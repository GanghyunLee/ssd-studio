"""실행 환경의 디스크 목록과 허용 디스크 지정의 장치 식별 기록 (docs/architecture.md 5.4, 7.4).

읽기 전용 명령으로만 조회해 machine별로 캐시한다. 메서드는 서버의 asyncio 루프 스레드에서 부른다.
예외로 `aliases_allowed`는 PTY 쓰기 스레드(Tool의 입력 직전 확인)에서도 부른다(읽기만 한다).
"""

from __future__ import annotations

import asyncio
import base64
import logging
import re
import secrets
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal

from ssd_studio.errors import ConflictError, InvalidRequestError, StudioError, UnavailableError
from ssd_studio.models import (
    DiskInventory,
    ExecResult,
    Terminal,
)
from ssd_studio.safety.devices import DiskIndex, Identity, PhysicalId, covers
from ssd_studio.services.disk_parsers import DiskParseError, parse_linux, parse_windows
from ssd_studio.services.disk_parsers import Parsed as Parsed
from ssd_studio.services.disk_parsers import gitbash_letters as gitbash_letters
from ssd_studio.services.environments import EnvironmentService
from ssd_studio.services.events import EventBus
from ssd_studio.services.exec import ExecService
from ssd_studio.terminal.pty import default_backend
from ssd_studio.terminal.session import TerminalSession

if TYPE_CHECKING:
    from ssd_studio.terminal.service import TerminalService

logger = logging.getLogger(__name__)

QUERY_TIMEOUT = 30.0
SSH_QUERY_TIMEOUT = 120.0
SSH_QUERY_COLS = 120  # Keep the framed base64 rows intact in the local PTY.
MAX_INTERACTIVE_PAYLOAD = 1_400_000  # Base64 text, before decoding.
WSL_NOTE = "WSL VM의 가상 디스크 목록이다(Windows 물리 디스크가 아니다)"
_IS_WINDOWS = sys.platform == "win32"
_Platform = Literal["linux", "windows"]

# POSIX sh, 읽기 전용. 구획 표식(@@이름) 뒤에 출력을 잇는다. `sh -c '…'`로 넘겨 작은따옴표가 없다.
# PATH 열 없이 다시 하는 lsblk의 stderr는 JSON에 섞지 않고, 실패했을 때만 @@failed 뒤에 낸다.
LINUX_SCRIPT = """\
LC_ALL=C; export LC_ALL
echo @@lsblk
{ lsblk -J -b -o NAME,KNAME,PATH,PKNAME,TYPE,SIZE,MODEL,SERIAL,WWN,TRAN,MAJ:MIN,FSTYPE 2>/dev/null \
|| e=$(lsblk -J -b -o NAME,KNAME,PKNAME,TYPE,SIZE,MODEL,SERIAL,WWN,TRAN,MAJ:MIN,FSTYPE 2>&1 >&3) \
|| printf "@@failed\\n%s\\n" "$e"; } 3>&1
echo @@mountinfo
cat /proc/self/mountinfo 2>/dev/null || echo @@failed
echo @@swaps
cat /proc/swaps 2>/dev/null || echo @@failed
echo @@links
for l in /dev/disk/by-*/* /dev/*/*; do
  if [ -L "$l" ] && [ -b "$l" ]; then printf "%s\\t%s\\n" "$l" "$(readlink -f "$l")"; fi
done
echo @@nvme
for c in /sys/class/nvme/nvme*; do
  [ -d "$c" ] || continue
  n=${c##*/}
  for f in model serial firmware_rev subsysnqn transport; do
    [ -r "$c/$f" ] && printf "ctrl\\t%s\\t%s\\t%s\\n" "$n" "$f" "$(cat "$c/$f" 2>/dev/null)"
  done
  for e in "$c"/nvme*; do [ -e "$e" ] && printf "path\\t%s\\t%s\\n" "$n" "${e##*/}"; done
done
for s in /sys/class/nvme-subsystem/nvme-subsys*; do
  [ -d "$s" ] || continue
  n=${s##*/}
  [ -r "$s/subsysnqn" ] && printf "subsys\\t%s\\t%s\\n" "$n" "$(cat "$s/subsysnqn" 2>/dev/null)"
  for e in "$s"/nvme*; do [ -e "$e" ] && printf "member\\t%s\\t%s\\n" "$n" "${e##*/}"; done
done
echo @@end
"""
LINUX_COMMAND = f"sh -c '{LINUX_SCRIPT}'"

