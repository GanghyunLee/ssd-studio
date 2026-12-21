"""격리된 VM의 호스트 선택과 전송. 실행 상태의 원본은 항상 대상 Linux의 QMP다."""

from __future__ import annotations

import base64
import json
import secrets
import shlex
import sys
import zlib
from functools import cache
from importlib.resources import files
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel

from ssd_studio.errors import ConflictError, InvalidRequestError, UnavailableError
from ssd_studio.models import Environment, LaunchSpec, Terminal
from ssd_studio.services.environments import EnvironmentService
from ssd_studio.services.exec import ExecService

if TYPE_CHECKING:
    from ssd_studio.terminal.service import TerminalService


class VmTarget(BaseModel):
    id: str
    label: str
    target_version: str | None


class VmStatus(BaseModel):
    environment_id: str
    state: Literal["running", "stopped", "unknown"]
    vm_id: str | None
    image: str | None
    images: list[str]
    qemu: bool
    accelerator: Literal["kvm", "tcg"] | None
    message: str


@cache
def _helper() -> str:
    # Linux에서 직접 읽을 수 있는 소스. Windows 명령줄 길이 제한을 위해 압축한다.
    source = files("ssd_studio.services").joinpath("vm_host.py").read_bytes()
    payload = base64.b64encode(zlib.compress(source)).decode("ascii")
    return f'import base64,zlib;exec(zlib.decompress(base64.b64decode("{payload}")))'


def _unknown(environment_id: str, reason: str) -> VmStatus:
    return VmStatus(
        environment_id=environment_id,
        state="unknown",
        vm_id=None,
        image=None,
        images=[],
        qemu=False,
        accelerator=None,
        message=f"가상 머신 상태를 확인할 수 없습니다. {reason}",
    )


class VmService:
    def __init__(
        self,
        environments: EnvironmentService,
        terminals: TerminalService,
        executor: ExecService | None = None,
    ) -> None:
        self._environments = environments
        self._terminals = terminals
        self._exec = executor or ExecService(environments)
        self._versions: dict[str, str] = {}
        environments.add_host_listener(self._forget_host)

    def _forget_host(self, environment_id: str) -> None:
        self._versions.pop(environment_id, None)

    def _version(self, environment_id: str) -> str | None:
        if not environment_id.startswith("ssh:"):
            return None
        if environment_id not in self._versions:
            self._versions[environment_id] = secrets.token_hex(16)
        return self._versions[environment_id]

    def targets(self) -> list[VmTarget]:
        return [
            VmTarget(
                id=env.id,
                label="로컬 Linux" if env.kind == "bash" else env.label,
                target_version=self._version(env.id),
            )
            for env in self._environments.list()
            if env.available
            and (
                (env.kind == "bash" and sys.platform == "linux")
                or env.kind == "wsl"
                or (env.kind == "ssh" and self._environments.shell_family(env.id) == "posix")
            )
        ]

    def _launch(
        self, environment_id: str, action: str, value: str, target_version: str | None = None
    ) -> tuple[Environment, LaunchSpec]:
        target = next((target for target in self.targets() if target.id == environment_id), None)
        if target is None:
            raise InvalidRequestError("로컬 Linux, WSL2 또는 등록한 Linux SSH 호스트를 선택하세요.")
        if action == "start" and target_version != target.target_version:
            raise ConflictError(
                "SSH 접속 설정이 바뀌었습니다. 대상을 다시 선택하세요.", code="environment_changed"
            )
        env = self._environments.get(environment_id)
        data = json.dumps([action, value, env.kind == "wsl"]).encode()
        argv = ["python3", "-I", "-c", _helper(), base64.b64encode(data).decode("ascii")]
        if env.kind == "bash":
            return env, LaunchSpec(argv, "posix", unset_env=self._environments.protected_env)
        # 배포와 동일한 비대화형 전송 정책(고정된 배포판 또는 호스트 키 검증, PTY 없음).
        return self._environments.deployment_launch(environment_id, "exec " + shlex.join(argv))

    async def _request(
        self, environment_id: str, action: str, value: str = "", target_version: str | None = None
    ) -> VmStatus:
        try:
            _, spec = self._launch(environment_id, action, value, target_version)
            version = self._version(environment_id)
            result = await self._exec.run_spec(spec, timeout=25)
            if version != self._version(environment_id):
                return _unknown(
                    environment_id, "SSH 접속 설정이 바뀌었습니다. 대상을 다시 선택하세요."
                )
            if result.timed_out:
                return _unknown(environment_id, "요청 시간이 초과되었습니다. 다시 조회하세요.")
            if result.exit_code != 0 or result.truncated:
                if environment_id.startswith("ssh:") and result.exit_code == 255:
                    return _unknown(
                        environment_id,
                        "SSH 연결과 호스트 키, 공개 키 인증을 확인한 후 다시 조회하세요.",
                    )
                return _unknown(environment_id, "대상의 Linux 환경과 Python 3 설치를 확인하세요.")
            data = json.loads(result.stdout)
            if not isinstance(data, dict):
                raise ValueError
            if "conflict" in data:
                raise ConflictError(str(data["conflict"]), code="vm_conflict")
            if "error" in data:
                return _unknown(environment_id, str(data["error"])[:512])
            status = VmStatus.model_validate({**data, "environment_id": environment_id})
            if status.state == "running" and not (status.vm_id and status.image):
                raise ValueError
            return status
        except UnavailableError as exc:
            return _unknown(environment_id, exc.message)
        except ValueError:
            return _unknown(environment_id, "실행 대상에서 올바른 응답을 받지 못했습니다.")

    async def status(self, environment_id: str) -> VmStatus:
        return await self._request(environment_id, "status")

    async def start(
        self, environment_id: str, image: str, target_version: str | None = None
    ) -> VmStatus:
        if (
            not image.endswith((".raw", ".img"))
            or len(image.encode()) > 255
            or not image.isprintable()
            or "/" in image
            or "\\" in image
        ):
            raise InvalidRequestError("전용 폴더의 .raw 또는 .img 파일 이름만 허용합니다.")
        return await self._request(environment_id, "start", image, target_version)

    async def stop(self, environment_id: str, vm_id: str) -> VmStatus:
        return await self._request(environment_id, "stop", vm_id)

    async def console(
        self, environment_id: str, vm_id: str, workspace_id: str | None = None
    ) -> Terminal:
        status = await self.status(environment_id)
        if status.state == "unknown":
            raise UnavailableError(status.message)
        if status.state != "running" or status.vm_id != vm_id:
            raise ConflictError("가상 머신이 변경되었습니다. 다시 조회하세요.", code="vm_conflict")
        # 연결할 때 호스트의 잠금 안에서 다시 QMP UUID를 검사한다.
        env, spec = self._launch(environment_id, "console", vm_id)
        return await self._terminals.create_console(
            environment=env, vm_id=vm_id, workspace_id=workspace_id, spec=spec
        )
