"""실제 WSL2 QEMU와 WSL Ubuntu의 임시 OpenSSH 서버를 검증한다.

PowerShell에서 `$env:SSD_STUDIO_VM_LIVE = "1"`을 설정하고
`uv run pytest tests/integration/test_vm_live.py`를 실행한다. Ubuntu WSL2,
QEMU x86_64, Python 3 및 GNU binutils가 있어야 한다. SSH 테스트는 OpenSSH
패키지를 임시 디렉터리에 내려받고 bubblewrap으로 실행한다.

영구 VM 테스트는 SSD_STUDIO_VM_ALPINE_ISO에 Alpine Extended 3.25.1 x86_64
공식 ISO의 로컬 경로를 지정하면 실행된다.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import suppress
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import pytest

from ssd_studio.errors import ConflictError
from ssd_studio.models import Environment, LaunchSpec
from ssd_studio.services import StudioServices, create_services
from ssd_studio.services.environments import EnvironmentService, SshHostSpec, find_ssh, find_wsl
from ssd_studio.services.freeze_dry import ProfileDraft, Rule
from ssd_studio.services.vm_models import VmPayload, VmStatus
from ssd_studio.terminal import StateEvent
from ssd_studio.terminal.pty_pipe import PipeProcess

from .verify_ssd_guest import SYNTHETIC_PROFILES

if TYPE_CHECKING:
    from conftest import SshKeys

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or os.environ.get("SSD_STUDIO_VM_LIVE") != "1",
    reason="실제 WSL2·QEMU 검증은 SSD_STUDIO_VM_LIVE=1로 명시할 때만 실행한다.",
)

IMAGE = "serial-echo.raw"
WSL_ID = "wsl:Ubuntu"
ALPINE_ISO = "alpine-extended-3.25.1-x86_64.iso"
ALPINE_SHA256 = "13aafcc944ad8d6a57c1ebc1b1c732f898cf7a32a093109e06c58b665d110a08"
GUEST_PASSWORD = "studio-live-test"

# A BIOS boot sector that emits "VM:<byte>" for every byte it reads from COM1.
BOOT_SECTOR = r"""
.code16
.global _start
_start:
    cli
    xor %ax, %ax
    mov %ax, %ss
    mov $0x7c00, %sp
    mov $0x3fb, %dx
    mov $0x80, %al
    out %al, %dx
    mov $0x3f8, %dx
    mov $0x01, %al
    out %al, %dx
    inc %dx
    xor %al, %al
    out %al, %dx
    mov $0x3fb, %dx
    mov $0x03, %al
    out %al, %dx
receive:
    mov $0x3fd, %dx
    in %dx, %al
    test $0x01, %al
    jz receive
    mov $0x3f8, %dx
    in %dx, %al
    mov %al, %bl
    mov $'V', %al
    call send
    mov $'M', %al
    call send
    mov $':', %al
    call send
    mov %bl, %al
    call send
    mov $13, %al
    call send
    mov $10, %al
    call send
    jmp receive
send:
    push %ax
    mov $0x3fd, %dx
wait_tx:
    in %dx, %al
    test $0x20, %al
    jz wait_tx
    pop %ax
    mov $0x3f8, %dx
    out %al, %dx
    ret
