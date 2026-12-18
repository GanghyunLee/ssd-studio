"""셸 종류별 인용과 경로 변환.

셸 명령 문자열을 만들 수밖에 없는 곳(산출물 실행, SSH 원격 cwd)에서만 쓴다. 우리가 직접 띄우는
프로세스는 항상 argv 리스트로 넘긴다.
"""

from __future__ import annotations

import ntpath
import re
import shlex
from collections.abc import Sequence

from ssd_studio.errors import InvalidRequestError
from ssd_studio.models import ShellFamily

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
# PowerShell은 이 네 가지 유니코드 따옴표도 작은따옴표로 취급한다.
_PS_SINGLE_QUOTES = "'\u2018\u2019\u201a\u201b"
_PS_BARE = re.compile(r"[\w./:\\+][\w\-./:=\\+]*")
_PS_OPTION = re.compile(r"--?[A-Za-z_][\w-]*")
_CMD_BARE = re.compile(r"[\w\-./:=\\+,@]+")
_DRIVE_PATH = re.compile(r"^([A-Za-z]):(?:[\\/](.*))?$", re.DOTALL)
_WSL_UNC = re.compile(
    r"^[\\/]{2}(?:wsl\$|wsl\.localhost)[\\/][^\\/]+(.*)$", re.IGNORECASE | re.DOTALL
)


def reject_control_chars(value: str, what: str) -> None:
    """줄바꿈 등 제어 문자는 터미널에 입력하면 명령이 중간에 실행되므로 받지 않는다."""
    if _CONTROL.search(value):
        raise InvalidRequestError(f"{what}에 제어 문자(줄바꿈 등)를 쓸 수 없다.")


def quote_posix(value: str) -> str:
    return shlex.quote(value)


def quote_posix_path(path: str) -> str:
    """POSIX 셸에 넘길 경로. 선행 `~`, `~/`만 인용 밖에 두어 셸이 홈으로 확장하게 한다.

    `~/a b` → `~/'a b'`. 나머지는 `quote_posix`와 같다. `~user/...`는 확장하지 않고 전부 인용한다
    (사용자 이름 자리를 인용 밖에 두면 셸 문법이 들어갈 여지가 생긴다).
    """
    if path == "~":
        return path
    if path.startswith("~/"):
        rest = path[2:]
        return "~/" + shlex.quote(rest) if rest else "~/"
    return shlex.quote(path)


def quote_powershell(value: str) -> str:
    """작은따옴표 문자열 리터럴. 안의 작은따옴표류는 두 번 써서 이스케이프한다."""
    escaped = "".join(ch * 2 if ch in _PS_SINGLE_QUOTES else ch for ch in value)
    return f"'{escaped}'"


def powershell_arg(value: str) -> str:
    """안전한 토큰은 그대로 둔다.

    `.ps1`의 `-Name` 같은 매개변수 이름은 인용하면 위치 인수가 되기 때문이다.

    `-`로 시작하는 토큰은 순수한 옵션 이름만 그대로 둔다. PowerShell 5.1은 `-a.b` 같은 토큰을
    네이티브 명령에 넘길 때 `.`에서 쪼갠다.
    """
    if value.startswith("-"):
        if _PS_OPTION.fullmatch(value):
            return value
    elif value and _PS_BARE.fullmatch(value):
        return value
    return quote_powershell(value)


def quote_cmd(value: str) -> str:
    """cmd 인수 인용. 큰따옴표는 cmd에서 안전하게 표현할 수 없어 거부한다.

    한계: cmd에는 `%NAME%` 확장을 막는 인용 방법이 없다. 정의된 환경 변수 이름을 `%`로 감싼 인수는
    확장된다.
    """
    if '"' in value:
        raise InvalidRequestError('cmd 환경에서는 인수에 큰따옴표(")를 쓸 수 없다.')
    if value and _CMD_BARE.fullmatch(value):
        return value
    # 닫는 따옴표 앞의 역슬래시는 MSVCRT 규칙상 이스케이프로 읽히므로 두 배로 만든다.
    trailing = len(value) - len(value.rstrip("\\"))
    return f'"{value}{"\\" * trailing}"'


def join_command(family: ShellFamily, program: str, args: Sequence[str]) -> str:
    """`program args...`를 해당 셸에 그대로 입력할 수 있는 한 줄로 만든다.

    posix에서 실행 경로의 선행 `~/`는 홈으로 확장한다(`quote_posix_path`). 인수는 확장하지 않는다.
    """
    reject_control_chars(program, "실행 경로")
    for arg in args:
        reject_control_chars(arg, "인수")
    if family == "posix":
        return " ".join([quote_posix_path(program), *(quote_posix(arg) for arg in args)])
    if family == "powershell":
        # 호출 연산자 없이 인용한 경로를 쓰면 문자열 리터럴로 출력될 뿐 실행되지 않는다.
        return " ".join(["&", quote_powershell(program), *(powershell_arg(a) for a in args)])
    if '"' in program:
        raise InvalidRequestError("실행 경로에 큰따옴표를 쓸 수 없다.")
    return " ".join([f'"{program}"', *(quote_cmd(a) for a in args)])


def is_windows_path(path: str) -> bool:
    return bool(_DRIVE_PATH.match(path)) or path.startswith(("\\\\", "//"))


def to_wsl_path(path: str) -> str:
    """`D:\\a\\b` → `/mnt/d/a/b`, `\\\\wsl$\\Ubuntu\\home\\x` → `/home/x`.

    그 밖의 경로는 그대로 둔다.
    """
    unc = _WSL_UNC.match(path)
    if unc:
        rest = unc.group(1).replace("\\", "/")
        return rest if rest.startswith("/") else "/" + rest
    drive = _DRIVE_PATH.match(path)
    if not drive:
        return path
    rest = (drive.group(2) or "").replace("\\", "/").strip("/")
    base = f"/mnt/{drive.group(1).lower()}"
    return f"{base}/{rest}" if rest else base


def join_windows_path(base: str, relative: str) -> str:
    return ntpath.normpath(ntpath.join(base, relative))
