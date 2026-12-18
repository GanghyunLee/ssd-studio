"""저장 장치에 파괴적일 수 있는 명령 분류 (docs 7).

에이전트 Tool 실행 계층이 이 결과로 bypass 모드에서도 승인을 요구한다.

원칙: 판단이 애매하면 파괴적으로 둔다. 승인을 한 번 더 묻는 비용이 승인 없이 지우는 비용보다
훨씬 작다. 오탐을 줄이는 예외는 아래에 적은 것뿐이다.

한계 — 이것은 보안 경계가 아니라 패턴 기반 휴리스틱이다.
- 판정 불가: 분류는 이벤트 루프에서 동기로 돌기 때문에 작업량에 한도를 둔다. 명령이 10,000자를
  넘거나, 검사한 문자·도구 규칙이 훑은 토큰의 합(줄 이어쓰기·`cd` 변형과 래퍼 재검사 포함)이 한도를
  넘거나, `/dev`·`/sys`·`/proc` 이동이 다섯 곳 이상이거나, 래퍼 재검사가 다섯 겹 이상·명령 치환이
  아홉 겹 이상이면 분석을 멈추고 "판정 불가" 이유로 파괴적으로 분류한다.
- 스크립트 파일 안의 명령, 셸 별칭·함수, 인코딩해 감춘 명령(`-EncodedCommand`는 예외적으로 풀어
  본다), 외부 프로그램 내부의 장치 접근은 탐지하지 못한다.
- 쓰기 대상(리디렉션, `dd of=`, tee/cp/shred/ddrescue의 출력, fio `--filename`)이 장치, sysfs
  (`/sys/...`: 컨트롤러 리셋·장치 제거·재검색 등. 어떤 속성이 안전한지 가리지 않고 모두),
  `/proc/sysrq-trigger`이면 파괴적이다. 도구 규칙은 리디렉션(연산자와 대상: `2>/dev/null`,
  `> out`, `2>$null`), posix 주석(`# ...`), find `-exec`의 종결자(`;`, `+`)를 뺀 인수로 판정한다
  (`cp img /dev/sdb 2>/dev/null`). 리디렉션 대상은 따로 판정한다.
- 변수 값은 알 수 없다. 그래서 쓰기 대상이 변수(`$X`, `${X}`, `$env:X`, `%X%`)면 장치일 수 있다고
  보고 파괴적으로 분류한다(`> "$LOG"`도 해당). `$null`과 경로 구분자가 뒤따르는 변수
  (`$DIR/out.txt`)는 제외한다. 따옴표 안의 `>`(`awk '$5 > $4'`)는 비교 연산자일 수 있으므로
  대상이 장치·sysfs일 때만 잡는다. 따옴표 안인지는 구분자로 나눈 세그먼트 안에서 센다. 그래서
  따옴표 안에 구분자가 있으면(`awk '{ if ($5 > $4) print $1 }'`, `jq '.[] | select(.t > $min)'`)
  `>`가 따옴표 밖으로 보여 오탐이 나고, 따옴표 밖의 `\\'`(posix `echo it\\'s > $DEV`)는 따옴표를
  연 것으로 보아 변수 대상을 놓친다. 래퍼(`bash -c '...'`)의 명령 문자열은 따로 다시 검사한다.
- Windows `format`은 드라이브 글자(`D:`)를 잡는다. format이 명령 자리(앞에 접두어·래퍼·옵션·`do`만
  있음)면 변수·치환 인수(`%1`, `%d:`, `%DRIVE%`, `$drive`, `$(...)`)도 드라이브로 본다. 다른 명령의
  인수 자리(`npm run format`, `ruff format src`)는 드라이브 글자만 본다.
- 명령 치환(`$(...)`: 따옴표 밖 괄호 깊이로 짝을 찾고 닫히지 않으면 끝까지. 백틱: PowerShell은
  이스케이프라 제외)과 공백 없는 중괄호(`{}`, `{.}`, `${X:-/dev/sda}`, `{a,b}`)는 값을 알 수 없는
  인수 하나로 바꾸고, 안쪽은 따로 명령으로 검사한다. 쓰기 대상이 이것이거나 빈 값이면 변수처럼
  파괴적이다(`of=$(readlink ...)`, `-exec shred {}`, `> "$(date).log"`도 해당). 프로세스 치환
  (`<(...)`, `>(...)`)은 셸처럼 `/dev/fd/63`으로 바꾼다(`tee >(wc -l)`은 정상). 래퍼·셸·eval의
  인수가 치환 결과뿐이면(`eval "$(...)"`, `bash <(...)`) 그 결과를 명령으로 실행하므로 안쪽의 텍스트
  전용 예외를 끈다. 도구 이름에 붙은 치환(`wipefs$()`)은 떼어 내고 대조한다. 경로 중간의 치환
  (`of=/de$(echo v)/sda`)은 `$DIR/x`처럼 경로로 보고 잡지 못한다.
- xargs·parallel은 표준 입력에서 온 인수를 같은 방식으로 본다. `-I 문자열`이 있으면 그 자리(래퍼에
  넘긴 명령 문자열 안도 포함: `xargs -I % sh -c 'shred %'`), 없으면 xargs는 항상 명령 끝에
  덧붙는다고 본다. parallel은 `{}` 같은 자리표시 인수가 없을 때만 끝에 덧붙인다. `-I` 앞에
  목록에 없는 값 옵션이 오면(`xargs --arg-file f -I %`) `-I`를 찾지 못한다.
- 줄 이어쓰기(역슬래시, 백틱, `^` 뒤 줄바꿈)는 그 셸의 문자만 합친 형태(다른 셸 문자로 끝나는 줄은
  그대로), 세 문자를 모두 공백으로 바꾼 것·지운 것, 원문을 모두 검사한다.
- `cd`·`pushd`·`Set-Location`으로 `/dev`, `/sys`, `/proc` 아래로 이동하는 부분이 명령 문자열에
  있으면, 상대 경로 인수와 `이름=` 값을 그 디렉터리 아래로 놓고 한 번 더 검사한다(`cd /dev &&
  dd of=sda`). 이동이 어디에 있든(뒤에 `cd ..`가 있어도) 적용한다. `../dev/sda`처럼 다른
  디렉터리에서 올라가 가리키는 경로, `cd /`·`cd dev`처럼 나눠 이동한 경우는 잡지 못한다. 이동
  앞의 옵션은 영숫자와 `-@:$`로 된 것(`-L`, `--`, `-Path`)만 건너뛴다.
- fio: 모든 `--rw`/`--readwrite` 값(작업마다 다를 수 있다)을 보고, `read`/`randread`가 아닌 값이
  하나라도 있으면 쓰기로 본다. 변수·알 수 없는 값도 쓰기다. 한 대시 표기(`-rw=`)와 공백 구분 값도
  같게 다룬다. 작업 파일(위치 인수)은 내용을 볼 수 없으므로 `--readonly` 없이는 파괴적으로 본다.
- 보수적으로 분류한다. `;`, `&&`, `|`, `&`, 괄호, 줄바꿈은 따옴표를 무시하고 나누므로
  `echo "a; nvme format"`은 파괴적으로 본다. 도구 이름은 명령 위치뿐 아니라 인수 위치에서도 찾는다
  (`xargs wipefs`, `docker exec c nvme format` 등 알 수 없는 래퍼를 잡기 위해).
  그래서 `git commit -m mkfs`처럼 따옴표 없는 단어 하나가 도구 이름과 같으면 오탐이 난다.
  명령 이름 자체를 치환으로 만들면(`$(echo nvme) format`, `sudo $(which nvme) format`) 잡지 못한다.
- 오탐 예외:
  - 텍스트만 다루는 명령(`echo`, `grep`, `man`, `which`, `ls` 등)의 인수는 명령으로 보지 않는다.
    `echo "nvme format"`은 정상이다. 단, 출력이 셸로 파이프되면 이 예외를 끈다. 파이프 뒤가 셸
    (`| sh`, `| iex`)이거나, 래퍼를 거쳐 셸에 닿거나(`| sudo -u root bash`, `| ssh h bash`,
    `| docker exec -i c sh`, `| % { iex $_ }`), 명령 없이 표준 입력을 셸로 읽는 경우(`| ssh h`,
    `| wsl`, `| su`, `| sudo -s`)다.
  - 패키지 관리자의 설치·삭제·조회(`apt install fio`, `pip install ...`, `pacman -S ...`)의 인수는
    패키지 이름으로 본다. 명령을 실행하는 하위 명령(`npx`, `pipx run`, `uv run` 등)은
    해당하지 않는다.
  - `--help`가 있으면 그 도구는 도움말만 출력한다고 본다(getopt 계열 리눅스 도구). 확인하지 못한
    hdparm, gdisk, cfdisk와 Windows `format`, `diskpart`, PowerShell cmdlet에는 적용하지 않는다.
    `--` 뒤의 `--help`(위치 인수)와 `=` 없는 옵션 바로 뒤의 `--help`(그 옵션의 값일 수 있다:
    `wipefs -t --help`)는 세지 않는다. `nvme help <명령>`도 정상이다. `POSIXLY_CORRECT`가 설정된
    환경에서는 getopt가 첫 위치 인수 뒤의 `--help`를 파일 이름으로 보므로(`wipefs -a /dev/sda
    --help`가 실제로 지운다) 이 예외가 틀린다. 환경 변수는 알 수 없어 고려하지 않는다.
  - 쓰기 대상을 따로 판정하는 도구(dd 계열, cp, tee, shred, ddrescue, fio)는 Windows 원시 장치
    경로가 읽기 쪽에만 있으면 정상이다. 그 밖의 명령은 원시 장치 경로가 보이기만 해도 파괴적이다.
- 장치로의 리디렉션(`> /dev/sda`)은 명령 종류와 관계없이 파괴적으로 본다.
- nvme-cli 하위 명령 목록은 nvme-cli의 bash completion(2026년 기준 master)에서 가져왔다. 벤더
  플러그인은 `set-*`/`clear-*`와 알려진 쓰기 명령만 잡는다. `nvme feat ...`는 값을 주면 설정을
  바꾸므로 항상 파괴적으로 본다. `device-self-test`는 비파괴 검사라 정상이다.
- hdparm은 man page가 위험하다고 표시한 옵션만 잡는다(쓰기 캐시·전원 설정 등은 정상).
- sedutil-cli는 `--scan`, `--query`, `--isValidSED`, `--help`, `--version`만 정상이다.
- 대소문자를 구분하지 않는다. 단, 대소문자로 의미가 갈리는 짧은 옵션(sgdisk, sfdisk,
  mdadm, hdparm)은 구분한다.
"""

