"""다른 호스트·컨테이너로 들어가는 명령 알아보기 (docs/architecture.md 7.2 "hop").

`entry`는 명령 자리의 이름과 인수를 보고 경계(`Hop`)와 안쪽 명령을 돌려준다. 안쪽 명령의 분석과
대상 모름 표시는 분석기(`commands`)가 한다. 파일만 옮기는 `scp`·`rsync`·`sftp`·`git`은 셸에 들어가지
않으므로 hop이 아니다.
"""

from __future__ import annotations

import re
from collections.abc import Container
from dataclasses import dataclass, replace

from ssd_studio.models import ShellFamily
from ssd_studio.safety.lexer import UNKNOWN, Word, literal
from ssd_studio.safety.risk import Hop

POSIX_SHELLS = frozenset(("sh", "bash", "zsh", "dash", "ksh", "ash", "mksh"))
_SHELLS = POSIX_SHELLS | {"fish", "cmd", "powershell", "pwsh"}
_RUNS_STRING = re.compile(r"-[a-z]*c[a-z]*|/c|/r|-command|-file|-encodedcommand|-enc|-e")
_PATH_SEP = re.compile(r"[\\/]")
_EXECUTABLE_SUFFIX = re.compile(r"\.(exe|com|cmd|bat|ps1)$")

_SSH_VALUES = "bBcDEeFIiJLlmOopPQRSWw"
_SSH_TAKES = frozenset("-" + letter for letter in _SSH_VALUES)
# `-o 키=값`·`-o "키 값"`(ssh_config 꼴, 키는 대소문자를 가리지 않는다).
_SSH_SETTING = re.compile(r"\s*([A-Za-z]+)(?:\s*=\s*|\s+)(.*)", re.DOTALL)
# 이 기계에서 실행하는 ssh 설정 명령.
_SSH_LOCAL = frozenset(("proxycommand", "localcommand", "knownhostscommand"))
_WSL_VALUES = frozenset(("-d", "--distribution", "-u", "--user", "--cd", "--shell-type"))
# 배포판에 들어가지 않는 wsl 관리 옵션.
_WSL_MANAGE = frozenset(
    (
        *("-l", "--list", "--shutdown", "-t", "--terminate", "--status", "--update"),
        *("--install", "-s", "--set-default", "--set-version", "--set-default-version"),
        *("--export", "--import", "--import-in-place", "--unregister", "--mount", "--unmount"),
        *("-v", "--version", "--help", "--manage", "--debug-shell"),
    )
)
# docker·podman·compose의 exec/run에서 값을 받지 않는 옵션. 값을 받는 옵션이 훨씬 많아서 이 밖의
# 옵션은 다음 인수를 값으로 본다(`--cpuset-cpus 0-3`, `-c 512`). 짧은 옵션 묶음(`-it`)은 글자가
# 모두 이 안에 있을 때만 값이 없다.
_DOCKER_FLAGS = frozenset(
    (
        *("--rm", "--privileged", "--init", "--read-only", "--detach", "--interactive", "--tty"),
        *("--publish-all", "--quiet", "--oom-kill-disable", "--no-healthcheck", "--no-deps"),
        *("--service-ports", "--use-aliases", "--build", "--quiet-pull", "--remove-orphans"),
        *("--disable-content-trust", "--sig-proxy", "--help"),
    )
)
_DOCKER_SHORT_FLAGS = frozenset("ditPqT")
_KUBECTL_VALUES = frozenset(
    ("-c", "--container", "-n", "--namespace", "-f", "--filename", "--context", "--kubeconfig")
)
_LXC_VALUES = frozenset(("--env", "--cwd", "--user", "--group", "--mode"))
_PSEXEC_VALUES = frozenset(("-u", "-p", "-w", "-n", "-a", "-r"))
_PS_REMOTE = ("-computername", "-cn", "-session", "-hostname", "-connectionuri")
_PS_CONTAINER = ("-vmname", "-vmid", "-containerid")
_WINDOWS_HOST = re.compile(r"\\\\[^\\.?]")  # `\\host`(장치 이름 공간 `\\.\`·`\\?\`는 빼고)


