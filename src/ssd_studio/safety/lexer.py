"""셸 문법 읽기: 단어, 명령, 같은 입력 안의 값 추적 (docs 7).

posix 셸, PowerShell, cmd의 따옴표·이스케이프·주석·구분자·리디렉션·here-document를 읽어 명령 목록을
만든다. 셸을 흉내 내지 않고, 분류에 필요한 만큼만 읽는다.

- 단어는 펼친 값 후보 목록이다. 값을 모르는 부분(출처를 모르는 변수, 명령 치환)은 `UNKNOWN` 글자로
  남긴다. 후보는 `MAX_VALUES`개까지만 둔다(중괄호 확장, for 목록, 배열).
- 같은 입력 안의 대입(`DEV=/dev/sdb`, `$d = 'x'`, `set D=E:`), for 목록, cd를 앞에서부터 기록해 뒤
  단어를 펼칠 때 쓴다. 조건 분기는 따지지 않는다(마지막 대입이 이긴다).
- 명령 치환·프로세스 치환의 본문은 `Context.analyze`로 넘긴다(분석기가 따로 본다).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from ssd_studio.models import ShellFamily

UNKNOWN = "\x00"
"""값을 모르는 부분을 나타내는 글자."""
MAX_VALUES = 16
# 배열 대입의 원소 구분(값 안에 남지 않는 글자).
_ARRAY_SEP = "\x01"
_STOPS: dict[ShellFamily, str] = {
    "posix": " \t\r\n;&|()<>",
    "powershell": " \t\r\n;|(){}>",
    "cmd": " \t\r\n&|()<>",
}
_ESCAPE: dict[ShellFamily, str] = {"posix": "\\", "powershell": "`", "cmd": "^"}
_POSIX_REDIRECT = re.compile(r"(\d+|&)?(<<<|<<-|<<|<>|>>|>\||>&|<&|>|<)")
_OTHER_REDIRECT = re.compile(r"(\d+|\*)?(>>|>&|>|<)")
_NAME = re.compile(r"[A-Za-z_]\w*")
_CMD_PERCENT = re.compile(r"%%?(~\w*)?[0-9*]|%%?[A-Za-z](?![A-Za-z0-9_]*%)|%([A-Za-z_]\w*)%")
_CMD_FOR = re.compile(
    r"(?i)\bfor[ \t]+(?:/[a-z][ \t]+)?(%%?[A-Za-z])[ \t]+in[ \t]*\(([^)\n]{0,400})\)[ \t]*do[ \t]+"
)
_BRACE_RANGE = re.compile(r"\{(\d+)\.\.(\d+)\}")
_BRACE_LIST = re.compile(r"\{([^{}\s]*,[^{}\s]*)\}")
_PS_REDIRECT = re.compile(r"[\d*]?>")
_FD_REDIRECT = re.compile(r"\d+[<>]")
_POSIX_VARIABLE = re.compile(r"\$([A-Za-z_]\w*|[0-9@*#?$!-])")
_PS_VARIABLE = re.compile(r"\$(env:)?([A-Za-z_]\w*)")
_PS_MEMBER = re.compile(r"(\.\w+)+")
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")
_CMDLET = re.compile(r"[A-Za-z]+-[A-Za-z]+")
_ECHO_OPTION = re.compile(r"-[neE]+")
_POSIX_DECLARE = frozenset(("export", "local", "declare", "readonly", "typeset"))
_CHANGE_DIR = frozenset(("cd", "pushd", "chdir", "set-location", "sl", "push-location"))


@dataclass(frozen=True)
class Word:
    """펼친 값 후보(`values`)와 원문. 후보는 하나 이상이다."""

    values: tuple[str, ...]
    raw: str = ""
    quoted: bool = False

    @property
    def text(self) -> str:
        return self.values[0]

    @property
    def unknown(self) -> bool:
        return any(UNKNOWN in value for value in self.values)


def literal(text: str) -> Word:
    return Word((text,), text)


@dataclass(eq=False)
class Command:
    """단순 명령 하나(파이프라인의 한 단계)."""

    words: list[Word] = field(default_factory=list[Word])
    redirects: list[tuple[str, Word]] = field(default_factory=list[tuple[str, Word]])
    """출력 리디렉션(연산자, 대상)."""
    stdin: str | None = None
    """here-document·here-string 본문."""
    stdin_file: str | None = None
    """`< 파일`의 파일 이름."""
    feeders: list[Command] = field(default_factory=list["Command"])
    """표준 입력을 대는 앞 명령(파이프). `(a; b) | c`면 a와 b."""
    cwd: str | None = None
    """같은 입력의 cd로 정해진 작업 디렉터리(절대 경로일 때만)."""


@dataclass
class Context:
    """한 번의 분류에서 공유하는 값과 분석기 연결점."""

    analyze: Callable[[str, ShellFamily], None]
    """치환 본문을 분석한다."""
    disk_source: Callable[[list[Word]], list[str]]
    """PowerShell `$d = Get-Disk 1`의 대상 값."""
    env: dict[str, list[str]] = field(default_factory=dict[str, list[str]])
    files: dict[str, str] = field(default_factory=dict[str, str])
    """같은 입력에서 내용을 쓴 파일(here-document, echo 리디렉션)."""
    functions: set[str] = field(default_factory=set[str])
    """같은 입력에서 정의한 셸 함수 이름(소문자). 본문은 정의한 자리에서 분석한다."""


def _product(alternatives: list[str], piece: list[str]) -> list[str]:
    return [a + b for a in alternatives for b in piece][:MAX_VALUES]


def brace_expand(text: str) -> list[str]:
    """posix 중괄호 확장(`{1..4}`, `{a,b}`) 한 번."""
    match = _BRACE_RANGE.search(text)
    if match:
        start, end = int(match.group(1)), int(match.group(2))
        end = min(end, start + MAX_VALUES - 1)
        return [text[: match.start()] + str(n) + text[match.end() :] for n in range(start, end + 1)]
    match = _BRACE_LIST.search(text)
    if match:
        parts = match.group(1).split(",")[:MAX_VALUES]
        return [text[: match.start()] + part + text[match.end() :] for part in parts]
    return [text]


class _WordBuilder:
    """후보 목록에 글자 조각을 붙인다. 리터럴은 모아 두었다가 한 번에 붙인다(긴 단어도 선형)."""

    def __init__(self) -> None:
        self.values = [""]
        self.buffer: list[str] = []

    def add(self, text: str) -> None:
        self.buffer.append(text)

    def add_values(self, values: list[str]) -> None:
        self.flush()
        self.values = _product(self.values, values)

    def flush(self) -> None:
        if self.buffer:
            joined = "".join(self.buffer)
            self.values = [value + joined for value in self.values]
            self.buffer = []

    def plain(self) -> str:
        self.flush()
        return self.values[0]


class Lexer:
    """한 셸 문법으로 글 하나를 읽어 명령 목록을 만든다."""

    def __init__(self, source: str, shell: ShellFamily, ctx: Context) -> None:
        self.s = source
        self.n = len(source)
        self.i = 0
        self.shell: ShellFamily = shell
        self.ctx = ctx
        self.commands: list[Command] = []
        self.current = Command()
        self.pending_heredocs: list[tuple[str, bool, Command]] = []
        self.cwd: str | None = None
        # 파이프로 이어질 앞 명령들과, 열린 괄호마다 그 안에서 처음 나온 명령의 위치.
        self.piped: list[Command] | None = None
        self.groups: list[int] = []
        self.closed_group: list[Command] = []

    # --- 이름 조회

    def lookup(self, name: str) -> list[str]:
        key = name if self.shell == "posix" else name.lower()
        value = self.ctx.env.get(key)
        return list(value) if value is not None else [UNKNOWN]

    # --- 주 반복

    def run(self) -> list[Command]:
        s = self.s
        while self.i < self.n:
            c = s[self.i]
            if c in " \t\r":
                self.i += 1
            elif c == "\n":
                self.end_command()
                self.i += 1
                self.read_heredocs()
            elif self.shell == "powershell" and s.startswith("<#", self.i):
                end = s.find("#>", self.i)
                self.i = self.n if end < 0 else end + 2
            elif self.at_comment():
                end = s.find("\n", self.i)
                self.i = self.n if end < 0 else end
            elif self.at_redirect():
                self.redirect()
            elif not self.separator():
                word = self.read_word()
                if word is not None:
                    self.current.words.append(word)
        self.end_command()
        return self.commands

    def at_comment(self) -> bool:
        if self.s[self.i] == "#":
            return self.shell != "cmd"
        if self.shell == "cmd" and not self.current.words:
            rest = self.s[self.i : self.i + 4].lower()
            return rest.startswith("::") or rest in ("rem", "rem ", "rem\t", "rem\r", "rem\n")
        return False

    def separator(self) -> bool:
        s, i, shell = self.s, self.i, self.shell
        two = s[i : i + 2]
        c = s[i]
        if two in ("&&", "||"):
            self.end_command()
            self.i += 2
        elif c == "|":
            self.end_command(piped=True)
            self.i += 2 if two == "|&" else 1
        elif c == "(" and shell == "posix" and two == "()" and len(self.current.words) == 1:
            self.ctx.functions.add(self.current.words[0].text.lower())  # `name() { … }`
            self.end_command()
            self.i += 2
        elif c == "(" or (shell == "powershell" and c == "{"):
            self.end_command()
            self.groups.append(len(self.commands))
            self.i += 1
        elif c == ")" or (shell == "powershell" and c == "}"):
            self.end_command()
            start = self.groups.pop() if self.groups else len(self.commands)
            self.closed_group = self.commands[start:]
            self.i += 1
            return True
        elif c == ";" or (c == "&" and shell != "powershell"):
            self.end_command()
            self.i += 1
        else:
            return False
        self.closed_group = []
        return True

    def at_redirect(self) -> bool:
        s, i = self.s, self.i
        if self.shell == "powershell":
            return bool(_PS_REDIRECT.match(s, i))
        if s[i] in "<>" or s.startswith("&>", i):
            return True
        return bool(_FD_REDIRECT.match(s, i))

    def redirect(self) -> None:
        s = self.s
        pattern = _POSIX_REDIRECT if self.shell == "posix" else _OTHER_REDIRECT
        match = pattern.match(s, self.i)
        if match is None:  # PowerShell `<`처럼 셸이 리디렉션으로 보지 않는 글자
            self.i += 1
            return
        op = match.group(2)
        self.i = match.end()
        if self.shell == "posix" and op in ("<", ">") and s.startswith("(", self.i):
            inner, self.i = self.paren(self.i + 1)
            self.ctx.analyze(inner, "posix")
            self.current.words.append(literal("/dev/fd/63"))
            return
        while self.i < self.n and s[self.i] in " \t":
            self.i += 1
        word = self.read_word()
        if word is None or op in (">&", "<&"):
            return
        if op in ("<<", "<<-"):
            self.pending_heredocs.append((word.raw.strip("'\""), op == "<<-", self.current))
        elif op == "<<<":
            self.current.stdin = word.text
        elif op == "<":
            self.current.stdin_file = word.text
        else:
            self.current.redirects.append((op, word))

    def read_heredocs(self) -> None:
        s = self.s
        for delimiter, strip_tabs, command in self.pending_heredocs:
            body: list[str] = []
            while self.i < self.n:
                end = s.find("\n", self.i)
                line = s[self.i : self.n if end < 0 else end]
                self.i = self.n if end < 0 else end + 1
                if (line.lstrip("\t") if strip_tabs else line).rstrip("\r") == delimiter:
                    break
                body.append(line)
            command.stdin = "\n".join(body)
            self.remember_file(command, command.stdin)
        self.pending_heredocs = []

    def remember_file(self, command: Command, content: str) -> None:
        """`cat > F <<EOF`, `tee F <<EOF`, `echo x > F`로 쓴 파일 내용을 기억한다."""
        for op, target in command.redirects:
            if op == ">":
                self.ctx.files[target.text] = content
            elif op == ">>":
                self.ctx.files[target.text] = self.ctx.files.get(target.text, "") + content
        words = command.words
        if len(words) > 1 and words[0].text == "tee":
            self.ctx.files[words[-1].text] = content

    def paren(self, start: int) -> tuple[str, int]:
        """`start`는 여는 괄호 다음. (안쪽 글, 닫는 괄호 다음 위치)."""
        s, depth, i = self.s, 1, start
        escape = _ESCAPE[self.shell]
        while i < self.n:
            c = s[i]
            if c == escape and self.shell != "cmd":
                i += 2
            elif c == "'" and self.shell != "cmd":
                end = s.find("'", i + 1)
                i = self.n if end < 0 else end + 1
            elif c == '"':
                i += 1
                while i < self.n and s[i] != '"':
                    i += 2 if s[i] == escape and self.shell != "cmd" else 1
                i += 1
            else:
                if c == "(":
                    depth += 1
                elif c == ")":
                    depth -= 1
                    if depth == 0:
                        return s[start:i], i + 1
                i += 1
        return s[start:], self.n

    # --- 단어

    def dollar(self, in_quotes: bool) -> list[str]:
        """`self.i`는 `$` 위치. 펼친 값 후보를 돌려주고 위치를 옮긴다."""
        s, i = self.s, self.i
        if s.startswith("$((", i):
            _, self.i = self.paren(i + 3)
            if s.startswith(")", self.i):
                self.i += 1
            return [UNKNOWN]
        if s.startswith("$(", i):
            inner, self.i = self.paren(i + 2)
            self.ctx.analyze(inner, self.shell)
            return [UNKNOWN]
        if s.startswith("${", i):
            end = s.find("}", i)
            end = self.n if end < 0 else end
            body = s[i + 2 : end]
            self.i = end + 1
            if self.shell == "powershell":
                return self.lookup(body)
            return self.parameter(body)
        if self.shell == "powershell":
            return self.powershell_variable(in_quotes)
        match = _POSIX_VARIABLE.match(s, i)
        if not match:
            self.i += 1
            return ["$"]
        self.i = match.end()
        name = match.group(1)
        return self.lookup(name) if _NAME.match(name) else [UNKNOWN]

    def parameter(self, body: str) -> list[str]:
        """posix `${...}` 본문. 이름, 배열 전체, 기본값(`:-`)만 푼다."""
        match = re.fullmatch(r"([A-Za-z_]\w*)(\[[@*]\])?", body)
        if match:
            return self.lookup(match.group(1))
        match = re.fullmatch(r"([A-Za-z_]\w*)(:?[-=?])(.*)", body)
        if match:
            value = self.lookup(match.group(1))
            if value == [UNKNOWN] and match.group(2) in (":-", "-", ":=", "="):
                return [UNKNOWN, match.group(3)]
            return value
        return [UNKNOWN]

    def powershell_variable(self, in_quotes: bool) -> list[str]:
        s = self.s
        match = _PS_VARIABLE.match(s, self.i)
        if not match:
            self.i += 1
            return ["$"]
        self.i = match.end()
        name = match.group(2).lower()
        member = _PS_MEMBER.match(s, self.i)
        if member and not in_quotes:  # `$disk.Number`: 속성 값은 모른다
            self.i = member.end()
            return [UNKNOWN]
        if match.group(1):
            return [UNKNOWN]
        constants = {"null": [""], "true": ["True"], "false": ["False"]}
        return constants.get(name) or self.lookup(name)

    def percent(self) -> list[str]:
        """cmd `%NAME%`, `%%d`(for 변수), `%1`(인수)."""
        match = _CMD_PERCENT.match(self.s, self.i)
        if not match:
            self.i += 1
            return ["%"]
        self.i = match.end()
        if match.group(2):
            return self.lookup(match.group(2))
        token = match.group(0).lstrip("%")
        if re.fullmatch(r"[A-Za-z]", token):
            return self.lookup("%" + token.lower())
        return [UNKNOWN]

    def backtick(self, builder: _WordBuilder) -> None:
        """posix 백틱 명령 치환."""
        end = self.s.find("`", self.i + 1)
        end = self.n if end < 0 else end
        self.ctx.analyze(self.s[self.i + 1 : end], "posix")
        builder.add_values([UNKNOWN])
        self.i = end + 1

    def double_quoted(self, builder: _WordBuilder) -> None:
        s, shell = self.s, self.shell
        self.i += 1
        while self.i < self.n and s[self.i] != '"':
            c = s[self.i]
            following = s[self.i + 1] if self.i + 1 < self.n else ""
            if shell == "posix" and c == "\\" and following:
                builder.add(following if following in '$`"\\\n' else "\\" + following)
                self.i += 2
            elif shell == "powershell" and c == "`" and following:
                builder.add({"n": "\n", "t": "\t"}.get(following, following))
                self.i += 2
            elif c == "$" and shell != "cmd":
                builder.add_values(self.dollar(True))
            elif c == "`" and shell == "posix":
                self.backtick(builder)
            elif c == "%" and shell == "cmd":
                builder.add_values(self.percent())
            else:
                builder.add(c)
                self.i += 1
        self.i += 1

    def read_word(self) -> Word | None:
        s, shell = self.s, self.shell
        stops = _STOPS[shell]
        escape = _ESCAPE[shell]
        start = self.i
        if shell == "powershell" and s.startswith(("@'", '@"'), self.i):
            quote = s[self.i + 1]
            end = s.find("\n" + quote + "@", self.i)
            end = self.n if end < 0 else end
            body = s[self.i + 2 : end].lstrip("\r\n")
            self.i = min(self.n, end + 3)
            return Word((body,), body, True)
        builder = _WordBuilder()
        started = quoted = False
        while self.i < self.n:
            c = s[self.i]
            if c in stops:
                break
            started = True
            following = s[self.i + 1] if self.i + 1 < self.n else ""
            if c == escape:
                if following == "\n":
                    self.i += 2
                elif shell == "posix" and following and following not in " \t\n;&|()<>'\"$`\\":
                    builder.add("\\")  # Git Bash의 Windows 경로(`C:\dev`)는 그대로 둔다
                    self.i += 1
                else:
                    if shell == "powershell":
                        following = {"n": "\n", "t": "\t", "0": "\0"}.get(following, following)
                    builder.add(following)
                    self.i += 2
                    quoted = True
            elif c == "'" and shell != "cmd":
                end = s.find("'", self.i + 1)
                if shell == "powershell":
                    while end >= 0 and s.startswith("'", end + 1):
                        end = s.find("'", end + 2)
                end = self.n if end < 0 else end
                body = s[self.i + 1 : end]
                builder.add(body.replace("''", "'") if shell == "powershell" else body)
                self.i = end + 1
                quoted = True
            elif c == '"':
                self.double_quoted(builder)
                quoted = True
            elif c == "$" and shell != "cmd":
                builder.add_values(self.dollar(False))
            elif c == "`" and shell == "posix":
                self.backtick(builder)
            elif c == "%" and shell == "cmd":
                builder.add_values(self.percent())
            elif c == "=" and shell == "posix" and following == "(":
                name = builder.plain()
                if not _NAME.fullmatch(name):
                    builder.add(c)
                    self.i += 1
                    continue
                inner, self.i = self.paren(self.i + 2)  # 배열 대입 NAME=(a b c)
                items = [
                    v
                    for c2 in Lexer(inner, "posix", self.ctx).run()
                    for w in c2.words
                    for v in w.values
                ]
                joined = _ARRAY_SEP.join(items[:MAX_VALUES])
                return Word((f"{name}={joined}",), s[start : self.i])
            else:
                builder.add(c)
                self.i += 1
        if not started:
            if self.i < self.n and s[self.i] not in " \t\n":
                self.i += 1  # 읽을 수 없는 글자는 건너뛴다
            return None
        builder.flush()
        values = builder.values
        if shell == "posix" and not quoted:
            values = [x for value in values for x in brace_expand(value)][:MAX_VALUES]
        return Word(tuple(values), s[start : self.i], quoted)

    # --- 명령 끝

    def end_command(self, piped: bool = False) -> None:
        command = self.current
        self.current = Command()
        if command.words or command.redirects or command.stdin_file:
            if self.piped is not None:
                command.feeders = self.piped
            command.cwd = self.cwd
            self.record(command)
            self.commands.append(command)
            self.piped = [command] if piped else None
        elif piped:
            # `(a; b) | c`: 괄호 안 명령들이 함께 표준 입력을 댄다. `|` 뒤 줄바꿈도 이어진다.
            self.piped = self.closed_group or self.piped
        if command.words and command.redirects and command.stdin is None:
            echoed = echo_text(command)
            if echoed is not None:
                self.remember_file(command, echoed + "\n")

    def record(self, command: Command) -> None:
        """대입·for·cd를 기록한다(같은 입력 안의 값 추적)."""
        words = command.words
        if not words:
            return
        if self.shell == "posix":
            self.record_posix(words)
        elif self.shell == "powershell":
            self.record_powershell(words, command.feeders)
        else:
            self.record_cmd(words)
        first = words[0].text.lower()
        if first == "function" and len(words) > 1:
            self.ctx.functions.add(words[1].text.lower())
        if first in _CHANGE_DIR and len(words) > 1:
            target = words[-1].text
            self.cwd = target if target.startswith("/") and UNKNOWN not in target else None

    def record_posix(self, words: list[Word]) -> None:
        env = self.ctx.env
        first = words[0].text
        rest = words[1:] if first in _POSIX_DECLARE else words
        operands = [w for w in rest if not w.text.startswith("-")]
        assigns = [w for w in operands if _ASSIGNMENT.match(w.text)]
        if assigns and len(assigns) == len(operands):
            for word in assigns:
                name = word.text.partition("=")[0]
                values = [v.partition("=")[2] for v in word.values]
                env[name] = [x for v in values for x in v.split(_ARRAY_SEP)][:MAX_VALUES]
        if first == "for" and len(words) >= 3 and words[2].text == "in":
            items = [v for w in words[3:] for v in w.values][:MAX_VALUES]
            env[words[1].text] = items or [UNKNOWN]
        elif first in ("read", "mapfile", "readarray"):
            for word in words[1:]:
                if _NAME.fullmatch(word.text):
                    env[word.text] = [UNKNOWN]

    def record_powershell(self, words: list[Word], feeders: list[Command]) -> None:
        env = self.ctx.env
        raw = words[0].raw
        if words[0].text.lower() in ("foreach-object", "%", "foreach") and len(words) == 1:
            # `2..3 | ForEach-Object { … $_ … }`: 블록은 뒤 명령으로 읽힌다.
            source = feeders[-1].words if feeders else []
            items = _ps_items(source) if source and all(not w.quoted for w in source) else []
            env["_"] = items or [UNKNOWN]
            return
        if raw.startswith("$") and len(words) >= 3 and words[1].text.lower() == "in":
            env[raw[1:].lower()] = _ps_items(words[2:]) or [UNKNOWN]  # `foreach ($n in 2,3)`
            return
        if len(words) == 1:
            match = re.fullmatch(r"\$(\w+)=(.+)", raw, re.S)
            if match:  # `$d='...'`: 붙여 쓴 대입
                inner = Lexer(match.group(2), "powershell", self.ctx).read_word()
                env[match.group(1).lower()] = list(inner.values) if inner else [UNKNOWN]
            return
        if raw.startswith("$") and len(words) >= 3 and words[1].text == "=":
            name = raw[1:].lower()
            source = words[2].text.lower()
            if source in ("get-disk", "get-physicaldisk", "get-partition", "get-volume"):
                env[name] = self.ctx.disk_source(words[3:]) or [UNKNOWN]
            elif len(words) == 3 and not _CMDLET.match(words[2].text):
                env[name] = list(words[2].values) if words[2].quoted else _ps_items(words[2:])
            else:
                env[name] = [UNKNOWN]

    def record_cmd(self, words: list[Word]) -> None:
        if words[0].text.lower() != "set" or len(words) < 2:
            return
        option = words[1].text.lower() if words[1].text.startswith("/") else ""
        text = " ".join(w.text for w in words[2:] if option) or " ".join(w.text for w in words[1:])
        name, eq, value = text.partition("=")
        if eq:
            self.ctx.env[name.strip().lower()] = [UNKNOWN] if option else [value]


def _ps_items(words: list[Word]) -> list[str]:
    """PowerShell 목록 `2,3`·범위 `1..4`를 펼친다. 모르는 값은 그대로 둔다."""
    items: list[str] = []
    for word in words:
        for value in word.values:
            for item in value.split(","):
                match = re.fullmatch(r"(\d+)\.\.(\d+)", item.strip())
                if match:
                    low, high = int(match.group(1)), int(match.group(2))
                    items += [str(n) for n in range(low, min(high, low + MAX_VALUES - 1) + 1)]
                elif item.strip():
                    items.append(item.strip())
    return items[:MAX_VALUES]


def echo_text(command: Command) -> str | None:
    """echo·printf·Write-Output 명령이 내는 글. 그런 명령이 아니면 None."""
    if not command.words:
        return None
    name = command.words[0].text.lower()
    args = command.words[1:]
    if name in ("echo", "write-output", "echo."):
        return " ".join(w.text for w in args if not _ECHO_OPTION.fullmatch(w.text))
    if name == "printf" and args:
        return args[0].text.replace("\\n", "\n") + " ".join(w.text for w in args[1:])
    return None


def prepare(text: str, shell: ShellFamily, ctx: Context) -> str:
    """줄 이어쓰기를 합치고, cmd `for %d in (...) do`의 목록을 기록한다."""
    if shell == "posix":
        return re.sub(r"\\\r?\n", "", text)
    if shell == "powershell":
        return re.sub(r"`\r?\n", " ", text)
    text = re.sub(r"\^\r?\n", "", text)

    def record_for(match: re.Match[str]) -> str:
        ctx.env["%" + match.group(1)[-1].lower()] = match.group(2).replace(",", " ").split()
        return ""

    text = re.sub(r"(?m)^\s*@", "", text)
    return _CMD_FOR.sub(record_for, text)