from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from ssd_studio.models import ShellFamily

RiskLevel = Literal["normal", "destructive"]


@dataclass
class CommandRisk:
    level: RiskLevel
    reasons: list[str] = field(default_factory=list)

    @property
    def destructive(self) -> bool:
        return self.level == "destructive"


@dataclass(frozen=True)
class _Token:
    raw: str  # 따옴표·이스케이프를 걷어낸 값(원래 대소문자)
    low: str
    spaced: bool  # 따옴표 안에 공백이 있던 토큰(래퍼에 넘긴 명령 문자열일 수 있다)


# 작업량 한도. 분류는 이벤트 루프에서 동기로 돌므로 넘으면 멈추고 "판정 불가"로 파괴적이다.
_MAX_COMMAND_CHARS = 10_000
# 검사한 문자 수 + 세그먼트마다 8 + 도구 규칙이 훑은 토큰마다 3(모든 변형·재검사 합계). 변형을
# 만들기 전의 일(이어쓰기 합치기, `cd` 변형 크기 세기, 셸 파이프 검사)은 원문 길이에 비례한다.
# 실측 최악(10,000자, 짧은 단어·리디렉션 수천 개)은 셸 하나 약 0.12초, 세 셸 합 약 0.3초다.
_MAX_WORK = 120_000
_MAX_CD_DIRECTORIES = 4
_MAX_DEPTH = 4  # 래퍼 명령 문자열 재검사
_MAX_NESTING = 8  # 명령 치환
_MAX_BRACE_PASSES = 8
_SEPARATORS = re.compile(r"\|\||&&|\$\(|[;&|\n\r(){}`]")
_ESCAPE = {"posix": "\\", "powershell": "`", "cmd": "^"}
_EXECUTABLE_SUFFIX = re.compile(r"\.(exe|com|cmd|bat|ps1|sh)$")
_ENV_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
# 줄 이어쓰기: posix `\`, PowerShell 백틱, cmd `^` + 줄바꿈(CRLF 포함). 셸별로 합치는 방식이
# 다르다: PowerShell은 공백, posix·cmd는 둘 다 지운다.
_CONTINUATION = re.compile(r"[\\`^]\r?\n")
_OWN_CONTINUATION: dict[ShellFamily, tuple[re.Pattern[str], str]] = {
    "posix": (re.compile(r"\\\r?\n"), ""),
    "powershell": (re.compile(r"`\r?\n"), " "),
    "cmd": (re.compile(r"\^\r?\n"), ""),
}
# 명령 치환·자리표시자를 대신하는 문자. 값을 알 수 없는 인수로 다룬다(사유에는 `…`로 보인다).
_HIDDEN = ""
# 프로세스 치환 `<(...)`, `>(...)`. 셸은 이것을 파이프 파일 이름으로 넘긴다.
_PROCESS_FILE = "/dev/fd/63"
# 명령 치환의 시작. PowerShell의 백틱은 이스케이프 문자라 치환이 아니다.
_OPENER = re.compile(r"[$<>]\(|`")
_OPENER_POWERSHELL = re.compile(r"[$<>]\(")
# 괄호 짝을 찾을 때 보는 문자(괄호, 따옴표, 이스케이프)와 큰따옴표 문자열의 나머지.
_PAREN_SPECIAL: dict[ShellFamily, re.Pattern[str]] = {
    "posix": re.compile(r"[()'\"\\]"),
    "powershell": re.compile(r"[()'\"`]"),
    "cmd": re.compile(r"[()\"^]"),
}
_DOUBLE_QUOTED_REST: dict[ShellFamily, re.Pattern[str]] = {
    "posix": re.compile(r'(?:[^"\\]|\\.)*"', re.S),
    "powershell": re.compile(r'(?:[^"`]|`.)*"', re.S),
    "cmd": re.compile(r'[^"]*"'),
}
# 공백 없는 중괄호(`{}`, `{.}`, `${X:-/dev/sda}`, `{a,b}`). 안쪽부터 바꾼다.
_BRACES = re.compile(r"\$?\{([^{}\s]*)\}")
# 출력을 셸 명령으로 실행하는 파이프(`| sh`, `| sudo -u root bash`, `| ssh host bash`).
_PIPED = re.compile(r"(?<!\|)\|(?!\|)&?([^;&|\n\r]*)")
_SHELLS = frozenset(
    (
        *("sh", "bash", "zsh", "dash", "ksh", "mksh", "ash", "csh", "tcsh", "fish"),
        *("iex", "invoke-expression", "powershell", "pwsh", "cmd"),
    )
)
# 명령 없이 실행하면 표준 입력을 셸 명령으로 읽는 것(원격·WSL·다른 사용자의 셸).
_STDIN_SHELLS = frozenset(("ssh", "wsl", "su"))
# `cd /dev` 등. 이후의 상대 경로 대상은 그 디렉터리 아래로 본다. 옵션 글자는 앞 경계 글자와 같은
# 집합이라 옵션 안에서 다른 `cd`가 시작하지 못하고, 구분자·줄바꿈을 넘지 않는다(선형 시간).
_CD_SPECIAL = re.compile(
    r"(?<![\w@:$-])(?:cd|chdir|pushd|set-location|sl)\s+(?:-[\w@:$-]*[ \t]+)*[\"']?"
    r"(/(?:dev|sys|proc)(?:/[^\s\"';&|)]*)?)(?=[\s\"';&|)]|$)"
)
# 상대 경로로 보이는 단어(`sda`)와 `이름=`·`>` 뒤의 값(`of=sda`, `>sda`) 앞자리.
_RELATIVE_ARGUMENT = re.compile(r"(?<=[=>])(?=[\w.])|(?<![^\s\"'])(?=[\w.][^\s=\"']*(?![^\s\"']))")
_REDIRECT = re.compile(r"(?<![-=])(?:\d|&)?>{1,2}\|?\s*(\"[^\"]*\"|'[^']*'|[^\s;&|<>()]+)")
# 도구 규칙에 넘기기 전에 지우는 리디렉션: 연산자(`>`, `>>`, `2>`, `*>`, `<`, `<<<`)와 대상. 대상이
# 없는 것(`2>&1`이 `&`에서 잘린 `2>`)도 지운다. fd 번호는 단어 첫머리일 때만(`PhysicalDrive1>x`).
_REDIRECTION = re.compile(
    r"(?:(?<!\S)(?:\d+|\*))?(?<![-=])(?P<op>>>?\|?|<{1,3})"
    r"(?:\s*(?:\"[^\"]*\"|'[^']*'|[^\s;&|<>()]+))?"
)
_FIND_EXEC = frozenset(("-exec", "-execdir", "-ok", "-okdir"))
_NON_STORAGE_DEV = re.compile(
    r"/dev/(?:null|zero|full|u?random|stdin|stdout|stderr|tty\w*|pts/\d+|fd/\d+|console|ptmx"
    r"|kmsg|log|shm/.*)"
)
# `\\?\GLOBALROOT\Device\`·`\\?\Device\` 아래의 NT 장치 이름(`Harddisk1\Partition0`)도 같다.
_WINDOWS_RAW_DEVICE = re.compile(
    r"[\\/]{2,4}[.?][\\/]{1,2}(?:globalroot[\\/]{1,2})?(?:device[\\/]{1,2})?"
    r"(?:physicaldrive(?:\d+|[$%])|harddisk(?:\d+|[$%])"
    r"|harddiskvolume(?:\d+|[$%])|[a-z]:(?![\\/]*[\w.])"
    r"|volume(?:\{[^}]*\}|)(?![\\/]*[\w.]))"
)
# 쓰기 대상 전체가 변수나 명령 치환(뒤에 경로 구분자 없는 접미사는 허용: `$DEV`p1).
_VARIABLE_TARGET = re.compile(
    r"(?:\$(?:env:)?[a-z_]\w*|\$[0-9@*]|%[a-z_]\w*%|![a-z_]\w*!|)[^\\/]*"
)
_BRACED_VARIABLE = re.compile(r"\$\{((?:env:)?[A-Za-z_]\w*|[0-9@*])\}")
_MKFS = re.compile(r"mkfs(?:\..+)?|mkfs_\w+|mke2fs|mkntfs|mkdosfs|mkexfatfs|mkswap")
_DRIVE = re.compile(r"[a-z]:\\?")
# 명령 자리의 format이 받는 cmd 변수 드라이브(`%d:`, `%%d:`, `%1`). `%X%`, `$X`, 치환은
# `_is_variable`이 본다.
_VARIABLE_DRIVE = re.compile(r"(?:%%?[a-z]|%[0-9*])[:\\]?")

