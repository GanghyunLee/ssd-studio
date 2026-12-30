"""디스크 목록 서비스 `DiskService`와 REST (docs 5.4, 7.4).

조회 명령은 실행하지 않는다(가짜 `ExecService`가 표본 출력을 돌려준다). 실제 조회는
`tests/integration/test_ssh_e2e.py`가 한다.
"""

from __future__ import annotations

import asyncio
import base64
import json
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ssd_studio.errors import ConflictError, NotFoundError, UnavailableError
from ssd_studio.models import Environment, ExecResult, Terminal
from ssd_studio.services import disks as disks_module
from ssd_studio.services.disks import (
    LINUX_COMMAND,
    QUERY_TIMEOUT,
    WINDOWS_SCRIPT,
    WSL_NOTE,
    DiskService,
)
from ssd_studio.services.events import EventBus
from ssd_studio.terminal import service as terminal_service_module

from .conftest import TEST_PORT, Studio
from .test_test_devices import FakeBackend

DATA = Path(__file__).parent / "data" / "disks"
SATA = (DATA / "linux_sata.txt").read_text(encoding="utf-8")
NVME = (DATA / "linux_nvme_root.txt").read_text(encoding="utf-8")
CT_BY_ID = "/dev/disk/by-id/ata-CT1000MX500SSD1_2219E5F1A2B3"
WINDOWS = json.dumps(
    {
        "disks": [
            {"Number": 0, "Model": "CT250P2SSD8", "SerialNumber": "6479_A749", "IsBoot": True},
            {"Number": 1, "Model": "Samsung SSD 870 EVO 1TB", "SerialNumber": "S6PTNM0T123456"},
        ],
        "partitions": [{"DiskNumber": 1, "PartitionNumber": 2, "DriveLetter": "E"}],
        "warnings": [],
    }
)

FAMILIES = {
    "powershell": "powershell",
    "cmd": "cmd",
    "gitbash": "posix",
    "bash": "posix",
    "wsl:Ubuntu": "posix",
    "ssh:lab": "posix",
    "ssh:win": "powershell",
    "ssh:wincmd": "cmd",
}


def ok(stdout: str) -> ExecResult:
    return ExecResult(exit_code=0, stdout=stdout, stderr="", duration_ms=5)


class FakeEnvironments:
    def get(self, environment_id: str) -> Environment:
        if environment_id not in FAMILIES:
            raise NotFoundError(f"실행 환경을 찾을 수 없다: {environment_id}")
        kind = environment_id.split(":")[0]
        location = {"wsl": "wsl", "ssh": "remote"}.get(kind, "local")
        return Environment.model_validate(
            {"id": environment_id, "kind": kind, "label": environment_id, "location": location}
        )

    def shell_family(self, environment_id: str) -> str:
        return FAMILIES[environment_id]

    def ssh_shared_launch(self, environment_id: str, command: str) -> None:
        return None