.org 510
.word 0xaa55
"""


class WslHost:
    def __init__(self, exe: str, root: PurePosixPath) -> None:
        self.argv = [exe, "-d", "Ubuntu", "--exec"]
        self.root = root
        self.home = root / "home"

    def run(self, *args: str, data: bytes | None = None) -> str:
        result = subprocess.run(
            [*self.argv, *args], input=data, capture_output=True, timeout=75, check=False
        )
        if result.returncode:
            pytest.fail(f"WSL {args[0]} failed: {result.stderr.decode('utf-8', 'replace')}")
        return result.stdout.decode("utf-8", "replace").strip()

    def write(self, path: PurePosixPath, data: str) -> None:
        self.run("tee", str(path), data=data.encode())


@pytest.fixture
def wsl_host() -> Iterator[WslHost]:
    wsl = find_wsl()
    assert wsl is not None, "WSL2 Ubuntu is required"
    root = subprocess.check_output(
        [wsl, "-d", "Ubuntu", "--exec", "sh", "-c", 'mktemp -d "$HOME/.ssd-vm-test-XXXXXXXX"'],
        encoding="utf-8",
        timeout=40,
    ).strip()
    host = WslHost(wsl, PurePosixPath(root))
    assert host.root.is_absolute() and host.root.name.startswith(".ssd-vm-test-")
    try:
        host.run("sh", "-c", "command -v python3 qemu-system-x86_64 as ld")
        images = host.home / ".local/share/ssd-studio/vm/images"
        host.run("mkdir", "-p", "-m", "700", str(images), str(host.home / "tmp"))
        source = host.root / "boot.s"
        obj = host.root / "boot.o"
        image = images / IMAGE
        host.write(source, BOOT_SECTOR)
        host.run("as", "--32", "-o", str(obj), str(source))
        host.run(
            "ld",
            "-m",
            "elf_i386",
            "-Ttext",
            "0x7c00",
            "--oformat",
            "binary",
            "-o",
            str(image),
            str(obj),
        )
        assert host.run("stat", "-c", "%s", str(image)) == "512"
        host.run("truncate", "-s", "16M", str(image))
        # 목록과 시작 직전 검사에서 장치·링크·FIFO가 게스트 디스크가 될 수 없다.
        host.run("ln", "-s", "/dev/null", str(images / "device.raw"))
        host.run("ln", "-s", str(image), str(images / "alias.img"))
        host.run("mkfifo", str(images / "pipe.raw"))
        host.run("cp", str(image), str(images / "copy.raw"))
        host.run("ln", str(images / "copy.raw"), str(images / "hardlink.img"))
        yield host
    finally:
        host.run("rm", "-rf", "--", str(host.root))


def _isolate_launch(
    monkeypatch: pytest.MonkeyPatch, host: WslHost, ssh_config: Path | None = None
) -> None:
    original = EnvironmentService.deployment_launch

    def launch(
        self: EnvironmentService, environment_id: str, command: str, *, terminal: bool = False
    ) -> tuple[Environment, LaunchSpec]:
        # Keep the real launcher, but confine image and socket paths to this fixture's home.
        command = (
            f"export HOME={shlex.quote(str(host.home))} "
            f"TMPDIR={shlex.quote(str(host.home / 'tmp'))}\n{command}"
        )
        if extra := os.environ.get("SSD_STUDIO_QEMU_SSD_DIR"):
            command = f'export PATH="$PATH":{shlex.quote(extra)}\n{command}'
        environment, spec = original(self, environment_id, command, terminal=terminal)
        if environment_id.startswith("ssh:"):
            assert ssh_config is not None
            spec = replace(spec, argv=[spec.argv[0], "-F", str(ssh_config), *spec.argv[1:]])
        return environment, spec

    monkeypatch.setattr(EnvironmentService, "deployment_launch", launch)


@pytest.fixture
async def vm_studio(tmp_path: Path) -> AsyncIterator[StudioServices]:
    services = create_services(tmp_path / "studio-data")
    try:
        yield services
    finally:
        await services.aclose()


async def test_freeze_dry_wsl(
    vm_studio: StudioServices, wsl_host: WslHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_launch(monkeypatch, wsl_host)
    vms = vm_studio.vms
    initial = await vms.status(WSL_ID)
    if not initial.freeze_dry and not os.environ.get("SSD_STUDIO_QEMU_SSD_DIR"):
        pytest.skip("동결건조 QEMU 설치 필요")
    assert initial.freeze_dry, initial.message

    async def chunks() -> AsyncIterator[bytes]:
        yield bytes(1024)

    await vms.upload_iso(WSL_ID, "empty.iso", 1024, chunks())
    created = await vms.create_machine(
        WSL_ID,
        {
            "name": "profile-vm",
            "iso": "empty.iso",
            "boot": "iso",
            "memory_mb": 512,
            "cpus": 1,
            "disk_gb": 1,
        },
    )
    profiles = [
        vm_studio.profiles.create(
            ProfileDraft(
                name=fixture.name,
                rules=[
                    Rule(
                        opcode=opcode,
                        nsid=nsid,
                        cdw=[cdw10, 0, 0, 0, 0, 0],
                        offset=0,
                        length=len(data),
                        payload="",
                        status=0,
                        data=data.hex(),
                    )
                    for opcode, nsid, cdw10, data in (
                        (6, 0, 1, fixture.identify),
                        (2, 0xFFFFFFFF, 2, fixture.smart),
                    )
                ],
            )
        )
        for fixture in SYNTHETIC_PROFILES
    ]
    # Select each saved profile on the same VM and check its launch-time reference.
    for profile in profiles:
        try:
            result = await vms.start_machine(
                WSL_ID,
                {
                    "machine_id": created.machines[0].machine_id,
                    "ssd_profile_id": profile.id,
                    "ssd_profile_revision": profile.revision,
                    "confirmed": True,
                },
            )
            assert result.started_vm_id, (profile.name, result.message)
            vm_studio.profiles.delete(profile.id, profile.revision)
            (run,) = (await vms.status(WSL_ID)).instances
            assert run.vm_id == result.started_vm_id and run.state == "running", (profile.name, run)
            assert run.ssd_profile is not None, (profile.name, run)
            assert (run.ssd_profile.id, run.ssd_profile.name, run.ssd_profile.revision) == (
                profile.id,
                profile.name,
                profile.revision,
            )
            record = wsl_host.home / f".local/share/ssd-studio/vm/run/vm-{run.vm_id}/instance.json"
            metadata = wsl_host.run("cat", str(record))
            assert all(rule.data not in metadata for rule in profile.rules), profile.name
        finally:
            await _cleanup_vm(vm_studio)


async def _guest_reply(services: StudioServices, terminal_id: str, char: str) -> None:
    async with asyncio.timeout(20):
        while True:
            output = services.terminals.read_output(terminal_id)
            if f"VM:{char}" in output:
                return
            assert services.terminals.get(terminal_id).status == "running", output
            await services.terminals.write_user_input(terminal_id, char)
            await asyncio.sleep(0.25)


async def _start_vm(services: StudioServices, environment_id: str) -> str:
    version = next(t.target_version for t in services.vms.targets() if t.id == environment_id)
    initial = await services.vms.status(environment_id)
    assert initial.state == "stopped", initial.message
    assert initial.images == [IMAGE]
    assert initial.qemu and initial.accelerator in ("kvm", "tcg"), initial.message
    running = await services.vms.start(environment_id, IMAGE, version)
    assert running.state == "running", running.message
    assert running.image == IMAGE and running.vm_id is not None
    with pytest.raises(ConflictError):
        await services.vms.start(environment_id, IMAGE, version)
    return running.vm_id


async def _open_console(
    services: StudioServices, environment_id: str, vm_id: str, char: str
) -> str:
    version = next(t.target_version for t in services.vms.targets() if t.id == environment_id)
    terminal = await services.vms.console(environment_id, vm_id, target_version=version)
    assert terminal.vm_id == vm_id and terminal.environment.id == environment_id
    await _guest_reply(services, terminal.id, char)
    return terminal.id


async def _cleanup_vm(services: StudioServices) -> None:
    # The SSH fixture and the local WSL launcher address the same temporary HOME.
    for terminal in services.terminals.list():
        await services.terminals.close(terminal.id)
    state = await services.vms.status(WSL_ID)
    if state.state == "running":
        assert state.vm_id is not None
        if state.machine_id:
            state = await services.vms.power(
                WSL_ID, {"vm_id": state.vm_id, "action": "force", "confirmed": True}
            )
        else:
            assert state.image == IMAGE
            state = await services.vms.stop(WSL_ID, state.vm_id)
    assert state.state == "stopped", state.message


async def test_wsl_qemu_serial_lifecycle(
    wsl_host: WslHost, vm_studio: StudioServices, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_launch(monkeypatch, wsl_host)
    try:
        for rejected in ("device.raw", "alias.img", "pipe.raw", "hardlink.img"):
            with pytest.raises(ConflictError):
                await vm_studio.vms.start(WSL_ID, rejected)
        vm_id = await _start_vm(vm_studio, WSL_ID)
        run = wsl_host.home / ".local/share/ssd-studio/vm/run" / f"vm-{vm_id}"
        assert wsl_host.run("stat", "-c", "%a", str(run)) == "700"
        for name in ("qmp.sock", "serial.sock"):
            wsl_host.run("test", "-S", str(run / name))
        metadata = run / "instance.json"
        previous = wsl_host.run("cat", str(metadata))
        try:
            # 이전 Studio에서 시작한 raw VM에는 새 가속기·그래픽 정보가 없다.
            legacy = {key: json.loads(previous)[key] for key in ("image", "vm_id", "accelerator")}
            wsl_host.write(metadata, json.dumps(legacy))
            recovered = await vm_studio.vms.status(WSL_ID)
            assert recovered.vm_id == vm_id and recovered.qemu and not recovered.graphics
            wsl_host.write(metadata, "{}")
            assert (await vm_studio.vms.status(WSL_ID)).state == "unknown"
            assert (await vm_studio.vms.start(WSL_ID, IMAGE)).state == "unknown"
        finally:
            wsl_host.write(metadata, previous)
        with pytest.raises(ConflictError):
            await vm_studio.vms.stop(WSL_ID, "stale-id")
        # 살아 있는 QEMU의 관리 소켓에 접근할 수 없어도 정지로 간주하지 않는다.
        qmp = str(run / "qmp.sock")
        wsl_host.run("mv", qmp, qmp + ".hidden")
        try:
            assert (await vm_studio.vms.status(WSL_ID)).state == "unknown"
            assert (await vm_studio.vms.start(WSL_ID, IMAGE)).state == "unknown"
        finally:
            wsl_host.run("mv", qmp + ".hidden", qmp)
        first = await _open_console(vm_studio, WSL_ID, vm_id, "a")
        await vm_studio.terminals.close(first)
        assert (await vm_studio.vms.status(WSL_ID)).vm_id == vm_id
        second = await _open_console(vm_studio, WSL_ID, vm_id, "b")
        assert second != first
        assert (await vm_studio.vms.stop(WSL_ID, vm_id)).state == "stopped"
        assert (await vm_studio.vms.status(WSL_ID)).vm_id is None
    finally:
        await _cleanup_vm(vm_studio)


class WslSshd:
    def __init__(self, host: WslHost, port: int, log: Path) -> None:
        self.host = host
        self.port = port
        self.log = log
        self.process: asyncio.subprocess.Process | None = None

    async def start(self) -> None:
        root = str(self.host.root)
        package = self.host.root / "sshd"
        args = [
            *self.host.argv,
            "bwrap",
            "--die-with-parent",
            "--ro-bind",
            "/",
            "/",
            "--dev-bind",
            "/dev",
            "/dev",
            "--bind",
            root,
            root,
            "--ro-bind",
            str(package / "usr/lib/openssh"),
            "/usr/lib/openssh",
            "--setenv",
            "LD_LIBRARY_PATH",
            str(package / "usr/lib/x86_64-linux-gnu"),
            str(package / "usr/sbin/sshd"),
            "-D",
            "-e",
            "-f",
            str(self.host.root / "sshd_config"),
        ]
        with self.log.open("ab") as log:
            self.process = await asyncio.create_subprocess_exec(
                *args, stdin=asyncio.subprocess.DEVNULL, stdout=log, stderr=log
            )
        try:
            async with asyncio.timeout(20):
                while self.process.returncode is None:
                    try:
                        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
                        try:
                            if (await reader.readline()).startswith(b"SSH-2.0-OpenSSH_"):
                                return
                        finally:
                            writer.close()
                            with suppress(OSError):
                                await writer.wait_closed()
                    except OSError:
                        pass
                    await asyncio.sleep(0.15)
        except TimeoutError:
            pass
        pytest.fail(self.log.read_text(encoding="utf-8", errors="replace"))

    async def stop(self) -> None:
        if self.process is not None:
            if self.process.returncode is None:
                self.process.terminate()
            await asyncio.wait_for(self.process.wait(), 10)
            self.process = None


@pytest.fixture
async def wsl_sshd(
    wsl_host: WslHost, ssh_keys: SshKeys, tmp_path: Path
) -> AsyncIterator[tuple[WslSshd, str, Path]]:
    wsl_host.run("sh", "-c", "command -v apt-get dpkg-deb bwrap ssh-keygen")
    wsl_host.run(
        "sh",
        "-c",
        'cd "$1" && apt-get download openssh-server libwrap0 && '
        "dpkg-deb -x openssh-server*.deb sshd && dpkg-deb -x libwrap0*.deb sshd",
        "sh",
        str(wsl_host.root),
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    user = wsl_host.run("id", "-un")
    host_key = wsl_host.root / "host_key"
    wsl_host.run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(host_key))
    authorized_keys = wsl_host.root / "authorized_keys"
    wsl_host.write(authorized_keys, ssh_keys.client.export_public_key().decode())
    wsl_host.write(
        wsl_host.root / "sshd_config",
        f"""Port {port}