# 이 명령들의 인수는 실행되지 않는 텍스트로 본다.
_TEXT_ONLY = frozenset(
    (
        *("echo", "printf", "print", "write-output", "write-host", "write-verbose"),
        *("write-information", "write-warning", "grep", "egrep", "fgrep", "rg", "ag", "ack"),
        *("findstr", "select-string", "sls", "man", "info", "apropos", "whatis", "help"),
        *("get-help", "which", "where", "whereis", "type", "get-command", "gcm", "history"),
        *("ls", "dir", "cat", "less", "more", "head", "tail", "wc", "stat", "file"),
        *("get-content", "gc", "get-childitem", "gci", "test-path", "rem", "::", "true", "false"),
    )
)
# 앞에 붙어 다른 명령을 실행하는 단어. 실제 명령을 찾을 때 건너뛴다.
_PREFIXES = frozenset(
    (
        *("sudo", "doas", "env", "time", "nohup", "exec", "command", "builtin", "nice"),
        *("ionice", "stdbuf", "timeout", "call", "start", "&", "."),
    )
)
# 따옴표 문자열을 명령으로 실행할 수 있는 래퍼. 있으면 공백이 든 따옴표 인수를 다시 검사한다.
_WRAPPERS = frozenset(
    (
        *("bash", "sh", "zsh", "dash", "ksh", "fish", "busybox", "su", "sudo", "doas"),
        *("runuser", "powershell", "pwsh", "cmd", "ssh", "wsl", "eval", "iex"),
        *("invoke-expression", "start-process", "invoke-command", "start-job", "script"),
        *("watch", "xargs", "env", "nohup", "timeout", "docker", "podman", "kubectl"),
        *("chroot", "nsenter", "flock", "parallel", "call"),
    )
)
# 인수가 치환 결과뿐이면 그것을 명령으로 실행한다(`eval "$(...)"`, `bash <(...)`, `sudo $(...)`).
_RUNS_ARGUMENT = _WRAPPERS | _PREFIXES | _SHELLS | {"eval", "source"}
_PS_ENCODED = frozenset({"-encodedcommand", "-enc", "-en", "-e", "-ec"})
# 하위 명령이 설치·삭제·조회면 인수를 패키지 이름으로 본다.
_PACKAGE_MANAGERS = frozenset(
    (
        *("apt", "apt-get", "aptitude", "dnf", "yum", "zypper", "apk", "brew", "port", "snap"),
        *("flatpak", "pip", "pip3", "pipx", "uv", "conda", "mamba", "npm", "pnpm", "yarn"),
        *("cargo", "gem", "choco", "winget", "scoop"),
    )
)
_PACKAGE_ACTIONS = frozenset(
    (
        *("install", "i", "in", "reinstall", "remove", "rm", "uninstall", "purge", "autoremove"),
        *("erase", "add", "del", "search", "show", "info", "download", "upgrade", "update"),
        "list",
    )
)
# 동작을 옵션으로 고르는 패키지 관리자(`pacman -S`). 명령을 실행하는 동작이 없다.
_PACKAGE_MANAGERS_BY_OPTION = frozenset(("pacman", "yay", "paru", "emerge"))
# 값을 다음 인수로 받는 xargs·parallel 옵션(`-d '\n'`, `-P 4`).
_XARGS_VALUE_OPTIONS = frozenset(("-a", "-d", "-E", "-L", "-n", "-P", "-s", "-j", "-S"))
# 쓰기 대상을 스스로 판정하는 도구. 원시 장치 경로가 보이기만 하면 잡는 일반 규칙을 건너뛴다.
_TARGET_AWARE = frozenset(
    ("dd", "dcfldd", "dc3dd", "sg_dd", "sgp_dd", "sgm_dd", "cp", "tee", "shred", "ddrescue", "fio")
)


class _Undecidable(Exception):
    """작업량 한도나 중첩 한도를 넘어 판정을 멈춘다. 파괴적으로 분류한다."""


@dataclass
class _Scan:
    """한 번의 분류에서 모은 이유와 쓴 작업량."""

    reasons: list[str] = field(default_factory=list)
    work: int = 0

    def spend(self, amount: int) -> None:
        self.work += amount
        if self.work > _MAX_WORK:
            raise _Undecidable("판정 불가(입력이 너무 큼): 분석 작업량 한도를 넘음")


def classify_command(command: str, shell_family: ShellFamily = "posix") -> CommandRisk:
    """명령 문자열을 `normal` 또는 `destructive`로 분류하고 이유를 모은다."""
    if len(command) > _MAX_COMMAND_CHARS:
        limit = f"{len(command):,}자(분석 한도 {_MAX_COMMAND_CHARS:,}자)"
        return CommandRisk("destructive", [f"판정 불가(입력이 너무 큼): {limit}"])
    state = _Scan()
    try:
        base, under = _variants(command, shell_family)
        # cd 변형은 단어 앞에 디렉터리만 붙여 이름(basename)이 같으므로 원문 쪽만 본다.
        strict = any(_pipes_to_shell(text) for text in base)
        for text in (*base, *under):
            # 단순 변수 `${X}`, `${env:X}`는 자리표시로 숨기지 않도록 미리 `$X` 형태로 바꾼다.
            text = _BRACED_VARIABLE.sub(r"$\1", text)
            _scan(text, shell_family, state, depth=0, strict=strict, nesting=0)
    except _Undecidable as exc:
        state.reasons.append(str(exc))
    unique = list(dict.fromkeys(reason.replace(_HIDDEN, "…") for reason in state.reasons))
    return CommandRisk("destructive" if unique else "normal", unique)


def _variants(command: str, family: ShellFamily) -> tuple[list[str], list[str]]:
    """검사할 형태들: (원문과 줄 이어쓰기를 합친 것들, `cd /dev` 뒤의 상대 경로를 펼친 것들).

    이어쓰기는 그 셸의 문자만 합친 것(다른 셸 문자로 끝나는 줄은 그대로 둔다)과, 셸을 잘못 알았을
    때를 위해 세 문자를 모두 공백으로 바꾼 것·지운 것(단어 중간을 끊은 경우)을 함께 본다.
    `cd` 변형은 만들기 전에 길이를 센다. 변형마다 `_scan`이 길이만큼 작업량을 쓰므로 모든 변형의
    길이 합이 한도를 넘으면 만들지 않고 판정 불가로 멈춘다.
    """
    pattern, joiner = _OWN_CONTINUATION[family]
    own = pattern.sub(joiner, command)
    base = [command, own, _CONTINUATION.sub(" ", command), _CONTINUATION.sub("", command)]
    base = list(dict.fromkeys(base))
    prefixes = {d.rstrip("/") + "/": None for d in _CD_SPECIAL.findall(own.lower())}
    if len(prefixes) > _MAX_CD_DIRECTORIES:
        raise _Undecidable("판정 불가(입력이 너무 큼): /dev·/sys·/proc로 이동하는 곳이 너무 많음")
    if not prefixes:
        return base, []
    points = sum(1 for _ in _RELATIVE_ARGUMENT.finditer(own))  # 디렉터리를 붙일 자리 수
    size = sum(map(len, base)) + sum(len(own) + len(prefix) * points for prefix in prefixes)
    if size > _MAX_WORK:
        raise _Undecidable("판정 불가(입력이 너무 큼): 분석 작업량 한도를 넘음")
    under = dict.fromkeys(_under(prefix, own) for prefix in prefixes)
    return base, [text for text in under if text not in base]


def _under(prefix: str, text: str) -> str:
    """상대 경로 인수와 `이름=` 값 앞에 디렉터리를 붙인다(`cd /dev` 뒤 `of=sda` → `of=/dev/sda`)."""
    # 치환 문자열로 넘기면 경로의 `\x20` 같은 역슬래시가 정규식 템플릿으로 해석된다.
    return _RELATIVE_ARGUMENT.sub(lambda _match: prefix, text)


