"""로컬 셸 실행 명세와 원격 명령 구성. SSH 연결과 보호 변수는 EnvironmentService가 관리한다."""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass, field, replace
from pathlib import Path

from ssd_studio.errors import InvalidRequestError
from ssd_studio.models import Environment, LaunchSpec, ShellFamily
from ssd_studio.services.shell import (
    is_windows_path,
    quote_cmd,
    quote_posix_path,
    quote_powershell,
    to_wsl_path,
)
from ssd_studio.terminal.integration import BASH_LAUNCH, bash_init, powershell_init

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
_NUL_OR_NEWLINE = re.compile(r"[\x00\r\n]")
_FAMILY: dict[str, ShellFamily] = {
    "powershell": "powershell",
    "cmd": "cmd",
    "gitbash": "posix",
    "wsl": "posix",
    "bash": "posix",
}


@dataclass(frozen=True)
class LocalShell:
    environment: Environment
    executable: str
    env: dict[str, str] = field(default_factory=dict)
    distro: str | None = None

    @property
    def family(self) -> ShellFamily:
        return _FAMILY[self.environment.kind]

    def terminal(self, cwd: str | None) -> LaunchSpec:
        exe = self.executable
        if self.environment.kind == "wsl":
            assert self.distro is not None
            argv = [exe, "-d", self.distro, "--cd", "~"]
            target = _wsl_cwd(cwd)
            if target is not None:
                # cd에 실패하면 셸을 띄우지 않고 오류를 남긴 채 끝난다(엉뚱한 위치에서 시작 방지).
                login = 'exec "${SHELL:-/bin/sh}" -l'
                argv += ["--exec", "sh", "-c", f"{_WSL_CD}\n{login}", "sh", target]
            return LaunchSpec(argv, shell_family="posix")
        local_cwd = _local_cwd(cwd)
        if self.environment.kind == "powershell":
            argv = [exe, "-NoLogo"]
        elif self.environment.kind == "cmd":
            argv = [exe]
        else:  # gitbash, bash
            argv = [exe, "--login", "-i"]
        return LaunchSpec(argv, self.family, cwd=local_cwd, env=dict(self.env))

    def command(self, command: str, cwd: str | None, *, terminal: bool) -> LaunchSpec:
        kind = self.environment.kind
        exe = self.executable
        if kind == "wsl":
            assert self.distro is not None
            # `--`는 남은 인수를 이어 붙여 기본 셸에 다시 해석시킨다(`$`, 백틱 확장).
            # `--exec`는 argv를 그대로 넘긴다.
            argv = [exe, "-d", self.distro, "--cd", "~", "--exec", "bash", "-lc"]
            target = _wsl_cwd(cwd)
            if target is None:
                argv.append(command)
            else:
                argv += [f"{_WSL_CD}\n{command}", "bash", target]
            # wsl.exe 자체 오류 메시지는 기본이 UTF-16이라 출력 디코딩이 깨진다.
            return LaunchSpec(argv, shell_family="posix", env={"WSL_UTF8": "1"})
        local_cwd = _local_cwd(cwd)
        if kind == "powershell":
            script = f"{command}\n{_PS_EPILOGUE}"
            if terminal:
                # 프로필이 위치를 바꿀 수 있어 지정한 절대 경로로 다시 이동한다.
                if cwd:
                    local_cwd = str(Path(local_cwd).absolute())
                    script = _with_remote_cwd("powershell", script, local_cwd)
                argv = [exe, "-NoLogo", "-Command", script]
            else:
                argv = [
                    exe,
                    "-NoLogo",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    f"{_PS_PRELUDE}\n{script}",
                ]
            return LaunchSpec(argv, "powershell", cwd=local_cwd)
        if kind == "cmd":
            return _cmd_spec(
                exe, command, local_cwd, _CMD_OUTER_TERMINAL if terminal else _CMD_OUTER
            )
        # Git Bash는 로그인 셸에서 PATH(/usr/bin 등)를 설정한다.
        flags = ["--login", "-c"] if terminal else ["-lc"]
        return LaunchSpec([exe, *flags, command], "posix", cwd=local_cwd, env=dict(self.env))


def remote_command(family: ShellFamily, command: str, cwd: str | None, *, terminal: bool) -> str:
    if family == "cmd":
        command = _single_cmd_line(command)
    elif terminal and family == "powershell":
        command = f"{command}\n{_PS_EPILOGUE}"
    return _with_remote_cwd(family, command, cwd)


def integrated_terminal_launch(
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
        return replace(spec, argv=[spec.argv[0], "-NoLogo", "-NoExit", "-EncodedCommand", encoded])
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


def check_command(command: str, cwd: str | None) -> None:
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
