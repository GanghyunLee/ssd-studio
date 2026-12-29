"""Opt-in Linux x86-64 guest test for two synthetic NVMe profiles.

No host block devices, guest network or root needed.

Prepare vmlinuz-virt and modloop-virt (Alpine 3.23.8 x86_64 netboot, 6.18.60-0-virt)
from https://dl-cdn.alpinelinux.org/alpine/v3.23/releases/x86_64/netboot/
or the corresponding alpine-netboot-3.23.8-x86_64.tar.gz release archive
and run on Linux with gcc, static libc, Linux UAPI headers and unsquashfs:

python3 tests/integration/verify_ssd_guest.py /path/to/qemu-system-x86_64-ssd \
    /path/to/vmlinuz-virt /path/to/modloop-virt
"""

from __future__ import annotations

import hashlib
import os
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

KERNEL_SHA = "0c41150f2c75a1edf0456ffeb54880837fd9cba86cbf3a351c4a1c94b6ab7978"
MODLOOP_SHA = "37cd6d77a271f8b99e0e019a5998ccc6c498687be017603de4db59304a4e520b"
MODULES = "modules/6.18.60-0-virt/kernel/drivers/nvme/host"


@dataclass(frozen=True)
class SyntheticProfile:
    name: str
    identify: bytes
    smart: bytes


def _synthetic_profile(name: str, temperature: int, marker: int) -> SyntheticProfile:
    # Keep the controller fields used by Linux compatible with QEMU's namespace.
    identify = bytearray(4096)
    struct.pack_into("<HH", identify, 0, 0x1B36, 0x1AF4)
    identify[4:24] = name.encode("ascii").ljust(20)
    identify[24:64] = b"Studio NVMe".ljust(40)
    identify[64:72] = b"1.0".ljust(8)
    identify[77] = 7  # MDTS
    struct.pack_into("<I", identify, 80, 0x10400)
    identify[93] = 1  # OAES namespace attribute changes.
    identify[256] = 10  # OACS Format NVM and Namespace Management.
    identify[261] = 7  # LPA per-namespace SMART, effects and offsets.
    struct.pack_into("<Q", identify, 280, 1 << 30)
    identify[512], identify[513], identify[516] = 0x66, 0x44, 1  # SQES, CQES, NN
    identify[-1] = marker  # Controller vendor-specific data
    smart = bytearray(512)
    struct.pack_into("<H", smart, 1, temperature)
    smart[32], smart[-1] = marker, marker
    return SyntheticProfile(name, bytes(identify), bytes(smart))


SYNTHETIC_PROFILES = (
    _synthetic_profile("synthetic-a", temperature=295, marker=0xAB),
    _synthetic_profile("synthetic-b", temperature=312, marker=0x4D),
)