def _pipes_to_shell(command: str) -> bool:
    """출력이 셸 명령으로 실행되는지. 래퍼를 거쳐 셸에 닿는 경우(`| ssh h bash`)도 본다."""
    for match in _PIPED.finditer(command.lower()):
        words = [_basename(word) for word in re.split(r"[\s\"'{}()]+", match.group(1)) if word]
        words = [word for word in words if not _ENV_ASSIGNMENT.match(word)]
        if not words:
            continue
        first, rest = words[0], set(words[1:])
        if first in _SHELLS or first in _STDIN_SHELLS:
            return True
        if first in _WRAPPERS or first in _PREFIXES or first in ("foreach-object", "%"):
            if rest & (_SHELLS | _STDIN_SHELLS):
                return True
            if first in ("sudo", "doas") and rest & {"-s", "-i", "--shell", "--login"}:
                return True
    return False


def _hide_substitutions(text: str, family: ShellFamily) -> tuple[str, list[str]]:
    """명령 치환을 자리표시로 바꾸고 안쪽 문자열을 돌려준다(안쪽은 따로 명령으로 검사한다).

    - `$(...)`: 따옴표 밖의 괄호 깊이로 짝을 찾는다. 닫히지 않으면 끝까지가 안쪽이다.
    - `<(...)`, `>(...)`: 프로세스 치환. 셸이 넘기는 것과 같은 파이프 파일 이름으로 바꾼다.
    - 백틱(PowerShell 제외): 다음 백틱까지. 짝이 없으면 끝까지.
    - 공백 없는 중괄호: 안쪽부터 `_MAX_BRACE_PASSES`겹까지. 남은 것은 구분자로 나뉜다.
    """
    opener = _OPENER_POWERSHELL if family == "powershell" else _OPENER
    out: list[str] = []
    inner: list[str] = []
    index = 0
    while (match := opener.search(text, index)) is not None:
        start = match.start()
        out.append(text[index:start])
        if match.group() == "`":
            end = text.find("`", start + 1)
            end = len(text) if end < 0 else end
            inner.append(text[start + 1 : end])
            out.append(_HIDDEN)
        else:
            end = _closing_paren(text, start + 2, family)
            inner.append(text[start + 2 : end])
            out.append(_HIDDEN if match.group() == "$(" else _PROCESS_FILE)
        index = end + 1
    out.append(text[index:])
    hidden = "".join(out)

    def hide(match: re.Match[str]) -> str:
        inner.append(match.group(1))
        return _HIDDEN

    for _ in range(_MAX_BRACE_PASSES):
        hidden, count = _BRACES.subn(hide, hidden)
        if not count:
            break
    return hidden, inner


def _closing_paren(text: str, start: int, family: ShellFamily) -> int:
    """`start` 앞의 여는 괄호와 짝인 `)`의 위치. 따옴표 안 괄호는 세지 않는다. 없으면 끝."""
    escape = _ESCAPE[family]
    special = _PAREN_SPECIAL[family]
    depth = 1
    index = start
    while (match := special.search(text, index)) is not None:
        char = match.group()
        index = match.end()
        if char == escape:
            index += 1
        elif char == "'":
            end = text.find("'", index)
            if end < 0:
                return len(text)
            index = end + 1
        elif char == '"':
            rest = _DOUBLE_QUOTED_REST[family].match(text, index)
            if rest is None:
                return len(text)
            index = rest.end()
        elif char == "(":
            depth += 1
        else:
            depth -= 1
            if depth == 0:
                return match.start()
    return len(text)


def _scan(
    text: str, family: ShellFamily, state: _Scan, *, depth: int, strict: bool, nesting: int
) -> None:
    if depth > _MAX_DEPTH:
        raise _Undecidable("판정 불가(중첩이 너무 깊음): 명령 문자열을 실행하는 래퍼")
    if nesting > _MAX_NESTING:
        raise _Undecidable("판정 불가(중첩이 너무 깊음): 명령 치환")
    state.spend(len(text) + 1)
    # 치환 안쪽은 따로 실행되는 명령이다. 바깥에서는 값을 알 수 없는 인수 하나로 남긴다.
    text, substitutions = _hide_substitutions(text, family)
    runs_hidden = False
    # 따옴표 상태는 줄 전체에서도 센다. 구분자에 잘린 닫는 따옴표를 여는 따옴표로 읽은 세그먼트
    # 마스크만으로는 변수 대상을 끄지 않는다(`cat "fw (1).img" > $DEV`).
    whole = _quoted_mask(text, family)
    start = 0
    for separator in (*_SEPARATORS.finditer(text), None):
        end = separator.start() if separator else len(text)
        if _scan_segment(
            text[start:end],
            whole[start:end],
            family,
            state,
            depth=depth,
            strict=strict,
            nesting=nesting,
        ):
            runs_hidden = True
        start = separator.end() if separator else end
    # 치환 결과를 명령으로 실행하면(`eval "$(...)"`) 안쪽의 텍스트 전용 예외를 끈다.
    for inner in substitutions:
        _scan(inner, family, state, depth=depth, strict=strict or runs_hidden, nesting=nesting + 1)


def _scan_segment(
    segment: str,
    whole: list[bool],
    family: ShellFamily,
    state: _Scan,
    *,
    depth: int,
    strict: bool,
    nesting: int,
) -> bool:
    """구분자로 나눈 한 명령을 검사한다. 치환 결과를 명령으로 실행하면 True.

    `whole`은 줄 전체에서 센 따옴표 상태 중 이 세그먼트 몫이다.
    """
    state.spend(8)
    tokens = _tokenize(segment, family)
    if not tokens:
        return False
    reasons = state.reasons
    low = segment.lower()
    quoted = _quoted_mask(low, family)
    # 소문자화로 길이가 바뀌면(`İ`) 줄 전체 마스크와 위치가 어긋난다. 그때는 따옴표 밖으로 본다.
    aligned = len(low) == len(whole)
    for match in _REDIRECT.finditer(low):
        arrow = match.start() + match.group(0).index(">")
        # 따옴표 안의 `>`는 비교 연산자일 수 있어 변수 대상은 보지 않는다(docstring). 세그먼트와
        # 줄 전체 양쪽에서 모두 따옴표 안일 때만 그렇게 본다: 한쪽이라도 밖이면 변수 대상을 본다.
        inside = quoted[arrow] and aligned and whole[arrow]
        target = _target_reason(match.group(1).strip("\"'"), variables=not inside)
        if target:
            reasons.append(f"리디렉션: {target}")
    position = _command_index(tokens)
    command = _basename(tokens[position].low) if position is not None else None
    if not strict and (
        command is None
        or command in _TEXT_ONLY
        or command.startswith("#")
        or _is_package_operation(tokens, position)
    ):
        return False
    raw_device = _WINDOWS_RAW_DEVICE.search(low)
    if raw_device and command not in _TARGET_AWARE:
        reasons.append(f"Windows 원시 장치 접근: {raw_device.group(0)}")
    # 이름에 붙은 빈 치환(`wipefs$()`)은 떼어 내고 대조한다.
    names = [_basename(t.low).replace(_HIDDEN, "") for t in tokens]
    # xargs·parallel이 넣는 인수를 드러낸 토큰도 본다(원래 토큰으로 잡던 것은 그대로 잡는다).
    stdin_tokens = _with_stdin_arguments(tokens, names)
    checked = (tokens,) if stdin_tokens is tokens else (tokens, stdin_tokens)
    # 도구 규칙에는 리디렉션·주석·find 종결자를 뺀 토큰을 넘긴다(`cp a /dev/sdb 2>/dev/null`).
    # 재검사와 `_runs_hidden`은 원래 토큰으로 한다(`bash <<< "..."`, `bash < <(...)`).
    rule_tokens = _rule_tokens(segment, family, tokens)
    rule_names, rule_checked = names, checked
    if rule_tokens is not tokens:
        rule_names = [_basename(t.low).replace(_HIDDEN, "") for t in rule_tokens]
        rule_stdin = _with_stdin_arguments(rule_tokens, rule_names)
        rule_checked = (rule_tokens,) if rule_stdin is rule_tokens else (rule_tokens, rule_stdin)
    for candidate in rule_checked:
        asks_help = _help_flags(candidate)
        for index, name in enumerate(rule_names):
            reason = _check_tool(name, candidate, index, asks_help[index], state)
            if reason:
                reasons.append(reason)
    runs_hidden = _runs_hidden(names, tokens)
    if strict or runs_hidden or any(name in _WRAPPERS for name in names):
        rescanned: set[str] = set()
        for candidate in checked:  # xargs `-I` 문자열을 바꾼 명령 문자열도 다시 검사한다
            for index, token in enumerate(candidate):
                if token.raw not in rescanned and (token.spaced or _SEPARATORS.search(token.raw)):
                    rescanned.add(token.raw)
                    _scan(token.raw, family, state, depth=depth + 1, strict=strict, nesting=nesting)
                if token.low in _PS_ENCODED and index + 1 < len(candidate):
                    decoded = _decode_powershell(candidate[index + 1].raw)
                    if decoded:
                        _scan(
                            decoded,
                            "powershell",
                            state,
                            depth=depth + 1,
                            strict=strict,
                            nesting=nesting,
                        )
    return runs_hidden