@dataclass(frozen=True)
class Entry:
    """경계 하나와 안쪽 명령. `hop`이 None이면 들어가지 않는 관리 명령(`wsl --list`)이다."""

    hop: Hop | None
    argv: list[Word] | None = None
    """인수 그대로 실행하는 안쪽 명령."""
    text: str | None = None
    """이어 붙여 다시 읽는 안쪽 명령(ssh처럼 원격 셸이 다시 읽는다)."""
    shell: ShellFamily = "posix"
    stdin: bool = False
    """안쪽 명령을 표준 입력으로 받는다."""
    elsewhere: bool = True
    """안쪽 op의 장치 이름이 이 기계의 것이 아니다(wsl만 False)."""
    following: bool = False
    """같은 입력의 뒤 명령이 안쪽이다(PowerShell `Invoke-Command … { 블록 }`)."""
    local: str | None = None
    """경계 밖, 이 기계에서 실행하는 명령(ssh `ProxyCommand`·`LocalCommand`)."""
    undecidable: str | None = None
    """안쪽 명령을 읽을 수 없는 사유(값을 모르는 ssh `RemoteCommand`)."""


def tool_name(word: Word) -> str:
    """경로·실행 파일 확장자를 뗀 소문자 이름."""
    name = _PATH_SEP.split(word.text.lower())[-1].replace(UNKNOWN, "")
    return _EXECUTABLE_SUFFIX.sub("", name)


def read_bundle(text: str, takes: Container[str]) -> tuple[list[str], str | None]:
    """짧은 옵션 묶음(`-vfpasswd`, `-Euroot`)을 왼쪽부터 읽는다: ([옵션], 값).

    값을 받는 옵션이 나오면 남은 글자가 그 값이고 거기서 끝난다. 남은 글자가 없으면 값은 ""(다음
    인수가 값), 값을 받는 옵션이 없으면 None이다.
    """
    options: list[str] = []
    for index in range(1, len(text)):
        option = "-" + text[index]
        options.append(option)
        if option in takes:
            return options, text[index + 1 :]
    return options, None


def skip_options(texts: list[str], short_values: str, long_values: frozenset[str]) -> int:
    """옵션을 건너뛴 첫 위치 인수의 위치. `--`에서 옵션이 끝난다."""
    takes = frozenset("-" + letter for letter in short_values)
    position = 0
    while position < len(texts) and texts[position].startswith("-"):
        text = texts[position]
        position += 1
        if text == "--":
            break
        if text.startswith("--"):
            position += text in long_values
        elif read_bundle(text, takes)[1] == "":
            position += 1
    return position


def _skip(texts: list[str], values: frozenset[str]) -> int:
    position = 0
    while position < len(texts) and texts[position].startswith("-"):
        if texts[position] == "--":
            return position + 1
        position += 2 if texts[position] in values else 1
    return position


def _subcommand(texts: list[str], names: frozenset[str]) -> int | None:
    """전역 옵션(`kubectl -n ns`, `docker -H host`, `lxc --project p`) 뒤 하위 명령의 위치.

    전역 옵션이 값을 받는지 모르므로 `=` 없는 옵션 뒤의 위치 인수 하나는 값으로 본다. 첫 하위
    명령이 `names`에 없으면 None.
    """
    value_allowed = False
    for position, text in enumerate(texts):
        if text.lower() in names:
            return position
        if text.startswith("-") and text != "--":
            value_allowed = "=" not in text
        elif value_allowed:
            value_allowed = False
        else:
            return None
    return None


