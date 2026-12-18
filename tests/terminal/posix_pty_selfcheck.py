"""POSIX PTY 백엔드 자체 점검 스크립트. pytest가 수집하지 않으며 단독으로 실행한다.

    python3 posix_pty_selfcheck.py <pty_posix.py 경로>

표준 라이브러리만 쓴다. Windows 개발 머신에서는 test_pty_posix.py가 WSL 안의 python3로
이 스크립트를 돌려 POSIX 백엔드를 실제 Linux 커널에서 확인한다.
"""

from __future__ import annotations

import importlib.util
import os
import re
import signal
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Spec:
    """`LaunchSpec`과 같은 모양. 대상 환경에 pydantic이 없어도 되게 따로 둔다."""

    argv: list[str]
    shell_family: str = "posix"
    cwd: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    unset_env: tuple[str, ...] = ()


class Reader(threading.Thread):
    def __init__(self, proc: Any) -> None:
        super().__init__(daemon=True)
        self._proc = proc
        self._cond = threading.Condition()
        self._data = b""
        self.eof = False
        self.start()

    def run(self) -> None:
        while True:
            chunk = self._proc.read()
            with self._cond:
                if chunk:
                    self._data += chunk
                else:
                    self.eof = True
                self._cond.notify_all()
            if not chunk:
                return

    def text(self) -> str:
        with self._cond:
            return self._data.decode("utf-8", "replace")

    def reset(self) -> None:
        """지금까지의 출력을 버린다(같은 패턴을 다시 기다릴 때)."""
        with self._cond:
            self._data = b""

    def expect(self, pattern: str, timeout: float = 15.0) -> re.Match[str]:
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                found = re.search(pattern, self._data.decode("utf-8", "replace"))
                if found:
                    return found
                remaining = deadline - time.monotonic()
                if remaining <= 0 or self.eof:
                    raise AssertionError(f"{pattern!r} 없음 (eof={self.eof}): {self._data!r}")
                self._cond.wait(remaining)

    def expect_eof(self, timeout: float = 10.0) -> None:
        deadline = time.monotonic() + timeout
        with self._cond:
            while not self.eof:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AssertionError(f"EOF가 오지 않았다: {self._data!r}")
                self._cond.wait(remaining)


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    # 좀비는 아직 pid가 남아 있다. 끝난 것으로 본다.
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii", errors="replace") as stat:
            return stat.read().rpartition(")")[2].split()[0] != "Z"
    except OSError:
        return True