def _runs_hidden(names: list[str], tokens: list[_Token]) -> bool:
    """래퍼·셸·eval 뒤에 치환 결과뿐인 인수가 있는지(`eval "$(...)"`, `bash <(...)`)."""
    start = next((i for i, name in enumerate(names) if name in _RUNS_ARGUMENT), None)
    if start is None:
        return False
    return any(t.raw in (_HIDDEN, _PROCESS_FILE) for t in tokens[start + 1 :])


def _tokenize(segment: str, family: ShellFamily) -> list[_Token]:
    escape = _ESCAPE[family]
    quotes = '"' if family == "cmd" else "\"'"
    tokens: list[_Token] = []
    buf: list[str] = []
    quote: str | None = None
    started = spaced = False

    def flush() -> None:
        nonlocal started, spaced
        if started:
            value = "".join(buf)
            tokens.append(_Token(value, value.lower(), spaced))
        buf.clear()
        started = spaced = False

    index = 0
    while index < len(segment):
        ch = segment[index]
        if quote is not None:
            if ch == quote:
                quote = None
            elif ch == escape and quote == '"' and family != "cmd" and index + 1 < len(segment):
                index += 1
                buf.append(segment[index])
            else:
                spaced = spaced or ch.isspace()
                buf.append(ch)
        elif ch in quotes:
            quote = ch
            started = True
        elif ch == escape and family != "posix" and index + 1 < len(segment):
            # posix의 따옴표 밖 역슬래시는 그대로 둔다. Git Bash에서는 Windows 경로가 섞인다.
            index += 1
            buf.append(segment[index])
            started = True
        elif ch.isspace():
            flush()
        else:
            buf.append(ch)
            started = True
        index += 1
    flush()
    return tokens


def _basename(value: str) -> str:
    name = re.split(r"[\\/]", value)[-1]
    return _EXECUTABLE_SUFFIX.sub("", name)


def _quoted_mask(segment: str, family: ShellFamily) -> list[bool]:
    """각 문자가 따옴표 안(또는 이스케이프된 문자)인지. `_tokenize`와 같은 규칙이다."""
    escape = _ESCAPE[family]
    quotes = '"' if family == "cmd" else "\"'"
    mask = [False] * len(segment)
    quote: str | None = None
    index = 0
    while index < len(segment):
        ch = segment[index]
        if quote is not None:
            if ch == quote:
                quote = None
            else:
                mask[index] = True
                if ch == escape and quote == '"' and family != "cmd" and index + 1 < len(segment):
                    index += 1
                    mask[index] = True
        elif ch in quotes:
            quote = ch
        elif ch == escape and family != "posix" and index + 1 < len(segment):
            index += 1
            mask[index] = True
        index += 1
    return mask


def _rule_tokens(segment: str, family: ShellFamily, tokens: list[_Token]) -> list[_Token]:
    """도구 규칙에 넘길 토큰. 리디렉션(연산자와 대상)을 빼고, posix는 주석과 find 종결자도 뺀다.

    리디렉션 대상은 `_REDIRECT`가 따로 판정한다. 따옴표 안의 `>`·`<`·`#`은 그대로 둔다. 따옴표는
    `_tokenize`처럼 세그먼트 안에서 센다(줄 단위로 세면 앞 세그먼트의 짝 없는 따옴표에 가린다).
    find의 `\\;`는 `;`에서 잘려 `\\`만 남는다. 뺄 것이 없으면 `tokens`를 그대로 돌려준다.
    """
    if re.search(r"[<>#]", segment):
        quoted = _quoted_mask(segment, family)
        text = segment
        if family == "posix":
            comments = (m.start() for m in re.finditer(r"(?<!\S)#", text) if not quoted[m.start()])
            text = text[: next(comments, len(text))]
        text = _REDIRECTION.sub(lambda m: m.group(0) if quoted[m.start("op")] else " ", text)
        if text != segment:
            tokens = _tokenize(text, family)
    if family == "posix":
        found = next((i for i, t in enumerate(tokens) if t.low in _FIND_EXEC), None)
        if found is not None and any(t.raw in ("\\", ";", "+") for t in tokens[found + 1 :]):
            rest = [t for t in tokens[found + 1 :] if t.raw not in ("\\", ";", "+")]
            tokens = [*tokens[: found + 1], *rest]
    return tokens


def _command_index(tokens: list[_Token]) -> int | None:
    """접두어(sudo 등)와 변수 대입을 건너뛴 실제 명령의 위치."""
    after_prefix = False
    for index, token in enumerate(tokens):
        if _basename(token.low) in _PREFIXES:
            after_prefix = True
        elif not (_ENV_ASSIGNMENT.match(token.raw) or (after_prefix and token.low.startswith("-"))):
            return index
    return None


def _with_stdin_arguments(tokens: list[_Token], names: list[str]) -> list[_Token]:
    """xargs·parallel이 표준 입력에서 넣는 인수를 값을 알 수 없는 인수(`_HIDDEN`)로 드러낸다.

    `-I 문자열`(`-i`, `--replace`는 `{}`)이 있으면 그 자리를, 없으면 명령 끝에 덧붙는 인수를 본다.
    parallel은 `{}` 같은 자리표시 인수가 있으면 덧붙이지 않는다.
    """
    start = next((i for i, name in enumerate(names) if name in ("xargs", "parallel")), None)
    if start is None:
        return tokens
    replace: str | None = None
    position = start + 1
    while position < len(tokens):  # 명령 앞의 xargs·parallel 옵션만 본다(`cp -i`와 구분)
        raw = tokens[position].raw
        if raw == "-I" and position + 1 < len(tokens):
            replace = tokens[position + 1].raw
        elif raw.startswith(("-I", "-i")):
            replace = raw[2:] or "{}"
        elif raw.startswith("--replace"):
            replace = raw.partition("=")[2] or "{}"
        elif raw.startswith("-") or raw.isdigit():
            position += 2 if raw in _XARGS_VALUE_OPTIONS else 1
            continue
        break
    after = tokens[start + 1 :]
    if replace is None:
        if names[start] == "parallel" and any(t.raw == _HIDDEN for t in after):
            return tokens
        return [*tokens, _Token(_HIDDEN, _HIDDEN, False)]
    if not replace:
        return tokens
    replaced = [t.raw.replace(replace, _HIDDEN) for t in after]
    return tokens[: start + 1] + [
        _Token(raw, raw.lower(), t.spaced) for t, raw in zip(after, replaced, strict=True)
    ]


def _is_package_operation(tokens: list[_Token], index: int | None) -> bool:
    """패키지 설치·삭제·조회면 True. 인수는 실행되지 않는 패키지 이름이다."""
    if index is None:
        return False
    name = _basename(tokens[index].low)
    if name in _PACKAGE_MANAGERS_BY_OPTION:
        return True
    if name not in _PACKAGE_MANAGERS:
        return False
    words = [t.low for t in _after(tokens, index) if not t.low.startswith("-")]
    if name == "uv" and words[:1] in (["pip"], ["tool"]):
        words = words[1:]
    return bool(words) and words[0] in _PACKAGE_ACTIONS


def _is_device(target: str) -> bool:
    target = target.lower()
    if target.startswith("/dev/"):
        return not _NON_STORAGE_DEV.fullmatch(target)
    return bool(_WINDOWS_RAW_DEVICE.match(target))


def _is_variable(target: str) -> bool:
    """값을 알 수 없는 변수·명령 치환 대상. `$null`과 `$DIR/x`처럼 경로가 이어지는 경우는 제외한다.

    빈 값과 `$`만 남은 값도 포함한다(구분자에 잘린 치환: 닫히지 않은 `$(`, 공백 든 `${...}`).
    """
    target = target.lower()
    if not target.strip("$"):
        return True
    return bool(_VARIABLE_TARGET.fullmatch(target)) and target not in ("$null", "${null}")


def _target_reason(target: str, *, variables: bool = True) -> str | None:
    """쓰기 대상이 장치·sysfs·변수·명령 치환이면 이유 문구."""
    low = target.lower()
    if _is_device(low):
        return f"장치 {target}"
    if low.startswith("/sys/") or low == "/proc/sysrq-trigger":
        return f"{target}(장치·드라이버 상태 변경)"
    if variables and _is_variable(low):
        if not low.strip("$") or low.startswith(_HIDDEN):
            return f"명령 치환·자리표시자 {target or '(빈 값)'}(값을 알 수 없어 장치일 수 있음)"
        return f"변수 {target}(장치일 수 있음)"
    return None


def _write_target(token: _Token) -> str | None:
    return _target_reason(token.raw)


