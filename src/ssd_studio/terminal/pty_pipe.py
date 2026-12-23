"""시리얼 연결에는 호스트의 터미널 드라이버를 거치지 않는다."""

from __future__ import annotations

import subprocess
import sys
import threading
from contextlib import suppress

from ssd_studio.models import LaunchSpec
from ssd_studio.services._proc import TREE_SPAWN_FLAGS, ProcessTree, child_env
from ssd_studio.terminal.pty import WriteGate

_DISCONNECT_GRACE = 0.5
_PREFIX_TIMEOUT = 25.0


class PipeBackend:
    def spawn(self, spec: LaunchSpec, cols: int, rows: int) -> PipeProcess:
        proc = subprocess.Popen(
            spec.argv,
            cwd=spec.cwd,
            env=child_env(spec.env, spec.unset_env),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
            creationflags=TREE_SPAWN_FLAGS,
            start_new_session=sys.platform != "win32",
        )
        try:
            tree = ProcessTree(proc.pid)
        except OSError:
            proc.kill()
            proc.communicate()
            raise
        process = PipeProcess(proc, tree)
        if spec.stdin_prefix:
            try:
                _send_prefix(process, tree, spec.stdin_prefix)
            except OSError:
                process.close()
                raise
        return process


def _send_prefix(process: PipeProcess, tree: ProcessTree, data: bytes) -> None:
    # Windows Python 런처의 자식도 stdin을 보유하므로 연결 트리 전체를 종료한다.
    timed_out = False

    def interrupt() -> None:
        nonlocal timed_out
        timed_out = True
        tree.kill()

    deadline = threading.Timer(_PREFIX_TIMEOUT, interrupt)
    deadline.start()
    try:
        process.write(data)
    except OSError:
        if not timed_out:
            raise
    finally:
        # kill()이 Job 핸들을 사용하는 동안 호출자가 close()하지 않도록 기다린다.
        deadline.cancel()
        deadline.join()
    if timed_out:
        raise TimeoutError("시리얼 콘솔 연결 요청 전송 시간이 초과되었습니다.")


class PipeProcess:
    def __init__(self, proc: subprocess.Popen[bytes], tree: ProcessTree) -> None:
        assert proc.stdin is not None and proc.stdout is not None
        self._proc = proc
        self._tree = tree
        self._stdin = proc.stdin
        self._stdout = proc.stdout
        self._closed = False
        self._close_lock = threading.Lock()
        self._read_lock = threading.Lock()
        self._write_lock = threading.Lock()

    @property
    def pid(self) -> int:
        return self._proc.pid

    def read(self) -> bytes:
        with self._read_lock:
            if self._closed:
                return b""
            try:
                return self._stdout.read(65536)
            except OSError:
                if self._closed:
                    return b""
                raise

    def write(self, data: bytes, gate: WriteGate | None = None) -> int:
        with self._write_lock:
            # Commit one bounded serial input under the gate. A blocked pipe must never
            # hold the session lock needed by takeover and close.
            if gate is not None:
                with gate() as allowed:
                    if not allowed:
                        return 0
            view = memoryview(data)
            while view:
                if self._closed:
                    raise OSError("시리얼 콘솔이 닫혔다")
                written = self._stdin.write(view)
                if not written:
                    raise OSError("시리얼 연결에 입력을 보낼 수 없다")
                view = view[written:]
        return len(data)

    def resize(self, cols: int, rows: int) -> None:
        """시리얼 연결에는 터미널 크기를 전송하는 기능이 없다."""

    def wait(self, timeout: float | None = None) -> int | None:
        try:
            return self._proc.wait(timeout)
        except subprocess.TimeoutExpired:
            return None

    def close(self) -> None:
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
            # 입력 파이프를 먼저 닫아 원격 중계기가 EOF를 감지할 시간을 준다. 쓸 때 막힌
            # 경우에는 기다리지 않고 연결 프로세스를 종료하여 해당 쓰기와 읽기를 풀어 준다.
            if self._write_lock.acquire(blocking=False):
                try:
                    self._stdin.close()
                finally:
                    self._write_lock.release()
                self.wait(_DISCONNECT_GRACE)
            # 시리얼 중계 프로세스의 수명만 이 트리에 속한다. 파이프에서 대기 중인 읽기와
            # 쓰기는 중계 프로세스를 종료한 뒤 풀린다.
            self._tree.close()
            with suppress(ProcessLookupError):
                self._proc.kill()
            self._proc.wait()
            with self._read_lock, self._write_lock:
                self._stdin.close()
                self._stdout.close()