# PowerShell 5.1 호환, 읽기 전용. 원격 셸의 재인코딩에 견디게 ASCII만 낸다(그 밖은 \\uXXXX).
# 프로필 등이 앞에 출력해도 되게 JSON 바로 앞에 @@json 줄을 낸다.
WINDOWS_SCRIPT = """\
$ProgressPreference='SilentlyContinue'
try{[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)}catch{}
$ErrorActionPreference='Stop'
$w=@()
$d=@(Get-Disk|ForEach-Object{[pscustomobject]@{Number=$_.Number;FriendlyName=$_.FriendlyName;\
Model=$_.Model;SerialNumber=$_.SerialNumber;BusType=[string]$_.BusType;Size=$_.Size;\
IsBoot=$_.IsBoot;IsSystem=$_.IsSystem;UniqueId=$_.UniqueId}})
try{$p=@(Get-Partition|ForEach-Object{[pscustomobject]@{DiskNumber=$_.DiskNumber;\
PartitionNumber=$_.PartitionNumber;DriveLetter=[string]$_.DriveLetter;IsBoot=$_.IsBoot;\
IsSystem=$_.IsSystem;Size=$_.Size;Type=[string]$_.Type}})}\
catch{$p=@();$w+=[string]$_.Exception.Message}
$j=[pscustomobject]@{disks=$d;partitions=$p;warnings=$w}|ConvertTo-Json -Depth 4 -Compress
'@@json'
[regex]::Replace($j,'[^\\x00-\\x7e]',{param($m)'\\u{0:x4}' -f [int][char]$m.Value})
"""


def encoded_powershell(script: str) -> str:
    """원격 Windows 셸(PowerShell·cmd)에 넘길 한 줄. 인용 규칙을 피하려고 UTF-16LE base64로 싼다."""
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return f"powershell -NoProfile -NonInteractive -EncodedCommand {encoded}"


def _ssh_query_command(platform: _Platform, marker: str) -> str:
    start, data, end = f"{marker}_BEGIN", f"{marker}_DATA ", f"{marker}_END"
    if platform == "windows":
        return encoded_powershell(
            f"'{start}'\n$out = & {{\n{WINDOWS_SCRIPT}\n}}\n"
            '$bytes = [Text.Encoding]::UTF8.GetBytes(($out -join "`n"))\n'
            "$encoded = [Convert]::ToBase64String($bytes, "
            "[Base64FormattingOptions]::InsertLineBreaks)\n"
            f"$encoded -split '\\r?\\n' | ForEach-Object {{ '{data}' + $_ }}\n'{end}'"
        )
    return (
        f"printf '\\n%s\\n' '{start}'; {LINUX_COMMAND} </dev/null | base64 | sed 's/^/{data}/' && "
        f"printf '%s\\n' '{end}'"
    )


def _ssh_query_output(text: str, marker: str, platform: _Platform) -> str:
    lines = text.splitlines()
    try:
        start = lines.index(f"{marker}_BEGIN")
        end = lines.index(f"{marker}_END", start + 1)
        prefix = f"{marker}_DATA "
        payload = "".join(
            line[len(prefix) :] for line in lines[start + 1 : end] if line.startswith(prefix)
        )
        if not payload or len(payload) > MAX_INTERACTIVE_PAYLOAD:
            raise ValueError
        output = base64.b64decode(payload, validate=True).decode("utf-8")
        if platform == "linux" and not output.rstrip().endswith("\n@@end"):
            raise ValueError
        return output
    except ValueError as exc:
        raise DiskParseError("SSH 디스크 조회가 완전한 결과를 반환하지 않았습니다") from exc


def machine_of(environment_id: str) -> str:
    """디스크 목록을 공유하는 단위. 로컬 셸(PowerShell·CMD·Git Bash·bash)은 모두 "local"이다."""
    return environment_id if environment_id.startswith(("wsl:", "ssh:")) else "local"