def bare_shell(words: list[Word]) -> bool:
    """명령이 없거나 셸 하나뿐이다(문자열·스크립트를 넘기지 않음)."""
    if not words:
        return True
    if tool_name(words[0]) not in _SHELLS:
        return False
    return all(
        w.text.startswith(("-", "/")) and not _RUNS_STRING.fullmatch(w.text.lower())
        for w in words[1:]
    )


def _interactive_flag(texts: list[str]) -> bool:
    return any(t == "--interactive" or (re.fullmatch(r"-[a-zA-Z]+", t) and "i" in t) for t in texts)


def _remote_shell(tool: str, rest: list[Word], position: int, has_stdin: bool) -> Entry:
    """ssh·rsh: 원격 셸이 인수를 이어 붙여 다시 읽는다. 명령이 없거나 셸 하나면 표준 입력."""
    inner = rest[position:]
    shell_only = len(inner) == 1 and tool_name(inner[0]) in POSIX_SHELLS
    interactive = bare_shell(inner) and not has_stdin
    hop = Hop("remote", tool, interactive)
    if inner and not shell_only:
        return Entry(hop, text=" ".join(w.text for w in inner))
    return Entry(hop, stdin=True)


def _docker(name: str, rest: list[Word], texts: list[str]) -> Entry | None:
    low = [t.lower() for t in texts]
    if name == "docker-compose":
        name = "docker compose"
    names = frozenset(("exec", "run", "container", "compose"))
    offset = -1
    while True:  # `docker -H host container exec`, `docker compose -f a.yml exec`
        found = _subcommand(low[offset + 1 :], names)
        if found is None:
            return None
        offset += 1 + found
        if low[offset] in ("exec", "run"):
            break
        if low[offset] == "compose":
            name = f"{name} compose"
        names = frozenset(("exec", "run"))
    sub = low[offset]
    compose = name.endswith("compose")
    position = offset + 1
    while position < len(texts) and texts[position].startswith("-"):
        text = texts[position]
        position += 1
        if text == "--":  # 옵션 끝: 다음이 컨테이너·이미지
            break
        flag = "=" in text or (
            text in _DOCKER_FLAGS if text.startswith("--") else set(text[1:]) <= _DOCKER_SHORT_FLAGS
        )
        position += 0 if flag else 1
    options = texts[offset + 1 : position]
    inner = rest[position + 1 :]  # 컨테이너·이미지·서비스 이름 뒤
    # compose exec는 기본으로 터미널을 붙인다(`-T`로 끈다).
    attached = (compose and "-T" not in options) or _interactive_flag(options)
    hop = Hop("container", f"{name} {sub}", attached and bare_shell(inner))
    return Entry(hop, argv=inner)


def _kubectl(rest: list[Word], texts: list[str]) -> Entry | None:
    found = _subcommand(texts, frozenset(("exec",)))
    if found is None:
        return None
    rest, texts = rest[found:], texts[found:]
    if "--" in texts:
        inner = rest[texts.index("--") + 1 :]
        options = texts[1 : texts.index("--")]
    else:  # 옛 꼴 `kubectl exec -it pod bash`
        position = 1 + _skip(texts[1:], _KUBECTL_VALUES)
        inner, options = rest[position + 1 :], texts[1:position]
    interactive = _interactive_flag(options) and bare_shell(inner)
    return Entry(Hop("container", "kubectl exec", interactive), argv=inner)


def _lxc(name: str, rest: list[Word], texts: list[str]) -> Entry | None:
    found = _subcommand(texts, frozenset(("exec", "shell")))
    if found is None:
        return None
    if texts[found].lower() == "shell":
        return Entry(Hop("container", f"{name} shell", True))
    # `lxc exec c -- 명령`, `lxc exec -- c 명령`, `lxc exec c 명령`: 옵션 뒤 첫 인수가 인스턴스다.
    position = found + 1
    position += _skip(texts[position:], _LXC_VALUES)
    inner = rest[position + 1 :]
    if inner[:1] and inner[0].text == "--":
        inner = inner[1:]
    return Entry(Hop("container", f"{name} exec", bare_shell(inner)), argv=inner)


