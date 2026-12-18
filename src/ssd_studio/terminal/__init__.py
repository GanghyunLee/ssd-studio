"""터미널 서브시스템: PTY 백엔드, 세션, 입력 중재, 공유 명령 실행.

하위 계층이다. `ssd_studio.services`, FastAPI, `agent_*` 패키지를 import하지 않는다.
"""

from ssd_studio.terminal.pty import PtyBackend, PtyProcess, default_backend
from ssd_studio.terminal.service import TerminalService
from ssd_studio.terminal.session import OutputEvent, StateEvent, Subscription, TerminalEvent

__all__ = [
    "OutputEvent",
    "PtyBackend",
    "PtyProcess",
    "StateEvent",
    "Subscription",
    "TerminalEvent",
    "TerminalService",
    "default_backend",
]
