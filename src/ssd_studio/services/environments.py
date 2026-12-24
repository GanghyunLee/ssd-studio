"""실행 환경 탐지, SSH 호스트 관리, 실행 명세(`LaunchSpec`) 생성.

로컬 셸 탐지는 비용이 있어(`wsl.exe -l`, `git --exec-path`) 캐시하고 `refresh()`로만 다시 한다.
SSH 환경은 저장된 호스트에서 매번 만든다.
"""

from __future__ import annotations

import asyncio
import base64
import glob
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ssd_studio.errors import ConflictError, InvalidRequestError, NotFoundError, UnavailableError
from ssd_studio.models import (
    Environment,
    EnvironmentKind,
    LaunchSpec,
    ShellFamily,
    SshHost,
)
from ssd_studio.services._proc import ProtectedEnv, run_quiet
from ssd_studio.services.credentials import SshCredentials
from ssd_studio.services.events import EventBus
from ssd_studio.services.shared_ssh import MAX_PASSWORD_ATTEMPTS, SharedSshHost
from ssd_studio.services.shell import (
    is_windows_path,
    quote_cmd,
    quote_posix_path,
    quote_powershell,
    to_wsl_path,
)
from ssd_studio.services.state import StateStore, StudioState
from ssd_studio.terminal.integration import BASH_LAUNCH, bash_init, powershell_init

_LOG = logging.getLogger(__name__)
_IS_WINDOWS = sys.platform == "win32"

