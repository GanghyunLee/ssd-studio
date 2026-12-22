"""Opt-in Linux x86-64 guest test. No host block devices, guest network or root needed.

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
from pathlib import Path

KERNEL_SHA = "0c41150f2c75a1edf0456ffeb54880837fd9cba86cbf3a351c4a1c94b6ab7978"
MODLOOP_SHA = "37cd6d77a271f8b99e0e019a5998ccc6c498687be017603de4db59304a4e520b"
MODULES = "modules/6.18.60-0-virt/kernel/drivers/nvme/host"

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

int main(void) {
    if (getpid() != 1) return 1;
    mkdir("/dev", 0755);
    if (mount("devtmpfs", "/dev", "devtmpfs", 0, NULL)) return 1;
    int tty = open("/dev/console", O_RDWR);
    dup2(tty, 1);
    dup2(tty, 2);
    setbuf(stdout, NULL);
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
    int fd = open("/dev/nvme0", O_RDONLY);
    unsigned char identify[4096];
    struct nvme_admin_cmd identify_cmd = {
        .opcode=6, .cdw10=1, .addr=(unsigned long long)identify,
        .data_len=sizeof(identify), .timeout_ms=5000
    };
    if (ioctl(fd, NVME_IOCTL_ADMIN_CMD, &identify_cmd) || memcmp(identify+4, "FROZEN", 6))
        return 5;
    puts("Identify: FROZEN");
    unsigned char data[512], expected[512] = {[1]=39, [2]=1, [32]=171, [511]=240};
    struct nvme_admin_cmd cmd = {
        .opcode=2, .nsid=0xffffffff, .cdw10=(127 << 16) | 2,
        .addr=(unsigned long long)data, .data_len=sizeof(data), .timeout_ms=5000
    };
    for (int i = 0; i < 2; ++i) {
        memset(data, 0, sizeof(data));
        int status = ioctl(fd, NVME_IOCTL_ADMIN_CMD, &cmd);
        printf("SMART status=%d temperature=%d K\n", status, data[1] + (data[2] << 8));
        if (status || memcmp(data, expected, sizeof(data))) return 3;
    }
    cmd.cdw10 = (127 << 16) | 3;
    if (ioctl(fd, NVME_IOCTL_ADMIN_CMD, &cmd) != 7) return 4;
    puts("PASS: SMART repeated and undefined log aborted");
    reboot(RB_POWER_OFF);
    return 0;
}
"""


def _entry(name: str, data: bytes, ino: int) -> bytes:
    """One uncompressed initramfs newc entry."""
    fields = [ino, 0o100755, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(name) + 1, 0]
    header = ("070701" + "".join(f"{n:08x}" for n in fields) + name + "\0").encode()
    return header + bytes(-len(header) % 4) + data + bytes(-len(data) % 4)


def verify(executable: Path, kernel: Path, modloop: Path) -> None:
    if sys.platform != "linux" or os.geteuid() == 0:
        raise SystemExit("Use a non-root Linux account.")
    for path, digest in [(kernel, KERNEL_SHA), (modloop, MODLOOP_SHA)]:
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise SystemExit(f"Unexpected Alpine image: {path}")
    with tempfile.TemporaryDirectory() as home, tempfile.TemporaryFile(dir=home) as profile:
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
        profile.write(struct.pack("<8sI", b"SSDFDR01", 2))
        # Synthetic Identify Controller. Identify Namespace remains QEMU's own.
        identify = bytearray(4096)
        struct.pack_into("<HH", identify, 0, 0x1B36, 0x1AF4)
        identify[4:24] = b"FROZEN".ljust(20)
        identify[24:64] = b"Studio NVMe".ljust(40)
        identify[64:72] = b"1.0".ljust(8)
        identify[77] = 7  # MDTS
        struct.pack_into("<I", identify, 80, 0x10400)
        identify[512], identify[513], identify[516] = 0x66, 0x44, 1  # SQES, CQES, NN
        profile.write(struct.pack("<8IQ4I", 6, 0, 1, 0, 0, 0, 0, 0, 0, 4096, 0, 0, 4096))
        profile.write(identify)
        data = bytearray(512)
        data[1], data[2], data[32], data[511] = 39, 1, 171, 240
        profile.write(struct.pack("<8IQ4I", 2, 0xFFFFFFFF, 2, 0, 0, 0, 0, 0, 0, 512, 0, 0, 512))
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
        print(result.stdout.decode(errors="replace"))
        if (
            result.returncode
            or b"PASS: SMART repeated and undefined log aborted" not in result.stdout
        ):
            raise SystemExit("NVMe guest verification failed")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    verify(*(Path(arg).resolve() for arg in sys.argv[1:]))
