"""실제 WSL2 QEMU와 WSL Ubuntu의 임시 OpenSSH 서버를 검증한다.

PowerShell에서 `$env:SSD_STUDIO_VM_LIVE = "1"`을 설정하고
`uv run pytest tests/integration/test_vm_live.py`를 실행한다. Ubuntu WSL2,
QEMU x86_64, Python 3 및 GNU binutils가 있어야 한다. SSH 테스트는 OpenSSH
패키지를 임시 디렉터리에 내려받고 bubblewrap으로 실행한다.
"""

from __future__ import annotations

import asyncio
import os
import shlex
import socket
import subprocess
import sys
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
from ssd_studio.terminal import StateEvent
from ssd_studio.terminal.pty_pipe import PipeProcess

if TYPE_CHECKING:
    from conftest import SshKeys

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or os.environ.get("SSD_STUDIO_VM_LIVE") != "1",
    reason="실제 WSL2·QEMU 검증은 SSD_STUDIO_VM_LIVE=1로 명시할 때만 실행한다.",
)

IMAGE = "serial-echo.raw"
WSL_ID = "wsl:Ubuntu"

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
    terminal = await services.vms.console(environment_id, vm_id)
    assert terminal.vm_id == vm_id and terminal.environment.id == environment_id
    await _guest_reply(services, terminal.id, char)
    return terminal.id


async def _cleanup_vm(services: StudioServices) -> None:
    # The SSH fixture and the local WSL launcher address the same temporary HOME.
    for terminal in services.terminals.list():
        await services.terminals.close(terminal.id)
    state = await services.vms.status(WSL_ID)
    if state.state == "running":
        assert state.image == IMAGE and state.vm_id is not None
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
        run = wsl_host.home / ".local/share/ssd-studio/vm/run"
        assert wsl_host.run("stat", "-c", "%a", str(run)) == "700"
        for name in ("qmp.sock", "serial.sock"):
            wsl_host.run("test", "-S", str(run / name))
        metadata = run / "instance.json"
        previous = wsl_host.run("cat", str(metadata))
        try:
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
            with pytest.raises(ConflictError):
                await vm_studio.vms.start(WSL_ID, IMAGE)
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
    try:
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
        assert (await vm_studio.vms.stop(environment_id, vm_id)).state == "unknown"
        await server.start()
        recovered = await vm_studio.vms.status(environment_id)
        assert recovered.state == "running", recovered.message
        assert recovered.vm_id == vm_id
        with pytest.raises(ConflictError):
            await vm_studio.vms.start(environment_id, IMAGE, version)
        assert await _open_console(vm_studio, environment_id, vm_id, "y") != console
        assert (await vm_studio.vms.stop(environment_id, vm_id)).state == "stopped"
    finally:
        await _cleanup_vm(vm_studio)