# 비대화형 PowerShell: 진행률 표시를 끄고 출력을 UTF-8로 강제한다.
# (5.1은 OEM 코드 페이지가 기본이다.)
# 사용자 명령은 별도 줄에 두어 오류 위치가 사용자 코드 기준으로 보이게 한다.
_PS_PRELUDE = (
    "$ProgressPreference='SilentlyContinue';"
    "try{[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)}catch{};"
    "$OutputEncoding=[Text.UTF8Encoding]::new($false)"
)
# PowerShell 5.1의 -Command는 네이티브 명령의 종료 코드를 0/1로 뭉갠다.
# 마지막 문장의 성공 여부와 $LASTEXITCODE로 되살린다.
_PS_EPILOGUE = "if(-not $?){if($LASTEXITCODE){exit $LASTEXITCODE};exit 1}"
# cmd는 시작할 때 코드 페이지를 읽어 두므로 같은 프로세스에서 chcp를 해도 내장 명령 출력은 그대로다.
# 바깥 cmd가 chcp 후 안쪽 cmd를 띄운다. 사용자 명령은 환경 변수로 전달해 바깥 cmd의 인용 규칙을
# 피한다(%확장은 한 번만 일어나 값 안의 %VAR%는 안쪽 cmd가 평소대로 확장한다).
_CMD_EXEC_VAR = "SSD_STUDIO_EXEC"
_CMD_OUTER = f"chcp 65001 >nul 2>&1 & %{_CMD_EXEC_VAR}%"
# 산출물 터미널(docs 9.3): 같은 전달 방식이지만 대화형 CMD 터미널과 같은 코드페이지를 쓴다.
_CMD_OUTER_TERMINAL = f"%{_CMD_EXEC_VAR}%"
_CMD_SPECIAL = frozenset('^&|<>()"')
_WSL_DISTRO = re.compile(r"[A-Za-z0-9._-]+")
_HOST = re.compile(r"[A-Za-z0-9_.:%\[\]-]+")
_WHITESPACE_OR_CONTROL = re.compile(r"[\s\x00-\x1f\x7f]")
_NUL_OR_NEWLINE = re.compile(r"[\x00\r\n]")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class SshHostSpec(BaseModel):
    """SSH 호스트 생성/수정 입력. 값이 ssh argv가 되므로 옵션으로 해석될 수 있는 값을 막는다."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=100)
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=22, ge=1, le=65535)
    user: str | None = Field(default=None, max_length=100)
    identity_file: str | None = Field(default=None, max_length=1024)
    remote_shell: ShellFamily = "posix"
    shared_login: bool = False
    openssh_only: bool = False

    @model_validator(mode="after")
    def _shared_user(self) -> SshHostSpec:
        if self.shared_login and not self.user:
            raise ValueError("직접 SSH 연결에는 사용자 이름이 필요합니다.")
        if self.shared_login and self.openssh_only:
            raise ValueError("SSH 로그인 방식을 하나만 선택하세요.")
        return self

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if _CONTROL.search(value):
            raise ValueError("이름에 제어 문자를 쓸 수 없다")
        return value

    @field_validator("host")
    @classmethod
    def _host(cls, value: str) -> str:
        if value.startswith("-") or not _HOST.fullmatch(value):
            raise ValueError("호스트는 영문자, 숫자, '.', '-', '_', ':', '%', '[]'만 쓸 수 있다")
        return value

    @field_validator("user")
    @classmethod
    def _user(cls, value: str | None) -> str | None:
        if not value:
            return None
        if value.startswith("-") or _WHITESPACE_OR_CONTROL.search(value):
            raise ValueError("사용자 이름은 '-'로 시작하거나 공백·제어 문자를 포함할 수 없다")
        return value

    @field_validator("identity_file")
    @classmethod
    def _identity(cls, value: str | None) -> str | None:
        if not value:
            return None
        if value.startswith("-") or _CONTROL.search(value):
            raise ValueError("키 파일 경로는 '-'로 시작하거나 제어 문자를 포함할 수 없다")
        return value


class DiscoveredSshHost(BaseModel):
    """`~/.ssh/config`의 Host 항목.

    `host`에 별칭을 넣어 ssh가 설정 파일(ProxyJump 등)을 그대로 적용하게 한다.
    """

    name: str
    host: str
    hostname: str | None = None
    port: int = 22
    user: str | None = None
    identity_file: str | None = None


@dataclass(frozen=True)
class _LocalShell:
    environment: Environment
    executable: str
    env: dict[str, str] = field(default_factory=dict)
    distro: str | None = None


@dataclass(frozen=True)
class _Detected:
    shells: dict[str, _LocalShell]
    ssh: str | None


class EnvironmentService:
    def __init__(
        self,
        state: StateStore,
        events: EventBus,
        *,
        ssh_config: Path | None = None,
        protected_env: ProtectedEnv | None = None,
    ) -> None:
        """`protected_env`: ProjectService와 공유할 보호 목록. 없으면 이 서비스 전용으로 만든다."""
        self._state = state
        self._events = events
        self._ssh_config = ssh_config or Path.home() / ".ssh" / "config"
        # 탐지 실행만 직렬화한다. 읽기는 캐시 참조를 락 없이 읽는다(교체는 원자적). 탐지 중
        # (`wsl -l`은 수십 초 걸릴 수 있다) 이벤트 루프의 조회가 막히지 않게 하기 위해서다.
        self._detect_lock = threading.Lock()
        self._detected: _Detected | None = None
        self._protected = protected_env or ProtectedEnv()
        self._host_listeners: list[Callable[[str], None]] = []
        self._ssh_credentials = SshCredentials(state.path)
        self._shared: dict[str, SharedSshHost] = {}
        self._automatic_ssh: dict[str, SharedSshHost] = {}
        self.add_host_listener(self._disconnect)
        self.on_ssh_connected: Callable[[str], None] | None = None

    def _disconnect(self, environment_id: str) -> None:
        shared = self._shared.pop(environment_id, None)
        if shared:
            shared.close()
        automatic = self._automatic_ssh.pop(environment_id, None)
        if automatic:
            automatic.close()

    def shared_launch(self, environment_id: str, command: str | None = None) -> LaunchSpec:
        host = self._ssh_host_for(environment_id)
        if not host.shared_login:
            raise InvalidRequestError("공유 로그인 환경이 아닙니다.")
        if environment_id not in self._shared:
            self._shared[environment_id] = SharedSshHost(
                host,
                [],
                self.on_ssh_connected,
                resolve_target=lambda: self._resolve_shared_target(host),
            )
        return LaunchSpec(
            [], host.remote_shell, shared_ssh=self._shared[environment_id], ssh_command=command
        )

    async def _resolve_shared_target(self, host: SshHost) -> tuple[SshHost, list[Path]]:
        ssh = self._require_ssh()
        target = await asyncio.to_thread(_automatic_ssh_target, ssh, host, self._ssh_config)
        if target is None:
            raise UnavailableError(
                "이 SSH 설정으로 직접 연결할 수 없습니다. 기본 OpenSSH로 다시 열어 "
                "호스트 키 또는 점프 호스트 설정을 확인하세요.",
                code="ssh_shared_unsupported",
            )
        return target

    def ssh_shared_launch(self, environment_id: str, command: str) -> LaunchSpec | None:
        if self._ssh_host_for(environment_id).shared_login:
            return self.shared_launch(environment_id, command)
        shared = self._automatic_ssh.get(environment_id)
        if shared and shared.has_shell:
            return LaunchSpec([], shared.host.remote_shell, shared_ssh=shared, ssh_command=command)
        return None

    def add_host_listener(self, listener: Callable[[str], None]) -> None:
        """SSH 호스트의 접속 설정(host·port·user·identity_file·remote_shell)을 고치거나 호스트를
        지우면 `listener("ssh:<id>")`(같은 id가 다른 기계일 수 있다)."""
        self._host_listeners.append(listener)

    def _host_changed(self, environment_id: str) -> None:
        for listener in self._host_listeners:
            try:
                listener(environment_id)
            except Exception:
                _LOG.exception("SSH 호스트 변경 알림 실패: %s", environment_id)

    # --- 탐지 ---

    def detect(self, *, force: bool = False) -> None:
        """로컬 환경을 탐지해 캐시한다. 블로킹 호출이므로 루프에서는 `refresh()`를 쓴다.

        캐시가 없을 때의 첫 탐지도 블로킹이므로 앱은 시작 시 스레드에서 미리 호출한다.
        """
        if self._detected is not None and not force:
            return
        with self._detect_lock:
            if self._detected is not None and not force:
                return
            self._detected = detect_local()

    # --- 보호 대상 환경 변수 ---

    def set_protected_env(self, names: Iterable[str]) -> None:
        """터미널과 exec 자식 프로세스의 상속 환경에서 뺄 변수 이름(Provider API 키 등).

        호출할 때마다 목록 전체를 바꾼다. 이후 만드는 모든 `LaunchSpec.unset_env`에 들어간다.
        모델이 `env`나 `Get-ChildItem Env:`를 실행해도 키가 Tool 결과로 새지 않게 하기 위해서다.
        """
        self._protected.set(names)

    @property
    def protected_env(self) -> tuple[str, ...]:
        return self._protected.names

    async def refresh(self) -> list[Environment]:
        await asyncio.to_thread(self.detect, force=True)
        self._events.publish({"type": "environments_changed"})
        return self.list()

    def list(self) -> list[Environment]:
        detected = self._local()
        state = self._state.snapshot()
        local = [shell.environment for shell in detected.shells.values()]
        return local + [_ssh_environment(host, detected.ssh) for host in state.ssh_hosts]

    def get(self, environment_id: str) -> Environment:
        if environment_id.startswith("ssh:"):
            return _ssh_environment(self._ssh_host_for(environment_id), self._local().ssh)
        return self._local_environment(environment_id)

    def shell_family(self, environment_id: str) -> ShellFamily:
        if environment_id.startswith("ssh:"):
            return self._ssh_host_for(environment_id).remote_shell
        return _FAMILY[self._local_shell(environment_id).environment.kind]

    # --- 실행 명세 ---

    def terminal_launch(
        self, environment_id: str, cwd: str | None
    ) -> tuple[Environment, LaunchSpec]:
        """대화형 셸 실행 명세. SSH는 cwd를 무시한다(원격 경로를 알 수 없다)."""
        environment, spec = self._terminal_spec(environment_id, cwd)
        return environment, replace(spec, unset_env=self._protected.names)

    async def user_terminal_launch(
        self, environment_id: str, cwd: str | None, openssh: bool = False
    ) -> tuple[Environment, LaunchSpec]:
        if not environment_id.startswith("ssh:"):
            return self.terminal_launch(environment_id, cwd)
        host = self._ssh_host_for(environment_id)
        if openssh:
            environment, spec = self._openssh_terminal(host)
            return environment, replace(spec, unset_env=self._protected.names)
        ssh = self._local().ssh
        if host.shared_login:
            environment, spec = self.terminal_launch(environment_id, cwd)
            return environment, replace(spec, ssh_credentials=self._ssh_credentials)
        if host.openssh_only or ssh is None:
            return self.terminal_launch(environment_id, cwd)

        automatic = await asyncio.to_thread(_automatic_ssh_target, ssh, host, self._ssh_config)
        current = self._ssh_host_for(environment_id)
        if _ssh_connection_settings(current) != _ssh_connection_settings(host):
            return self.terminal_launch(environment_id, cwd)
        shared = self._automatic_ssh.get(environment_id)
        same_connection = False
        if shared and automatic:
            target, known_hosts = automatic
            same_connection = (
                _ssh_connection_settings(shared.host) == _ssh_connection_settings(target)
                and shared.known_hosts == known_hosts
            )
        if shared and shared.has_shell and not same_connection:
            raise ConflictError("SSH 설정이 바뀌었습니다. 공유 터미널을 닫고 다시 접속하세요.")
        if automatic is None:
            return self.terminal_launch(environment_id, cwd)
        target, known_hosts = automatic
        if shared is None or not same_connection:
            shared = SharedSshHost(target, known_hosts, self.on_ssh_connected)
            self._automatic_ssh[environment_id] = shared
        environment = _ssh_environment(current, ssh).model_copy(
            update={"shared_login": True, "detail": target.destination}
        )
        return environment, LaunchSpec(
            [], host.remote_shell, shared_ssh=shared, ssh_credentials=self._ssh_credentials
        )

    def integrated_terminal_launch(
        self,
        environment: Environment,
        spec: LaunchSpec,
        cwd: str | None,
        scope: str,
        artifact: bool,
    ) -> LaunchSpec | None:
        """Start an owned interactive shell. The caller verifies its first prompt before use."""
        kind = environment.kind
        if kind == "powershell":
            init = powershell_init(scope, artifact=artifact)
            if artifact and cwd and spec.cwd:
                init = _with_remote_cwd("powershell", init, str(Path(spec.cwd).absolute()))
            encoded = base64.b64encode(init.encode("utf-16-le")).decode("ascii")
            return replace(
                spec, argv=[spec.argv[0], "-NoLogo", "-NoExit", "-EncodedCommand", encoded]
            )
        if kind in ("bash", "gitbash"):
            return replace(
                spec,
                argv=[spec.argv[0], "-c", BASH_LAUNCH, "bash", bash_init(scope, artifact=artifact)],
            )
        if kind == "wsl":
            target = _wsl_cwd(cwd) or "~"
            # A non-Bash login shell uses the ordinary launch after this probe exits.
            launch = (
                'if [ "${SHELL##*/}" != bash ]; then exit 0; fi\n' if not artifact else ""
            ) + 'exec bash -c "$1" bash "$2"'
            return replace(
                spec,
                argv=[
                    *spec.argv[:5],
                    "--exec",
                    "sh",
                    "-c",
                    f"{_WSL_CHANGE_DIR}shift\n{launch}",
                    "sh",
                    target,
                    BASH_LAUNCH,
                    bash_init(scope, artifact=artifact),
                ],
                env={**spec.env, "WSL_UTF8": "1"},
            )
        return None

    def exec_launch(self, environment_id: str, command: str, cwd: str | None) -> LaunchSpec:
        """비대화형 실행 명세(docs 5.3). 명령 문자열은 해당 셸이 해석한다."""
        spec = self._exec_spec(environment_id, command, cwd)
        return replace(spec, unset_env=self._protected.names)

    def deployment_launch(
        self, environment_id: str, command: str, *, terminal: bool = False
    ) -> tuple[Environment, LaunchSpec]:
        """File deployment uses a fixed POSIX script and an explicit transport."""
        _check_command(command, None)
        if environment_id.startswith("ssh:"):
            host = self._ssh_host_for(environment_id)
            if host.remote_shell != "posix":
                raise InvalidRequestError("SSH 배포에는 POSIX 원격 셸이 필요하다.")
            shared = self.ssh_shared_launch(environment_id, command)
            if shared is not None:
                return self.get(environment_id), replace(shared, ssh_pty=terminal)
            return self._ssh_transfer_launch(host, command, terminal=terminal)
        shell = self._local_shell(environment_id)
        if shell.environment.kind != "wsl":
            raise InvalidRequestError("배포 대상은 SSH 또는 WSL 실행 환경이어야 한다.")
        assert shell.distro is not None
        argv = [shell.executable, "-d", shell.distro, "--cd", "~", "--exec", "sh", "-c", command]
        return shell.environment, LaunchSpec(
            argv, "posix", env={"WSL_UTF8": "1"}, unset_env=self._protected.names
        )

    def windows_vm_launch(
        self, environment_id: str, bootstrap: str, prefix: bytes
    ) -> tuple[Environment, LaunchSpec]:
        if environment_id.startswith("ssh:"):
            host = self._ssh_host_for(environment_id)
            if host.remote_shell not in {"powershell", "cmd"}:
                raise InvalidRequestError("Windows VM에는 PowerShell 또는 CMD 원격 셸이 필요하다.")
            command = f'python.exe -I -c "{bootstrap}"'
            spec = self.ssh_shared_launch(environment_id, command)
            if spec is not None:
                return self.get(environment_id), replace(spec, stdin_prefix=prefix)
            env, spec = self._ssh_transfer_launch(host, command)
            return env, replace(spec, stdin_prefix=prefix)
        env = self.get(environment_id)
        if env.kind != "powershell" or sys.platform != "win32":
            raise InvalidRequestError("로컬 Windows 실행 환경을 선택하세요.")
        python = "python.exe" if getattr(sys, "frozen", False) else sys.executable
        return env, LaunchSpec(
            [python, "-I", "-c", bootstrap],
            "powershell",
            unset_env=self._protected.names,
            stdin_prefix=prefix,
        )

    def _ssh_transfer_launch(
        self, host: SshHost, command: str, *, terminal: bool = False
    ) -> tuple[Environment, LaunchSpec]:
        ssh = self._require_ssh()
        argv = [ssh, "-tt" if terminal else "-T", "-e", "none"]
        for option in (
            "BatchMode=yes",
            "PreferredAuthentications=publickey",
            "ConnectTimeout=15",
            "ServerAliveInterval=10",
            "ServerAliveCountMax=3",
            "StrictHostKeyChecking=yes",
            "ControlPath=none",
            "ClearAllForwardings=yes",
            "ForwardAgent=no",
            "ForwardX11=no",
            "PermitLocalCommand=no",
            "RemoteCommand=none",
        ):
            argv.extend(("-o", option))
        argv.extend((*_ssh_options(host), "--", host.host, command))
        return _ssh_environment(host, ssh), LaunchSpec(
            argv, host.remote_shell, unset_env=self._protected.names
        )

    def ssh_disk_query_launch(
        self, environment_id: str, command: str
    ) -> tuple[Environment, LaunchSpec]:
        """Run a fixed query with a local authentication prompt and no remote PTY."""
        _check_command(command, None)
        host = self._ssh_host_for(environment_id)
        argv = [self._require_ssh(), "-T", "-e", "none"]
        for option in (
            "BatchMode=no",
            "ConnectTimeout=15",
            "StrictHostKeyChecking=yes",
            "ControlPath=none",
            "ClearAllForwardings=yes",
            "ForwardAgent=no",
            "ForwardX11=no",
            "PermitLocalCommand=no",
        ):
            argv.extend(("-o", option))
        argv.extend((*_ssh_options(host), "--", host.host, command))
        return _ssh_environment(host, argv[0]), LaunchSpec(
            argv, shell_family=host.remote_shell, unset_env=self._protected.names
        )

    def command_terminal_launch(
        self, environment_id: str, command: str, cwd: str | None
    ) -> tuple[Environment, LaunchSpec]:
        """산출물 터미널의 실행 명세(docs 9.3). 셸이 명령 한 줄을 실행하고 끝난다.

        PTY에서 도는 대화형 프로세스다. 프로세스 종료 코드가 명령의 종료 코드다. 사용자가 그 탭에서
        프롬프트(`Read-Host`, SSH 비밀번호·호스트 키 확인)에 답할 수 있게 비대화형 옵션
        (`-NonInteractive`, `BatchMode`)을 쓰지 않는다.
        """
        spec = self._command_terminal_spec(environment_id, command, cwd)
        return self.get(environment_id), replace(spec, unset_env=self._protected.names)

    def _command_terminal_spec(
        self, environment_id: str, command: str, cwd: str | None
    ) -> LaunchSpec:
        _check_command(command, cwd)
        if environment_id.startswith("ssh:"):
            host = self._ssh_host_for(environment_id)
            if host.remote_shell == "cmd":
                command = _single_cmd_line(command)
            if host.remote_shell == "powershell":
                # 원격 PowerShell의 -Command도 네이티브 명령의 종료 코드를 0/1로 뭉갠다.
                command = f"{command}\n{_PS_EPILOGUE}"
            remote = _with_remote_cwd(host.remote_shell, command, cwd)
            # -tt: 원격 프로그램이 터미널을 얻어 대화형으로 돈다. BatchMode를 쓰지 않아 비밀번호와
            # 처음 보는 호스트 키 확인을 이 탭에서 사용자가 입력한다.
            argv = [self._require_ssh(), "-tt", *_ssh_options(host), "--", host.host, remote]
            return LaunchSpec(argv, shell_family=host.remote_shell)
        shell = self._local_shell(environment_id)
        kind = shell.environment.kind
        if kind == "wsl":
            return self._exec_spec(environment_id, command, cwd)
        exe = shell.executable
        local_cwd = _local_cwd(cwd)
        if kind == "powershell":
            # 대화형 터미널처럼 프로필을 읽는다(그래서 `exec_command`의 -NoProfile 실행과
            # 별칭·함수가 다를 수 있다). 프로필이 위치를 바꿨을 수 있으므로 작업 폴더로 다시
            # 이동한다(원격과 같은 try/catch: 실패하면 명령을 실행하지 않고 1로 끝난다. 프로필이
            # 위치를 바꿔도 같은 폴더이도록 절대 경로로). 에필로그가 네이티브 명령의 종료 코드를
            # 되살린다.
            script = f"{command}\n{_PS_EPILOGUE}"
            if cwd:
                local_cwd = str(Path(local_cwd).absolute())
                script = _with_remote_cwd("powershell", script, local_cwd)
            argv = [exe, "-NoLogo", "-Command", script]
            return LaunchSpec(argv, "powershell", cwd=local_cwd)
        if kind == "cmd":
            return _cmd_spec(exe, command, local_cwd, _CMD_OUTER_TERMINAL)
        # gitbash, bash: 로그인 셸이어야 Git Bash의 PATH(/usr/bin 등)가 잡힌다.
        argv = [exe, "--login", "-c", command]
        return LaunchSpec(argv, "posix", cwd=local_cwd, env=dict(shell.env))

    def _terminal_spec(
        self, environment_id: str, cwd: str | None
    ) -> tuple[Environment, LaunchSpec]:
        if environment_id.startswith("ssh:"):
            host = self._ssh_host_for(environment_id)
            if host.shared_login:
                return self.get(environment_id), self.shared_launch(environment_id)
            return self._openssh_terminal(host)
        shell = self._local_shell(environment_id)
        environment = self._local_environment(environment_id)
        exe = shell.executable
        if environment.kind == "wsl":
            assert shell.distro is not None
            argv = [exe, "-d", shell.distro, "--cd", "~"]
            target = _wsl_cwd(cwd)
            if target is not None:
                # cd에 실패하면 셸을 띄우지 않고 오류를 남긴 채 끝난다(엉뚱한 위치에서 시작 방지).
                login = 'exec "${SHELL:-/bin/sh}" -l'
                argv += ["--exec", "sh", "-c", f"{_WSL_CD}\n{login}", "sh", target]
            return environment, LaunchSpec(argv, shell_family="posix")
        local_cwd = _local_cwd(cwd)
        if environment.kind == "powershell":
            argv = [exe, "-NoLogo"]
        elif environment.kind == "cmd":
            argv = [exe]
        else:  # gitbash, bash
            argv = [exe, "--login", "-i"]
        family = _FAMILY[environment.kind]
        return environment, LaunchSpec(argv, family, cwd=local_cwd, env=dict(shell.env))

    def _openssh_terminal(self, host: SshHost) -> tuple[Environment, LaunchSpec]:
        ssh = self._require_ssh()
        argv = [
            ssh,
            "-tt",
            "-o",
            f"NumberOfPasswordPrompts={MAX_PASSWORD_ATTEMPTS}",
            *_ssh_options(host),
            "--",
            host.host,
        ]
        environment = _ssh_environment(host, ssh).model_copy(update={"shared_login": False})
        return environment, LaunchSpec(argv, shell_family=host.remote_shell)

    def _exec_spec(self, environment_id: str, command: str, cwd: str | None) -> LaunchSpec:
        _check_command(command, cwd)
        if environment_id.startswith("ssh:"):
            host = self._ssh_host_for(environment_id)
            if host.remote_shell == "cmd":
                command = _single_cmd_line(command)
            remote = _with_remote_cwd(host.remote_shell, command, cwd)
            shared = self.ssh_shared_launch(environment_id, remote)
            if shared is not None:
                return shared
            argv = [
                self._require_ssh(),
                "-o",
                "BatchMode=yes",
                "-o",
                "ConnectTimeout=15",
                "-T",
                *_ssh_options(host),
                "--",
                host.host,
                remote,
            ]
            return LaunchSpec(argv, shell_family=host.remote_shell)
        shell = self._local_shell(environment_id)
        kind = shell.environment.kind
        exe = shell.executable
        if kind == "wsl":
            assert shell.distro is not None
            # `--`는 남은 인수를 이어 붙여 기본 셸에 다시 해석시킨다(`$`, 백틱 확장).
            # `--exec`는 argv를 그대로 넘긴다.
            argv = [exe, "-d", shell.distro, "--cd", "~", "--exec", "bash", "-lc"]
            target = _wsl_cwd(cwd)
            if target is None:
                argv.append(command)
            else:
                argv += [f"{_WSL_CD}\n{command}", "bash", target]
            # wsl.exe 자체 오류 메시지는 기본이 UTF-16이라 출력 디코딩이 깨진다.
            return LaunchSpec(argv, shell_family="posix", env={"WSL_UTF8": "1"})
        local_cwd = _local_cwd(cwd)
        if kind == "powershell":
            script = f"{_PS_PRELUDE}\n{command}\n{_PS_EPILOGUE}"
            argv = [exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script]
            return LaunchSpec(argv, "powershell", cwd=local_cwd)
        if kind == "cmd":
            return _cmd_spec(exe, command, local_cwd, _CMD_OUTER)
        # gitbash, bash: 로그인 셸이어야 Git Bash의 PATH(/usr/bin 등)가 잡힌다.
        return LaunchSpec([exe, "-lc", command], "posix", cwd=local_cwd, env=dict(shell.env))

    # --- SSH 호스트 ---

    def list_ssh_hosts(self) -> list[SshHost]:
        return self._state.snapshot().ssh_hosts

    def has_ssh_password(self, host_id: str) -> bool:
        return self._ssh_credentials.has_password(host_id)

    def forget_ssh_password(self, host_id: str) -> None:
        self.get_ssh_host(host_id)
        self._ssh_credentials.discard(host_id)

    def get_ssh_host(self, host_id: str) -> SshHost:
        for host in self._state.snapshot().ssh_hosts:
            if host.id == host_id:
                return host
        raise NotFoundError(f"SSH 호스트를 찾을 수 없다: {host_id}")

    def create_ssh_host(self, spec: SshHostSpec) -> SshHost:
        host = SshHost(id=secrets.token_hex(6), **spec.model_dump())

        def add(state: StudioState) -> SshHost:
            state.ssh_hosts.append(host)
            return host

        created = self._state.update(add)
        self._events.publish({"type": "environments_changed"})
        return created

    def update_ssh_host(self, host_id: str, spec: SshHostSpec) -> SshHost:
        def replace(state: StudioState) -> tuple[SshHost, SshHost]:
            for index, existing in enumerate(state.ssh_hosts):
                if existing.id == host_id:
                    updated = SshHost(id=host_id, **spec.model_dump())
                    if _ssh_connection_settings(existing) != _ssh_connection_settings(updated):
                        credential_update.enter_context(self._ssh_credentials.discarding(host_id))
                    state.ssh_hosts[index] = updated
                    return existing, updated
            raise NotFoundError(f"SSH 호스트를 찾을 수 없다: {host_id}")

        with ExitStack() as credential_update:
            existing, updated = self._state.update(replace)
        if _ssh_connection_settings(existing) != _ssh_connection_settings(updated):
            self._host_changed(f"ssh:{host_id}")
        self._events.publish({"type": "environments_changed"})
        return updated

    def delete_ssh_host(self, host_id: str) -> None:
        def remove(state: StudioState) -> None:
            before = len(state.ssh_hosts)
            state.ssh_hosts = [h for h in state.ssh_hosts if h.id != host_id]
            if len(state.ssh_hosts) == before:
                raise NotFoundError(f"SSH 호스트를 찾을 수 없다: {host_id}")

        self.get_ssh_host(host_id)
        with self._ssh_credentials.discarding(host_id):
            self._state.update(remove)
        self._host_changed(f"ssh:{host_id}")
        self._events.publish({"type": "environments_changed"})

    def discovered(self) -> list[DiscoveredSshHost]:
        return parse_ssh_config(self._ssh_config)

    # --- 내부 ---

    def _local(self) -> _Detected:
        detected = self._detected
        if detected is None:
            self.detect()
            detected = self._detected
        assert detected is not None
        return detected

    def _local_shell(self, environment_id: str) -> _LocalShell:
        shell = self._local().shells.get(environment_id)
        if shell is None:
            raise NotFoundError(f"실행 환경을 찾을 수 없다: {environment_id}")
        return shell

    def _local_environment(self, environment_id: str) -> Environment:
        return self._local_shell(environment_id).environment

    def _ssh_host_for(self, environment_id: str) -> SshHost:
        return self.get_ssh_host(environment_id.removeprefix("ssh:"))

    def _require_ssh(self) -> str:
        ssh = self._local().ssh
        if ssh is None:
            raise UnavailableError("ssh 클라이언트를 찾을 수 없다.")
        return ssh


def claude_shell_environment_id(tool_name: str) -> str:
    """Claude Code 자체 셸 Tool(`Bash`, `PowerShell`)이 도는 로컬 실행 환경 id(docs 7.7, 9.4).

    Claude는 Studio 서버 기계에서 돈다. Windows의 `Bash`는 Git Bash(`gitbash`)다.
    """
    if tool_name == "PowerShell":
        return "powershell"
    return "gitbash" if _IS_WINDOWS else "bash"


_FAMILY: dict[str, ShellFamily] = {
    "powershell": "powershell",
    "cmd": "cmd",
    "gitbash": "posix",
    "wsl": "posix",
    "bash": "posix",
}


def _ssh_environment(host: SshHost, ssh: str | None) -> Environment:
    detail = host.destination
    return Environment(
        id=f"ssh:{host.id}",
        kind="ssh",
        label=host.name,
        location="remote",
        detail=detail if ssh else f"{detail} (ssh 클라이언트 없음)",
        available=ssh is not None,
        connection_version=hashlib.sha256(
            json.dumps(_ssh_connection_settings(host), sort_keys=True).encode()
        ).hexdigest(),
        shared_login=host.shared_login,
        openssh_only=host.openssh_only,
    )


def _ssh_connection_settings(host: SshHost) -> dict[str, object]:
    return host.model_dump(exclude={"id", "name"})


def _automatic_ssh_target(
    ssh: str, host: SshHost, user_config: Path
) -> tuple[SshHost, list[Path]] | None:
    """Resolve a direct OpenSSH destination without changing its other connection options."""
    import asyncssh

    options = [*_ssh_options(host), "--", host.host]
    try:
        identity = Path(host.identity_file).expanduser() if host.identity_file else None
        if identity and not identity.is_file():
            return None
        effective = run_quiet([ssh, "-G", *options], timeout=3)
        defaults = run_quiet([ssh, "-G", "-F", "none", *options], timeout=3)
        if effective.returncode or defaults.returncode:
            return None
        endpoint = (
            b"hostname ",
            b"user ",
            b"port ",
            # Local logging and keepalives don't change the destination or authentication.
            b"loglevel ",
            b"serveraliveinterval ",
            b"serveralivecountmax ",
            # The shared connection always verifies the key against known_hosts.
            b"stricthostkeychecking ",
        )
        effective_lines = effective.stdout.splitlines()
        if [line for line in effective_lines if not line.startswith(endpoint)] != [
            line for line in defaults.stdout.splitlines() if not line.startswith(endpoint)
        ]:
            return None
        settings = dict(
            line.split(" ", 1) for line in effective.stdout.decode().splitlines() if " " in line
        )
        hostname = settings["hostname"].removeprefix("[").removesuffix("]")
        user = settings["user"]
        port = int(settings["port"])
        global_dir = (
            Path(os.environ.get("PROGRAMDATA", "C:/ProgramData")) / "ssh"
            if _IS_WINDOWS
            else Path("/etc/ssh")
        )
        paths = [
            user_config.with_name("known_hosts"),
            user_config.with_name("known_hosts2"),
            global_dir / "ssh_known_hosts",
            global_dir / "ssh_known_hosts2",
        ]
        known_hosts = [path for path in paths if path.is_file()]
        if known_hosts:
            name = hostname if port == 22 else f"[{hostname}]:{port}"
            keys, authorities, *_ = asyncssh.read_known_hosts(
                [str(path) for path in known_hosts]
            ).match(name, "", None)
            if keys or authorities:
                return host.model_copy(
                    update={
                        "host": hostname,
                        "user": user,
                        "port": port,
                        "identity_file": str(identity) if identity else None,
                    }
                ), known_hosts
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, asyncssh.Error):
        pass
    return None


def _ssh_options(host: SshHost) -> list[str]:
    # 기본값은 넘기지 않는다. `-p 22`를 붙이면 ~/.ssh/config의 Port 설정을 덮어쓴다.
    options: list[str] = []
    if host.port != 22:
        options += ["-p", str(host.port)]
    if host.identity_file:
        options += ["-i", host.identity_file]
    if host.user:
        options += ["-l", host.user]
    return options


def _with_remote_cwd(family: ShellFamily, command: str, cwd: str | None) -> str:
    """원격 셸이 `cwd`로 이동한 뒤 `command`를 실행하는 문자열. 이동에 실패하면 셸을 끝낸다.

    `cd X && command`는 쓰지 않는다. `&&`는 명령의 첫 문장에만 걸려 `a; b`, `a || b`, 여러 줄
    명령, cmd의 `a & b`에서 뒷부분이 원격 홈에서 실행된다.
    """
    if not cwd:
        return command
    if family == "posix":
        # `_WSL_CD`처럼 cd를 따로 한 줄로 두어 명령의 문법과 상관없이 먼저 끝나게 한다.
        return f"cd -- {quote_posix_path(cwd)} || exit 1\n{command}"
    if family == "powershell":
        # Set-Location 실패는 기본적으로 종료 오류가 아니어서 `;` 뒤 명령이 원격 홈에서 실행된다.
        # -ErrorAction Stop만으로는 부족하다: 명령 안의 `trap`은 같은 범위의 앞 문장 오류도 잡아
        # 이어서 실행한다. try/catch는 trap보다 먼저 잡고 `exit`는 trap이 막지 못한다.
        return (
            f"try{{Set-Location -LiteralPath {quote_powershell(cwd)} -ErrorAction Stop}}"
            f"catch{{[Console]::Error.WriteLine($_.Exception.Message);exit 1}}; {command}"
        )
    # sshd는 명령을 `cmd /c <한 줄>`로 실행한다. `&`는 `||`보다 약하게 묶여
    # `(cd || exit /b 1) & command`로 읽히고, `exit /b`는 `/c` 줄의 나머지를 실행하지 않고 끝낸다.
    return f"cd /d {quote_cmd(cwd)} || exit /b 1 & {command}"


def _cmd_spec(exe: str, command: str, cwd: str, outer: str) -> LaunchSpec:
    """바깥 cmd가 환경 변수로 받은 안쪽 cmd 줄을 실행한다(바깥 cmd의 인용 규칙을 피한다).

    `outer`: exec는 `chcp 65001` 뒤에 실행하고, 산출물 터미널은 그대로 실행한다.
    """
    line = _single_cmd_line(command)
    escaped = "".join(f"^{ch}" if ch in _CMD_SPECIAL else ch for ch in line)
    inner = f'"{exe}" /d /s /c ^"{escaped}^"'
    argv = [exe, "/d", "/v:off", "/s", "/c", outer]
    return LaunchSpec(argv, "cmd", cwd=cwd, env={_CMD_EXEC_VAR: inner})


def _check_command(command: str, cwd: str | None) -> None:
    if not command.strip():
        raise InvalidRequestError("명령이 비어 있다.")
    if "\x00" in command:
        raise InvalidRequestError("명령에 NUL 문자를 쓸 수 없다.")
    if cwd and _NUL_OR_NEWLINE.search(cwd):
        # 원격에서는 cd 줄을 끊어 뒤를 명령으로 실행시킬 수 있다. 정상 경로에는 없다.
        raise InvalidRequestError("작업 디렉터리에 NUL·줄바꿈 문자를 쓸 수 없다.")


def _single_cmd_line(command: str) -> str:
    """cmd에 넘길 한 줄. `cmd /c`는 첫 줄만 실행하고 나머지를 조용히 버리므로 여러 줄은 거부한다.

    sshd도 원격 cmd에 `cmd /c <명령>`으로 넘긴다.
    """
    line = command.strip("\r\n")
    if "\n" in line or "\r" in line:
        raise InvalidRequestError("cmd 환경은 여러 줄 명령을 지원하지 않는다.")
    return line


def _local_cwd(cwd: str | None) -> str:
    if not cwd:
        return str(Path.home())
    path = Path(cwd).expanduser()
    if not path.is_dir():
        raise InvalidRequestError(f"작업 디렉터리가 없다: {cwd}")
    return str(path)


# WSL 안에서 `$1`로 cd한다. 실패하면 뒤따르는 명령을 실행하지 않는다(exit 1).
# `wsl --cd`는 없는 리눅스 경로를 만나면 경고만 출력하고 `/`에서 명령을 실행하므로 쓰지 않는다.
# `$1`: `~`, `~/...`, 리눅스 절대 경로, 또는 Windows 경로(wslpath가 automount 설정대로 변환).
_WSL_CHANGE_DIR = (
    'case $1 in "~") __ssd_cwd=$HOME;; "~/"*) __ssd_cwd=$HOME/${1#"~/"};; '
    '/*) __ssd_cwd=$1;; *) __ssd_cwd=$(wslpath -u "$1") || exit 1;; esac; '
    'cd -- "$__ssd_cwd" || exit 1; unset __ssd_cwd; '
)
_WSL_CD = _WSL_CHANGE_DIR + "set --"


def _wsl_cwd(cwd: str | None) -> str | None:
    """`_WSL_CD`에 넘길 경로. None이면 홈에서 시작한다."""
    if not cwd:
        return None
    if cwd.startswith(("\\\\", "//")):
        # \\wsl$\<배포판>\... 는 리눅스 경로로 바꾼다. 그 밖의 UNC 경로는 wslpath에 맡긴다.
        return to_wsl_path(cwd)
    if is_windows_path(cwd):
        if not Path(cwd).is_dir():
            raise InvalidRequestError(f"작업 디렉터리가 없다: {cwd}")
        return cwd
    if cwd == "~" or cwd.startswith(("/", "~/")):
        return cwd
    raise InvalidRequestError(f"WSL 작업 디렉터리는 절대 경로여야 한다: {cwd}")


# --- 로컬 탐지 ---


def detect_local() -> _Detected:
    shells: dict[str, _LocalShell] = {}

    def add(kind: EnvironmentKind, label: str, exe: str, env: dict[str, str] | None = None) -> None:
        environment = Environment(id=kind, kind=kind, label=label, location="local", detail=exe)
        shells[kind] = _LocalShell(environment, exe, env=env or {})

    if not _IS_WINDOWS:
        bash = find_posix_bash()
        if bash:
            add("bash", "Bash", bash)
    powershell = find_powershell()
    if powershell:
        add("powershell", powershell[1], powershell[0])
    if _IS_WINDOWS:
        add("cmd", "CMD", find_cmd())
        git_bash = find_git_bash()
        if git_bash:
            bash, msystem = git_bash
            # CHERE_INVOKING: 로그인 프로필이 HOME으로 이동하지 않고 지정한 cwd에서 시작하게 한다.
            add("gitbash", "Git Bash", bash, env={"MSYSTEM": msystem, "CHERE_INVOKING": "1"})
        wsl = find_wsl()
        if wsl:
            for distro in list_wsl_distros(wsl):
                environment = Environment(
                    id=f"wsl:{distro}",
                    kind="wsl",
                    label=f"{distro} (WSL)",
                    location="wsl",
                    detail=f"wsl.exe -d {distro}",
                )
                shells[environment.id] = _LocalShell(environment, wsl, distro=distro)
    return _Detected(shells=shells, ssh=find_ssh())


def _system_root() -> Path:
    return Path(os.environ.get("SYSTEMROOT") or os.environ.get("WINDIR") or r"C:\Windows")


def find_powershell() -> tuple[str, str] | None:
    """(실행 파일, 표시 이름). PowerShell 7(pwsh)이 있으면 우선한다."""
    pwsh = shutil.which("pwsh")
    if pwsh:
        return pwsh, "PowerShell"
    if not _IS_WINDOWS:
        return None
    candidate = _system_root() / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if candidate.is_file():
        return str(candidate), "Windows PowerShell"
    found = shutil.which("powershell")
    return (found, "Windows PowerShell") if found else None


def find_cmd() -> str:
    comspec = os.environ.get("COMSPEC")
    if comspec and Path(comspec).name.lower() == "cmd.exe" and Path(comspec).is_file():
        return comspec
    return str(_system_root() / "System32" / "cmd.exe")


def find_git_bash() -> tuple[str, str] | None:
    """Git for Windows의 `bin\\bash.exe`와 MSYSTEM.

    PATH의 `bash`는 쓰지 않는다. `C:\\Windows\\System32\\bash.exe`는 WSL 실행기다.
    """
    seen: set[str] = set()
    for root in _git_root_candidates():
        key = os.path.normcase(str(root))
        if key in seen:
            continue
        seen.add(key)
        if _is_git_for_windows_root(root):
            return str(root / "bin" / "bash.exe"), _msystem(root)
    return None


def _git_root_candidates() -> Iterator[Path]:
    git = shutil.which("git")
    if git:
        # ...\Git\cmd\git.exe 또는 ...\Git\mingw64\bin\git.exe
        yield from list(Path(git).parents)[:3]
        try:
            result = run_quiet([git, "--exec-path"], timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            result = None
        if result is not None and result.returncode == 0:
            exec_path = Path(result.stdout.decode("utf-8", "replace").strip())
            # ...\Git\mingw64\libexec\git-core
            yield from list(exec_path.parents)[:4]
    if sys.platform == "win32":
        import winreg

        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\GitForWindows") as key:
                    value, _ = winreg.QueryValueEx(key, "InstallPath")
            except OSError:
                continue
            if isinstance(value, str) and value:
                yield Path(value)
    for var in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
        base = os.environ.get(var)
        if base:
            yield Path(base) / "Git"
    local = os.environ.get("LOCALAPPDATA")
    if local:
        yield Path(local) / "Programs" / "Git"


def _is_git_for_windows_root(root: Path) -> bool:
    system_root = os.path.normcase(str(_system_root()))
    if os.path.normcase(str(root)).startswith(system_root):
        return False
    return (root / "bin" / "bash.exe").is_file() and (root / "usr" / "bin").is_dir()


def _msystem(root: Path) -> str:
    for name in ("mingw64", "clangarm64", "mingw32"):
        if (root / name).is_dir():
            return name.upper()
    return "MINGW64"


def find_wsl() -> str | None:
    candidate = _system_root() / "System32" / "wsl.exe"
    if candidate.is_file():
        return str(candidate)
    return shutil.which("wsl")


def list_wsl_distros(wsl: str) -> list[str]:
    try:
        result = run_quiet([wsl, "-l", "-q"], timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        _LOG.warning("WSL 배포판 목록을 가져오지 못했다", exc_info=True)
        return []
    if result.returncode != 0:
        return []
    return parse_wsl_list(result.stdout)


def parse_wsl_list(raw: bytes) -> list[str]:
    """`wsl.exe -l -q` 출력. 보통 UTF-16LE(NUL 포함)이고 `WSL_UTF8=1`이면 UTF-8이다."""
    text = raw.decode("utf-16-le", "ignore") if b"\x00" in raw else raw.decode("utf-8", "ignore")
    names: list[str] = []
    for line in text.replace("\x00", "").replace("\ufeff", "").splitlines():
        name = line.strip()
        # 도움말·오류 문장이 섞여도 배포판 이름 형식만 받는다.
        if not _WSL_DISTRO.fullmatch(name) or name.lower().startswith("docker-desktop"):
            continue
        if name not in names:
            names.append(name)
    return names


def find_ssh() -> str | None:
    if _IS_WINDOWS:
        # Windows 내장 OpenSSH는 ConPTY와 잘 맞는다. 없으면 PATH(예: Git의 ssh)를 쓴다.
        candidate = _system_root() / "System32" / "OpenSSH" / "ssh.exe"
        if candidate.is_file():
            return str(candidate)
    return shutil.which("ssh")


def find_posix_bash() -> str | None:
    found = shutil.which("bash")
    if found:
        return found
    return "/bin/bash" if Path("/bin/bash").is_file() else None


# --- ~/.ssh/config ---


def parse_ssh_config(path: Path) -> list[DiscoveredSshHost]:
    """Host 항목을 최선 노력으로 읽는다. 와일드카드 패턴과 Match 블록은 건너뛴다."""
    options: dict[str, dict[str, str]] = {}
    _read_ssh_config(path, options, depth=0)
    hosts: list[DiscoveredSshHost] = []
    for alias, values in options.items():
        if alias.startswith("-") or not _HOST.fullmatch(alias):
            continue
        try:
            port = int(values.get("port", "22"))
        except ValueError:
            port = 22
        hosts.append(
            DiscoveredSshHost(
                name=alias,
                host=alias,
                hostname=values.get("hostname"),
                port=port if 0 < port < 65536 else 22,
                user=values.get("user"),
                identity_file=values.get("identityfile"),
            )
        )
    return hosts


def _read_ssh_config(path: Path, options: dict[str, dict[str, str]], depth: int) -> None:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return
    current: list[str] = []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = re.split(r"\s*=\s*|\s+", line, maxsplit=1)
        key = parts[0].lower()
        value = parts[1].strip() if len(parts) > 1 else ""
        if key == "host":
            current = [p for p in _split_values(value) if not any(c in p for c in "*?!")]
            for alias in current:
                options.setdefault(alias, {})
        elif key == "match":
            current = []
        elif key == "include" and depth < 3:
            for pattern in _split_values(value):
                expanded = os.path.expanduser(pattern)
                if not os.path.isabs(expanded):
                    expanded = str(path.parent / expanded)
                for included in sorted(glob.glob(expanded)):
                    _read_ssh_config(Path(included), options, depth + 1)
        elif key in ("hostname", "user", "port", "identityfile"):
            values = _split_values(value)
            if values:
                for alias in current:
                    # ssh 설정은 처음 나온 값이 이긴다.
                    options[alias].setdefault(key, values[0])


def _split_values(value: str) -> list[str]:
    return [a or b for a, b in re.findall(r'"([^"]*)"|(\S+)', value)]