# This binary only runs as the initramfs init inside the guest.
INIT = r"""
#include <fcntl.h>
#include <linux/fs.h>
#include <linux/nvme_ioctl.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/reboot.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

static void load(const char *name) {
    int fd = open(name, O_RDONLY);
    if (fd < 0 || syscall(SYS_finit_module, fd, "", 0) < 0) {
        perror(name);
        reboot(RB_POWER_OFF);
    }
    close(fd);
}

static void admin(int fd, const char *name, struct nvme_admin_cmd *cmd) {
    unsigned char *data = (unsigned char *)cmd->addr;
    memset(data, 0xa5, cmd->data_len);
    int status = ioctl(fd, NVME_IOCTL_ADMIN_CMD, cmd);
    if (status < 0) perror(name);
    printf("NVME %s %d", name, status);
    if (status == 0) {
        putchar(' ');
        for (unsigned int i = 0; i < cmd->data_len; ++i)
            printf("%02x", (unsigned int)data[i]);
    }
    putchar('\n');
}

int main(void) {
    if (getpid() != 1) return 1;
    mkdir("/dev", 0755);
    if (mount("devtmpfs", "/dev", "devtmpfs", 0, NULL)) return 1;
    int tty = open("/dev/console", O_RDWR);
    dup2(tty, 1);
    dup2(tty, 2);
    setvbuf(stdout, NULL, _IOLBF, BUFSIZ);
    load("/nvme-core.ko");
    load("/nvme.ko");
    int disk = -1;
    for (int i = 0; i < 100 && disk < 0; ++i) {
        usleep(100000);
        disk = open("/dev/nvme0n1", O_RDONLY);
    }
    unsigned long long size = 0;
    if (disk < 0 || ioctl(disk, BLKGETSIZE64, &size) || size != 1073741824ULL)
        return 2;
    printf("Linux guest /dev/nvme0n1: %llu bytes\n", size);
    int fd = open("/dev/nvme0", O_RDWR);
    unsigned char identify[4096];
    struct nvme_admin_cmd identify_cmd = {
        .opcode=6, .cdw10=1, .addr=(unsigned long long)identify,
        .data_len=sizeof(identify), .timeout_ms=5000
    };
    admin(fd, "identify", &identify_cmd);
    unsigned char data[512];
    struct nvme_admin_cmd cmd = {
        .opcode=2, .nsid=0xffffffff, .cdw10=(127 << 16) | 2,
        .addr=(unsigned long long)data, .data_len=sizeof(data), .timeout_ms=5000
    };
    admin(fd, "smart-1", &cmd);
    unsigned char block[4096];
    struct nvme_passthru_cmd read_cmd = {
        .opcode=2, .nsid=1, .cdw12=7, .addr=(unsigned long long)block,
        .data_len=sizeof(block), .timeout_ms=5000
    };
    if (ioctl(disk, NVME_IOCTL_IO_CMD, &read_cmd)) return 3;
    admin(fd, "smart-2", &cmd);
    admin(fd, "smart-3", &cmd);
    cmd.cdw10 = (127 << 16) | 3;
    admin(fd, "undefined-log", &cmd);
    close(disk);
    struct nvme_admin_cmd format = {
        .opcode=0x80, .nsid=1, .cdw10=4, .timeout_ms=5000
    };
    struct nvme_admin_cmd remove_ns = {
        .opcode=0x0d, .nsid=1, .cdw10=1, .timeout_ms=5000
    };
    int status = ioctl(fd, NVME_IOCTL_ADMIN_CMD, &format);
    identify_cmd.nsid = 1;
    identify_cmd.cdw10 = 0;
    if (!status) status = ioctl(fd, NVME_IOCTL_ADMIN_CMD, &identify_cmd);
    if (!status && identify[26] == 4 && identify[146] == 12) {
        status = ioctl(fd, NVME_IOCTL_ADMIN_CMD, &remove_ns);
        identify_cmd.nsid = 0;
        identify_cmd.cdw10 = 2;
        if (!status) admin(fd, "active-after-delete", &identify_cmd);
    }
    if (status) printf("Format or namespace command failed: %d\n", status);
    reboot(RB_POWER_OFF);
    return 0;
}
"""


def _entry(name: str, data: bytes, ino: int) -> bytes:
    """One uncompressed initramfs newc entry."""
    fields = [ino, 0o100755, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(name) + 1, 0]
    header = ("070701" + "".join(f"{n:08x}" for n in fields) + name + "\0").encode()
    return header + bytes(-len(header) % 4) + data + bytes(-len(data) % 4)


def _check_response(
    output: list[str], profile: str, command: str, label: str, expected: bytes | None
) -> bytes:
    prefix = f"NVME {label} "
    record = next((line[len(prefix) :] for line in output if line.startswith(prefix)), "")
    status, _, data = record.partition(" ")
    expected_status, status_name = (7, "Abort") if expected is None else (0, "Success")
    context = (
        f"{profile} {command}: expected completion status {expected_status} ({status_name}), "
        f"actual {status or 'missing'}"
    )
    if status != str(expected_status):
        raise SystemExit(context)
    if expected is None:
        return b""
    try:
        actual = bytes.fromhex(data)
    except ValueError as exc:
        raise SystemExit(f"{context}; invalid response hex") from exc
    if len(actual) != len(expected):
        raise SystemExit(f"{context}; expected {len(expected)} response bytes, got {len(actual)}")
    for offset, (wanted, received) in enumerate(zip(expected, actual, strict=True)):
        if label in {"smart-1", "smart-2"} and (32 <= offset < 48 or 64 <= offset < 80):
            continue  # Linux scans the partition table before init can issue SMART.
        if wanted != received:
            raise SystemExit(
                f"{context}; first differing byte at offset {offset:#x}, "
                f"expected {wanted:#04x}, got {received:#04x}"
            )
    return actual