# --- 서비스 ---


@dataclass
class _Binding:
    """허용 디스크 지정 하나(터미널, 지정 버전)의 장치 식별 기록(docs 7.4)."""

    version: int
    machine: str
    gitbash: bool
    min_version: int  # 별칭 대응에 쓸 수 있는 최소 목록 버전
    identities: dict[str, Identity | None]  # None: 아직 모름(다음 성공한 조회에서 기록)
    confirmed: frozenset[str]  # 선택할 때 성공 목록에서 식별한 장치 이름
    physical: dict[str, frozenset[PhysicalId]]
    owner: str
    cleared: tuple[int, str] | None = None  # 지정이 해제된 조회 버전과 사유


@dataclass(frozen=True)
class DesignationCheck:
    """승인 생략을 위해 확인한 목록 버전 또는 승인 카드에 표시할 사유."""

    inventory_version: int | None = None
    reason: str | None = None
    cleared: bool = False


_UNIDENTIFIED = "새 디스크 목록에서 대상 장치의 식별값을 확인할 수 없음"
_DEVICE_CHANGED = "새 디스크 목록에서 대상 장치가 바뀐 것을 확인함"


def _failure(result: ExecResult, *, ssh: bool) -> str | None:
    if result.timed_out:
        return f"디스크 목록 조회가 {QUERY_TIMEOUT:g}초 안에 끝나지 않았다"
    if result.exit_code == 0:
        return None
    last = next((line.strip() for line in reversed(result.stderr.splitlines()) if line.strip()), "")
    detail = f": {last[:300]}" if last else ""
    if ssh and result.exit_code == 255:
        if re.search(r"\bPermission denied \([^)]+\)\.?$", last):
            return (
                "SSH 키 인증에 실패했습니다. SSH 호스트에 설정한 사용자와 키 파일"
                f"(또는 ssh-agent에 등록한 키)을 확인한 뒤 다시 조회하세요. {last[:300]}"
            )
        return f"SSH로 접속하지 못했습니다{detail}"
    return f"디스크 목록 조회 명령이 실패했다(종료 코드 {result.exit_code}){detail}"