class FakeExec:
    """조회 명령을 기록하고 `output`을 돌려준다. `gate`가 있으면 열릴 때까지 기다린다."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, float]] = []
        self.output: ExecResult | Exception = ok(SATA)
        self.gate: asyncio.Event | None = None

    async def run(
        self,
        environment_id: str,
        command: str,
        *,
        cwd: str | None = None,
        timeout: float = 120.0,  # noqa: ASYNC109
    ) -> ExecResult:
        self.calls.append((environment_id, command, timeout))
        if self.gate is not None:
            await self.gate.wait()
        if isinstance(self.output, Exception):
            raise self.output
        return self.output


class FakeTerminals:
    """`TerminalService`의 지정 부분. 검사 순서는 실제 서비스와 같다(버전 → check → 끝남)."""

    def __init__(self) -> None:
        self.terminals: dict[str, Terminal] = {}
        self.cleared: list[tuple[str, str]] = []

    def add(self, terminal_id: str, environment_id: str) -> None:
        environment = FakeEnvironments().get(environment_id)
        created = datetime(2026, 1, 1, tzinfo=UTC)
        self.terminals[terminal_id] = Terminal(
            id=terminal_id, title=terminal_id, environment=environment, created_at=created
        )

    def set_test_devices(
        self,
        terminal_id: str,
        devices: list[str],
        *,
        expected_version: int | None = None,
        check: Callable[[Terminal], None] | None = None,
        disk_allowlist_enabled: bool = True,
        require_disk_inventory: bool | None = None,
    ) -> Terminal:
        terminal = self.terminals[terminal_id]
        if expected_version is not None and expected_version != terminal.test_devices_version:
            raise ConflictError("지정이 바뀌었다", code="test_devices_changed")
        if check is not None:
            check(terminal)
        if terminal.status != "running":
            raise ConflictError("끝난 터미널", code="terminal_exited")
        settings = {"disk_allowlist_enabled": disk_allowlist_enabled}
        if require_disk_inventory is not None:
            settings["require_disk_inventory"] = require_disk_inventory
        self.terminals[terminal_id] = terminal.model_copy(update=settings)
        return self._update(terminal_id, devices)

    def _update(self, terminal_id: str, devices: list[str]) -> Terminal:
        terminal = self.terminals[terminal_id]
        version = terminal.test_devices_version + 1
        terminal = terminal.model_copy(
            update={"test_devices": devices, "test_devices_version": version}
        )
        self.terminals[terminal_id] = terminal
        return terminal

    def test_devices(self, terminal_id: str) -> tuple[tuple[str, ...], int]:
        if terminal_id not in self.terminals:
            raise NotFoundError("없는 터미널", code="terminal_not_found")
        terminal = self.terminals[terminal_id]
        return tuple(terminal.test_devices), terminal.test_devices_version

    def clear_test_devices(self, terminal_id: str, reason: str) -> bool:
        if not self.terminals[terminal_id].test_devices:
            return False
        self._update(terminal_id, [])
        self.cleared.append((terminal_id, reason))
        return True


class Bench:
    def __init__(self) -> None:
        self.exec = FakeExec()
        self.terminals = FakeTerminals()
        self.events = EventBus()
        self.published: list[dict[str, Any]] = []
        self.events.publish = self.published.append  # type: ignore[method-assign]
        self.service = DiskService(
            FakeEnvironments(),  # type: ignore[arg-type]
            self.exec,  # type: ignore[arg-type]
            self.terminals,  # type: ignore[arg-type]
            self.events,
        )


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch) -> Bench:
    monkeypatch.setattr(disks_module, "_IS_WINDOWS", False)
    return Bench()


# --- 조회와 캐시 ---


async def test_inventory_is_cached_per_machine(bench: Bench) -> None:
    first = await bench.service.inventory("bash")
    assert (first.environment_id, first.machine, first.platform) == ("bash", "local", "linux")
    assert (first.version, first.error, first.note) == (1, None, None)
    assert first.fetched_at is not None
    assert [d.path for d in first.disks] == ["/dev/sda", "/dev/sdb"]
    assert bench.exec.calls == [("bash", LINUX_COMMAND, QUERY_TIMEOUT)]

    # 같은 machine("local")의 다른 실행 환경은 캐시를 함께 쓴다.
    shared = await bench.service.inventory("gitbash")
    assert (shared.environment_id, shared.machine, shared.version) == ("gitbash", "local", 1)
    assert len(bench.exec.calls) == 1

    refreshed = await bench.service.inventory("bash", refresh=True)
    assert refreshed.version == 2
    assert len(bench.exec.calls) == 2

    wsl = await bench.service.inventory("wsl:Ubuntu")
    assert (wsl.machine, wsl.version, wsl.note) == ("wsl:Ubuntu", 1, WSL_NOTE)
    assert bench.published == [
        {"type": "disks_changed", "machine": "local"},
        {"type": "disks_changed", "machine": "local"},
        {"type": "disks_changed", "machine": "wsl:Ubuntu"},
    ]


async def test_unknown_environment_is_not_found(bench: Bench) -> None:
    with pytest.raises(NotFoundError):
        await bench.service.inventory("nope")
    assert bench.exec.calls == []
    assert bench.service.index_for("nope") is None


async def test_designation_recheck_uses_the_noninteractive_ssh_query(bench: Bench) -> None:
    environment_id = "ssh:lab"
    bench.terminals.add("t1", environment_id)
    inventory = await bench.service.inventory(environment_id)
    bench.service.set_test_devices("t1", ["/dev/sdb"], version=0, disks_version=inventory.version)
    check = await bench.service.recheck_designation(environment_id, "t1", 1, ("/dev/sdb1",))
    assert check.reason is None and check.inventory_version == inventory.version + 1
    assert bench.exec.calls == [(environment_id, LINUX_COMMAND, QUERY_TIMEOUT)] * 2


async def test_designation_recheck_rejects_cached_inventory_during_interactive_ssh_query(
    bench: Bench,
) -> None:
    environment_id = "ssh:lab"
    bench.terminals.add("t1", environment_id)
    inventory = await bench.service.inventory(environment_id)
    bench.service.set_test_devices("t1", ["/dev/sdb"], version=0, disks_version=inventory.version)
    bench.service._interactive.add(environment_id)
    check = await bench.service.recheck_designation(environment_id, "t1", 1, ("/dev/sdb",))
    assert check.reason and "대화형 SSH" in check.reason
    assert check.inventory_version is None
    assert len(bench.exec.calls) == 1


async def test_designation_recheck_detects_a_retargeted_alias(bench: Bench) -> None:
    bench.terminals.add("t1", "bash")
    inventory = await bench.service.inventory("bash")
    bench.service.set_test_devices("t1", ["/dev/sdb"], version=0, disks_version=inventory.version)
    bench.exec.output = ok(SATA.replace(f"{CT_BY_ID}\t/dev/sdb", f"{CT_BY_ID}\t/dev/sda"))
    check = await bench.service.recheck_designation("bash", "t1", 1, ("/dev/sdb1", CT_BY_ID))
    assert check.reason and "장치가 바뀐" in check.reason
    assert check.inventory_version is None and check.cleared
    assert bench.terminals.cleared == [("t1", "device_changed")]


async def test_concurrent_requests_share_one_query(bench: Bench) -> None:
    bench.exec.gate = asyncio.Event()
    tasks = [
        asyncio.create_task(bench.service.inventory(env, refresh=True))
        for env in ("bash", "gitbash", "bash")
    ]
    await asyncio.sleep(0.01)
    assert len(bench.exec.calls) == 1
    bench.exec.gate.set()
    results = await asyncio.gather(*tasks)
    assert [r.version for r in results] == [1, 1, 1]
    assert [r.environment_id for r in results] == ["bash", "gitbash", "bash"]
    assert len(bench.published) == 1


async def test_cancelled_request_still_fills_the_cache(bench: Bench) -> None:
    bench.exec.gate = asyncio.Event()
    task = asyncio.create_task(bench.service.inventory("bash"))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    bench.exec.gate.set()
    for _ in range(20):
        await asyncio.sleep(0)
    cached = await bench.service.inventory("bash")
    assert cached.version == 1
    assert len(bench.exec.calls) == 1


async def test_aclose_cancels_running_queries(bench: Bench) -> None:
    bench.exec.gate = asyncio.Event()
    task = asyncio.create_task(bench.service.inventory("bash"))
    await asyncio.sleep(0.01)
    await bench.service.aclose()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.parametrize(
    ("environment_id", "output", "error"),
    [
        (
            "bash",
            ExecResult(exit_code=None, stdout="", stderr="", duration_ms=30000, timed_out=True),
            "디스크 목록 조회가 30초 안에 끝나지 않았다",
        ),
        (
            "ssh:lab",
            ExecResult(
                exit_code=255,
                stdout="",
                stderr="Warning: x\nroot@10.0.0.5: Permission denied (publickey,password).\n",
                duration_ms=40,
            ),
            "SSH 키 인증에 실패했습니다. SSH 호스트에 설정한 사용자와 키 파일"
            "(또는 ssh-agent에 등록한 키)을 확인한 뒤 다시 조회하세요. "
            "root@10.0.0.5: Permission denied (publickey,password).",
        ),
        (
            "ssh:lab",
            ExecResult(exit_code=255, stdout="", stderr="\n", duration_ms=40),
            "SSH로 접속하지 못했습니다",
        ),
        (
            "ssh:lab",
            ExecResult(
                exit_code=255, stdout="", stderr="Host key verification failed.\n", duration_ms=40
            ),
            "SSH로 접속하지 못했습니다: Host key verification failed.",
        ),
        (
            "bash",
            ExecResult(exit_code=255, stdout="", stderr="", duration_ms=40),
            "디스크 목록 조회 명령이 실패했다(종료 코드 255)",
        ),
        (
            "wsl:Ubuntu",
            ExecResult(exit_code=1, stdout="", stderr="sh: 1: oops\n", duration_ms=40),
            "디스크 목록 조회 명령이 실패했다(종료 코드 1): sh: 1: oops",
        ),
        (
            "bash",
            ok("@@lsblk\nsh: 1: lsblk: not found\n@@failed\n@@end\n"),
            "lsblk가 없거나 JSON 출력을 지원하지 않는다(util-linux 2.27 이상 필요): "
            "sh: 1: lsblk: not found",
        ),
        (
            "bash",
            UnavailableError("bash를 찾을 수 없다"),
            "디스크 목록 조회 명령을 실행하지 못했다: bash를 찾을 수 없다",
        ),
        ("bash", RuntimeError("boom"), "디스크 목록을 조회하지 못했다(RuntimeError)"),
    ],
)
async def test_failures_are_cached_inventories_with_an_error(
    bench: Bench, environment_id: str, output: ExecResult | Exception, error: str
) -> None:
    bench.exec.output = output
    inventory = await bench.service.inventory(environment_id)
    assert inventory.error == error
    assert (inventory.version, inventory.disks, inventory.stacked) == (1, [], [])
    assert bench.published == [{"type": "disks_changed", "machine": inventory.machine}]
    assert bench.service.index_for(environment_id) is None
    # 실패도 캐시에 남는다. 다시 조회는 refresh다.
    assert (await bench.service.inventory(environment_id)).version == 1
    assert len(bench.exec.calls) == 1
    bench.exec.output = ok(SATA)
    assert (await bench.service.inventory(environment_id, refresh=True)).error is None


FAILED = ExecResult(exit_code=1, stdout="", stderr="x", duration_ms=1)


async def test_dashboard_compares_consecutive_successes_per_machine(bench: Bench) -> None:
    inventory = bench.service.inventory
    first = await inventory("bash", compare=True)
    assert first.previous_success is None
    await inventory("ssh:lab")
    second = await inventory("gitbash", refresh=True)
    assert second.previous_success is None
    for _ in range(2):
        cached = await inventory("bash", compare=True)
        assert cached.version == second.version
        assert cached.previous_success == first
    bench.exec.output = FAILED
    for _ in range(2):
        failed = await inventory("bash", refresh=True, compare=True)
        assert failed.error and failed.previous_success is None
        assert failed.last_good and failed.last_good.previous_success is None
    bench.exec.output = ok(NVME)
    recovered = await inventory("gitbash", refresh=True, compare=True)
    assert recovered.previous_success == second
    assert (await inventory("ssh:lab", compare=True)).previous_success is None
    bench.service.forget("ssh:lab", login=True)
    logged_in = await inventory("ssh:lab", compare=True)
    assert logged_in.previous_success and logged_in.previous_success.version == 1
    bench.service.forget("ssh:lab")
    assert (await inventory("ssh:lab", compare=True)).previous_success is None
    assert (await inventory("gitbash", compare=True)) == recovered


async def test_failed_query_keeps_the_last_good_list(bench: Bench) -> None:
    bench.terminals.add("t1", "bash")
    listed = await bench.service.inventory("bash")
    bench.service.set_test_devices("t1", [CT_BY_ID], version=0, disks_version=listed.version)
    assert bench.service.aliases_allowed("t1", 1) == 1
    bench.exec.output = FAILED
    failed = await bench.service.inventory("gitbash", refresh=True)
    assert (failed.version, failed.disks) == (2, [])
    assert failed.error == "디스크 목록 조회 명령이 실패했다(종료 코드 1): x"
    good = failed.last_good
    assert good is not None
    assert (good.version, good.environment_id, good.error, good.last_good) == (
        1,
        "gitbash",
        None,
        None,
    )
    assert [d.path for d in good.disks] == ["/dev/sda", "/dev/sdb"]
    # 더 묻는 쪽 판정(시스템 디스크, multipath 교정)에는 마지막 성공 목록의 색인을 쓴다.
    index = bench.service.index_for("bash")
    assert index is not None and index.system_reason("/dev/sda1") is not None
    # 별칭 대응은 쓰지 않는다. 지정은 지우지 않는다(장치 확인은 성공한 조회에서만).
    assert bench.service.aliases_allowed("t1", 1) is None
    assert bench.terminals.cleared == []
    # 또 실패해도 같은 마지막 성공 목록이다. JSON은 한 단계만 싼다.
    again = (await bench.service.inventory("bash", refresh=True)).model_dump(mode="json")
    assert (again["version"], again["last_good"]["version"]) == (3, 1)
    assert again["last_good"]["last_good"] is None
    # 성공하면 last_good이 없다.
    bench.exec.output = ok(SATA)
    fresh = await bench.service.inventory("bash", refresh=True)
    assert (fresh.version, fresh.last_good) == (4, None)
    assert bench.service.aliases_allowed("t1", 1) == 4


async def test_failure_without_an_earlier_success_has_no_last_good(bench: Bench) -> None:
    bench.exec.output = FAILED
    for refresh in (False, True):
        failed = await bench.service.inventory("bash", refresh=refresh)
        assert failed.error is not None and failed.last_good is None
        assert bench.service.index_for("bash") is None


async def test_forget_drops_the_list_and_the_last_good_list(bench: Bench) -> None:
    bench.terminals.add("s1", "ssh:lab")
    listed = await bench.service.inventory("ssh:lab")
    bench.service.set_test_devices("s1", ["/dev/sdb"], version=0, disks_version=listed.version)
    bench.exec.output = FAILED
    assert (await bench.service.inventory("ssh:lab", refresh=True)).last_good is not None
    assert bench.service.index_for("ssh:lab") is not None
    bench.published.clear()
    bench.service.forget("ssh:lab")
    assert bench.published == [{"type": "disks_changed", "machine": "ssh:lab"}]
    assert bench.service.index_for("ssh:lab") is None
    assert bench.service.aliases_allowed("s1", 1) is None
    # 다음 요청은 다시 조회한다(버전은 이어서 오른다). 실패해도 예전 목록을 남기지 않는다.
    failed = await bench.service.inventory("ssh:lab")
    assert (failed.version, failed.last_good) == (4, None)
    assert len(bench.exec.calls) == 3
    # 지정과 식별 기록은 남는다. 다음 성공한 조회가 장치를 확인한다.
    assert bench.terminals.test_devices("s1") == (("/dev/sdb",), 1)
    bench.exec.output = ok(NVME)
    await bench.service.inventory("ssh:lab", refresh=True)
    assert bench.terminals.cleared == [("s1", "device_changed")]


async def test_forget_during_a_query_discards_its_result(bench: Bench) -> None:
    await bench.service.inventory("ssh:lab")
    bench.exec.gate = asyncio.Event()
    task = asyncio.create_task(bench.service.inventory("ssh:lab", refresh=True))
    await asyncio.sleep(0.01)
    bench.service.forget("ssh:lab")  # v2
    bench.exec.gate.set()
    inventory = await task
    assert inventory.error == "조회하는 동안 SSH 호스트 설정이 바뀌었다. 다시 조회하라"
    assert (inventory.version, inventory.disks, inventory.last_good) == (3, [], None)
    assert bench.service.index_for("ssh:lab") is None
    bench.exec.gate = None
    assert (await bench.service.inventory("ssh:lab", refresh=True)).error is None


def _decoded(command: str) -> str:
    assert command.startswith("powershell -NoProfile -NonInteractive -EncodedCommand ")
    return base64.b64decode(command.split()[-1]).decode("utf-16-le")


@pytest.mark.parametrize(
    ("windows", "environment_id", "target", "platform"),
    [
        (True, "powershell", "powershell", "windows"),
        (True, "cmd", "powershell", "windows"),
        (True, "gitbash", "powershell", "windows"),
        (False, "bash", "bash", "linux"),
        (True, "wsl:Ubuntu", "wsl:Ubuntu", "linux"),
        (True, "ssh:lab", "ssh:lab", "linux"),
        (False, "ssh:win", "ssh:win", "windows"),
        (True, "ssh:wincmd", "ssh:wincmd", "windows"),
    ],
)
async def test_query_routes(
    bench: Bench,
    monkeypatch: pytest.MonkeyPatch,
    windows: bool,
    environment_id: str,
    target: str,
    platform: str,
) -> None:
    monkeypatch.setattr(disks_module, "_IS_WINDOWS", windows)
    bench.exec.output = ok(WINDOWS if platform == "windows" else SATA)
    inventory = await bench.service.inventory(environment_id)
    assert inventory.platform == platform
    assert inventory.error is None and inventory.disks
    ((called, command, timeout),) = bench.exec.calls
    assert (called, timeout) == (target, QUERY_TIMEOUT)
    if environment_id.startswith("ssh:") and platform == "windows":
        assert _decoded(command) == WINDOWS_SCRIPT
    else:
        assert command == (WINDOWS_SCRIPT if platform == "windows" else LINUX_COMMAND)


async def test_gitbash_index_knows_gitbash_names(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(disks_module, "_IS_WINDOWS", True)
    bench.exec.output = ok(WINDOWS)
    assert bench.service.index_for("powershell") is None  # 조회 전: 조회하지 않는다
    assert bench.exec.calls == []
    await bench.service.inventory("powershell")
    plain, gitbash = bench.service.index_for("powershell"), bench.service.index_for("gitbash")
    assert plain is not None and gitbash is not None
    assert gitbash.key("/dev/sdb2") == "disk:1:p2"
    assert plain.key("/dev/sdb2") is None
    assert plain.key("E:") == "disk:1:p2"


# --- 지정의 장치 식별 (docs 7.4) ---


async def test_designation_from_the_list_allows_aliases_at_once(bench: Bench) -> None:
    bench.terminals.add("t1", "bash")
    listed = await bench.service.inventory("bash")
    terminal = bench.service.set_test_devices(
        "t1", [CT_BY_ID], version=0, disks_version=listed.version
    )
    assert terminal.test_devices == [CT_BY_ID]
    assert bench.service.aliases_allowed("t1", terminal.test_devices_version)
    assert not bench.service.aliases_allowed("t1", terminal.test_devices_version + 1)
    assert not bench.service.aliases_allowed("other", 1)


async def test_host_and_ssh_guest_cannot_designate_the_same_disk(bench: Bench) -> None:
    service = bench.service
    bench.terminals.add("host", "bash")
    bench.terminals.add("guest", "ssh:win")
    await service.inventory("bash")
    bench.exec.output = ok(
        WINDOWS.replace('"Number": 1', '"Number": 1, "UniqueId": "500A0751E5F1A2B3"')
    )
    await service.inventory("ssh:win")
    service.set_test_devices("host", [CT_BY_ID], version=0, disks_version=1)
    for name in ("disk:1", " E: "):
        with pytest.raises(ConflictError) as conflict:
            service.set_test_devices("guest", [name], version=0)
        assert conflict.value.code == "disk_in_use"
        assert bench.terminals.test_devices("guest") == ((), 0)
    service.set_test_devices("host", [], version=1)
    service.set_test_devices("guest", ["E:"], version=0, disks_version=1)
    with pytest.raises(ConflictError, match="ssh:win"):
        service.set_test_devices("host", ["/dev/sdb1"], version=2, disks_version=1)
    with pytest.raises(ConflictError, match="ssh:win"):
        service.set_test_devices("host", ["/dev/sdb99"], version=2)
    bench.terminals.clear_test_devices("guest", "exited")
    service.set_test_devices("host", ["/dev/sdb1"], version=2)


async def test_guest_designation_identified_later_conflicts_with_host_controller(
    bench: Bench,
) -> None:
    service = bench.service
    bench.terminals.add("host", "bash")
    bench.terminals.add("guest", "ssh:lab")
    bench.exec.output = ok(NVME)
    await service.inventory("bash")
    service.set_test_devices("host", ["/dev/nvme1"], version=0, disks_version=1)
    service.set_test_devices("guest", ["/dev/nvme1n1"], version=0)
    await service.inventory("ssh:lab")
    assert bench.terminals.cleared == [("guest", "disk_in_use")]
    assert bench.terminals.test_devices("host") == (("/dev/nvme1",), 1)


async def test_vm_attachment_excludes_host_and_releases_on_confirmed_stop(bench: Bench) -> None:
    service = bench.service
    bench.terminals.add("host", "bash")
    await service.inventory("bash")
    service.set_test_devices("host", [CT_BY_ID], version=0)
    assert service.host_designated("bash", frozenset({"/dev/sdb"}))
    assert not service.host_designated("bash", frozenset({"/dev/sda"}))
    service.set_vm_paths("bash", frozenset({"/dev/sdb"}))
    assert bench.terminals.cleared == [("host", "disk_in_use")]
    with pytest.raises(ConflictError) as conflict:
        service.set_test_devices("host", ["/dev/sdb1"], version=2)
    assert conflict.value.code == "disk_in_use"
    service.set_test_devices("host", ["/dev/sda"], version=2)
    service.set_vm_paths("bash", None)
    service.set_test_devices("host", [], version=3)
    with pytest.raises(ConflictError, match="VM"):
        service.set_test_devices("host", ["/dev/sda"], version=4)
    service.set_vm_paths("bash", frozenset())
    service.set_test_devices("host", [CT_BY_ID], version=4)


async def test_no_controller_metadata_still_checks_namespace_ownership(bench: Bench) -> None:
    service = bench.service
    bench.terminals.add("host", "bash")
    bench.terminals.add("guest", "ssh:lab")
    bench.exec.output = ok(NVME.split("@@nvme")[0] + "@@end\n")
    await service.inventory("bash")
    await service.inventory("ssh:lab")
    service.set_test_devices("guest", ["/dev/nvme1n1"], version=0)
    with pytest.raises(ConflictError, match="ssh:lab"):
        service.set_test_devices("host", ["/dev/nvme1"], version=0)


async def test_vm_alias_conflicts_survive_ssh_cache_invalidation(bench: Bench) -> None:
    service = bench.service
    env = "ssh:lab"
    bench.terminals.add("host", env)
    await service.inventory(env)
    service.set_test_devices("host", [CT_BY_ID], version=0, disks_version=1)
    service.ssh_connected(env)
    paths = frozenset({"/dev/sdb"})
    assert service.host_designated(env, paths)
    service.set_test_devices("host", [], version=1)
    service.set_vm_paths(env, paths)
    with pytest.raises(ConflictError, match="VM"):
        service.set_test_devices("host", [CT_BY_ID], version=2)
    await service.inventory(env)
    with pytest.raises(ConflictError, match="VM"):
        service.set_test_devices("host", ["/dev/disk/by-id/unresolved"], version=2)
    service.set_test_devices("host", ["/dev/sda"], version=2)


async def test_interactive_query_cannot_supply_cached_vm_conflict_checks(bench: Bench) -> None:
    service = bench.service
    env = "ssh:lab"
    bench.terminals.add("host", env)
    await service.inventory(env)
    service.set_vm_paths(env, frozenset({"/dev/sda"}))
    service._interactive.add(env)
    with pytest.raises(ConflictError) as attachment:
        service.host_designated(env, frozenset({"/dev/sdb"}))
    assert attachment.value.code == "disks_busy"
    with pytest.raises(ConflictError) as direct:
        service.set_test_devices("host", [CT_BY_ID], version=0)
    assert direct.value.code == "disks_busy"


async def test_stale_disks_version_is_refused(bench: Bench) -> None:
    bench.terminals.add("t1", "bash")
    await bench.service.inventory("bash")
    await bench.service.inventory("bash", refresh=True)  # 화면은 버전 1을 보고 있다
    with pytest.raises(ConflictError) as raised:
        bench.service.set_test_devices("t1", ["/dev/sdb"], version=0, disks_version=1)
    assert raised.value.code == "disks_changed"
    assert bench.terminals.test_devices("t1") == ((), 0)
    # 지정 버전 검사가 먼저다.
    with pytest.raises(ConflictError) as raised:
        bench.service.set_test_devices("t1", ["/dev/sdb"], version=5, disks_version=1)
    assert raised.value.code == "test_devices_changed"
    # 목록을 조회한 적이 없는 machine의 버전은 0이다.
    bench.terminals.add("w1", "wsl:Ubuntu")
    with pytest.raises(ConflictError) as unqueried:
        bench.service.set_test_devices("w1", ["/dev/sdb"], version=0, disks_version=0)
    assert unqueried.value.code == "disks_changed"
    assert bench.service.set_test_devices("w1", ["/dev/sdb"], version=0)
    with pytest.raises(ConflictError):
        bench.service.set_test_devices("w1", ["/dev/sdc"], version=1, disks_version=1)


async def test_typed_designation_waits_for_the_next_list(bench: Bench) -> None:
    bench.terminals.add("t1", "bash")
    await bench.service.inventory("bash")
    terminal = bench.service.set_test_devices("t1", [CT_BY_ID], version=0)
    assert not bench.service.aliases_allowed("t1", terminal.test_devices_version)
    await bench.service.inventory("bash", refresh=True)
    assert bench.service.aliases_allowed("t1", terminal.test_devices_version)
    # 오류인 목록이면 별칭을 쓰지 않는다(지정은 지우지 않는다).
    bench.exec.output = ok("garbage")
    await bench.service.inventory("bash", refresh=True)
    assert not bench.service.aliases_allowed("t1", terminal.test_devices_version)
    assert bench.terminals.test_devices("t1") == ((CT_BY_ID,), 1)
    assert bench.terminals.cleared == []


async def test_designation_before_any_list(bench: Bench) -> None:
    bench.terminals.add("t1", "bash")
    terminal = bench.service.set_test_devices("t1", ["/dev/sdb"], version=0)
    assert not bench.service.aliases_allowed("t1", terminal.test_devices_version)
    await bench.service.inventory("bash")
    assert bench.service.aliases_allowed("t1", terminal.test_devices_version)


@pytest.mark.parametrize(
    "changed",
    [
        SATA.replace("2219E5F1A2B3", "2219E5F19999"),  # 같은 이름에 다른 SSD
        NVME,  # /dev/sdb가 없어짐
    ],
)
@pytest.mark.parametrize("from_list", [True, False])
async def test_changed_device_clears_the_designation(
    bench: Bench, changed: str, from_list: bool
) -> None:
    bench.terminals.add("t1", "bash")
    listed = await bench.service.inventory("bash")
    disks_version = listed.version if from_list else None
    bench.service.set_test_devices("t1", ["/dev/sdb1"], version=0, disks_version=disks_version)
    if not from_list:
        await bench.service.inventory("bash", refresh=True)  # 이때 식별값을 기록한다
    assert bench.terminals.cleared == []
    bench.exec.output = ok(changed)
    bench.published.clear()
    await bench.service.inventory("bash", refresh=True)
    assert bench.terminals.cleared == [("t1", "device_changed")]
    assert bench.terminals.test_devices("t1") == ((), 2)
    assert bench.published == [{"type": "disks_changed", "machine": "local"}]
    assert not bench.service.aliases_allowed("t1", 2)


async def test_unchanged_or_unknown_devices_keep_the_designation(bench: Bench) -> None:
    bench.terminals.add("t1", "bash")
    bench.terminals.add("w1", "wsl:Ubuntu")
    listed = await bench.service.inventory("bash")
    # 목록에 없는 이름은 식별값이 없어 바뀜을 알 수 없다(지우지 않는다).
    bench.service.set_test_devices(
        "t1", ["/dev/sdb", "/dev/sdz"], version=0, disks_version=listed.version
    )
    bench.service.set_test_devices("w1", ["/dev/sdb"], version=0)
    await bench.service.inventory("bash", refresh=True)
    # 다른 machine. 그 목록에 없던 장치는 나중에 보일 때 기록한다.
    bench.exec.output = ok(NVME)
    await bench.service.inventory("wsl:Ubuntu", refresh=True)
    bench.exec.output = ok(SATA)
    await bench.service.inventory("wsl:Ubuntu", refresh=True)
    assert bench.terminals.cleared == []
    bench.exec.output = ok(NVME)
    await bench.service.inventory("wsl:Ubuntu", refresh=True)
    assert bench.terminals.cleared == [("w1", "device_changed")]


async def test_failed_query_does_not_check_devices(bench: Bench) -> None:
    bench.terminals.add("t1", "bash")
    listed = await bench.service.inventory("bash")
    bench.service.set_test_devices("t1", ["/dev/sdb"], version=0, disks_version=listed.version)
    bench.exec.output = ExecResult(exit_code=1, stdout="", stderr="x", duration_ms=1)
    await bench.service.inventory("bash", refresh=True)
    assert bench.terminals.cleared == []
    bench.exec.output = ok(NVME)
    await bench.service.inventory("bash", refresh=True)
    assert bench.terminals.cleared == [("t1", "device_changed")]


async def test_redesignation_or_clearing_replaces_the_record(bench: Bench) -> None:
    bench.terminals.add("t1", "bash")
    listed = await bench.service.inventory("bash")
    bench.service.set_test_devices("t1", ["/dev/sdb"], version=0, disks_version=listed.version)
    bench.service.set_test_devices("t1", [], version=1)
    assert not bench.service.aliases_allowed("t1", 2)
    # 사용자 밖에서 지정이 지워졌으면(컨테이너 진입 등) 기록만 버린다.
    bench.service.set_test_devices("t1", ["/dev/sdb"], version=2, disks_version=listed.version)
    bench.terminals.clear_test_devices("t1", "container_hop")
    bench.exec.output = ok(NVME)
    await bench.service.inventory("bash", refresh=True)
    assert bench.terminals.cleared == [("t1", "container_hop")]


async def test_redesignation_without_a_list_keeps_the_record(bench: Bench) -> None:
    bench.terminals.add("t1", "bash")
    listed = await bench.service.inventory("bash")
    bench.service.set_test_devices(
        "t1", [CT_BY_ID, "/dev/sdz"], version=0, disks_version=listed.version
    )
    # 칩 삭제(목록 버전 없이 줄이기만): 최소 목록 버전을 그대로 둬 별칭을 바로 쓴다.
    bench.service.set_test_devices("t1", [CT_BY_ID], version=1)
    assert bench.service.aliases_allowed("t1", 2) == 1
    # 새 이름을 더하면 다음 조회 목록부터 쓴다. 이미 기록한 식별값은 그대로 둔다.
    bench.service.set_test_devices("t1", [CT_BY_ID, "/dev/sdc"], version=2)
    assert bench.service.aliases_allowed("t1", 3) is None
    bench.exec.output = ok(SATA.replace("2219E5F1A2B3", "2219E5F19999"))  # 같은 이름에 다른 SSD
    await bench.service.inventory("bash", refresh=True)
    assert bench.terminals.cleared == [("t1", "device_changed")]


async def test_redesignation_after_an_outside_clear_waits_for_a_list(bench: Bench) -> None:
    bench.terminals.add("t1", "bash")
    listed = await bench.service.inventory("bash")
    bench.service.set_test_devices("t1", [CT_BY_ID], version=0, disks_version=listed.version)
    bench.terminals.clear_test_devices("t1", "container_hop")  # 기록은 다음 조회까지 남는다
    bench.service.set_test_devices("t1", [CT_BY_ID], version=2)
    assert bench.service.aliases_allowed("t1", 3) is None
    await bench.service.inventory("bash", refresh=True)
    assert bench.service.aliases_allowed("t1", 3) == 2


async def test_windows_designations_by_number_and_gitbash_name(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(disks_module, "_IS_WINDOWS", True)
    bench.exec.output = ok(WINDOWS)
    bench.terminals.add("p1", "powershell")
    bench.terminals.add("g1", "gitbash")
    listed = await bench.service.inventory("powershell")
    bench.service.set_test_devices("p1", ["disk:1"], version=0, disks_version=listed.version)
    bench.service.set_test_devices("g1", ["/dev/sdb"], version=0, disks_version=listed.version)
    await bench.service.inventory("cmd", refresh=True)
    assert bench.terminals.cleared == []
    bench.exec.output = ok(WINDOWS.replace("S6PTNM0T123456", "S6PTNM0T999999"))
    await bench.service.inventory("gitbash", refresh=True)
    assert sorted(bench.terminals.cleared) == [("g1", "device_changed"), ("p1", "device_changed")]


# --- REST ---

API = "/api/studio"
ORIGIN = f"http://127.0.0.1:{TEST_PORT}"


@pytest.fixture
def backend(monkeypatch: pytest.MonkeyPatch) -> FakeBackend:
    fake = FakeBackend()
    monkeypatch.setattr(terminal_service_module, "default_backend", lambda: fake)
    return fake


@pytest.fixture
def studio(
    make_studio: Callable[..., Studio], backend: FakeBackend, monkeypatch: pytest.MonkeyPatch
) -> Studio:
    monkeypatch.setattr(disks_module, "_IS_WINDOWS", False)
    return make_studio()


@pytest.fixture
def query(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> FakeExec:
    fake = FakeExec()
    monkeypatch.setattr(studio.services.exec, "run", fake.run)
    return fake


def _local(studio: Studio) -> str:
    local = [e.id for e in studio.services.environments.list() if e.kind != "ssh"]
    if not local:
        pytest.skip("로컬 실행 환경이 없다")
    return local[0]


def test_get_disks(studio: Studio, query: FakeExec) -> None:
    env = _local(studio)
    assert studio.client.get(f"{API}/environments/nope/disks").status_code == 404
    first = studio.client.get(f"{API}/environments/{env}/disks")
    assert first.status_code == 200, first.text
    body = first.json()
    assert (body["environment_id"], body["version"], body["error"]) == (env, 1, None)
    assert [d["path"] for d in body["disks"]] == ["/dev/sda", "/dev/sdb"]
    assert body["disks"][0]["system_reasons"] == ["/ ← /dev/sda2", "/boot/efi ← /dev/sda1"]
    assert studio.client.get(f"{API}/environments/{env}/disks").json()["version"] == 1
    assert len(query.calls) == 1
    query.output = ExecResult(exit_code=2, stdout="", stderr="denied", duration_ms=1)
    failed = studio.client.get(f"{API}/environments/{env}/disks", params={"refresh": "true"})
    assert failed.status_code == 200
    assert failed.json()["version"] == 2
    assert failed.json()["error"] == "디스크 목록 조회 명령이 실패했다(종료 코드 2): denied"
    assert failed.json()["disks"] == []
    # 실패한 조회는 마지막 성공 목록을 함께 준다(그 안의 last_good은 null).
    assert body["last_good"] is None
    good = failed.json()["last_good"]
    assert (good["version"], good["environment_id"], good["last_good"]) == (1, env, None)
    assert [d["path"] for d in good["disks"]] == ["/dev/sda", "/dev/sdb"]


def test_cache_only_never_starts_a_disk_scan(studio: Studio, query: FakeExec) -> None:
    url = f"{API}/environments/{_local(studio)}/disks"
    miss = studio.client.get(url, params={"cache_only": True})
    assert miss.status_code == 409
    assert miss.json()["error"]["code"] == "disks_changed"
    invalid = studio.client.get(url, params={"cache_only": True, "refresh": True})
    assert invalid.status_code == 422
    assert not query.calls
    inventory = studio.client.get(url).json()
    assert studio.client.get(url, params={"cache_only": True}).json() == inventory
    assert len(query.calls) == 1


def test_get_disks_dashboard_comparison(studio: Studio, query: FakeExec) -> None:
    url = f"{API}/environments/{_local(studio)}/disks"
    first = studio.client.get(url).json()
    second = studio.client.get(url, params={"refresh": True, "compare": True}).json()
    assert second["previous_success"] == first
    assert studio.client.get(url, params={"compare": True}).json() == second
    assert studio.client.get(url).json()["previous_success"] is None
    assert len(query.calls) == 2


def test_get_disks_needs_the_session(studio: Studio, query: FakeExec) -> None:
    env = _local(studio)
    studio.client.cookies.clear()
    assert studio.client.get(f"{API}/environments/{env}/disks").status_code == 401
    assert query.calls == []


@pytest.fixture
def published(studio: Studio) -> Iterator[list[dict[str, Any]]]:
    events: list[dict[str, Any]] = []
    bus = studio.services.events
    original = bus.publish

    def record(event: dict[str, Any]) -> None:
        events.append(event)
        original(event)

    bus.publish = record  # type: ignore[method-assign]
    yield events
    bus.publish = original  # type: ignore[method-assign]


@pytest.fixture
def test_terminal(studio: Studio, query: FakeExec, backend: FakeBackend) -> str:
    """test 환경의 터미널(가짜 PTY). 그 machine의 목록은 한 번 조회해 버전 1이다."""
    env = _local(studio)
    opened = studio.client.post(
        f"{API}/terminals", json={"environment_id": env}, headers={"origin": ORIGIN}
    )
    assert opened.status_code == 200, opened.text
    assert studio.client.get(f"{API}/environments/{env}/disks").json()["version"] == 1
    return opened.json()["id"]


def _designate(
    studio: Studio, terminal_id: str, devices: list[str], version: int, disks: int | None = None
) -> Any:
    body: dict[str, Any] = {"devices": devices, "version": version}
    if disks is not None:
        body["disks_version"] = disks
    return studio.client.put(
        f"{API}/terminals/{terminal_id}/test-devices", json=body, headers={"origin": ORIGIN}
    )


def _code(response: Any) -> str:
    return response.json()["error"]["code"]


def test_put_test_devices_checks_the_disks_version(studio: Studio, test_terminal: str) -> None:
    stale = _designate(studio, test_terminal, ["/dev/sdb"], 0, disks=0)
    assert stale.status_code == 409
    assert _code(stale) == "disks_changed"
    assert studio.services.terminals.test_devices(test_terminal) == ((), 0)
    # 표의 순서: 값 검사(422) → 지정 버전 → 목록 버전
    assert _designate(studio, test_terminal, [""], 3, disks=0).status_code == 422
    assert _code(_designate(studio, test_terminal, ["/dev/sdb"], 3, disks=0)) == (
        "test_devices_changed"
    )

    done = _designate(studio, test_terminal, [CT_BY_ID], 0, disks=1)
    assert done.status_code == 200, done.text
    assert done.json()["test_devices"] == [CT_BY_ID]
    assert studio.services.disks.aliases_allowed(test_terminal, 1)
    # disks_version 없이(직접 입력)도 된다. 별칭은 다음 조회부터 쓴다.
    typed = _designate(studio, test_terminal, ["/dev/sdc"], 1)
    assert typed.status_code == 200
    assert not studio.services.disks.aliases_allowed(test_terminal, 2)


def test_exited_terminal_is_checked_after_the_disks_version(
    studio: Studio, test_terminal: str, backend: FakeBackend
) -> None:
    backend.procs[-1].exit()
    for _ in range(500):
        if studio.services.terminals.get(test_terminal).status == "exited":
            break
        threading.Event().wait(0.01)
    version = studio.services.terminals.test_devices(test_terminal)[1]
    assert _code(_designate(studio, test_terminal, ["/dev/sdb"], version, disks=0)) == (
        "disks_changed"
    )
    assert _code(_designate(studio, test_terminal, ["/dev/sdb"], version, disks=1)) == (
        "terminal_exited"
    )


def test_device_change_clears_the_designation(
    studio: Studio, query: FakeExec, test_terminal: str, published: list[dict[str, Any]]
) -> None:
    env = studio.services.terminals.get(test_terminal).environment.id
    assert _designate(studio, test_terminal, ["/dev/sdb"], 0, disks=1).status_code == 200
    query.output = ok(NVME)
    refreshed = studio.client.get(f"{API}/environments/{env}/disks", params={"refresh": "true"})
    assert refreshed.json()["version"] == 2
    cleared = {
        "type": "test_devices_cleared",
        "terminal_id": test_terminal,
        "reason": "device_changed",
    }
    changed = {"type": "disks_changed", "machine": refreshed.json()["machine"]}
    assert published.index(changed) < published.index(cleared)
    assert studio.services.terminals.test_devices(test_terminal) == ((), 2)


def test_ssh_host_change_forgets_its_list(
    studio: Studio, query: FakeExec, published: list[dict[str, Any]]
) -> None:
    created = studio.client.post(
        f"{API}/ssh-hosts", json={"name": "lab", "host": "10.0.0.5"}, headers={"origin": ORIGIN}
    )
    assert created.status_code == 200, created.text
    host = created.json()["id"]
    env, disks = f"ssh:{host}", studio.services.disks
    url = f"{API}/environments/{env}/disks"
    assert studio.client.get(url).json()["version"] == 1
    assert disks.index_for(env) is not None
    changed = {"type": "disks_changed", "machine": env}

    # 이름만 바꾸면 목록을 그대로 쓴다.
    published.clear()
    renamed = {"name": "bench", "host": "10.0.0.5"}
    assert studio.client.put(
        f"{API}/ssh-hosts/{host}", json=renamed, headers={"origin": ORIGIN}
    ).is_success
    assert changed not in published
    assert disks.index_for(env) is not None

    spec = {"name": "lab", "host": "10.0.0.6"}  # 같은 id가 다른 기계를 가리킨다
    edited = studio.client.put(f"{API}/ssh-hosts/{host}", json=spec, headers={"origin": ORIGIN})
    assert edited.status_code == 200, edited.text
    assert changed in published
    assert disks.index_for(env) is None
    assert studio.client.get(url).json()["version"] == 3
    assert len(query.calls) == 2

    published.clear()
    removed = studio.client.delete(f"{API}/ssh-hosts/{host}", headers={"origin": ORIGIN})
    assert removed.status_code == 204
    assert changed in published
    assert disks.index_for(env) is None