def _decode_powershell(value: str) -> str | None:
    try:
        return base64.b64decode(value, validate=True).decode("utf-16-le")
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return None


# --- 도구별 규칙. (토큰 목록, 도구 위치) → 이유 또는 None ---

Rule = Callable[[list[_Token], int], str | None]


def _after(tokens: list[_Token], index: int) -> list[_Token]:
    return tokens[index + 1 :]


def _always(reason: str) -> Rule:
    return lambda tokens, index: reason


def _short_flags(token: _Token) -> set[str]:
    """`-wsv` 같은 짧은 옵션 묶음의 글자들 (대소문자 유지)."""
    if re.fullmatch(r"-[A-Za-z]+", token.raw):
        return set(token.raw[1:])
    return set()


# nvme-cli 내장 명령 중 데이터를 쓰거나 장치 상태를 바꾸는 것.
# 출처: nvme-cli completions/bash-nvme-completion.sh (내장 명령 목록 전체를 검토했다).
_NVME_DESTRUCTIVE = {
    "format": "미디어 포맷(데이터 삭제)",
    "sanitize": "Sanitize(데이터 삭제)",
    "sanitize-ns": "네임스페이스 Sanitize(데이터 삭제)",
    "write": "LBA 쓰기",
    "write-zeroes": "LBA 0 쓰기",
    "write-uncor": "LBA를 정정 불가로 표시",
    "dsm": "Dataset Management(TRIM/Deallocate)",
    "copy": "LBA 복사(쓰기)",
    "fw-download": "펌웨어 다운로드",
    "fw-commit": "펌웨어 커밋/활성화",
    "fw-activate": "펌웨어 활성화",
    "delete-ns": "네임스페이스 삭제",
    "create-ns": "네임스페이스 생성",
    "attach-ns": "네임스페이스 연결 변경",
    "detach-ns": "네임스페이스 분리",
    "capacity-mgmt": "용량 구성 변경",
    "virt-mgmt": "가상화 자원 변경",
    "reset": "컨트롤러 리셋",
    "subsystem-reset": "서브시스템 리셋",
    "admin-passthru": "임의 Admin 명령",
    "io-passthru": "임의 I/O 명령",
    "nvme-mi-send": "임의 NVMe-MI 명령",
    "security-send": "보안 명령(잠금/삭제 가능)",
    "set-feature": "기능 설정 변경",
    "set-property": "컨트롤러 속성 변경",
    "set-reg": "컨트롤러 레지스터 쓰기",
    "dir-send": "Directive 설정 변경",
    "io-mgmt-send": "I/O 관리 명령",
    "lockdown": "명령/기능 잠금",
    "resv-acquire": "예약 획득/선점",
    "resv-register": "예약 키 등록",
    "resv-release": "예약 해제",
}
# `nvme <플러그인> <하위 명령>` 중 쓰기·상태 변경. 같은 출처의 플러그인 목록 전체를 검토했다.
_NVME_PLUGIN_DESTRUCTIVE: dict[str, frozenset[str]] = {
    "zns": frozenset(
        (
            *("reset-zone", "finish-zone", "offline-zone", "open-zone", "close-zone"),
            *("set-zone-desc", "zone-append", "zone-mgmt-send", "zrwa-flush-zone"),
        )
    ),
    "sed": frozenset(("initialize", "lock", "unlock", "password", "revert")),
    "ns": frozenset(("attach", "create", "delete", "detach")),
    "fw": frozenset(("activate", "commit", "download")),
    "resv": frozenset(("acquire", "register", "release")),
    "rpmb": frozenset(("program-key", "write-config", "write-data")),
    "security": frozenset(("send",)),
    "dir": frozenset(("send",)),
    "io-mgmt": frozenset(("send",)),
    "nvme-mi": frozenset(("send",)),
    "fdp": frozenset(("set-events", "update", "feature")),
    "lm": frozenset(("create-cdq", "delete-cdq", "set-cdq", "migration-send", "track-send")),
    "sfx": frozenset(("change-cap", "expand-cap")),
    "wdc": frozenset(
        ("drive-resize", "namespace-resize", "purge", "vs-telemetry-controller-option")
    ),
    "sndk": frozenset(("drive-resize", "namespace-resize", "vs-telemetry-controller-option")),
    "micron": frozenset(
        (
            *("select-download", "vs-smbus-option", "vs-telemetry-controller-option"),
            "latency-tracking",
        )
    ),
    "memblaze": frozenset(("select-download", "lat-set-feature-x")),
    "intel": frozenset(("lat-stats-tracking",)),
    "ocp": frozenset(("eol-plp-failure-mode",)),
}
# `nvme feat <기능>`은 값을 주면 설정을 바꾼다. 조회와 구분하지 않고 파괴적으로 본다.
_NVME_ALWAYS_PLUGINS = frozenset(("feat",))


def _nvme(tokens: list[_Token], index: int) -> str | None:
    # `nvme <sub>` 또는 플러그인 형식 `nvme <plugin> <sub>`.
    # 옵션 값이 앞에 올 수 있어 두 단어를 본다.
    words = [t.low for t in _after(tokens, index) if not t.low.startswith("-")][:2]
    if words[:1] == ["help"]:  # `nvme help format`은 도움말만 출력한다
        return None
    for position, word in enumerate(words):
        if word in _NVME_DESTRUCTIVE:
            return f"nvme {word}: {_NVME_DESTRUCTIVE[word]}"
        if word in _NVME_ALWAYS_PLUGINS:
            return f"nvme {word}: 기능 설정(값을 주면 변경)"
        if position + 1 < len(words):
            sub = words[position + 1]
            # 벤더 플러그인 공통: set-*/clear-*는 장치 설정·기록을 바꾼다.
            if sub in _NVME_PLUGIN_DESTRUCTIVE.get(word, ()) or sub.startswith(("set-", "clear-")):
                return f"nvme {word} {sub}: 쓰기 또는 장치 상태 변경"
    return None


def _dd(tokens: list[_Token], index: int) -> str | None:
    # dc3dd는 hof=, ofs=, hofs=도 출력이다.
    for token in _after(tokens, index):
        key, eq, value = token.raw.partition("=")
        if eq and key.lower() in ("of", "hof", "ofs", "hofs"):
            target = _write_target(_Token(value, value.lower(), token.spaced))
            if target:
                return f"{_basename(tokens[index].low)}: {target}에 직접 쓰기"
    return None


def _positional(tokens: list[_Token]) -> list[_Token]:
    """옵션과 숫자 옵션 값(`-b 4096`)을 뺀 인수."""
    return [
        t for t in tokens if not t.low.startswith("-") and not re.fullmatch(r"\d[\w.%]*", t.low)
    ]


def _writes_any(tokens: list[_Token], index: int) -> str | None:
    """모든 위치 인수가 출력인 도구(tee, shred)."""
    for token in _positional(_after(tokens, index)):
        target = _write_target(token)
        if target:
            return f"{_basename(tokens[index].low)}: {target}에 쓰기"
    return None


def _cp(tokens: list[_Token], index: int) -> str | None:
    """출력은 마지막 위치 인수(또는 -t/--target-directory 값)다. 장치에서 읽는 것은 정상."""
    args = _after(tokens, index)
    candidates: list[_Token] = []
    for position, token in enumerate(args):
        if token.low.startswith("--target-directory="):
            value = token.raw.split("=", 1)[1]
            candidates.append(_Token(value, value.lower(), token.spaced))
        elif token.low == "-t" and position + 1 < len(args):
            candidates.append(args[position + 1])
    positional = _positional(args)
    if positional and not candidates:
        candidates.append(positional[-1])
    for token in candidates:
        target = _write_target(token)
        if target:
            return f"cp: {target}에 쓰기"
    return None


def _ddrescue(tokens: list[_Token], index: int) -> str | None:
    """`ddrescue [옵션] 입력 출력 [맵 파일]`. 입력 장치에서 읽는 것은 정상."""
    for token in _positional(_after(tokens, index))[1:]:
        target = _write_target(token)
        if target:
            return f"ddrescue: {target}에 쓰기"
    return None


# 이 값만 읽기다. 나머지(write, trim, rw, randrw, trimwrite, 변수, 오타 등)는 쓰기로 본다.
_FIO_READ_RW = frozenset(("read", "randread"))
_FIO_VALUE_OPTIONS = frozenset(("rw", "readwrite", "filename"))


