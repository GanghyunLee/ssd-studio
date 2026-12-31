"""Copy a registered host file, then open an artifact terminal on its target."""

from __future__ import annotations

import asyncio
import hashlib
import os
import posixpath
import re
import secrets
import shlex
import stat
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from io import BufferedReader
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel

from ssd_studio.errors import ConflictError, InvalidRequestError, UnavailableError
from ssd_studio.models import Artifact, ArtifactDeployment, ExecResult, Terminal
from ssd_studio.services.artifacts import MAX_TERMINAL_TITLE, ArtifactService
from ssd_studio.services.environments import EnvironmentService
from ssd_studio.services.exec import ExecService
from ssd_studio.services.shell import join_command, quote_posix_path

if TYPE_CHECKING:
    from ssd_studio.terminal.service import TerminalService

_DRIVE_ABSOLUTE = re.compile(r"^[A-Za-z]:[/\\]")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

# Both connections use the same private staging directory. Keep the received file only
# after SHA-256 succeeds, and let the terminal consume it exactly once.
_UPLOAD = """
directory=$1 stage=$2 expected=$3 marker=$4
cd -P -- "$directory" || exit 1
umask 077
mkdir -- "$stage" || exit 1
keep=no
trap 'if [ "$keep" = no ]; then rm -f -- "$stage/file"; rmdir -- "$stage"; fi' 0
trap 'exit 1' HUP INT TERM
cat > "$stage/file" || exit 1
actual=$(sha256sum -b < "$stage/file") || exit 1
if [ "$actual" != "$expected *-" ]; then
    printf '\n%s:integrity\n' "$marker"
    exit 1
fi
keep=yes
printf '\n%s:verified\n' "$marker"
"""

_RUN = """
directory=$1 stage=$2 expected=$3 marker=$4 lock=$5 program=$6
shift 6
status() { printf '\n%s:%s\n' "$marker" "$1"; }
fail() { status not_started; exit 1; }
cd -P -- "$directory" || fail
[ -f "$stage/file" ] || fail
locked=no
cleanup() {
    rm -f -- "$stage/file"
    rmdir -- "$stage"
    if [ "$locked" = yes ]; then rmdir -- "$lock"; fi
}
trap cleanup 0
trap 'exit 1' HUP INT TERM
if ! (umask 077; mkdir -- "$lock"); then
    printf '%s\n' '대상 파일을 다른 배포가 사용 중이거나 잠금을 만들 수 없습니다.' >&2
    fail
fi
locked=yes
actual=$(sha256sum -b < "$stage/file") || fail
if [ "$actual" != "$expected *-" ]; then
    status integrity
    exit 1
fi
chmod u+x -- "$stage/file" && mv -fT -- "$stage/file" "$program" || fail
status running
"$program" "$@"
code=$?
status "exit:$code"
exit "$code"
"""

_CLEANUP = """
cd -P -- "$1" || exit 1
[ -d "$2" ] || exit 1
rm -f -- "$2/file" && rmdir -- "$2"
"""


class DeploymentResult(BaseModel):
    deployment: ArtifactDeployment
    terminal: Terminal | None = None


@dataclass(frozen=True)
class DeploymentTarget:
    path: str
    stage: str
    marker: str

    @property
    def program(self) -> str:
        return f"./{posixpath.basename(self.path)}"

    def command(self, script: str, *args: str) -> str:
        parent = quote_posix_path(posixpath.dirname(self.path))
        tail = shlex.join([self.stage, *args])
        return f"sh -c {shlex.quote(script)} sh {parent} {tail}"


