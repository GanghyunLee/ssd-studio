"""공유 터미널에서 실행할 명령에 시작/끝 표식(sentinel)을 붙인다. docs/architecture.md 5.2.

터미널에 "타이핑"할 한 줄을 셸 종류별로 만든다.

    <START 표식 출력>; <명령>; <END 표식 + exit code 출력>

- 출력은 START와 END 사이만 취한다. 셸이 입력을 되울리는(echo) 부분은 START보다 앞이므로
  되울림이 어떻게 그려지든(PSReadLine의 덮어쓰기, 화면 폭 줄바꿈) 결과에 섞이지 않는다.
- 되울림에는 표식의 "틀"만 보여야 한다. 그래서 표식을 실행 시점에 조립하고(`%s`, 문자열 연결,
  `^` 이스케이프), END는 exit code 자리에 숫자가 있어야만 일치한다.
- 전체가 한 줄이다. 명령이 표준 입력을 읽어도 표식 부분이 입력으로 빨려 들어가지 않고,
  에이전트가 `send_agent_input`으로 프롬프트에 답할 수 있다.

posix와 powershell은 명령을 따옴표로 감싸 `eval`/`Invoke-Expression`에 넘긴다. 따옴표가 닫히지
않았거나 주석·`&`로 끝나는 명령도 표식을 망가뜨리지 않고, 여러 줄 명령도 그대로 실행된다.
현재 셸에서 실행되므로 `cd`와 변수는 유지된다. cmd에는 그런 수단이 없어 한 줄 명령만 받는다.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass

from ssd_studio.errors import InvalidRequestError
from ssd_studio.models import ShellFamily

MAX_COMMAND_CHARS = 16_000
# cmd.exe 한 줄 한도는 8191자다. 표식을 붙일 여유를 둔다.
MAX_CMD_COMMAND_CHARS = 8_000

# PowerShell은 유니코드 작은따옴표(U+2018, 2019, 201A, 201B)도 작은따옴표로 취급한다.
_PS_SINGLE_QUOTES = re.compile("(['\u2018\u2019\u201a\u201b])")
# `if`/`for` 뒤의 `& ...`는 그 본문에 묶인다. 괄호로 감싸 END 표식을 분리한다.
_CMD_BLOCK_KEYWORD = re.compile(r"(?:^|[&|(])\s*@?\s*(?:if|for)\b", re.IGNORECASE)


@dataclass(frozen=True)
class CommandScript:
    text: str  # PTY에 쓸 문자열. Enter(\r) 포함
    start: re.Pattern[str]
    # group(1)이 exit code. `x`는 셸이 코드를 정하기 전에 명령이 끝났다는 뜻이다(END_ABRUPT).
    end: re.Pattern[str]


# PowerShell에서 명령이 `exit`, 맨 바깥의 `break`/`return`, Ctrl-C로 끝났을 때의 exit code 자리.
# `exit`도 이 표식을 찍은 뒤에야 셸을 끝내므로, 호출자가 셸 종료를 잠깐 기다려 구별한다.
END_ABRUPT = "x"


def new_nonce() -> str:
    return secrets.token_hex(4)


def build_script(
    family: ShellFamily,
    command: str,
    nonce: str,
    *,
    scope: str | None = None,
    artifact: bool = False,
) -> CommandScript:
    """`command`를 표식으로 감싼다. 안전하게 실행할 수 없는 명령은 InvalidRequestError."""
    command = command.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if not command.strip():
        raise InvalidRequestError("명령이 비어 있다", code="empty_command")
    if len(command) > MAX_COMMAND_CHARS:
        raise InvalidRequestError(
            f"명령이 너무 길다({len(command)}자, 한도 {MAX_COMMAND_CHARS}자). "
            "스크립트 파일로 실행하라",
            code="command_too_long",
        )
    for ch in command:
        if ch != "\n" and (ch < " " or ch == "\x7f"):
            # 대화형 셸에서 탭은 자동 완성, 그 밖의 제어 문자는 편집 키로 동작한다.
            name = "탭" if ch == "\t" else f"제어 문자 0x{ord(ch):02x}"
            raise InvalidRequestError(
                f"명령에 {name}가 있어 터미널에 입력할 수 없다. 공백이나 이스케이프 표기로 바꿔라",
                code="unsupported_character",
            )
    if family == "posix":
        line = _posix(command, nonce, scope, artifact)
    elif family == "powershell":
        line = _powershell(command, nonce, scope, artifact)
    else:
        line = _cmd(command, nonce)
    return CommandScript(
        # 터미널에서 Enter는 CR이다. 따옴표 안의 줄바꿈도 CR로 보내면 셸이 이어 쓰기로 받는다.
        text=line.replace("\n", "\r") + "\r",
        start=re.compile(rf"__SDS_S_{nonce}__"),
        end=re.compile(rf"__SDS_E_{nonce}_(-?\d+|{END_ABRUPT})__"),
    )


def _posix(command: str, nonce: str, scope: str | None, artifact: bool) -> str:
    quoted = command.replace("'", "'\\''")
    # 앞의 공백: HISTCONTROL=ignorespace인 셸에서 히스토리에 남지 않는다.
    osc_start = f"builtin printf '\\033]133;C;sds={scope}:{nonce}\\007'; " if scope else ""
    osc_end = (
        f"builtin printf '\\033]133;D;%s;sds={scope}:{nonce}\\007' \"$__sds_rc\"; " if scope else ""
    )
    status = "$?" if scope is None else "$__sds_rc"
    save = "__sds_rc=$?; " if scope else ""
    cd = 'builtin cd -- "$__sds_artifact_dir" && ' if artifact else ""
    return (
        f" printf '__SDS_%s_{nonce}__\\n' S; {osc_start}{cd}eval '{quoted}'; {save}{osc_end}"
        f"printf '\\n__SDS_%s_{nonce}_%s__\\n' E \"{status}\""
    )


def _powershell(command: str, nonce: str, scope: str | None, artifact: bool) -> str:
    quoted = _PS_SINGLE_QUOTES.sub(r"\1\1", command)
    # - $LASTEXITCODE를 비워 이전 명령의 값에 속지 않는다.
    # - Invoke-Expression 뒤의 $?는 항상 참이라, 평가하는 문자열 안에서 $?를 받아 둔다.
    # - 종료 오류(throw, 구문 오류, 없는 명령)는 catch에서 메시지만 표시한다. 잡지 않으면 오류가
    #   END 표식 뒤에 찍히고, 기본 형식으로 찍으면 위치 정보에 이 감싸는 줄이 그대로 나온다.
    # - 출력을 `Out-Default`로 보내 그 자리에서 그리게 한다. 그러지 않으면 표 형식 출력(열 폭을
    #   정하려고 300ms까지 모아 둔다)이 줄 전체가 끝난 뒤, 곧 END 표식 뒤에 찍힌다. `Out-Host`가
    #   아니라 `Out-Default`여야 네이티브 프로그램이 파이프가 아닌 콘솔에 직접 쓴다(PowerShell이
    #   바로 뒤의 Out-Default만 그렇게 취급한다). 단, 표를 모으는 중에 종료 오류가 나면 그 표는
    #   출력되지 않는다.
    # - finally는 exit/break/Ctrl-C에도 표식을 찍는다. 이때는 $__sds가 비어 있어 `x`를 찍는다.
    # - 마지막 문장이 성공하면 0, 아니면 네이티브 exit code, 그것도 없으면 1.
    start = f"__sdsOsc 'C;sds={scope}:{nonce}'; " if scope else ""
    cd = (
        "Set-Location -LiteralPath $global:__sdsArtifactDir -ErrorAction Stop; " if artifact else ""
    )
    end = (
        f"if ($__sdsCode -ne '{END_ABRUPT}') {{ __sdsOsc \"D;$__sdsCode;sds={scope}:{nonce}\" }}; "
        if scope
        else ""
    )
    return (
        "$global:LASTEXITCODE = $null; $__sds = $null; "
        f"Write-Host ('__SDS_' + 'S_{nonce}__'); {start}"
        f"try {{ {cd}Invoke-Expression ('{quoted}' + \"`n\" + '$__sds = $?') | Out-Default }} "
        'catch { $__sds = $false; Write-Host "$_" -ForegroundColor Red } '
        f"finally {{ $__sdsCode = $(if ($null -eq $__sds) {{ '{END_ABRUPT}' }} "
        "elseif ($__sds) { 0 } elseif ($LASTEXITCODE) { $LASTEXITCODE } else { 1 }); "
        f"{end}Write-Host (\"`n__SDS_E_{nonce}_\" + $__sdsCode + '__') }}"
    )


def _cmd(command: str, nonce: str) -> str:
    if "\n" in command:
        raise InvalidRequestError(
            "cmd 터미널은 여러 줄 명령을 지원하지 않는다. 한 줄로 쓰거나 배치 파일로 실행하라",
            code="multiline_unsupported",
        )
    if len(command) > MAX_CMD_COMMAND_CHARS:
        raise InvalidRequestError(
            f"cmd 명령이 너무 길다({len(command)}자, 한도 {MAX_CMD_COMMAND_CHARS}자)",
            code="command_too_long",
        )
    if _cmd_quote_open(command):
        # 닫히지 않은 따옴표는 뒤에 붙인 표식까지 문자열로 삼킨다.
        raise InvalidRequestError("cmd 명령의 큰따옴표가 닫히지 않았다", code="unbalanced_quote")
    # 명령 바로 뒤에 `&`를 붙인다(공백을 넣으면 `set X=1`의 값에 공백이 들어간다).
    # 단, 끝이 `^`이면 `&`를 이스케이프하므로 공백을 둔다.
    body = command + (" " if command.endswith("^") else "")
    if _CMD_BLOCK_KEYWORD.search(command):
        body = f"({body})"
    # - `^S`: 되울림에는 `^`가 보이고 출력에서는 사라져, START가 실제 출력에서만 일치한다.
    # - `%errorlevel%`은 줄을 읽을 때 치환된다. `%^errorlevel%`은 그때는 변수가 아니라 그대로
    #   남고, `^`가 빠진 뒤 `call`이 다시 해석하면서 실행 시점의 값으로 치환된다.
    # - `echo(`는 errorlevel을 바꾸지 않고 줄을 바꿔, END가 항상 줄 처음에서 시작하게 한다.
    # - cmd는 `call`로 실행한 명령을 창 제목에 덧붙이고 지우지 않는다. 그대로 두면 명령을 실행할
    #   때마다 제목(과 그것을 알리는 출력)이 길어지므로 기본 제목으로 되돌린다.
    return (
        f"echo __SDS_^S_{nonce}__& {body}& echo(& "
        f"call echo __SDS_E_{nonce}_%^errorlevel%__& title %ComSpec%"
    )


def _cmd_quote_open(command: str) -> bool:
    in_quote = False
    escaped = False
    for ch in command:
        if escaped:
            escaped = False
        elif ch == '"':
            in_quote = not in_quote
        elif ch == "^" and not in_quote:
            escaped = True
    return in_quote