def _fio(tokens: list[_Token], index: int) -> str | None:
    """쓰기 `--rw`가 하나라도 있고 대상(`--filename`)이 장치·sysfs·변수면 파괴적이다.

    작업이 여럿이면(`--name=a --rw=write --name=b --rw=read`) 어느 작업이 어느 파일을 쓰는지
    따지지 않고 합쳐서 본다. 작업 파일(위치 인수)은 내용을 볼 수 없으므로 파괴적으로 본다.
    `--readonly`는 fio가 쓰기와 trim을 막으므로 정상이다.
    """
    args = _after(tokens, index)
    if any(t.low in ("--readonly", "-readonly") for t in args):
        return None
    rw_values: list[str] = []
    filenames: list[str] = []
    job_files: list[str] = []
    position = 0
    while position < len(args):
        token = args[position]
        if token.low.startswith("-"):
            # fio는 한 대시 긴 옵션(`-rw=write`)도 받는다.
            key, eq, value = token.raw.lstrip("-").partition("=")
            key = key.lower()
            if key in _FIO_VALUE_OPTIONS:
                if not eq and position + 1 < len(args):
                    position += 1
                    value = args[position].raw
                if key == "filename":
                    # 여러 파일은 `:`로 나눈다. `\:`는 이름 안의 콜론이다. 빈 값은 알 수 없는 대상.
                    filenames += [name for name in re.split(r"(?<!\\):", value) if name] or [""]
                else:
                    rw_values.append(value.lower().split(":", 1)[0])
        else:
            job_files.append(token.raw)
        position += 1
    if job_files:
        return f"fio 작업 파일 {job_files[0]}: 내용을 확인할 수 없음(--readonly가 없으면 쓰기 가능)"
    writes = [value for value in rw_values if value not in _FIO_READ_RW]
    if writes:
        for name in filenames:
            target = _write_target(_Token(name, name.lower(), False))
            if target:
                return f"fio --rw={writes[0]}: {target}에 쓰기"
    return None


def _wipefs(tokens: list[_Token], index: int) -> str | None:
    if any(t.low in ("-n", "--no-act") for t in _after(tokens, index)):
        return None
    return "wipefs: 파일 시스템/파티션 시그니처 삭제"


def _badblocks(tokens: list[_Token], index: int) -> str | None:
    for token in _after(tokens, index):
        flags = _short_flags(token)
        if "w" in flags or "n" in flags:
            return "badblocks -w/-n: 쓰기 검사(데이터 덮어씀)"
    return None


# hdparm man page(9.65)가 위험하다고 표시한 긴 옵션.
_HDPARM_DANGEROUS = (
    "--security-",
    "--trim-sector-ranges",
    "--write-sector",
    "--repair-sector",
    "--make-bad-sector",
    "--fwdownload",
    "--dco-restore",
    "--dco-setmax",
    "--dco-freeze",
    "--drq-hsm-error",
    "--set-sector-size",
    "--yes-i-know-what-i-am-doing",
)


def _hdparm(tokens: list[_Token], index: int) -> str | None:
    args = _after(tokens, index)
    for position, token in enumerate(args):
        if token.low.startswith(_HDPARM_DANGEROUS):
            return f"hdparm {token.low}: 보안 삭제/TRIM/펌웨어/섹터 쓰기"
        following = args[position + 1].raw if position + 1 < len(args) else ""
        # -N: 값이 있으면 최대 섹터 수(HPA) 변경, -s0/-s1: 대기 상태 전원 켜기, -w: 장치 리셋.
        if re.fullmatch(r"-Np?\d*", token.raw) and (
            token.raw not in ("-N", "-Np") or re.fullmatch(r"p?\d+", following)
        ):
            return "hdparm -N: 최대 섹터 수(HPA) 변경"
        if re.fullmatch(r"-s[01]?", token.raw) and (token.raw != "-s" or following in ("0", "1")):
            return "hdparm -s: 대기 상태 전원 켜기 설정"
        if "w" in _short_flags(token):
            return "hdparm -w: 장치 리셋"
    return None


def _list_or_edit(tool: str, safe_flags: set[str], safe_long: set[str]) -> Rule:
    """`-l` 등 조회 옵션이 없으면 대화형 편집으로 보고 파괴적으로 분류한다."""

    def rule(tokens: list[_Token], index: int) -> str | None:
        for token in _after(tokens, index):
            if token.low in safe_long or _short_flags(token) & safe_flags:
                return None
        return f"{tool}: 파티션 테이블 편집"

    return rule


_SFDISK_WRITE = {
    "--delete",
    "--activate",
    "--part-type",
    "--part-label",
    "--part-uuid",
    "--part-attrs",
    "--reorder",
    "--relocate",
    "--append",
    "--move-data",
    "--disk-id",
    "--wipe",
    "--wipe-partitions",
}
_SFDISK_READ = {
    "--list",
    "--dump",
    "--json",
    "--show-size",
    "--verify",
    "--show-geometry",
    "--list-free",
    "--help",
    "--version",
    "--backup-pt-sectors",
}


def _sfdisk(tokens: list[_Token], index: int) -> str | None:
    args = _after(tokens, index)
    longs = {t.low.split("=", 1)[0] for t in args if t.low.startswith("--")}
    flags: set[str] = set().union(*(_short_flags(t) for t in args))
    if "n" in flags or "--no-act" in longs:
        return None
    if longs & _SFDISK_WRITE or flags & {"N", "A", "a", "r"}:
        return "sfdisk: 파티션 테이블 변경"
    if longs & _SFDISK_READ or flags & {"l", "d", "J", "s", "V", "v", "g", "F", "h"}:
        return None
    return "sfdisk: 파티션 테이블 쓰기(표준 입력 스크립트)"


_SGDISK_SAFE = {
    "-p",
    "--print",
    "-i",
    "--info",
    "-v",
    "--verify",
    "-b",
    "--backup",
    "-D",
    "--display-alignment",
    "-O",
    "--print-mbr",
    "-L",
    "--list-types",
    "-V",
    "--version",
    "-?",
    "--help",
}


def _sgdisk(tokens: list[_Token], index: int) -> str | None:
    options = [t.raw.split("=", 1)[0] for t in _after(tokens, index) if t.raw.startswith("-")]
    if "-P" in options or "--pretend" in options:
        return None
    unsafe = [o for o in options if o not in _SGDISK_SAFE]
    if unsafe:
        return f"sgdisk {' '.join(unsafe)}: GPT 변경"
    return None


_PARTED_WRITE = {
    "mklabel",
    "mktable",
    "mkpart",
    "mkpartfs",
    "rm",
    "resizepart",
    "resize",
    "rescue",
    "name",
    "set",
    "toggle",
    "disk_set",
    "disk_toggle",
    "move",
    "cp",
    "mkfs",
    "type",
}


def _parted(tokens: list[_Token], index: int) -> str | None:
    words = {t.low for t in _after(tokens, index)}
    written = words & _PARTED_WRITE
    if written:
        return f"parted {' '.join(sorted(written))}: 파티션 테이블 변경"
    if words & {"-l", "--list", "print", "p", "help", "-h", "--help", "-v", "--version"}:
        return None
    return "parted: 대화형 파티션 편집"


def _format_drive(tokens: list[_Token], index: int) -> str | None:
    """`format D:`. format이 명령 자리면 변수·치환 인수도 드라이브로 본다(`format %1`, `$drive`).

    명령 자리: 이름이 `format`(`.com`, `.exe`)이고 앞에 접두어·래퍼, 옵션(`-x`, `/c`), 변수 대입,
    `do`(for 반복)만 있다. `npm run format`, `ruff format src` 같은 인수 자리는 드라이브 글자만
    본다.
    """
    name = re.split(r"[\\/]", tokens[index].low)[-1].replace(_HIDDEN, "")
    command = name in ("format", "format.com", "format.exe") and index <= _leading_length(tokens)
    for token in _after(tokens, index):
        if _DRIVE.fullmatch(token.low) or (
            command and (_is_variable(token.low) or _VARIABLE_DRIVE.fullmatch(token.low))
        ):
            return f"format {token.raw}: 볼륨 포맷"
    return None


# `_leading_length`가 마지막으로 센 토큰 목록과 그 값. 한 세그먼트에 format이 여럿이어도 앞 토큰을
# 목록마다 한 번만 훑는다. 목록 자체를 쥐고 `is`로 비교하므로 다른 목록의 값을 쓰지 않는다.
_LEADING: tuple[list[_Token], int] | None = None


def _leading_length(tokens: list[_Token]) -> int:
    """앞에서부터 명령 앞에 올 수 있는 토큰(접두어·래퍼, 옵션 `-x`·`/c`, 변수 대입, `do`)의 수."""
    global _LEADING
    cached = _LEADING  # 한 번만 읽는다(튜플이라 목록과 값이 어긋나지 않는다)
    if cached is not None and cached[0] is tokens:
        return cached[1]
    length = next(
        (
            position
            for position, t in enumerate(tokens)
            if not (
                _basename(t.low) in _RUNS_ARGUMENT
                or t.low.startswith("-")
                or re.fullmatch(r"/\w+", t.low)
                or t.low == "do"
                or _ENV_ASSIGNMENT.match(t.raw)
            )
        ),
        len(tokens),
    )
    _LEADING = (tokens, length)
    return length


def _subcommand(tool: str, subcommands: dict[str, str]) -> Rule:
    def rule(tokens: list[_Token], index: int) -> str | None:
        for token in _after(tokens, index):
            if token.low in subcommands:
                return f"{tool} {token.low}: {subcommands[token.low]}"
        return None

    return rule


