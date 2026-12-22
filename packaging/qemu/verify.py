"""Exercise real NVMe admin SQ/CQ entries on a diskless QEMU qtest machine."""

import signal
import struct
import subprocess
import sys
import tempfile
from contextlib import contextmanager

BAR = 0xE0000000
SQ, CQ, DATA = 0x100000, 0x101000, 0x102000
IDENTIFY = bytes(range(256)) * 16
SMART = bytes(reversed(range(256))) * 2
MAX_LOG = b"".join(bytes([i]) * 4096 for i in range(16))
ALL = 0xFFFFFFFF


def rule(op, ns, dw10, length, *, off=0, payload=b"", data=b"", status=0):
    return (
        struct.pack(
            "<8IQ4I", op, ns, dw10, 0, 0, 0, 0, 0, off, length, status, len(payload), len(data)
        )
        + payload
        + data
    )


def image(*rules):
    return struct.pack("<8sI", b"SSDFDR01", len(rules)) + b"".join(rules)


@contextmanager
def machine(executable, profile):
    with tempfile.TemporaryFile() as file:
        device = "nvme,drive=stub,serial=STUDIO,addr=04.0"
        if profile is not None:
            file.write(profile)
            file.flush()
            device += f",ssd-profile=/proc/self/fd/{file.fileno()}"
        args = [
            executable,
            "-machine",
            "q35,accel=qtest",
            "-display",
            "none",
            "-nodefaults",
            "-blockdev",
            "driver=null-co,node-name=stub,size=1073741824,read-zeroes=on",
            "-device",
            device,
            "-qtest",
            "stdio",
            "-qtest-log",
            "none",
        ]
        with subprocess.Popen(
            args,
            pass_fds=(file.fileno(),),
            text=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ) as proc:
            try:
                yield proc
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()


class Controller:
    def __init__(self, proc):
        self.proc = proc
        self.index = 0
        # Map PCI BAR 0 and enable bus mastering at 00:04.0.
        self.call("outl 0xcf8 0x80002010")
        self.call(f"outl 0xcfc {BAR}")
        self.call("outl 0xcf8 0x80002004")
        self.call("outw 0xcfc 6")
        self.call(f"writel {BAR + 0x24} 0x1f001f")
        self.call(f"writeq {BAR + 0x28} {SQ}")
        self.call(f"writeq {BAR + 0x30} {CQ}")
        self.call(f"writel {BAR + 0x14} 0x460001")
        assert int(self.call(f"readl {BAR + 0x1C}"), 0) & 1

    def call(self, cmd):
        print(cmd, file=self.proc.stdin, flush=True)
        result = self.proc.stdout.readline().strip()
        if not result:
            raise RuntimeError(self.proc.stderr.read())
        assert result.startswith("OK"), (cmd, result)
        return result[2:].strip()

    def admin(self, op, ns, *cdw, payload=b"", status=0, data=None):
        idx = self.index
        self.index += 1
        length = max(len(data or b""), len(payload), 4096)
        prp2 = 0
        if length > 8192:
            prp2 = DATA + 65536
            pages = b"".join(struct.pack("<Q", DATA + i) for i in range(4096, length, 4096))
            self.call(f"write {prp2} {len(pages)} 0x{pages.hex()}")
        elif length > 4096:
            prp2 = DATA + 4096
        cmd = struct.pack(
            "<BBHIQQQQ6I", op, 0, idx, ns, 0, 0, DATA, prp2, *cdw, *([0] * (6 - len(cdw)))
        )
        self.call(f"memset {DATA} {length} 0")
        if payload:
            self.call(f"write {DATA} {len(payload)} 0x{payload.hex()}")
        self.call(f"write {SQ + idx * 64} 64 0x{cmd.hex()}")
        self.call(f"writel {BAR + 0x1000} {idx + 1}")
        for _ in range(100):
            self.call("clock_step 10000")
            result = int(self.call(f"readl {CQ + idx * 16 + 12}"), 0)
            if result & 0x10000:
                break
        assert result == (status << 17) | 0x10000 | idx, (idx, status, hex(result))
        self.call(f"writel {BAR + 0x1004} {idx + 1}")
        if data is not None:
            assert self.call(f"read {DATA} {len(data)}") == "0x" + data.hex()


def verify(executable):
    identify = rule(6, 0, 1, 4096, data=IDENTIFY)
    profile = image(
        identify,
        rule(2, ALL, 2, 512, data=SMART),
        rule(2, ALL, 3, 4, off=2**32 + 4, data=b"TEST"),
        rule(2, ALL, 5, 65536, data=MAX_LOG),
        rule(129, 0, 1, 4, payload=b"ABCD", status=0x4102),
        rule(129, 0, 1, 4, payload=b"EFGH"),
        rule(130, 0, 1, 4, data=b"RESP"),
    )
    for invalid in (
        profile[:-1],
        profile + b"?",
        image(identify, identify),
        image(),
        image(rule(2, ALL, 2, 4, data=b"X")),
        image(rule(129, 0, 1, ALL, status=0)),
        image(rule(130, 0, 1, 4, status=0x8000)),
    ):
        with machine(executable, invalid) as proc:
            assert proc.wait(timeout=5) == 1
            assert "invalid or incomplete NVMe ssd-profile" in proc.stderr.read()

    with machine(executable, profile) as proc:
        dev = Controller(proc)
        dev.admin(6, 0, 1, data=IDENTIFY)
        dev.admin(6, 1, 0, data=struct.pack("<Q", 2**21))  # Default Identify Namespace
        dev.admin(10, 0, 7)  # Default Get Features, Number of Queues
        dev.admin(2, ALL, 127 << 16 | 2, data=SMART)
        dev.admin(2, ALL, 3, 0, 4, 1, data=b"TEST")
        dev.admin(2, ALL, 3, 0, 4, 0, status=7)
        dev.admin(2, ALL, 16383 << 16 | 5, data=MAX_LOG)
        dev.admin(2, ALL, 127 << 16 | 2, 1, status=7)
        dev.admin(129, 0, 1, 4, payload=b"ABCD", status=0x4102)
        dev.admin(129, 0, 1, 4, payload=b"EFGH")
        dev.admin(129, 0, 1, 4, payload=b"MISS", status=7)
        dev.admin(130, 0, 1, 4, data=b"RESP")
        dev.admin(130, 0, 1, ALL, status=7)
        dev.admin(0xFF, 0, status=7)

    with machine(executable, None) as proc:
        dev = Controller(proc)
        dev.admin(6, 0, 1, data=bytes.fromhex("361b f41a") + b"STUDIO")
        dev.admin(0xFF, 0, status=0x4001)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without Python optimization to enable verification")
    signal.alarm(30)
    verify(sys.argv[1])
    print("NVMe static response and default controller checks passed")