class DiskService:
    def __init__(
        self,
        environments: EnvironmentService,
        exec_service: ExecService,
        terminals: TerminalService,
        events: EventBus,
    ) -> None:
        self._environments = environments
        self._exec = exec_service
        self._terminals = terminals
        self._events = events
        self._cache: dict[str, DiskInventory] = {}
        # Dashboard only. Keep the raw snapshots free of recursive history.
        self._successes: dict[str, tuple[DiskInventory | None, DiskInventory]] = {}
        self._versions: dict[str, int] = {}
        self._running: dict[str, asyncio.Task[DiskInventory]] = {}
        self._interactive: set[str] = set()
        self._indexes: dict[tuple[str, bool], DiskIndex | None] = {}
        self._bindings: dict[str, _Binding] = {}
        # None means a VM attachment is in flight or its outcome is still unknown.
        self._vm_paths: dict[str, frozenset[str] | None] = {}

    # --- 조회 ---

    async def inventory(
        self,
        environment_id: str,
        *,
        refresh: bool = False,
        compare: bool = False,
        cache_only: bool = False,
    ) -> DiskInventory:
        """그 실행 환경 machine의 목록. 캐시가 없거나 `refresh`면 조회한다(같은 machine은 한
        조회를 함께 기다린다). 없는 실행 환경은 `NotFoundError`."""
        self._environments.get(environment_id)
        machine = machine_of(environment_id)
        inventory = self._cache.get(machine)
        if cache_only:
            if refresh:
                raise InvalidRequestError("캐시 전용 조회와 새로고침을 함께 요청할 수 없습니다.")
            if inventory is None:
                raise ConflictError("디스크 목록을 다시 조회하세요.", code="disks_changed")
        if (inventory is None or refresh) and machine in self._interactive:
            if inventory is None:
                raise ConflictError("SSH 디스크 조회가 진행 중입니다", code="disks_busy")
            refresh = False
        if inventory is None or refresh:
            task = self._running.get(machine)
            if task is None:
                task = asyncio.create_task(self._query(environment_id, machine))
                self._running[machine] = task
            # 요청이 취소돼도 조회는 끝까지 해 캐시에 남긴다.
            inventory = await asyncio.shield(task)
        good = inventory.last_good and inventory.last_good.model_copy(
            update={"environment_id": environment_id}
        )
        result = inventory.model_copy(update={"environment_id": environment_id, "last_good": good})
        if compare and inventory.error is None:
            pair = self._successes.get(machine)
            if pair and pair[1] is inventory and pair[0] is not None:
                result.previous_success = pair[0].model_copy(
                    update={"environment_id": environment_id}
                )
        return result

    def last_query(self, environment_id: str) -> str:
        inventory = self._cache.get(machine_of(environment_id))
        if inventory is None:
            return "not checked"
        return "failed" if inventory.error else "succeeded"

    def index_for(self, environment_id: str) -> DiskIndex | None:
        """캐시된 목록(오류면 마지막 성공 목록)의 색인. 없으면 None. 조회하지 않는다."""
        return self._index(machine_of(environment_id), environment_id == "gitbash")

    def _index(self, machine: str, gitbash: bool) -> DiskIndex | None:
        key = (machine, gitbash)
        if key not in self._indexes:
            inventory = self._cache.get(machine)
            if inventory is not None and inventory.error is not None:
                inventory = inventory.last_good  # 실패한 조회 뒤: 마지막 성공 목록(없으면 None)
            self._indexes[key] = (
                None if inventory is None else DiskIndex(inventory, gitbash=gitbash)
            )
        return self._indexes[key]

    def _route(self, environment_id: str, machine: str) -> tuple[str, str, _Platform]:
        """(실행할 실행 환경, 명령, platform). 로컬 Windows 셸은 로컬 PowerShell로 조회한다."""
        if machine == "local" and _IS_WINDOWS:
            return "powershell", WINDOWS_SCRIPT, "windows"
        if machine == "local":
            return "bash", LINUX_COMMAND, "linux"
        ssh = machine.startswith("ssh:")
        if ssh and self._environments.shell_family(environment_id) != "posix":
            return environment_id, encoded_powershell(WINDOWS_SCRIPT), "windows"
        return environment_id, LINUX_COMMAND, "linux"

    async def _fetch(self, environment_id: str, machine: str) -> DiskInventory:
        note = WSL_NOTE if machine.startswith("wsl:") else None
        inventory = DiskInventory(environment_id=environment_id, machine=machine, note=note)
        try:
            target, command, inventory.platform = self._route(environment_id, machine)
            spec = (
                self._environments.ssh_shared_launch(target, command)
                if machine.startswith("ssh:")
                else None
            )
            if spec is not None:
                result = await self._exec.run_spec(spec, timeout=QUERY_TIMEOUT)
            else:
                result = await self._exec.run(target, command, timeout=QUERY_TIMEOUT)
        except StudioError as exc:
            inventory.error = f"디스크 목록 조회 명령을 실행하지 못했다: {exc.message}"
            return inventory
        inventory.error = _failure(result, ssh=machine.startswith("ssh:"))
        if inventory.error is None:
            self._parse_inventory(inventory, result.stdout)
        return inventory

    @staticmethod
    def _parse_inventory(inventory: DiskInventory, output: str) -> None:
        try:
            parse = parse_windows if inventory.platform == "windows" else parse_linux
            inventory.disks, inventory.stacked, inventory.warnings = parse(output)
        except DiskParseError as exc:
            inventory.error = str(exc)

    @asynccontextmanager
    async def ssh_query_terminal(
        self, environment_id: str, *, connection_version: str | None = None
    ) -> AsyncIterator[tuple[TerminalSession, Callable[[], bool]]]:
        if not environment_id.startswith("ssh:"):
            raise InvalidRequestError("SSH 호스트에서만 로그인으로 디스크를 조회할 수 있습니다")
        if environment_id in self._running or environment_id in self._interactive:
            raise ConflictError("SSH 디스크 조회가 진행 중입니다", code="disks_busy")
        started = self._versions.get(environment_id, 0)
        _, _, platform = self._route(environment_id, environment_id)
        marker = f"SDS_DISKS_{secrets.token_hex(12)}"
        environment, spec = self._environments.ssh_disk_query_launch(
            environment_id, _ssh_query_command(platform, marker)
        )
        if connection_version is not None and environment.connection_version != connection_version:
            raise ConflictError(
                "SSH 호스트 설정이 바뀌었습니다. 접속 대상을 다시 선택하세요.",
                code="environment_changed",
            )
        self._interactive.add(environment_id)
        try:
            cols, rows = SSH_QUERY_COLS, 30
            spawn = asyncio.create_task(
                asyncio.to_thread(default_backend().spawn, spec, cols, rows)
            )
            try:
                process = await asyncio.shield(spawn)
            except asyncio.CancelledError:
                (result,) = await asyncio.gather(spawn, return_exceptions=True)
                if not isinstance(result, BaseException):
                    await asyncio.to_thread(result.close)
                raise
            except OSError as exc:
                raise UnavailableError("디스크 조회용 SSH 연결을 시작하지 못했습니다") from exc
            terminal = TerminalSession(
                terminal_id=marker,
                title="SSH 디스크 조회",
                environment=environment,
                shell_family=spec.shell_family,
                proc=process,
                cols=cols,
                rows=rows,
                workspace_id=None,
                cwd=None,
                on_change=lambda: None,
            )
            terminal.start()

            def finish() -> bool:
                if self._versions.get(environment_id, 0) != started:
                    return False
                inventory = DiskInventory(
                    environment_id=environment_id, machine=environment_id, platform=platform
                )
                if terminal.snapshot().exit_code != 0:
                    inventory.error = (
                        "SSH 로그인을 완료하지 못했거나 디스크 조회 명령이 실패했습니다"
                    )
                else:
                    try:
                        self._parse_inventory(
                            inventory,
                            _ssh_query_output(terminal.read_logical_output(), marker, platform),
                        )
                    except DiskParseError as exc:
                        inventory.error = str(exc)
                self._store_inventory(environment_id, inventory)
                return inventory.error is None

            try:
                yield terminal, finish
            finally:
                await terminal.dispose()
        finally:
            self._interactive.discard(environment_id)

    async def _query(self, environment_id: str, machine: str) -> DiskInventory:
        started = self._versions.get(machine, 0)
        try:
            try:
                inventory = await self._fetch(environment_id, machine)
            except Exception as exc:  # 예상 밖 오류도 목록에 남긴다.
                logger.exception("디스크 목록 조회 오류(%s)", machine)
                error = f"디스크 목록을 조회하지 못했다({type(exc).__name__})"
                inventory = DiskInventory(
                    environment_id=environment_id, machine=machine, error=error
                )
            if self._versions.get(machine, 0) != started:  # 조회하는 동안 `forget`했다
                error = "조회하는 동안 SSH 호스트 설정이 바뀌었다. 다시 조회하라"
                inventory = DiskInventory(
                    environment_id=environment_id, machine=machine, error=error
                )
            return self._store_inventory(machine, inventory)
        finally:
            self._running.pop(machine, None)

    def _store_inventory(self, machine: str, inventory: DiskInventory) -> DiskInventory:
        previous = self._cache.get(machine)
        if inventory.error is not None and previous is not None:  # 마지막 성공 목록을 남긴다
            inventory.last_good = previous if previous.error is None else previous.last_good
        version = self._versions.get(machine, 0) + 1
        self._versions[machine] = version
        inventory.version = version
        inventory.fetched_at = datetime.now(UTC)
        self._cache[machine] = inventory
        if inventory.error is None:
            pair = self._successes.get(machine)
            self._successes[machine] = (pair[1] if pair else None, inventory)
        self._indexes = {k: v for k, v in self._indexes.items() if k[0] != machine}
        self._events.publish({"type": "disks_changed", "machine": machine})
        if inventory.error is None:
            self._check_devices(machine)
        return inventory

    def forget(self, environment_id: str, *, login: bool = False) -> None:
        """그 machine의 목록(마지막 성공 목록 포함)을 버린다(SSH 호스트를 고치거나 지움). 지정의
        식별 기록은 남기고 다음 성공한 조회가 확인한다."""
        machine = machine_of(environment_id)
        self._cache.pop(machine, None)
        if not login:
            self._successes.pop(machine, None)
            self._vm_paths.pop(machine, None)
        self._indexes = {k: v for k, v in self._indexes.items() if k[0] != machine}
        self._versions[machine] = self._versions.get(machine, 0) + 1
        event = {"type": "disks_changed", "machine": machine}
        if login:
            self._events.publish({**event, "invalidated": True})
        else:
            self._events.publish(event)

    def ssh_connected(self, environment_id: str) -> None:
        """Invalidate a pre-login inventory, including one still being fetched."""
        running = self._running.get(environment_id)
        if running is None:
            self.forget(environment_id, login=True)
        else:
            generation = self._versions.get(environment_id, 0)

            def invalidate(task: asyncio.Task[DiskInventory]) -> None:
                if not task.cancelled() and self._versions.get(environment_id) == generation + 1:
                    self.forget(environment_id, login=True)

            running.add_done_callback(invalidate)

    async def aclose(self) -> None:
        tasks = list(self._running.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # --- 허용 디스크 지정의 장치 식별 (docs 7.4) ---

    def _live(self, tid: str, binding: _Binding) -> bool:
        try:
            return self._terminals.test_devices(tid)[1] == binding.version
        except StudioError:
            return False

    def _overlap(self, machine: str, gitbash: bool, name: str, paths: frozenset[str]) -> bool:
        if not paths:
            return False
        current = self._cache.get(machine)
        if current is None or current.error is not None:
            return True
        index = self._index(machine, gitbash)
        if index is None or not (bases := index.physical_bases(name)):
            return True
        if covers(paths, name, index, aliases=True):
            return True
        ids = index.physical_ids(name)
        return any(
            covers(name, path, index, aliases=True)
            or bool(bases & index.physical_bases(path))
            or bool(ids & index.physical_ids(path))
            for path in paths
        )

    def check_vm_inventory_idle(self, environment_id: str) -> None:
        if machine_of(environment_id) in self._interactive:
            raise ConflictError("SSH 디스크 조회가 진행 중입니다", code="disks_busy")

    def host_designated(self, environment_id: str, paths: frozenset[str] | None = None) -> bool:
        machine = machine_of(environment_id)
        self.check_vm_inventory_idle(environment_id)
        return any(
            b.machine == machine
            and self._live(tid, b)
            and (
                paths is None
                or any(self._overlap(machine, b.gitbash, n, paths) for n in b.identities)
            )
            for tid, b in self._bindings.items()
        )

    def set_vm_paths(self, environment_id: str, paths: frozenset[str] | None) -> None:
        machine = machine_of(environment_id)
        self._vm_paths[machine] = paths
        if not paths:
            return
        for tid, b in list(self._bindings.items()):
            if (
                b.machine == machine
                and self._live(tid, b)
                and any(self._overlap(machine, b.gitbash, n, paths) for n in b.identities)
            ):
                del self._bindings[tid]
                self._terminals.clear_test_devices(tid, "disk_in_use")

    def _other_pc(self, machine: str, ids: frozenset[PhysicalId]) -> str | None:
        if not ids or machine.startswith("wsl:"):
            return None
        for tid, binding in self._bindings.items():
            if binding.machine == machine or binding.machine.startswith("wsl:"):
                continue
            if not any(ids & other for other in binding.physical.values()):
                continue
            if self._live(tid, binding):
                return binding.owner
        return None

    def set_test_devices(
        self,
        terminal_id: str,
        devices: list[str],
        *,
        version: int,
        disks_version: int | None = None,
        disk_allowlist_enabled: bool = True,
        require_disk_inventory: bool | None = None,
    ) -> Terminal:
        """지정을 바꾸고 장치 식별값을 기록한다. 목록 버전이 다르면 `disks_changed`(docs 7.4)."""

        def check(terminal: Terminal) -> None:
            current = self._cache.get(machine_of(terminal.environment.id))
            if disks_version is not None and (
                current is None or current.error is not None or disks_version != current.version
            ):
                message = "그사이 디스크 목록이 바뀌었다. 목록을 다시 읽고 다시 고르라"
                raise ConflictError(message, code="disks_changed")
            # 터미널 버전 검사와 저장 사이에 await 없이 확인한다. 직접 입력도 같은 검사 대상이다.
            env = terminal.environment.id
            index = self.index_for(env)
            machine = machine_of(env)
            paths = self._vm_paths.get(machine, frozenset())
            for name in {device.strip() for device in devices} - set(terminal.test_devices):
                if paths:
                    self.check_vm_inventory_idle(env)
                if paths is None or self._overlap(machine, env == "gitbash", name, paths):
                    raise ConflictError(
                        "VM에 연결됐거나 중복 여부를 확인할 수 없습니다. "
                        "VM 상태와 디스크 목록을 다시 조회하세요.",
                        code="disk_in_use",
                    )
                if index and (other := self._other_pc(machine, index.physical_ids(name))):
                    raise ConflictError(
                        f"같은 물리 디스크가 다른 PC({other})에 지정되어 있습니다. "
                        "먼저 해당 터미널에서 지정을 해제하세요.",
                        code="disk_in_use",
                    )

        terminal = self._terminals.set_test_devices(
            terminal_id,
            devices,
            expected_version=version,
            check=check,
            disk_allowlist_enabled=disk_allowlist_enabled,
            require_disk_inventory=require_disk_inventory,
        )
        self._bind(terminal, disks_version)
        return terminal

    def _bind(self, terminal: Terminal, disks_version: int | None) -> None:
        previous = self._bindings.pop(terminal.id, None)
        if not terminal.test_devices:
            return
        if previous is not None and previous.version != terminal.test_devices_version - 1:
            previous = None  # 그사이 사용자 밖에서 지워진(컨테이너 진입 등) 지정의 기록이다
        environment_id = terminal.environment.id
        machine, gitbash = machine_of(environment_id), environment_id == "gitbash"
        # 화면이 보던 목록에서 골랐으면 그 목록으로 기록한다. 아니면(직접 입력·칩 삭제) 이미 기록한
        # 식별값은 두고 새 이름은 다음 조회에서 기록한다. 줄이기만 했으면 최소 버전도 그대로 둔다.
        old = previous.identities if previous else {}
        index = self._index(machine, gitbash) if disks_version is not None else None
        identities = {
            n: old[n] if n in old else index.identity(n) if index else None
            for n in terminal.test_devices
        }
        confirmed = previous.confirmed.intersection(identities) if previous else frozenset()
        if index is not None:
            confirmed |= frozenset(
                n for n, identity in identities.items() if n not in old and identity is not None
            )
        if disks_version is not None:
            minimum = disks_version
        elif previous is not None and identities.keys() <= old.keys():
            minimum = previous.min_version
        else:
            minimum = self._versions.get(machine, 0) + 1
        detection = self.index_for(environment_id)
        prior = previous.physical if previous else {}
        physical = {
            n: detection.physical_ids(n) if detection else prior.get(n, frozenset())
            for n in terminal.test_devices
        }
        env = terminal.environment
        pc = "이 PC" if machine == "local" else env.label
        self._bindings[terminal.id] = _Binding(
            terminal.test_devices_version,
            machine,
            gitbash,
            minimum,
            identities,
            confirmed,
            physical,
            f"{pc} · {terminal.title}",
        )

    def confirmed_devices(self, terminal_id: str, designation_version: int) -> frozenset[str]:
        binding = self._bindings.get(terminal_id)
        if binding is not None and binding.version == designation_version:
            return binding.confirmed
        return frozenset()

    async def recheck_designation(
        self,
        environment_id: str,
        terminal_id: str,
        designation_version: int,
        targets: tuple[str, ...],
    ) -> DesignationCheck:
        """목록을 재조회하고 모든 대상이 같은 장치를 가리키는지 확인한다."""
        machine = machine_of(environment_id)
        binding = self._bindings.get(terminal_id)
        if binding is None or binding.version != designation_version or binding.machine != machine:
            return DesignationCheck(reason="허용 디스크의 기존 식별 기록을 확인할 수 없음")
        if machine in self._interactive:
            return DesignationCheck(reason="대화형 SSH 디스크 조회가 진행 중임")
        previous = self._index(machine, binding.gitbash)
        before = {target: previous.identity(target) if previous else None for target in targets}
        try:
            async with asyncio.timeout(QUERY_TIMEOUT):
                inventory = await self.inventory(environment_id, refresh=True)
        except TimeoutError:
            return DesignationCheck(
                reason=f"디스크 목록 재조회가 {QUERY_TIMEOUT:g}초 안에 끝나지 않음"
            )
        except StudioError as exc:
            return DesignationCheck(reason=f"디스크 목록 재조회 실패: {exc.message}")
        if inventory.error:
            return DesignationCheck(reason=inventory.error)
        if (cleared := binding.cleared) is not None and cleared[0] == inventory.version:
            return DesignationCheck(reason=cleared[1], cleared=True)
        if (
            self.aliases_allowed(terminal_id, designation_version, require_inventory=True)
            != inventory.version
        ):
            return DesignationCheck(reason="재조회한 디스크 목록 또는 허용 디스크 지정이 바뀜")
        current = self._index(machine, binding.gitbash)
        assert current is not None
        after = {target: current.identity(target) for target in targets}
        if any(old and after[target] and old != after[target] for target, old in before.items()):
            self._clear_changed(terminal_id, binding, inventory.version, _DEVICE_CHANGED)
            return DesignationCheck(reason=_DEVICE_CHANGED, cleared=True)
        if not all(before.values()) or not all(after.values()):
            return DesignationCheck(reason=_UNIDENTIFIED)
        return DesignationCheck(inventory_version=inventory.version)

    def aliases_allowed(
        self, terminal_id: str, designation_version: int, *, require_inventory: bool = False
    ) -> int | None:
        """그 지정에 별칭 대응을 쓸 수 있으면(지금 목록이 오류가 아니고 최소 목록 버전 이상) 그
        목록 버전, 아니면 None. 입력 직전 확인이 판정 때 값과 비교한다(docs 7.4).

        Tool의 `_write_guard`를 거쳐 PTY 쓰기 스레드에서도 부른다. dict 조회와 속성 읽기만 하므로
        GIL 아래에서 루프 스레드의 갱신과 함께 불러도 된다(쓰기 직전 값의 비교일 뿐이다)."""
        binding = self._bindings.get(terminal_id)
        if binding is None or binding.version != designation_version:
            return None
        if require_inventory and (
            binding.machine in self._running or binding.machine in self._interactive
        ):
            return None
        found = self._cache.get(binding.machine)
        if found is None or found.error is not None or found.version < binding.min_version:
            return None
        return found.version

    def _check_devices(self, machine: str) -> None:
        """성공한 조회 뒤: 장치가 없어졌거나 바뀐 지정을 지우고, 빈 식별값은 이때 기록한다."""
        for terminal_id, binding in list(self._bindings.items()):
            index = self._index(machine, binding.gitbash) if binding.machine == machine else None
            if index is None:
                continue
            try:
                current = self._terminals.test_devices(terminal_id)[1] == binding.version
            except StudioError:
                current = False
            if not current:  # 지정이 바뀌었거나 터미널이 닫혔다
                del self._bindings[terminal_id]
                continue
            found = {name: index.identity(name) for name in binding.identities}
            changed = [n for n, old in binding.identities.items() if old not in (None, found[n])]
            if changed:
                reason = _DEVICE_CHANGED if any(found[n] for n in changed) else _UNIDENTIFIED
                self._clear_changed(terminal_id, binding, self._versions[machine], reason)
                continue
            physical = {n: index.physical_ids(n) for n in found}
            paths = self._vm_paths.get(machine)
            if any(self._other_pc(machine, ids) for ids in physical.values()) or (
                paths and any(self._overlap(machine, binding.gitbash, n, paths) for n in found)
            ):
                del self._bindings[terminal_id]
                self._terminals.clear_test_devices(terminal_id, "disk_in_use")
            else:
                binding.physical = physical
                binding.identities = {n: old or found[n] for n, old in binding.identities.items()}

    def _clear_changed(
        self, terminal_id: str, binding: _Binding, version: int, reason: str
    ) -> None:
        del self._bindings[terminal_id]
        if self._terminals.clear_test_devices(terminal_id, "device_changed"):
            binding.cleared = (version, reason)