class DeploymentService:
    def __init__(
        self,
        artifacts: ArtifactService,
        environments: EnvironmentService,
        executor: ExecService,
        terminals: TerminalService,
    ) -> None:
        self._artifacts = artifacts
        self._environments = environments
        self._exec = executor
        self._terminals = terminals

    async def deploy(
        self,
        project_id: str,
        artifact_id: str,
        *,
        workspace_id: str,
        environment_id: str,
        connection_version: str | None = None,
        path: str,
        cols: int,
        rows: int,
    ) -> DeploymentResult:
        environment = self._environments.get(environment_id)
        if connection_version is not None and connection_version != environment.connection_version:
            raise ConflictError(
                "SSH 접속 설정이 바뀌었습니다. 배포 대상을 다시 선택하세요.",
                code="environment_changed",
            )
        artifact, workspace_path = await self._artifacts.deployment_source(
            project_id, artifact_id, workspace_id
        )
        source_path = await self._source_path(artifact, workspace_path)
        path = await self._target_path(environment_id, path)
        report = ArtifactDeployment(
            source_workspace_id=workspace_id,
            source_path=str(source_path),
            target_environment=environment,
            target_path=path,
        )
        nonce = secrets.token_hex(16)
        destination = path
        launch_cwd = None
        if environment.kind == "wsl":
            try:
                physical, launch_cwd = await self._exec.resolve_wsl_cwd(
                    environment_id, posixpath.dirname(path)
                )
            except (InvalidRequestError, UnavailableError) as exc:
                report.error = exc.message
                return DeploymentResult(deployment=report)
            destination = posixpath.join(physical, posixpath.basename(path))
        target = DeploymentTarget(destination, f"./.ssd-studio-{nonce}", f"SSD_DEPLOY_{nonce}")
        try:
            with _open_source(source_path) as stream:
                checksum = await asyncio.to_thread(_hash_source, stream)
                report.sha256 = checksum
                upload_env, upload = self._environments.deployment_launch(
                    environment_id, target.command(_UPLOAD, checksum, target.marker)
                )
                cleanup_env, cleanup = self._environments.deployment_launch(
                    environment_id, target.command(_CLEANUP)
                )
                # Lock uses the name in the target directory, so alternate spellings of
                # its parent still serialize publication and execution of the same file.
                lock_name = posixpath.basename(path)
                if environment.kind == "wsl":
                    lock_name = lock_name.casefold()
                lock_id = hashlib.sha256(lock_name.encode("utf-8")).hexdigest()
                run_env, run = self._environments.deployment_launch(
                    environment_id,
                    target.command(
                        _RUN,
                        checksum,
                        target.marker,
                        f"./.ssd-studio-{lock_id}.lock",
                        target.program,
                        *artifact.args,
                    ),
                    terminal=True,
                )
                # Hashing yields to host edits. Check the actual launch specs before sending bytes.
                if any(
                    env.connection_version != environment.connection_version
                    for env in (upload_env, cleanup_env, run_env)
                ):
                    raise ConflictError(
                        "SSH 접속 설정이 바뀌었습니다. 배포 대상을 다시 선택하세요.",
                        code="environment_changed",
                    )
                result = await self._exec.run_spec(upload, stdin=stream)
        except OSError:
            report.error = "소스 실행 파일을 읽지 못했습니다. 파일과 읽기 권한을 확인하세요."
            return DeploymentResult(deployment=report)
        except UnavailableError as exc:
            report.error = (
                exc.message
                if exc.code.startswith("ssh_")
                else ("전송 프로그램을 시작하지 못했습니다. 대상 환경을 확인하세요.")
            )
            return DeploymentResult(deployment=report)

        if result.exit_code != 0 or f"{target.marker}:verified" not in result.stdout.splitlines():
            report.error = _transfer_error(result, environment.kind == "ssh", target.marker)
            return DeploymentResult(deployment=report)

        stage = posixpath.join(posixpath.dirname(destination), target.stage)
        report.staging_path = stage

        async def cleanup_notice() -> str:
            with suppress(UnavailableError):
                if (await self._exec.run_spec(cleanup, timeout=15)).exit_code == 0:
                    return ""
            return f" 배포 임시 폴더를 확인하세요. {stage}"

        report.transfer = "verified"
        report.execution = "starting"
        try:
            terminal = await self._terminals.create(
                environment_id,
                workspace_id=workspace_id,
                cwd=posixpath.dirname(path),
                title=artifact.name[:MAX_TERMINAL_TITLE],
                cols=cols,
                rows=rows,
                command=join_command("posix", path, artifact.args),
                artifact_id=artifact.id,
                deployment=(report, target.marker, run, launch_cwd),
            )
        except ConflictError as exc:
            if exc.code == "worktree_in_use" and (notice := await cleanup_notice()):
                raise ConflictError(exc.message + notice, code=exc.code) from exc
            raise
        except UnavailableError as exc:
            if exc.code == "service_closed":
                report.execution = "unknown"
                report.error = (
                    f"터미널 서비스가 종료됐습니다. 실행 상태와 임시 폴더를 확인하세요. {stage}"
                )
            else:
                report.execution = "not_started"
                report.error = "실행 터미널을 시작하지 못했습니다." + await cleanup_notice()
            return DeploymentResult(deployment=report)
        return DeploymentResult(deployment=terminal.deployment or report, terminal=terminal)

    async def _source_path(self, artifact: Artifact, workspace_path: str) -> Path:
        assert artifact.path is not None
        path = artifact.path
        environment = self._environments.get(artifact.environment_id)
        if environment.kind == "wsl" and path.startswith(("/", "~/")):
            path = await self._wsl_path(environment.id, path, "-w")
        source = Path(workspace_path, path)
        if not source.is_absolute():
            raise InvalidRequestError("소스 파일 경로를 Workspace에서 해석할 수 없다.")
        return source

    async def _target_path(self, environment_id: str, path: str) -> str:
        if not path or _CONTROL.search(path):
            raise InvalidRequestError("제어 문자가 없는 대상 파일 경로가 필요하다.")
        environment = self._environments.get(environment_id)
        if environment.kind == "ssh" and self._environments.shell_family(environment_id) != "posix":
            raise InvalidRequestError("SSH 배포에는 POSIX 원격 셸이 필요하다.")
        if environment.kind not in ("ssh", "wsl"):
            raise InvalidRequestError("배포 대상은 SSH 또는 WSL 실행 환경이어야 한다.")
        if environment.kind == "wsl" and _DRIVE_ABSOLUTE.match(path):
            if path.endswith(("/", "\\")):
                raise InvalidRequestError("대상 경로에 파일 이름이 필요하다.")
            path = await self._wsl_path(environment_id, path, "-u")
        if not path.startswith(("/", "~/")) or posixpath.basename(path) in ("", ".", ".."):
            raise InvalidRequestError("대상 파일의 절대 경로 또는 ~/ 경로가 필요하다.")
        return path

    async def _wsl_path(self, environment_id: str, path: str, direction: str) -> str:
        _, converter = self._environments.deployment_launch(
            environment_id, f"wslpath -a {direction} {quote_posix_path(path)}"
        )
        result = await self._exec.run_spec(converter, timeout=15)
        converted = result.stdout.removesuffix("\n")
        absolute = Path(converted).is_absolute() if direction == "-w" else converted.startswith("/")
        if result.exit_code != 0 or not absolute or _CONTROL.search(converted):
            raise InvalidRequestError("선택한 WSL 배포판에서 파일 경로를 변환하지 못했다.")
        return converted


@contextmanager
def _open_source(path: Path) -> Iterator[BufferedReader]:
    if not path.is_file():
        raise OSError("source is not a regular file")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    with open(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("source is not a regular file")
        yield stream


def _hash_source(stream: BufferedReader) -> str:
    checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    stream.seek(0)
    return checksum


def _transfer_error(result: ExecResult, ssh: bool, marker: str) -> str:
    if f"{marker}:integrity" in result.stdout.splitlines():
        return "전송된 파일의 SHA-256이 소스와 일치하지 않습니다."
    if result.timed_out:
        return "전송 시간이 초과됐습니다."
    if ssh and result.exit_code == 255:
        return (
            "SSH 연결 또는 인증에 실패했습니다. Studio의 공유 로그인 터미널에 먼저 로그인하거나 "
            "OpenSSH에서 호스트 키를 확인하고, "
            "키 파일 또는 SSH 에이전트로 ssh -o BatchMode=yes 접속이 되는지 확인하세요."
        )
    return "전송을 완료하지 못했습니다. 대상 폴더와 쓰기 권한, sha256sum 설치를 확인하세요."