def _mdadm(tokens: list[_Token], index: int) -> str | None:
    for token in _after(tokens, index):
        if token.raw in ("-C", "--create", "--zero-superblock") or token.raw.startswith(
            "--create="
        ):
            return f"mdadm {token.raw}: RAID 생성/슈퍼블록 삭제"
    return None


def _sg_persist(tokens: list[_Token], index: int) -> str | None:
    """기본은 조회(--in). --out이면 예약을 바꾼다."""
    for token in _after(tokens, index):
        if token.low == "--out" or "o" in _short_flags(token):
            return "sg_persist --out: 예약 변경"
    return None


_SEDUTIL_READ = frozenset(("--scan", "--query", "--isvalidsed", "--help", "--version"))


def _sedutil(tokens: list[_Token], index: int) -> str | None:
    """조회 명령 외에는 모두 잠금·암호·MBR 설정을 바꾸거나 데이터를 지운다."""
    for token in _after(tokens, index):
        if token.low.startswith(("--revert", "--psidrevert", "--yesireallywanttoerase")):
            return f"sedutil-cli {token.raw}: SED 초기화(데이터 삭제)"
        if token.low.startswith("--") and token.low not in _SEDUTIL_READ:
            return f"sedutil-cli {token.raw}: SED 설정 변경(잠금·암호·초기화)"
    return None


_RULES: dict[str, Rule] = {
    "nvme": _nvme,
    "dd": _dd,
    "dcfldd": _dd,
    "dc3dd": _dd,
    "sg_dd": _dd,
    "sgp_dd": _dd,
    "sgm_dd": _dd,
    "tee": _writes_any,
    "cp": _cp,
    "shred": _writes_any,
    "ddrescue": _ddrescue,
    "fio": _fio,
    "wipefs": _wipefs,
    "blkdiscard": _always("blkdiscard: 장치 전체 discard(데이터 삭제)"),
    "badblocks": _badblocks,
    "hdparm": _hdparm,
    # sg3_utils(src/ 목록 기준) 중 쓰기·포맷·임의 명령·장치 상태 변경.
    "sg_raw": _always("sg_raw: 임의 SCSI 명령"),
    "sg_format": _always("sg_format: SCSI 포맷"),
    "sg_sanitize": _always("sg_sanitize: SCSI Sanitize"),
    "sg_write_buffer": _always("sg_write_buffer: 펌웨어 쓰기"),
    "sg_ses_microcode": _always("sg_ses_microcode: 펌웨어 쓰기"),
    "sg_unmap": _always("sg_unmap: UNMAP(데이터 삭제)"),
    "sg_write_same": _always("sg_write_same: 블록 쓰기"),
    "sg_write_long": _always("sg_write_long: 블록 쓰기"),
    "sg_write_verify": _always("sg_write_verify: 블록 쓰기"),
    "sg_write_x": _always("sg_write_x: 블록 쓰기"),
    "sg_compare_and_write": _always("sg_compare_and_write: 블록 쓰기"),
    "sg_xcopy": _always("sg_xcopy: 장치 간 복사(쓰기)"),
    "sg_reassign": _always("sg_reassign: 블록 재할당"),
    "sg_reset_wp": _always("sg_reset_wp: 존 쓰기 포인터 리셋(데이터 삭제)"),
    "sg_zone": _always("sg_zone: 존 상태 변경"),
    "sg_wr_mode": _always("sg_wr_mode: 모드 페이지 변경"),
    "sg_write_attr": _always("sg_write_attr: 속성 쓰기"),
    "sg_sat_set_features": _always("sg_sat_set_features: ATA 기능 변경"),
    "sg_senddiag": _always("sg_senddiag: 진단 명령 전송"),
    "sg_reset": _always("sg_reset: 장치/버스 리셋"),
    "sg_start": _always("sg_start: 장치 시작/정지"),
    "sg_stpg": _always("sg_stpg: 대상 포트 그룹 변경"),
    "sg_bg_ctl": _always("sg_bg_ctl: 백그라운드 작업 제어"),
    "sg_emc_trespass": _always("sg_emc_trespass: 경로 소유권 변경"),
    "sg_persist": _sg_persist,
    "fdisk": _list_or_edit(
        "fdisk", {"l", "x", "V", "h"}, {"--list", "--list-details", "--help", "--version"}
    ),
    "gdisk": _list_or_edit("gdisk", {"l"}, {"--help", "--version"}),
    "cfdisk": _always("cfdisk: 대화형 파티션 편집"),
    "sfdisk": _sfdisk,
    "sgdisk": _sgdisk,
    "parted": _parted,
    "diskpart": _always("diskpart: 디스크/파티션 편집(clean 등)"),
    "format": _format_drive,
    "format-volume": _always("Format-Volume: 볼륨 포맷"),
    "clear-disk": _always("Clear-Disk: 디스크 초기화(데이터 삭제)"),
    "initialize-disk": _always("Initialize-Disk: 파티션 테이블 생성"),
    "remove-partition": _always("Remove-Partition: 파티션 삭제"),
    "new-partition": _always("New-Partition: 파티션 생성"),
    "resize-partition": _always("Resize-Partition: 파티션 크기 변경"),
    "new-volume": _always("New-Volume: 볼륨 생성/포맷"),
    "reset-physicaldisk": _always("Reset-PhysicalDisk: 디스크 초기화"),
    "update-storagefirmware": _always("Update-StorageFirmware: 펌웨어 갱신"),
    "set-disk": _always("Set-Disk: 디스크 상태 변경(오프라인·읽기 전용·파티션 형식)"),
    "set-partition": _always("Set-Partition: 파티션 속성 변경(드라이브 문자·오프라인 등)"),
    "blkzone": _subcommand(
        "blkzone",
        {
            "reset": "존 쓰기 포인터 리셋(데이터 삭제)",
            "finish": "존 상태 변경",
            "open": "존 상태 변경",
            "close": "존 상태 변경",
        },
    ),
    "cryptsetup": _subcommand(
        "cryptsetup",
        {
            "luksformat": "LUKS 포맷",
            "erase": "키 슬롯 삭제",
            "lukserase": "키 슬롯 삭제",
            "reencrypt": "재암호화",
        },
    ),
    "zpool": _subcommand(
        "zpool", {"create": "풀 생성", "destroy": "풀 삭제", "labelclear": "레이블 삭제"}
    ),
    "mdadm": _mdadm,
    "pvcreate": _always("pvcreate: LVM 물리 볼륨 생성"),
    "pvremove": _always("pvremove: LVM 물리 볼륨 삭제"),
    "vgremove": _always("vgremove: LVM 볼륨 그룹 삭제"),
    "lvremove": _always("lvremove: LVM 논리 볼륨 삭제"),
    "fwupdmgr": _subcommand(
        "fwupdmgr",
        dict.fromkeys(("install", "update", "upgrade", "reinstall", "downgrade"), "펌웨어 갱신"),
    ),
    "fwupdtool": _subcommand(
        "fwupdtool", dict.fromkeys(("install", "install-blob", "update"), "펌웨어 갱신")
    ),
    "sedutil-cli": _sedutil,
}


# `--help`를 도움말로 처리한다고 확인하지 못한 도구(Windows 명령, PowerShell cmdlet, 인수를
# 직접 해석하는 hdparm, 대화형 gdisk/cfdisk).
_NO_HELP_EXEMPTION = frozenset(
    (
        *("hdparm", "gdisk", "cfdisk"),
        *("format", "diskpart", "format-volume", "clear-disk", "initialize-disk"),
        *("remove-partition", "new-partition", "resize-partition", "new-volume"),
        *("reset-physicaldisk", "update-storagefirmware", "set-disk", "set-partition"),
    )
)


def _check_tool(
    name: str, tokens: list[_Token], index: int, asks_help: bool, state: _Scan
) -> str | None:
    rule = _RULES.get(name)
    if rule is None and _MKFS.fullmatch(name):
        rule = _always(f"{name}: 파일 시스템 생성(기존 데이터 삭제)")
    if rule is None:
        return None
    if name not in _NO_HELP_EXEMPTION and asks_help:
        return None  # getopt 계열 도구는 --help면 도움말만 출력하고 끝난다
    state.spend(3 * (len(tokens) - index))  # 규칙은 도구 뒤의 토큰을 훑는다
    return rule(tokens, index)


def _help_flags(tokens: list[_Token]) -> list[bool]:
    """각 위치 뒤에 도움말을 요청하는 `--help`가 있는지(세그먼트마다 한 번 계산한다).

    `--` 뒤(위치 인수)와 `=` 없는 옵션 바로 뒤(그 옵션의 값일 수 있다: `wipefs -t --help`)의
    `--help`는 세지 않는다.
    """
    flags = [False] * len(tokens)
    found = False
    for index in range(len(tokens) - 1, -1, -1):
        flags[index] = found
        token = tokens[index]
        if token.raw == "--":
            found = False
        elif token.low == "--help":
            previous = tokens[index - 1].low if index else ""
            if not (previous.startswith("-") and "=" not in previous):
                found = True
    return flags
