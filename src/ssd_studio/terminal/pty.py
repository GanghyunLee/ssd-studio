"""PTY 백엔드 프로토콜.

세션 계층은 이 프로토콜만 안다. Windows(ConPTY)와 POSIX(pty) 구현이 있고,
향후 QEMU Guest(Serial/SSH) 콘솔도 같은 프로토콜의 구현으로 추가한다.
"""

from __future__ import annotations

import sys
from typing import Protocol

from ssd_studio.models import LaunchSpec


class PtyProcess(Protocol):
    """PTY에 연결된 프로세스 하나. `read`는 전용 스레드에서, 나머지는 다른 스레드에서 호출된다."""

    @property
    def pid(self) -> int | None: ...

    def read(self) -> bytes:
        """출력이 올 때까지 블록한다. 프로세스가 끝났거나 `close`되면 `b""`를 반환한다."""
        ...

    def write(self, data: bytes) -> None:
        """입력을 모두 쓴다. 자식이 읽지 않으면 블록할 수 있다. 실패 시 OSError."""
        ...

    def resize(self, cols: int, rows: int) -> None: ...

    def wait(self, timeout: float | None = None) -> int | None:
        """exit code를 반환한다. 시한 안에 끝나지 않으면 None."""
        ...

    def close(self) -> None:
        """프로세스 트리를 종료하고 자원을 해제한다. 블록 중인 `read`가 풀린다. 재호출 가능."""
        ...


class PtyBackend(Protocol):
    def spawn(self, spec: LaunchSpec, cols: int, rows: int) -> PtyProcess:
        """`spec`을 PTY 안에서 실행한다. 실행할 수 없으면 OSError."""
        ...


def default_backend() -> PtyBackend:
    """호스트 OS에 맞는 백엔드. 다른 OS의 모듈을 import하지 않도록 여기서 고른다."""
    if sys.platform == "win32":
        from ssd_studio.terminal.pty_windows import WindowsPtyBackend

        return WindowsPtyBackend()
    from ssd_studio.terminal.pty_posix import PosixPtyBackend

    return PosixPtyBackend()