def _wsl(rest: list[Word], texts: list[str], has_stdin: bool) -> Entry:
    position = 0
    while position < len(texts) and texts[position].startswith(("-", "~")):
        if texts[position].lower() in _WSL_MANAGE:
            return Entry(None)
        if texts[position] in ("-e", "--exec", "--"):
            position += 1
            break
        position += 2 if texts[position] in _WSL_VALUES else 1
    inner = rest[position:]
    hop = Hop("container", "wsl", bare_shell(inner) and not has_stdin)
    # wsl은 인수를 그대로 넘긴다(ssh처럼 이어 붙여 다시 읽지 않는다). 같은 기계의 장치다.
    return Entry(hop, argv=inner or None, stdin=not inner, elsewhere=False)


def _windows_remote(name: str, rest: list[Word], texts: list[str]) -> Entry | None:
    low = [t.lower() for t in texts]
    if name in ("enter-pssession", "etsn"):
        return Entry(Hop("remote", "Enter-PSSession", True))
    if name in ("invoke-command", "icm"):
        keys = [t.partition(":")[0] for t in low if t.startswith("-")]
        if any(k.startswith(_PS_REMOTE) for k in keys):
            return Entry(Hop("remote", "Invoke-Command", False), following=True)
        if any(k.startswith(_PS_CONTAINER) for k in keys):
            return Entry(Hop("container", "Invoke-Command", False), following=True)
        return None
    if name == "winrs":
        position = 0
        while position < len(texts) and texts[position].startswith(("-", "/")):
            position += 1  # `-r:host`, `-u:user`
        inner = rest[position:]
        hop = Hop("remote", "winrs", bare_shell(inner))
        return Entry(hop, text=" ".join(w.text for w in inner) or None, shell="cmd")
    if name in ("psexec", "psexec64"):
        hosts = [k for k, w in enumerate(rest) if _WINDOWS_HOST.match(w.text)]
        if not hosts:
            return None  # 이 기계에서 실행
        position = hosts[0] + 1
        position += _skip(texts[position:], _PSEXEC_VALUES)
        inner = rest[position:]
        hop = Hop("remote", "psexec", bare_shell(inner))
        return Entry(hop, text=" ".join(w.text for w in inner) or None, shell="cmd")
    return None


def _ssh_options(texts: list[str]) -> tuple[int, list[str]]:
    """ssh 옵션을 건너뛴다: (호스트 위치, [`-o` 값])."""
    position = 0
    settings: list[str] = []
    while position < len(texts) and texts[position].startswith("-"):
        text = texts[position]
        position += 1
        if text == "--":
            break
        options, value = read_bundle(text, _SSH_TAKES)
        if value == "" and position < len(texts):
            value = texts[position]
            position += 1
        if options[-1:] == ["-o"] and value:
            settings.append(value)
    return position, settings


def _ssh(tool: str, rest: list[Word], has_stdin: bool) -> Entry:
    """ssh·autossh. `-o RemoteCommand=…`는 원격 명령, `ProxyCommand`·`LocalCommand`는 이 기계의
    명령이다. 설정 파일(`-F`, `~/.ssh/config`)의 값은 읽지 않는다."""
    texts = [w.text for w in rest]
    position, settings = _ssh_options(texts)
    remote: list[str] = []
    local: list[str] = []
    for setting in settings:
        match = _SSH_SETTING.fullmatch(setting)
        if match is None:
            continue
        key, value = match[1].lower(), match[2].strip()
        if len(value) >= 2 and value[0] == value[-1] == '"':
            value = value[1:-1]
        if not value or value.lower() == "none":
            continue
        if key == "remotecommand":
            remote.append(value)
        elif key in _SSH_LOCAL:
            local.append(value)
    if not remote:
        found = _remote_shell(tool, rest, position + 1, has_stdin)
        return replace(found, local="\n".join(local) or None)
    inner = rest[position + 1 :]  # 명령줄 명령과 함께 주면 ssh가 거부하지만 둘 다 본다
    command = "\n".join([*remote, *([" ".join(w.text for w in inner)] if inner else [])])
    tokens = [literal(token) for token in command.split()]
    shell_only = len(tokens) == 1 and tool_name(tokens[0]) in POSIX_SHELLS
    hop = Hop("remote", tool, bare_shell(tokens) and not has_stdin)
    reason = f"{tool} RemoteCommand 값을 알 수 없음" if UNKNOWN in command else None
    return Entry(
        hop,
        text=None if shell_only else command,
        stdin=shell_only,
        local="\n".join(local) or None,
        undecidable=reason,
    )