def _verify_profile(
    executable: Path, kernel: Path, root: Path, env: dict[str, str], expected: SyntheticProfile
) -> None:
    with tempfile.TemporaryFile(dir=root) as profile:
        override = expected.name == "synthetic-b"
        profile.write(struct.pack("<8sI", b"SSDFDR03" if override else b"SSDFDR01", 2))
        controller = bytearray(expected.identify)
        if override:
            profile.write(controller[4:24])
            controller[4:24] = b"ORIGINAL".ljust(20)
        for opcode, nsid, cdw10, data in (
            (6, 0, 1, controller),
            (2, 0xFFFFFFFF, 2, expected.smart),
        ):
            profile.write(
                struct.pack(
                    "<8IQ4I", opcode, nsid, cdw10, 0, 0, 0, 0, 0, 0, len(data), 0, 0, len(data)
                )
            )
            if override:
                profile.write(bytes(4))  # SSDFDR03 result DW0
            profile.write(data)
        profile.flush()
        device = f"nvme,drive=stub,serial=STUDIO,ssd-profile=/proc/self/fd/{profile.fileno()}"
        args = [
            executable,
            "-machine",
            "q35,accel=tcg",
            "-cpu",
            "max",
            "-m",
            "512",
            "-nodefaults",
            "-no-reboot",
            "-nic",
            "none",
            "-display",
            "none",
            "-serial",
            "stdio",
            "-kernel",
            kernel,
            "-initrd",
            "initramfs",
            "-append",
            "console=ttyS0 panic=1 quiet",
            "-blockdev",
            "driver=null-co,node-name=stub,size=1073741824,read-zeroes=on",
            "-device",
            device,
        ]
        try:
            result = subprocess.run(
                args,
                cwd=root,
                env=env,
                stdin=subprocess.DEVNULL,
                pass_fds=(profile.fileno(),),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=90,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise SystemExit(f"{expected.name}: QEMU did not shut down within 90 seconds") from exc

    output = result.stdout.decode(errors="replace").splitlines()
    for line in output:
        if not line.startswith("NVME "):
            print(f"{expected.name}: {line}")
    _check_response(output, expected.name, "Identify Controller", "identify", expected.identify)
    first = _check_response(output, expected.name, "SMART/Health #1", "smart-1", expected.smart)
    second = _check_response(output, expected.name, "SMART/Health #2", "smart-2", expected.smart)
    _check_response(output, expected.name, "SMART/Health #3", "smart-3", second)
    units = [int.from_bytes(data[32:48], "little") for data in (expected.smart, first, second)]
    reads = [int.from_bytes(data[64:80], "little") for data in (first, second)]
    if not units[0] <= units[1] <= units[2] <= units[1] + 1 or reads[1] != reads[0] + 1:
        raise SystemExit(f"{expected.name}: invalid SMART counters {units=}, {reads=}")
    _check_response(output, expected.name, "Get Log Page (LID 0x03)", "undefined-log", None)
    _check_response(
        output, expected.name, "Format and Delete NS", "active-after-delete", bytes(4096)
    )
    if result.returncode:
        raise SystemExit(f"{expected.name}: QEMU exited with status {result.returncode}")
    print(f"{expected.name}: PASS (Identify, dynamic SMART {reads=}, Format, Delete NS)")


def verify(executable: Path, kernel: Path, modloop: Path) -> None:
    if sys.platform != "linux" or os.geteuid() == 0:
        raise SystemExit("Use a non-root Linux account.")
    for path, digest in [(kernel, KERNEL_SHA), (modloop, MODLOOP_SHA)]:
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise SystemExit(f"Unexpected Alpine image: {path}")
    with tempfile.TemporaryDirectory() as home:
        root = Path(home)
        env = {"HOME": home, "PATH": os.environ["PATH"], "TMPDIR": home}
        subprocess.run(
            ["gcc", "-static", "-Os", "-x", "c", "-", "-o", root / "init"],
            input=INIT.encode(),
            check=True,
            cwd=root,
            env=env,
        )
        archive = _entry("init", (root / "init").read_bytes(), 1)
        for index, name in enumerate(("nvme-core.ko", "nvme.ko"), start=2):
            module = subprocess.check_output(
                ["unsquashfs", "-cat", modloop, f"{MODULES}/{name}"], cwd=root, env=env
            )
            archive += _entry(name, module, index)
        (root / "initramfs").write_bytes(archive + _entry("TRAILER!!!", b"", 4))
        for profile in SYNTHETIC_PROFILES:
            _verify_profile(executable, kernel, root, env, profile)


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    verify(*(Path(arg).resolve() for arg in sys.argv[1:]))
