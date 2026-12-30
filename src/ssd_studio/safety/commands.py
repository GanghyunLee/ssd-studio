"""저장 장치를 바꾸는 명령 분류 (docs 7).

방어 대상은 실수하는 에이전트(엉뚱한 디스크, 잘못된 옵션)다. 악의적 우회는 대상이 아니다. 분류기는
알려진 장치 제어 도구의 호출과 장치 경로로의 쓰기를 찾아 무엇을(사유) 어디에(대상) 하는지 낸다.

읽는 순서:
1. 셸별로 명령을 읽는다(`lexer`). 따옴표·heredoc 안의 글은 명령이 아니다.
2. 명령마다 리디렉션 대상이 장치·sysfs 경로면 op를 낸다.
3. 앞머리(`sudo`, `timeout 10`, 변수 대입 등)를 건너뛰어 명령 자리를 찾는다. 명령 문자열을 실행하는
   래퍼(`bash -c`, `ssh 호스트 …`, `powershell -Command`, `find -exec` 등)는 안쪽을 다시 읽는다.
4. 명령 자리의 이름에 규칙이 있으면 적용한다(`rules`). 인수 자리의 단어는 도구로 보지 않는다.

범위 밖(분석하지 않는다): 출처를 모르는 변수·치환으로의 일반 쓰기(`cat img > $DEV`, `tee $X`),
`eval`·`iex` 외의 문자열 실행(`bash <(…)`), 스크립트·실행 파일 내부, 대화형 프로그램에 보내는 입력,
앞 입력에서 정한 셸 변수. 단 알려진 장치 도구의 대상 자리(dd `of=`, nvme 장치 인수 등)가 모르는
값이면 대상 모름으로 낸다.

입력 길이 초과나 내부 오류는 "판정 불가" op 하나로 돌려준다.
래퍼·치환의 문자열 분석 깊이를 넘으면 "판정 불가" op를 추가하고 나머지 분석을 계속한다.
분류는 이벤트 루프에서 동기로 돌고 예외를 밖으로 내지 않는다.
"""

from __future__ import annotations

import base64
import binascii
import logging
import re
from dataclasses import dataclass, replace

from ssd_studio.models import ShellFamily
from ssd_studio.safety.hops import (
    POSIX_SHELLS,
    Entry,
    bare_shell,
    entry,
    read_bundle,
    skip_options,
    tool_name,
)
from ssd_studio.safety.lexer import UNKNOWN, Command, Context, Lexer, Word, literal, prepare
from ssd_studio.safety.risk import CommandRisk, DeviceOp, Hop, undecidable
from ssd_studio.safety.rule_inputs import (
    Call,
    device_name,
    device_prefix,
    is_device,
    is_sysfs,
    resolve_cwd,
    stdin_text,
    sysfs_write,
)
from ssd_studio.safety.rule_windows import ps_targets
from ssd_studio.safety.rules import check

logger = logging.getLogger(__name__)

MAX_COMMAND_CHARS = 32_000
_MAX_DEPTH = 6  # 래퍼·치환 중첩


@dataclass(frozen=True)
class _Prefix:
    """앞머리 명령의 인수 모양: 값을 다음 인수로 받는 옵션, 명령 앞의 위치 인수 수."""

    values: frozenset[str] = frozenset()
    operands: int = 0
    assignments: bool = False


def _prefix(*values: str, operands: int = 0, assignments: bool = False) -> _Prefix:
    return _Prefix(frozenset(values), operands, assignments)