ListenAddress 127.0.0.1
HostKey {host_key}
AuthorizedKeysFile {authorized_keys}
PidFile {wsl_host.root / "sshd.pid"}
AllowUsers {user}
AuthenticationMethods publickey
PasswordAuthentication no
KbdInteractiveAuthentication no
DisableForwarding yes
PermitUserRC no
UsePAM no
""",
    )
    known_hosts = tmp_path / "known_hosts"
    public = wsl_host.run("cat", f"{host_key}.pub")
    known_hosts.write_text(f"[127.0.0.1]:{port} {public}\n", encoding="utf-8")
    ssh_config = tmp_path / "ssh_config"
    ssh_config.write_text(
        f'UserKnownHostsFile "{known_hosts.as_posix()}"\n'
        f'GlobalKnownHostsFile "{(tmp_path / "empty").as_posix()}"\n'
        "StrictHostKeyChecking yes\nUpdateHostKeys no\nIdentityAgent none\nIdentitiesOnly yes\n",
        encoding="utf-8",
    )
    server = WslSshd(wsl_host, port, tmp_path / "sshd.log")
    try:
        await server.start()
        yield server, user, ssh_config
    finally:
        await server.stop()


async def test_ssh_qemu_recovers_same_vm_after_disconnect(
    wsl_host: WslHost,
    wsl_sshd: tuple[WslSshd, str, Path],
    ssh_keys: SshKeys,
    vm_studio: StudioServices,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert find_ssh() is not None, "OpenSSH client is required"
    server, user, config = wsl_sshd
    _isolate_launch(monkeypatch, wsl_host, ssh_config=config)
    host = vm_studio.environments.create_ssh_host(
        SshHostSpec(
            name="VM live integration",
            host="127.0.0.1",
            port=server.port,
            user=user,
            identity_file=str(ssh_keys.client_path),
            remote_shell="posix",
        )
    )
    environment_id = f"ssh:{host.id}"
    version = next(t.target_version for t in vm_studio.vms.targets() if t.id == environment_id)

    async def binary_chunks() -> AsyncIterator[bytes]:
        for _ in range(4):
            yield bytes(range(256)) * 1024

    try:
        uploaded = await vm_studio.vms.upload_iso(
            environment_id, "ssh.iso", 1024**2, binary_chunks(), version
        )
        iso = wsl_host.home / ".local/share/ssd-studio/vm/iso/ssh.iso"
        assert uploaded.sha256 == wsl_host.run("sha256sum", str(iso)).split()[0]
        vm_id = await _start_vm(vm_studio, environment_id)
        console = await _open_console(vm_studio, environment_id, vm_id, "x")
        # 콘솔을 정상 종료하지 않고 이 테스트가 연 SSH 클라이언트만 강제 단절한다.
        transport = vm_studio.terminals._session(console)._proc
        assert isinstance(transport, PipeProcess)
        subscription = vm_studio.terminals.subscribe(console)
        try:
            transport._proc.kill()
            async with asyncio.timeout(10):
                async for event in subscription:
                    if isinstance(event, StateEvent) and event.terminal.status == "exited":
                        break
            assert vm_studio.terminals.get(console).status == "exited"
        finally:
            subscription.close()
        await server.stop()
        assert (await vm_studio.vms.status(environment_id)).state == "unknown"
        assert (await vm_studio.vms.start(environment_id, IMAGE, version)).state == "unknown"
        assert (await vm_studio.vms.stop(environment_id, vm_id, version)).state == "unknown"
        await server.start()
        recovered = await vm_studio.vms.status(environment_id)
        assert recovered.state == "running", recovered.message
        assert recovered.vm_id == vm_id
        with pytest.raises(ConflictError):
            await vm_studio.vms.start(environment_id, IMAGE, version)
        assert await _open_console(vm_studio, environment_id, vm_id, "y") != console
        assert (await vm_studio.vms.stop(environment_id, vm_id, version)).state == "stopped"
    finally:
        await _cleanup_vm(vm_studio)


@pytest.fixture
def alpine_iso() -> Path:
    path = os.environ.get("SSD_STUDIO_VM_ALPINE_ISO")
    if path is None:
        pytest.skip("Set SSD_STUDIO_VM_ALPINE_ISO to the official Alpine Extended x86_64 ISO")
    iso = Path(path)
    assert iso.is_file(), iso
    return iso


async def _iso_chunks(iso: Path) -> AsyncIterator[bytes]:
    with iso.open("rb") as media:
        while chunk := await asyncio.to_thread(media.read, 1024 * 1024):
            yield chunk


class AlpineConsole:
    def __init__(self, services: StudioServices, terminal_id: str) -> None:
        self.services = services
        self.terminal_id = terminal_id

    async def send(self, data: str) -> None:
        await self.services.terminals.write_user_input(self.terminal_id, data + "\r")

    async def wait_for(self, pattern: str, *, seconds: float = 240) -> re.Match[str]:
        output = ""
        try:
            async with asyncio.timeout(seconds):
                while True:
                    output = self.services.terminals.read_output(self.terminal_id)
                    match = re.search(pattern, output, flags=re.MULTILINE)
                    if match is not None:
                        return match
                    assert self.services.terminals.get(self.terminal_id).status == "running", output
                    await asyncio.sleep(0.2)
        except TimeoutError:
            pytest.fail(f"Guest output did not match {pattern!r}:\n{output}")

    async def login(self, *, installed: bool = False) -> None:
        await self.wait_for(r"localhost login:")
        await self.send("root")
        if installed:
            await self.wait_for(r"Password:", seconds=45)
            await self.send(GUEST_PASSWORD)
        await self.wait_for(r"localhost:~#", seconds=45)

    async def run(self, command: str, *, seconds: float = 60) -> None:
        token = uuid.uuid4().hex[:10]
        await self.send(f"{command}; printf '\\n%s%s:%s\\n' SSD {token} \"$?\"")
        match = await self.wait_for(rf"^SSD{token}:(\d+)", seconds=seconds)
        assert match[1] == "0", self.services.terminals.read_output(self.terminal_id)


async def _assert_vnc(
    services: StudioServices, environment_id: str, vm_id: str, version: str | None = None
) -> None:
    async with services.vms.open_graphics(environment_id, vm_id, version) as pipe:
        async with asyncio.timeout(25):
            assert await pipe.stdout.readexactly(12) == b"RFB 003.008\n"
            await pipe.write(b"RFB 003.008\n")
            assert await pipe.stdout.readexactly(2) == b"\x01\x01"
            await pipe.write(b"\x01")
            assert await pipe.stdout.readexactly(4) == b"\0" * 4
            await pipe.write(b"\x01")
            header = await pipe.stdout.readexactly(24)
            assert int.from_bytes(header[:2], "big") > 0
            assert int.from_bytes(header[2:4], "big") > 0


async def _wait_for_shutdown(services: StudioServices, environment_id: str) -> VmStatus:
    state = None
    try:
        async with asyncio.timeout(120):
            while True:
                state = await services.vms.status(environment_id)
                if state.state == "stopped":
                    return state
                # QMP can disconnect while QEMU is still releasing its process lock.
                await asyncio.sleep(0.5)
    except TimeoutError:
        pytest.fail(f"Guest did not shut down: {state}")


async def _install_alpine(services: StudioServices, vm_id: str) -> None:
    terminal = await services.vms.console(WSL_ID, vm_id)
    guest = AlpineConsole(services, terminal.id)
    await guest.login()
    await _assert_vnc(services, WSL_ID, vm_id)
    await guest.run('test "$(ls /sys/class/net)" = lo && test -b /dev/vda && test -b /dev/sr0')
    await guest.run(
        f"printf 'root:%s\\n' {GUEST_PASSWORD} | chpasswd && rc-update add acpid default"
    )
    await guest.run("ERASE_DISKS=/dev/vda setup-disk -q -m sys -s 0 /dev/vda", seconds=420)
    # The live guest uses the CD for both APKs and its loop-mounted kernel modules.
    await guest.run("rc-service modloop stop && umount /media/cdrom && rc-service acpid start")


async def test_persistent_alpine_wsl_install_and_ssh_recovery(
    alpine_iso: Path,
    wsl_host: WslHost,
    wsl_sshd: tuple[WslSshd, str, Path],
    ssh_keys: SshKeys,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server, user, config = wsl_sshd
    _isolate_launch(monkeypatch, wsl_host, ssh_config=config)
    data_dir = tmp_path / "studio-data"
    vm_root = wsl_host.home / ".local/share/ssd-studio/vm"
    studio = create_services(data_dir)
    try:
        info = await asyncio.to_thread(alpine_iso.stat)
        upload = await studio.vms.upload_iso(
            WSL_ID, ALPINE_ISO, info.st_size, _iso_chunks(alpine_iso)
        )
        assert upload.name == ALPINE_ISO and upload.sha256 == ALPINE_SHA256
        iso = vm_root / "iso" / ALPINE_ISO
        assert wsl_host.run("sha256sum", str(iso)).split()[0] == ALPINE_SHA256
        ssh = studio.environments.create_ssh_host(
            SshHostSpec(
                name="VM live integration",
                host="127.0.0.1",
                port=server.port,
                user=user,
                identity_file=str(ssh_keys.client_path),
                remote_shell="posix",
            )
        )
        ssh_id = f"ssh:{ssh.id}"
        created = await studio.vms.create_machine(
            WSL_ID,
            {
                "name": "Alpine offline install",
                "iso": ALPINE_ISO,
                "boot": "iso",
                "memory_mb": 1024,
                "cpus": 1,
                "disk_gb": 2,
            },
        )
        assert created.state == "stopped" and len(created.machines) == 1, created.message
        assert created.isos == [ALPINE_ISO] and created.qemu_img and created.graphics
        machine_id = created.machines[0].machine_id
        machine: VmPayload = {"machine_id": machine_id}
        running = await studio.vms.start_machine(WSL_ID, machine)
        vm_id = running.vm_id
        assert running.state == "running" and vm_id and running.machine_id == machine_id, running
        assert running.iso == ALPINE_ISO and running.image is None
        await _assert_vnc(studio, WSL_ID, vm_id)
        with pytest.raises(ConflictError):
            await studio.vms.delete_machine(WSL_ID, {**machine, "confirmed": True})
        await _install_alpine(studio, vm_id)
        ejected = await studio.vms.power(WSL_ID, {"vm_id": vm_id, "action": "eject"})
        assert ejected.state == "running" and ejected.iso is None, ejected.message
        assert ejected.machines[0].boot == "disk" and ejected.machines[0].iso is None
        await studio.vms.power(WSL_ID, {"vm_id": vm_id, "action": "shutdown"})
        await _wait_for_shutdown(studio, WSL_ID)

        running = await studio.vms.start_machine(WSL_ID, machine)
        disk_vm_id = running.vm_id
        assert running.state == "running" and disk_vm_id and disk_vm_id != vm_id, running
        terminal = await studio.vms.console(WSL_ID, disk_vm_id)
        guest = AlpineConsole(studio, terminal.id)
        await guest.login(installed=True)
        await guest.run("grep -Eq '^/dev/vda[0-9]+ / ext4 ' /proc/mounts")
        await guest.run(
            'test "$(ls /sys/class/net)" = lo && ! grep -Eq " (9p|virtiofs) " /proc/mounts'
        )
        await guest.run("echo ssd-studio-persistent > /root/ssd-live.txt && sync")

        await studio.aclose()
        studio = create_services(data_dir)
        version = next(t.target_version for t in studio.vms.targets() if t.id == ssh_id)
        recovered = await studio.vms.status(ssh_id)
        assert recovered.state == "running" and recovered.vm_id == disk_vm_id, recovered.message
        assert recovered.machine_id == machine_id and recovered.iso is None
        with pytest.raises(ConflictError):
            await studio.vms.start_machine(ssh_id, machine, version)
        await _assert_vnc(studio, ssh_id, disk_vm_id, version)
        await server.stop()
        assert (await studio.vms.status(ssh_id)).state == "unknown"
        assert (await studio.vms.start_machine(ssh_id, machine, version)).state == "unknown"
        await server.start()
        assert (await studio.vms.status(ssh_id)).vm_id == disk_vm_id

        reconnected = await studio.vms.console(ssh_id, disk_vm_id, target_version=version)
        assert reconnected.id != terminal.id
        guest = AlpineConsole(studio, reconnected.id)
        await guest.run("grep -qx ssd-studio-persistent /root/ssd-live.txt")
        await studio.vms.power(ssh_id, {"vm_id": disk_vm_id, "action": "shutdown"}, version)
        await _wait_for_shutdown(studio, ssh_id)

        restarted = await studio.vms.start_machine(ssh_id, machine, version)
        restart_id = restarted.vm_id
        assert restarted.state == "running" and restart_id and restart_id != disk_vm_id, restarted
        terminal = await studio.vms.console(ssh_id, restart_id, target_version=version)
        guest = AlpineConsole(studio, terminal.id)
        await guest.login(installed=True)
        await guest.run("grep -qx ssd-studio-persistent /root/ssd-live.txt")
        await studio.vms.power(ssh_id, {"vm_id": restart_id, "action": "shutdown"}, version)
        await _wait_for_shutdown(studio, ssh_id)
        deleted = await studio.vms.delete_machine(ssh_id, {**machine, "confirmed": True}, version)
        assert deleted.machines == [] and deleted.isos == [ALPINE_ISO]
        wsl_host.run("test", "!", "-e", str(vm_root / "machines" / machine_id))
        removed = await studio.vms.delete_iso(
            ssh_id, {"name": ALPINE_ISO, "confirmed": True}, version
        )
        assert removed.isos == []
    finally:
        try:
            await _cleanup_vm(studio)
        finally:
            await studio.aclose()


async def test_wsl_vm_storage_guards(
    wsl_host: WslHost, vm_studio: StudioServices, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_launch(monkeypatch, wsl_host)
    vms = vm_studio.vms
    root = wsl_host.home / ".local/share/ssd-studio/vm"
    iso = root / "iso"
    name = "installer,한글.ISO"

    async def chunks() -> AsyncIterator[bytes]:
        yield b"X" * 512
        yield b"\x00" * 512

    # 헬퍼에 짧은 본문과 잘못된 검증값을 전달한다. 어느 경우에도 공개 파일이 없다.
    _, launch = vms._launch(WSL_ID, "upload", {"name": name, "size": 1024})
    for body in (b"short", bytes(1024 + 32)):
        proc = await asyncio.create_subprocess_exec(
            *launch.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )
        output, _ = await asyncio.wait_for(proc.communicate(body), 15)
        assert b'"conflict"' in output
        assert not wsl_host.run("ls", "-A", str(iso))

    assert (await vms.upload_iso(WSL_ID, name, 1024, chunks())).name == name
    with pytest.raises(ConflictError):
        await vms.upload_iso(WSL_ID, name, 1024, chunks())
    wsl_host.run("ln", "-s", str(iso / name), str(iso / "link.iso"))
    wsl_host.run("mkfifo", str(iso / "pipe.iso"))
    wsl_host.run("ln", str(iso / name), str(iso / "hard.iso"))
    assert (await vms.status(WSL_ID)).isos == []
    wsl_host.run("unlink", str(iso / "hard.iso"))

    config: VmPayload = {
        "name": "first",
        "iso": name,
        "boot": "iso",
        "cpus": 1,
        "disk_gb": 1,
        "memory_mb": 512,
    }
    first = await vms.create_machine(WSL_ID, config)
    assert first.isos == [name] and len(first.machines) == 1, first.message
    machine_id = first.machines[0].machine_id
    folder = root / "machines" / machine_id
    disk = folder / "disk.qcow2"
    assert int(wsl_host.run("stat", "-c", "%b", str(disk))) * 512 < 1024**3
    second = await vms.create_machine(WSL_ID, {**config, "name": "second"})
    assert len(second.machines) == 2 and second.machines[1].machine_id != machine_id
    with pytest.raises(ConflictError):
        await vms.delete_iso(WSL_ID, {"name": name, "confirmed": True})
    delete: VmPayload = {"machine_id": machine_id, "confirmed": True}
    wsl_host.run("touch", str(folder / "other"))
    with pytest.raises(ConflictError):
        await vms.delete_machine(WSL_ID, delete)
    wsl_host.run("unlink", str(folder / "other"))
    wsl_host.run("ln", str(disk), str(folder / "copy"))
    with pytest.raises(ConflictError):
        await vms.delete_machine(WSL_ID, delete)
    wsl_host.run("unlink", str(folder / "copy"))

    # backing_file_offset와 incompatible_features.external_data_file을 각각 변조한다.
    def change(offset: int, value: int) -> None:
        wsl_host.run(
            "dd", f"of={disk}", "bs=1", f"seek={offset}", "conv=notrunc", data=bytes([value])
        )

    try:
        for offset, value in [(14, 1), (79, 4)]:
            change(offset, value)
            with pytest.raises(ConflictError, match="qcow2"):
                await vms.start_machine(WSL_ID, {"machine_id": machine_id})
            change(offset, 0)
        state = await vms.start_machine(WSL_ID, {"machine_id": machine_id})
        assert state.vm_id and state.iso == name, state.message
        with pytest.raises(ConflictError):
            await vms.stop(WSL_ID, state.vm_id)
        with pytest.raises(ConflictError):
            await vms.update_machine(WSL_ID, {**config, "machine_id": machine_id})
        metadata = root / "run" / f"vm-{state.vm_id}" / "instance.json"
        previous = wsl_host.run("cat", str(metadata))
        try:
            wsl_host.write(metadata, previous.replace(machine_id, second.machines[1].machine_id))
            assert (await vms.status(WSL_ID)).state == "unknown"
            assert (await vms.delete_machine(WSL_ID, delete)).state == "unknown"
        finally:
            wsl_host.write(metadata, previous)
        assert (await vms.status(WSL_ID)).machine_id == machine_id
    finally:
        await _cleanup_vm(vm_studio)


async def test_wsl_parallel_start_and_partial_recovery(
    wsl_host: WslHost, vm_studio: StudioServices, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_launch(monkeypatch, wsl_host)
    vms = vm_studio.vms
    root = wsl_host.home / ".local/share/ssd-studio/vm/run"

    async def chunks():
        yield bytes(2048)

    name = (await vms.upload_iso(WSL_ID, "shared.iso", 2048, chunks())).name
    config: VmPayload = {
        "name": "A",
        "iso": name,
        "boot": "iso",
        "cpus": 1,
        "disk_gb": 1,
        "memory_mb": 256,
    }
    await vms.create_machine(WSL_ID, config)
    saved = await vms.create_machine(WSL_ID, {**config, "name": "B"})
    a: VmPayload = {"machine_id": saved.machines[0].machine_id}
    b: VmPayload = {"machine_id": saved.machines[1].machine_id}
    try:
        results = await asyncio.gather(
            vms.start_machine(WSL_ID, a), vms.start_machine(WSL_ID, a), return_exceptions=True
        )
        assert sum(isinstance(r, ConflictError) for r in results) == 1, results
        first = next(r.started_vm_id for r in results if isinstance(r, VmStatus))
        second = (await vms.start_machine(WSL_ID, b)).started_vm_id
        assert first and second and first != second
        metadata = root / f"vm-{first}" / "instance.json"
        previous = wsl_host.run("cat", str(metadata))
        try:
            wsl_host.write(metadata, previous.replace(first, second))
            partial = await vms.status(WSL_ID)
            assert partial.state == "unknown" and partial.vm_id is None
            assert {run.vm_id for run in partial.instances} == {None, second}
            assert (await vms.delete_machine(WSL_ID, {**a, "confirmed": True})).state == "unknown"
            terminal = await vms.console(WSL_ID, second)
            await vm_studio.terminals.close(terminal.id)
            with pytest.raises(ConflictError):
                await vms.power(WSL_ID, {"action": "reset", "vm_id": first, "confirmed": True})
        finally:
            wsl_host.write(metadata, previous)
        status = await vms.power(WSL_ID, {"action": "eject", "vm_id": first})
        assert {run.vm_id: run.iso for run in status.instances} == {first: None, second: name}
        with pytest.raises(ConflictError):
            await vms.delete_iso(WSL_ID, {"name": name, "confirmed": True})
    finally:
        for run in (await vms.status(WSL_ID)).instances:
            if run.vm_id:
                await vms.power(WSL_ID, {"action": "force", "vm_id": run.vm_id, "confirmed": True})