def wait_dead(pid: int, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while alive(pid):
        if time.monotonic() >= deadline:
            raise AssertionError(f"프로세스 {pid}가 남아 있다")
        time.sleep(0.05)


def main(module_path: str) -> None:
    spec = importlib.util.spec_from_file_location("pty_posix_under_test", module_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    backend = module.PosixPtyBackend()
    bash = ["/bin/bash", "--norc", "--noprofile", "-i"]
    # 서버가 SIGINT를 무시한 채 시작된 상황을 만든다. 자식은 그래도 Ctrl-C를 받아야 한다(3번).
    signal.signal(signal.SIGINT, signal.SIG_IGN)

    # 1. 대화형 셸: 크기, TERM, 환경 변수 덧씌우기와 빼기, 한글 왕복
    os.environ.update(
        SDS_SECRET="leaked",
        SDS_EXPLICIT="inherited",
        SDS_KEPT="kept",
        WSLENV="SDS_SECRET/u:SDS_KEPT",
    )
    spec = Spec(
        bash,
        env={"SDS_VALUE": "값_42", "PS1": "ready> ", "SDS_EXPLICIT": "explicit"},
        unset_env=("SDS_SECRET", "SDS_EXPLICIT", "SDS_NOT_SET"),
    )
    proc = backend.spawn(spec, 100, 30)
    reader = Reader(proc)
    reader.expect(r"ready> ")
    assert "no job control" not in reader.text(), reader.text()  # 제어 터미널을 얻었다
    proc.write(b'echo "size=$(stty size) term=$TERM value=$SDS_VALUE"\r')
    reader.expect(r"size=30 100 term=xterm-256color value=값_42")
    # unset_env의 변수는 상속되지 않고 WSLENV 목록에서도 빠진다. env에 명시한 값은 남는다.
    proc.write(b'echo "s=[$SDS_SECRET] e=[$SDS_EXPLICIT] k=[$SDS_KEPT] w=[$WSLENV]"\r')
    reader.expect(r"s=\[\] e=\[explicit\] k=\[kept\] w=\[SDS_KEPT\]")
    proc.write("echo 한글''입출력\r".encode())
    reader.expect(r"한글입출력")

    # 2. 크기 변경
    proc.resize(90, 20)
    proc.write(b'echo "resized=$(stty size)"\r')
    reader.expect(r"resized=20 90")

    # 3. Ctrl-C가 포그라운드 프로세스에 SIGINT로 전달된다. job control이 없는 sh -c 안에서도
    #    (무시 상태를 물려받지 않고) 끝나야 한다.
    for command in (b"sleep 100\r", b"sh -c 'sleep 100; true'\r"):
        proc.write(command)
        time.sleep(0.5)
        proc.write(b"\x03")
        time.sleep(0.3)  # 인터럽트 직후의 입력은 tty가 버린다
        proc.write(b'echo "interrupted=$?"\r')
        reader.expect(r"interrupted=130")
        reader.reset()

    # 4. close는 백그라운드 job을 포함한 프로세스 트리를 끝내고 read를 풀어 준다
    proc.write(b'sleep 300 & echo "bg=$!"\r')
    background = int(reader.expect(r"bg=(\d+)").group(1))
    proc.write(b"sh -c 'echo fg=$$; exec sleep 300'\r")
    foreground = int(reader.expect(r"fg=(\d+)").group(1))
    shell_pid = proc.pid
    assert alive(background) and alive(foreground)
    proc.close()
    reader.expect_eof()
    for pid in (shell_pid, background, foreground):
        wait_dead(pid)
    assert proc.wait(1.0) is not None
    proc.close()  # 재호출 가능
    assert proc.read() == b""

    # 5. exit code와 마지막 출력
    proc = backend.spawn(Spec(["/bin/bash", "-c", "printf done; exit 7"]), 80, 24)
    reader = Reader(proc)
    reader.expect_eof()
    assert reader.text() == "done", reader.text()
    assert proc.wait(5.0) == 7
    proc.close()

    # 6. 시그널로 끝나면 128+n
    proc = backend.spawn(Spec(["/bin/bash", "-c", "kill -9 $$"]), 80, 24)
    Reader(proc).expect_eof()
    assert proc.wait(5.0) == 137
    proc.close()

    # 7. 셸이 끝났는데 슬레이브를 쥔 프로세스가 남은 경우에도 EOF가 온다.
    #    (보통은 커널이 SIGHUP으로 정리한다. SIGHUP을 무시하는 프로세스로 남는 경우를 만든다.)
    script = "trap '' HUP; sleep 300 & echo straggler=$!; exit 3"
    proc = backend.spawn(Spec(["/bin/bash", "-c", script]), 80, 24)
    reader = Reader(proc)
    straggler = int(reader.expect(r"straggler=(\d+)").group(1))
    reader.expect_eof()
    assert proc.wait(5.0) == 3
    assert alive(straggler)
    proc.close()
    wait_dead(straggler)

    # 8. 실행할 수 없는 명령
    try:
        backend.spawn(Spec(["/nonexistent/sds-shell"]), 80, 24)
    except OSError:
        pass
    else:
        raise AssertionError("없는 실행 파일인데 OSError가 나지 않았다")

    # 9. tty를 raw 모드로 두고 입력을 읽지 않는 프로그램에 큰 입력을 쓰면 쓰기가 막힌다(실제
    #    터미널과 같은 동작). close는 그 쓰기를 풀어 주고 끝나야 한다.
    proc = backend.spawn(
        Spec(["/bin/sh", "-c", "stty raw -echo; echo armed; exec sleep 300"]), 80, 24
    )
    Reader(proc).expect(r"armed")
    outcome: list[str] = []

    def write_a_lot() -> None:
        try:
            proc.write(b"x" * 4_000_000)
            outcome.append("written")
        except OSError:
            outcome.append("error")

    writer = threading.Thread(target=write_a_lot, daemon=True)
    writer.start()
    writer.join(1.5)
    assert writer.is_alive(), f"쓰기가 막히지 않았다: {outcome}"
    closer = threading.Thread(target=proc.close, daemon=True)
    closer.start()
    closer.join(10)
    assert not closer.is_alive(), "close가 막힌 쓰기를 기다리며 끝나지 않는다"
    writer.join(5)
    assert not writer.is_alive() and outcome == ["error"], outcome

    print("POSIX_PTY_OK")


if __name__ == "__main__":
    main(sys.argv[1])