_SUDO_VALUES = (
    *("-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-U", "-r", "-t", "--user", "--group"),
    *("--host", "--prompt", "--chdir", "--role", "--type", "--other-user", "--close-from"),
)
# 뒤따르는 인수를 다른 명령으로 실행하는 앞머리.
_PREFIXES: dict[str, _Prefix] = {
    "sudo": _prefix(*_SUDO_VALUES, assignments=True),
    "doas": _prefix("-u", "-C"),
    "pkexec": _prefix("--user"),
    "run0": _prefix("-u", "--user", "-g", "--group", "-D", "--chdir", "--setenv", "--nice"),
    "env": _prefix("-u", "--unset", "-C", "--chdir", "-S", assignments=True),
    "timeout": _prefix("-s", "--signal", "-k", "--kill-after", operands=1),
    "nice": _prefix("-n", "--adjustment"),
    "ionice": _prefix("-c", "-n", "-p", "--class", "--classdata", "--pid"),
    "stdbuf": _prefix("-i", "-o", "-e", "--input", "--output", "--error"),
    "nohup": _prefix(),
    "time": _prefix("-f", "-o", "--format", "--output"),
    "command": _prefix(),
    "builtin": _prefix(),
    "exec": _prefix("-a"),
    "setsid": _prefix(),
    "chrt": _prefix(operands=1),
    "taskset": _prefix(operands=1),
    "numactl": _prefix(
        *("-C", "-N", "-m", "-i", "-p", "-P", "--physcpubind", "--cpunodebind", "--membind"),
        *("--interleave", "--preferred"),
    ),
    "strace": _prefix("-o", "-e", "-p", "-s", "-u", "-a", "-E", "-P", "-S", "-I", "-b", "-X"),
    "ltrace": _prefix("-o", "-e", "-p", "-s", "-u", "-a", "-l", "-n", "-x"),
    "chroot": _prefix("--userspec", "--groups", operands=1),
    "sshpass": _prefix("-p", "-f", "-d", "-P"),
    "systemd-nspawn": _prefix(
        *("-D", "--directory", "-i", "--image", "-M", "--machine", "-u", "--user", "--bind"),
        *("--bind-ro", "-E", "--setenv", "--network-bridge", "--overlay", "--tmpfs", "--chdir"),
    ),
    "flock": _prefix("-w", "--timeout", "-E", "--conflict-exit-code", operands=1),
    "nsenter": _prefix(
        "-t", "--target", "-S", "--setuid", "-G", "--setgid", "-r", "--root", "-w", "--wd"
    ),
    "unshare": _prefix("--map-user", "--map-group", "-R", "--root", "-w", "--wd", "-S", "-G"),
    "setarch": _prefix(operands=1),
    "gosu": _prefix(operands=1),
    "su-exec": _prefix(operands=1),
    "faketime": _prefix("-f", operands=1),
    "systemd-run": _prefix(
        *("-u", "--unit", "-p", "--property", "-E", "--setenv", "--uid", "--gid", "-M"),
        *("--machine", "-H", "--host", "--slice", "--description", "--working-directory"),
    ),
    "xargs": _prefix(
        *("-a", "-d", "-E", "-I", "-L", "-n", "-P", "-s", "--arg-file", "--delimiter"),
        *("--max-args", "--max-procs", "--max-lines", "--max-chars", "--eof"),
        "--process-slot-var",
    ),
    "parallel": _prefix(
        *("-j", "--jobs", "-S", "--sshlogin", "-a", "--arg-file", "-N", "-n", "-L", "-I"),
        *("--colsep", "-d", "--delimiter", "--results", "--joblog", "--tmpdir", "--retries"),
        *("--timeout", "--memfree", "--load", "--halt", "--delay", "--workdir", "--wd"),
    ),
    **dict.fromkeys(
        (
            *("fakeroot", "unbuffer", "eatmydata", "chronic", "torsocks", "dumb-init", "tini"),
            *("winpty", "setpriv", "busybox", "noglob", "nocorrect", "call", "&", "."),
        ),
        _prefix(),
    ),
}
# 다른 루트·이름 공간에서 뒤 명령을 실행하는 앞머리(컨테이너 hop).
_CONTAINER_PREFIXES = frozenset(("nsenter", "chroot", "systemd-nspawn"))
_KEYWORDS = frozenset(("if", "then", "else", "elif", "do", "while", "until", "!", "{"))
_NOT_COMMANDS = frozenset(("for", "case", "fi", "done", "esac", "}", "in", "select"))
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")
_FIND_EXEC = frozenset(("-exec", "-execdir", "-ok", "-okdir"))
_PS_ENCODED = frozenset(("-encodedcommand", "-enc", "-en", "-e", "-ec"))
_PLACEHOLDER = re.compile(r"\{[^{}\s]*\}")
# Start-Process의 값을 받지 않는 매개변수(-Wait, -PassThru, -NoNewWindow, -LoadUserProfile,
# -UseNewEnvironment)의 앞부분.
_START_SWITCHES = ("-wa", "-p", "-n", "-l", "-u")
# cmd `if`의 조건 꼴: `exist X`, `defined X`, `errorlevel N`, `cmdextversion N`.
_CMD_IF_CONDITIONS = frozenset(("exist", "defined", "errorlevel", "cmdextversion"))
_CMD_COMPARE = frozenset(("==", "equ", "neq", "lss", "leq", "gtr", "geq"))