def _gcloud_ssh(texts: list[str]) -> list[str] | None:
    """`gcloud [beta|alpha] compute ssh`의 하위 명령 뒤 인수. 아니면 None."""
    found = _subcommand(texts, frozenset(("compute", "beta", "alpha")))
    if found is not None and texts[found].lower() != "compute":
        track = _subcommand(texts[found + 1 :], frozenset(("compute",)))
        found = None if track is None else found + 1 + track
    if found is None:
        return None
    ssh = _subcommand(texts[found + 1 :], frozenset(("ssh",)))
    return None if ssh is None else texts[found + ssh + 2 :]


def entry(name: str, rest: list[Word], has_stdin: bool) -> Entry | None:
    """다른 호스트·컨테이너로 들어가는 명령이면 그 경계와 안쪽 명령. 아니면 None."""
    texts = [w.text for w in rest]
    if name == "ssh":
        return _ssh("ssh", rest, has_stdin)
    if name == "autossh":  # `-M 포트` 등 자기 옵션 뒤는 ssh 인수다
        ssh = [w for k, w in enumerate(rest) if w.text != "-M" and (k == 0 or texts[k - 1] != "-M")]
        return _ssh("autossh", ssh, has_stdin)
    if name == "gcloud" and (args := _gcloud_ssh(texts)) is not None:
        texts = args
        command = [t.partition("=")[2] for t in texts if t.startswith("--command=")]
        for position, text in enumerate(texts[:-1]):
            if text == "--command":
                command.append(texts[position + 1])
        if "--" in texts:
            command.append(" ".join(texts[texts.index("--") + 1 :]))
        hop = Hop("remote", "gcloud compute ssh", not command and not has_stdin)
        return Entry(hop, text=" ".join(command) or None, stdin=not command)
    if name == "rsh":
        return _remote_shell("rsh", rest, skip_options(texts, "l", frozenset()) + 1, has_stdin)
    if name in ("telnet", "rlogin"):
        return Entry(Hop("remote", name, True))
    if name == "mosh":
        inner = rest[texts.index("--") + 1 :] if "--" in texts else []
        hop = Hop("remote", "mosh", not inner)
        return Entry(hop, text=" ".join(w.text for w in inner) or None)
    if name in ("docker", "podman", "docker-compose"):
        return _docker(name, rest, texts)
    if name == "kubectl":
        return _kubectl(rest, texts)
    if name in ("lxc", "incus"):
        return _lxc(name, rest, texts)
    if name == "wsl":
        return _wsl(rest, texts, has_stdin)
    if name == "virsh" and _subcommand(texts, frozenset(("console",))) is not None:
        return Entry(Hop("container", "virsh console", True))
    if name == "vagrant" and (found := _subcommand(texts, frozenset(("ssh",)))) is not None:
        texts = texts[found:]
        for position, text in enumerate(texts[:-1]):
            if text in ("-c", "--command"):
                return Entry(Hop("container", "vagrant ssh", False), text=texts[position + 1])
        return Entry(Hop("container", "vagrant ssh", True))
    return _windows_remote(name, rest, texts)