def _substituted(word: Word, old: str) -> Word:
    """xargs·find의 자리표시(`{}`)를 모르는 값으로 바꾼다."""
    return Word(tuple(v.replace(old, UNKNOWN) for v in word.values), word.raw, word.quoted)


def _decode_powershell(value: str) -> str | None:
    try:
        return base64.b64decode(value, validate=True).decode("utf-16-le")
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return None


class _Analyzer:
    """입력 하나를 분류한다. op를 모으고 래퍼·치환 중첩을 센다."""

    def __init__(self, source: str) -> None:
        self.source = source
        self.ops: list[DeviceOp] = []
        self.hops: list[Hop] = []
        self.depth = 0
        self.following = False  # 같은 입력의 뒤 명령이 원격·컨테이너 안(Invoke-Command 블록)
        self.ctx = Context(analyze=self.analyze, disk_source=self.disk_source)

    def disk_source(self, words: list[Word]) -> list[str]:
        return ps_targets(words, [])[0]

    def analyze(self, text: str, shell: ShellFamily) -> None:
        if self.depth >= _MAX_DEPTH:
            self.ops.append(undecidable("래퍼·치환 중첩이 너무 깊음"))
            return
        self.depth += 1
        try:
            text = prepare(text, shell, self.ctx)
            inside: int | None = None
            for command in Lexer(text, shell, self.ctx).run():
                self.following = False
                self.command(command, shell)
                if self.following and inside is None:
                    inside = len(self.ops)
            if inside is not None:
                self.elsewhere(inside)
        finally:
            self.depth -= 1

    # --- 명령 하나

    def command(self, command: Command, shell: ShellFamily) -> None:
        self.redirects(command)
        words = command.words
        start = 0
        if shell == "powershell" and len(words) > 2 and words[0].raw.startswith("$"):
            start = 2 if words[1].text == "=" else 0  # `$r = Clear-Disk …`
        self.words(words[start:], command, shell)

    def redirects(self, command: Command) -> None:
        """리디렉션 대상이 리터럴(또는 같은 입력의 대입으로 풀린) 장치·sysfs 경로면 op."""
        for op, word in command.redirects:
            for value in word.values:
                value = resolve_cwd(value, command.cwd)
                if UNKNOWN not in value and is_sysfs(value):
                    dangerous, target = sysfs_write(value)
                    if dangerous:
                        reason = f"{op} {value}: 장치 제거·리셋"
                        targets = (target,) if target else ()
                        self.ops.append(DeviceOp("리디렉션", reason, targets, not target))
                elif UNKNOWN not in value and is_device(value):
                    target = device_name(value)
                    self.ops.append(DeviceOp("리디렉션", f"{op} {value}: 장치에 쓰기", (target,)))
                elif device_prefix(value):
                    self.ops.append(DeviceOp("리디렉션", f"{op} 장치(대상 모름)", (), True))

    def words(self, words: list[Word], command: Command, shell: ShellFamily) -> None:
        """앞머리를 건너뛰어 명령 자리를 찾고, 래퍼면 안쪽을, 아니면 도구 규칙을 본다."""
        position = 0
        feeds_arguments: str | None = None  # 표준 입력을 인수로 붙이는 앞머리(xargs, parallel)
        placeholder: str | None = None
        stdin_shell = False
        contained: str | None = None
        while position < len(words):
            word = words[position]
            name = tool_name(word)
            if shell == "posix" and _ASSIGNMENT.match(word.text) and not word.quoted:
                position += 1
            elif shell == "cmd" and name == "if":
                position = self.skip_cmd_if(words, position + 1)
            elif name == "function" and shell == "posix":
                position += 2  # `function 이름 { 본문`
            elif name in _KEYWORDS:
                position += 1
            elif name in _PREFIXES and not (name == "." and position + 1 == len(words)):
                spec = _PREFIXES[name]
                if name in ("xargs", "parallel"):
                    feeds_arguments = name
                if name in _CONTAINER_PREFIXES:
                    contained = name
                position, options = self.skip_prefix(words, position, spec, shell, name)
                for option, value in options:
                    if name in ("xargs", "parallel") and option.startswith(
                        ("-I", "-i", "--replace")
                    ):
                        placeholder = value or "{}"
                    if name in ("sudo", "doas") and option in ("-s", "-i"):
                        stdin_shell = True
            else:
                break
        args = words[position:]
        if contained is None:
            self.invoke(args, command, shell, feeds_arguments, placeholder, stdin_shell)
            return
        self.hops.append(Hop("container", contained, bare_shell(args)))
        start = len(self.ops)
        self.invoke(args, command, shell, feeds_arguments, placeholder, stdin_shell)
        self.elsewhere(start)

    def invoke(
        self,
        args: list[Word],
        command: Command,
        shell: ShellFamily,
        feeds_arguments: str | None,
        placeholder: str | None,
        stdin_shell: bool,
    ) -> None:
        """명령 자리의 명령 하나: find -exec, 래퍼, 도구 규칙."""
        if not args:
            text = stdin_text(command, self.ctx) if stdin_shell else None
            if text:
                self.analyze(text, "posix")
            return
        name = tool_name(args[0])
        rest = args[1:]
        if name == "find" and any(w.text in _FIND_EXEC for w in rest):
            at = next(k for k, w in enumerate(rest) if w.text in _FIND_EXEC)
            inner = [
                _substituted(w, "{}") for w in rest[at + 1 :] if w.text not in (";", "\\;", "+")
            ]
            self.words(inner, Command(words=inner, feeders=command.feeders, cwd=command.cwd), shell)
            return
        if name in _NOT_COMMANDS:
            return
        if placeholder:
            rest = [_substituted(w, placeholder) for w in rest]
        elif feeds_arguments == "xargs" or (
            feeds_arguments == "parallel" and not any(_PLACEHOLDER.search(w.text) for w in rest)
        ):
            rest = [*rest, literal(UNKNOWN)]  # 표준 입력의 값이 끝에 붙는다
        if feeds_arguments == "parallel":
            rest = [
                Word(tuple(_PLACEHOLDER.sub(UNKNOWN, v) for v in w.values), w.raw, w.quoted)
                for w in rest
            ]
        if self.wrapper(name, rest, command, shell):
            return
        call = Call(name, rest, command, shell, self.ctx, self.source)
        op = check(call)
        if op is not None:
            self.ops.append(op)

    @staticmethod
    def skip_cmd_if(words: list[Word], position: int) -> int:
        """cmd `if [/i] [not] 조건 명령`의 조건을 건너뛴다."""
        low = [w.text.lower() for w in words]
        while position < len(low) and low[position] in ("/i", "not"):
            position += 1
        if position < len(low) and low[position] in _CMD_IF_CONDITIONS:
            return position + 2
        if position + 1 < len(low) and low[position + 1] in _CMD_COMPARE:
            return position + 3  # `A == B`, `A equ B`
        return position + 1  # `A==B`

    def skip_prefix(
        self, words: list[Word], position: int, spec: _Prefix, shell: ShellFamily, name: str
    ) -> tuple[int, list[tuple[str, str]]]:
        """앞머리의 옵션·대입·위치 인수를 건너뛴다: (명령 위치, [(옵션, 값)])."""
        position += 1
        options: list[tuple[str, str]] = []
        while position < len(words):
            text = words[position].text
            if text == "--":
                position += 1
                break
            if text.startswith("-") and len(text) > 1:
                position += 1
                if text.startswith("--"):
                    option, equals, value = text.partition("=")
                    if not equals and option in spec.values and position < len(words):
                        value = words[position].text
                        position += 1
                    options.append((option, value))
                    continue
                # 짧은 옵션 묶음은 왼쪽부터 읽는다(`-Euroot`, `-vfpasswd`, `-0I{}`): 값을 받는
                # 글자가 나오면 남은 글자가 값이고, 끝 글자면 다음 인수가 값이다.
                letters, value = read_bundle(text, spec.values)
                if value == "" and position < len(words):
                    value = words[position].text
                    position += 1
                options.extend((letter, "") for letter in letters[:-1])
                options.append((letters[-1], value or ""))
            elif spec.assignments and _ASSIGNMENT.match(text):
                position += 1
            else:
                break
        return position + spec.operands, options

    # --- 래퍼

    def wrapper(self, name: str, rest: list[Word], command: Command, shell: ShellFamily) -> bool:
        """명령 문자열을 실행하는 래퍼면 안쪽을 분석하고 True."""
        texts = [w.text for w in rest]
        low = [t.lower() for t in texts]
        has_stdin = bool(command.feeders) or command.stdin is not None or bool(command.stdin_file)
        found = entry(name, rest, has_stdin)
        if found is not None:
            self.enter(found, command)
            return True
        if name in POSIX_SHELLS:
            for position, text in enumerate(texts):
                if re.fullmatch(r"-[a-z]*c[a-z]*", text) and position + 1 < len(texts):
                    self.analyze(texts[position + 1], "posix")
                    return True
            if [t for t in texts if not t.startswith("-")]:
                return False  # `bash x.sh /dev/sdb`: 스크립트 실행은 인수만 본다
            self.analyze_stdin(command)
            return True
        if name in ("su", "runuser"):
            for position, text in enumerate(texts[:-1]):
                if text in ("-c", "--command"):
                    self.analyze(texts[position + 1], "posix")
                    return True
            if len([t for t in texts if not t.startswith("-")]) <= 1:
                self.analyze_stdin(command)
            return True
        if name == "watch":
            position = skip_options(texts, "nq", frozenset(("--interval", "--equexit")))
            if rest[position:]:
                self.analyze(" ".join(texts[position:]), "posix")
            return True
        if name == "cmd":
            for position, text in enumerate(low):
                if text in ("/c", "/k", "/r"):
                    self.analyze(" ".join(texts[position + 1 :]), "cmd")
                    break
            return True
        if name in ("powershell", "pwsh"):
            for position, text in enumerate(low[:-1]):
                if text in ("-command", "-c", "/c"):
                    self.analyze(" ".join(texts[position + 1 :]), "powershell")
                    break
                if text in _PS_ENCODED:
                    decoded = _decode_powershell(texts[position + 1])
                    if decoded is not None:
                        self.analyze(decoded, "powershell")
                    break
            else:
                if [t for t in texts if not t.startswith("-")]:
                    return False  # `-File x.ps1 …`
                self.analyze_stdin(command, "powershell")
            return True
        if name in ("start-process", "saps") or (name == "start" and shell == "powershell"):
            self.start_process(rest, command, shell)
            return True
        if name == "start" and shell == "cmd":
            position = 0
            while position < len(rest) and (
                rest[position].quoted or texts[position].startswith("/")
            ):
                position += 1  # 창 제목과 `/wait` 같은 옵션
            self.words(rest[position:], command, shell)
            return True
        if name == "eval":
            self.analyze(" ".join(texts), shell)
            return True
        if name in ("iex", "invoke-expression"):
            if texts:
                self.analyze(" ".join(texts), "powershell")
            else:
                self.analyze_stdin(command, "powershell")
            return True
        return False

    def start_process(self, rest: list[Word], command: Command, shell: ShellFamily) -> None:
        """`Start-Process 프로그램 -ArgumentList '/s', $f`: 프로그램과 인수 목록을 명령으로 본다."""
        program: list[Word] = []
        arguments: list[Word] = []
        position = 0
        while position < len(rest):
            word = rest[position]
            key = word.text.lower().partition(":")[0]
            position += 1
            if not key.startswith("-") or word.quoted:
                (arguments if program else program).append(word)
                continue
            if key.startswith(_START_SWITCHES) or ":" in word.text:
                continue
            if key.startswith("-a"):  # -ArgumentList: 쉼표로 이은 단어들
                while position < len(rest):
                    arguments.append(rest[position])
                    position += 1
                    if not rest[position - 1].text.endswith(",") and not (
                        position < len(rest) and rest[position].text.startswith(",")
                    ):
                        break
            elif key.startswith("-f") and position < len(rest):
                program = [rest[position]]
                position += 1
            else:
                position += 1  # 값을 받는 매개변수(-Verb, -WorkingDirectory 등)
        inner = program[:1]
        for word in arguments:
            if word.unknown:
                inner.append(word)
            else:
                inner += [literal(t) for t in word.text.replace(",", " ").split()]
        if inner:
            self.words(inner, Command(words=inner, cwd=command.cwd), shell)

    def enter(self, found: Entry, command: Command) -> None:
        """다른 호스트·컨테이너로 들어가는 명령: hop을 적고 안쪽 명령을 본다."""
        if found.local:
            # 이 기계에서 도는 연결 보조 명령(ssh `ProxyCommand`): op는 이 기계의 것이고, 그 안의
            # ssh·nc는 들어가는 경계가 아니라 통로라서 hop으로 적지 않는다.
            hops = len(self.hops)
            self.analyze(found.local, "posix")
            del self.hops[hops:]
        if found.hop is not None:
            self.hops.append(found.hop)
        start = len(self.ops)
        if found.argv:
            self.words(found.argv, command, found.shell)
        elif found.text:
            self.analyze(found.text, found.shell)
        elif found.stdin:
            self.analyze_stdin(command, found.shell)
        if found.elsewhere:
            self.elsewhere(start)
        if found.undecidable:
            self.ops.append(undecidable(found.undecidable))
        self.following = found.following

    def elsewhere(self, start: int) -> None:
        """원격 호스트·컨테이너 안의 op: 장치 이름이 이 기계의 것이 아니므로 대상 모름으로 둔다."""
        mark = " (원격·컨테이너 안)"
        self.ops[start:] = [
            replace(
                op,
                reason=op.reason if op.reason.endswith(mark) else op.reason + mark,
                target_unknown=True,
            )
            for op in self.ops[start:]
        ]

    def analyze_stdin(self, command: Command, shell: ShellFamily = "posix") -> None:
        text = stdin_text(command, self.ctx)
        if text:
            self.analyze(text, shell)


def classify_command(command: str, shell_family: ShellFamily = "posix") -> CommandRisk:
    """명령 문자열에서 장치를 바꾸는 호출을 찾는다. 예외를 내지 않는다."""
    if len(command) > MAX_COMMAND_CHARS:
        limit = f"{len(command):,}자(분석 한도 {MAX_COMMAND_CHARS:,}자)"
        return CommandRisk((undecidable(f"입력이 너무 큼: {limit}"),))
    analyzer = _Analyzer(command)
    try:
        analyzer.analyze(command, shell_family)
    except RecursionError:
        failure = undecidable("재귀 한도")
    except Exception as exc:
        # 명령 글은 남기지 않는다(`sshpass -p 비밀번호` 같은 비밀값이 섞일 수 있다).
        logger.error("명령 분류 중 내부 오류(%s): %s", shell_family, type(exc).__name__)
        failure = undecidable(f"내부 오류({type(exc).__name__})")
    else:
        return CommandRisk(tuple(dict.fromkeys(analyzer.ops)), tuple(dict.fromkeys(analyzer.hops)))
    # 실패해도 그때까지 찾은 hop은 둔다(원격 실행을 놓치지 않는다).
    return CommandRisk((failure,), tuple(dict.fromkeys(analyzer.hops)))
