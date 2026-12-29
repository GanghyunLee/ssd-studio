"""Exercise real NVMe admin SQ/CQ entries on a diskless QEMU qtest machine."""

import signal
import struct
import subprocess
import sys
import tempfile
from contextlib import contextmanager

BAR = 0xE0000000
SQ, CQ, DATA = 0x100000, 0x101000, 0x102000
MIB = 1 << 20
PRP_LIST = DATA + MIB
IO_SQ, IO_CQ = PRP_LIST + 4096, PRP_LIST + 8192
IDENTIFY = bytes(range(256)) * 16
SMART = bytes(reversed(range(256))) * 2
MAX_LOG = b"".join(bytes([i]) * 4096 for i in range(16))
ALL = 0xFFFFFFFF


def rule(op, ns, dw10, length, *, off=0, payload=b"", data=b"", status=0, result=None):
    return (
        struct.pack(
            "<8IQ4I", op, ns, dw10, 0, 0, 0, 0, 0, off, length, status, len(payload), len(data)
        )
        + (b"" if result is None else struct.pack("<I", result))
        + payload
        + data
    )


def image(*rules, v2=False, serial=None):
    if serial is not None:
        return struct.pack("<8sI", b"SSDFDR03", len(rules)) + serial.ljust(20) + b"".join(rules)
    return struct.pack("<8sI", b"SSDFDR02" if v2 else b"SSDFDR01", len(rules)) + b"".join(rules)


@contextmanager
def machine(executable, profile, *, raw_wrapper=False):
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
            (
                "driver=raw,node-name=stub,file.driver=null-co,file.size=1073741824"
                if raw_wrapper
                else "driver=null-co,node-name=stub,size=1073741824,read-zeroes=on"
            ),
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
        self.io_index = 0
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

    def admin(self, op, ns, *cdw, **kwargs):
        self.command(0, op, ns, *cdw, **kwargs)

    def command(self, queue, op, ns, *cdw, payload=b"", status=0, data=None, prp=DATA, dw0=None):
        if queue:
            sq, cq, idx = IO_SQ, IO_CQ, self.io_index
            self.io_index += 1
        else:
            sq, cq, idx = SQ, CQ, self.index
            self.index += 1
        assert idx < 31
        length = max(len(data or b""), len(payload), 4096)
        assert length <= MIB
        prp2 = 0
        if length > 8192:
            prp2 = PRP_LIST
            pages = b"".join(struct.pack("<Q", DATA + i) for i in range(4096, length, 4096))
            self.call(f"write {prp2} {len(pages)} 0x{pages.hex()}")
        elif length > 4096:
            prp2 = DATA + 4096
        cmd = struct.pack(
            "<BBHIQQQQ6I", op, 0, idx, ns, 0, 0, prp, prp2, *cdw, *([0] * (6 - len(cdw)))
        )
        self.call(f"memset {DATA} {length} 0")
        if payload:
            self.call(f"write {DATA} {len(payload)} 0x{payload.hex()}")
        self.call(f"write {sq + idx * 64} 64 0x{cmd.hex()}")
        self.call(f"writel {BAR + 0x1000 + queue * 8} {idx + 1}")
        for _ in range(100):
            self.call("clock_step 10000")
            result = int(self.call(f"readl {cq + idx * 16 + 12}"), 0)
            if result & 0x10000:
                break
        assert result == (status << 17) | 0x10000 | idx, (idx, status, hex(result))
        if dw0 is not None:
            assert int(self.call(f"readl {cq + idx * 16}"), 0) == dw0
        self.call(f"writel {BAR + 0x1004 + queue * 8} {idx + 1}")
        if data is not None:
            assert self.call(f"read {DATA} {len(data)}") == "0x" + data.hex()


def verify(executable):
    help_text = subprocess.check_output([executable, "-device", "nvme,help"], timeout=5)
    assert b"ssd-profile-v2-1m=<bool>" in help_text
    assert b"ssd-profile-v3=<bool>" in help_text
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
        image(*(rule(2, ALL, 7, 4, off=i * 4, data=b"1234") for i in range(129))),
        image(*(rule(2, ALL, 7, 65536, off=i * 65536, data=MAX_LOG) for i in range(17))),
        image(rule(2, ALL, 7, 65540, status=7)),
        image(rule(2, ALL, 7, MIB + 4, status=7, result=0), v2=True),
        image(*(rule(0xC0, 0, i, 0, result=0) for i in range(16385)), v2=True),
        image(rule(0xC0, 0, 1, 0)),
        image(rule(0xC3, 0, 1, 0, result=0), v2=True),
        image(
            rule(0xC2, 0, 1, 4, data=b"DATA", result=0),
            rule(0xC2, 0, 1, 2, data=b"AB", result=0),
            v2=True,
        ),
    ):
        with machine(executable, invalid) as proc:
            assert proc.wait(timeout=5) == 1
            assert "invalid or incomplete NVMe ssd-profile" in proc.stderr.read()

    with machine(executable, profile) as proc:
        dev = Controller(proc)
        controller = bytearray(IDENTIFY)
        controller[78:80] = bytes(2)
        controller[93] |= 1
        controller[256] |= 10
        controller[257] &= ~1
        controller[261] |= 7
        controller[280:312] = (1 << 30).to_bytes(32, "little")
        struct.pack_into("<I", controller, 516, 1)
        controller[524] = 0
        dev.admin(6, 0, 1, data=controller)
        dev.admin(6, 1, 0, data=struct.pack("<Q", 2**21))  # Default Identify Namespace
        dev.admin(10, 0, 7)  # Default Get Features, Number of Queues
        dev.admin(2, ALL, 127 << 16 | 2, data=SMART)
        dev.admin(2, ALL, 3, 0, 4, 1, data=b"TEST")
        dev.admin(2, ALL, 3, 0, 4, 0, status=7)
        effects = bytearray(MAX_LOG)
        for opcode, flags in ((0x0D, 9), (0x15, 25), (0x80, 7)):
            struct.pack_into("<I", effects, opcode * 4, (2 << 16) | flags)
        dev.admin(2, ALL, 16383 << 16 | 5, data=effects)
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

    extended = image(
        rule(0xC0, 0, 1, 0, result=0xAABBCCDD),
        rule(0xC1, 0, 2, 4, payload=b"ABCD", result=1),
        rule(0xC1, 0, 2, 4, payload=b"ABCE", result=2),
        rule(0xC2, 0, 3, 4, data=b"DATA", result=3),
        rule(0xC2, 0, 4, 4, status=0x4102, result=4),
        rule(2, ALL, 2, 512, data=SMART, result=5),
        v2=True,
    )
    with machine(executable, extended) as proc:
        dev = Controller(proc)
        dev.admin(0xC0, 0, 1, dw0=0xAABBCCDD)
        dev.admin(0xC1, 0, 2, payload=b"ABCE", dw0=2)
        dev.admin(0xC1, 0, 2, payload=b"MISS", status=7)
        dev.admin(0xC2, 0, 3, data=b"DATA", dw0=3)
        dev.admin(0xC2, 0, 4, status=0x4102, dw0=4)
        dev.admin(0xC2, 0, 3, 1, status=7)
        dev.admin(2, ALL, 127 << 16 | 2, data=SMART, dw0=5)
        dev.admin(2, ALL, 3, status=7)
        dev.admin(6, 1, 0)

    verify_smart(executable)
    verify_namespaces(executable)
    verify_format(executable)
    verify_telemetry(executable)


def verify_namespaces(executable):
    identify = rule(6, 0, 1, 4096, data=IDENTIFY, result=0)
    serial = b"LAB,SSD-1"
    for invalid in (b" ", b"\x00", b"123\x7f"):
        with machine(executable, image(identify, serial=invalid)) as proc:
            assert proc.wait(timeout=5) == 1
    with machine(executable, image(identify, serial=serial)) as proc:
        dev = Controller(proc)
        dev.admin(6, 0, 1, data=IDENTIFY[:4] + serial.ljust(20) + IDENTIFY[24:64])
        ctrl = int(dev.call(f"readw {DATA + 78}"), 0)
        controllers = struct.pack("<HH", 1, ctrl).ljust(4096, b"\0")
        assert int(dev.call(f"readw {DATA + 256}"), 0) & 10 == 10
        dev.admin(2, ALL, 1023 << 16 | 5)
        for opcode in (0x0D, 0x15, 0x80):
            flags = int(dev.call(f"readl {DATA + 4 * opcode}"), 0)
            assert flags & 1 and (flags >> 16) & 3 == 2
        assert int(dev.call(f"readl {DATA + 4 * 0x7C}"), 0) == 0
        dev.admin(5, 0, 31 << 16 | 1, 1, prp=IO_CQ)
        dev.admin(1, 0, 31 << 16 | 1, 1 << 16 | 1, prp=IO_SQ)
        dev.command(1, 1, 1, 0, 0, 7, payload=b"W" * 4096)
        dev.admin(0x0D, 2, 1, status=0x400B)
        dev.admin(0x0D, 1, 1)
        dev.admin(6, 0, 1)
        assert int(dev.call(f"readq {DATA + 296}"), 0) == 1 << 30
        dev.admin(6, 0, 2, data=bytes(8))
        dev.admin(6, 0, 0x10, data=bytes(8))
        dev.admin(6, ALL, 0, data=bytes(24))
        assert int(dev.call(f"readb {DATA + 146}"), 0) == 12
        dev.admin(0x80, 1, 4, status=0x400B)
        dev.admin(0x0D, 1, 1, status=0x400B)
        dev.command(1, 2, 1, status=0x4002)
        dev.admin(2, ALL, 1023 << 16 | 4, data=struct.pack("<II", 1, 0))
        dev.admin(2, ALL, 1023 << 16 | 4, data=bytes(8))

        def create(blocks, lbaf=4, status=0):
            payload = struct.pack("<QQ10xB", blocks, blocks, lbaf).ljust(4096, b"\0")
            dev.admin(0x0D, 0, 0, payload=payload, status=status, dw0=0 if status else 1)

        create(2**18 + 1, status=0x4115)
        create(0, status=0x4002)
        create(1, 1, status=0x410A)
        create(2**17)
        create(2**17, status=0x4116)
        dev.admin(6, 0, 2, data=bytes(8))
        dev.admin(6, 0, 0x10, data=struct.pack("<II", 1, 0))
        dev.admin(6, 1, 0x11, data=struct.pack("<Q", 2**17))
        dev.admin(0x15, 1, 0, payload=bytes(4096), status=0x411C)
        dev.admin(0x15, 1, 0, payload=controllers)
        dev.admin(6, 1, 0, data=struct.pack("<Q", 2**17))
        dev.command(1, 2, 1, 2**17 - 1)
        dev.command(1, 2, 1, 2**17, status=0x4080)
        dev.admin(0x80, 1, 0)
        dev.admin(6, 1, 0, data=struct.pack("<Q", 2**20))
        dev.admin(0x15, 1, 1, payload=controllers)
        dev.admin(0x0D, 1, 1)
        dev.admin(2, ALL, 15 << 16 | 2, 0, 32, data=struct.pack("<Q8x", 1) * 4)

    # No Identify or SMART records. Exercise the native identity and counters.
    profile = image(rule(0xC0, 0, 1, 0, result=0), serial=serial)
    with machine(executable, profile) as proc:
        dev = Controller(proc)
        dev.admin(6, 0, 1, data=bytes.fromhex("361b f41a") + serial.ljust(20))
        dev.admin(5, 0, 31 << 16 | 1, 1, prp=IO_CQ)
        dev.admin(1, 0, 31 << 16 | 1, 1 << 16 | 1, prp=IO_SQ)
        dev.admin(0x80, 1, 4)
        dev.command(1, 2, 1, 0, 0, 124, data=bytes(512000))
        dev.command(1, 2, 1)
        dev.command(1, 1, 1, payload=b"W" * 4096)
        for nsid in (1, ALL):
            dev.admin(
                2,
                nsid,
                15 << 16 | 0x8002,
                0,
                32,
                data=struct.pack("<Q8x", 2)
                + struct.pack("<Q8x", 1)
                + struct.pack("<Q8x", 2)
                + struct.pack("<Q8x", 1),
            )


def verify_telemetry(executable):
    # NUMD=0x3ffff uses both CDW10 and CDW11. Check every byte through PRPs.
    telemetry = b"".join(bytes([i]) * 4096 for i in range(256))
    large_page = rule(2, ALL, 7, MIB, off=MIB, data=telemetry, result=0)
    with machine(executable, image(large_page, v2=True)) as proc:
        dev = Controller(proc)
        dev.admin(6, 0, 1)
        assert int(dev.call(f"readb {DATA + 77}"), 0) >= 8
        dev.admin(2, ALL, 0xFFFF0007, 3, MIB, data=telemetry)
        dev.admin(2, ALL, 0xFFFF0007, 0, MIB, status=7)
        dev.admin(2, ALL, 7, 4, MIB, status=7)
    captured = bytearray(4096)
    captured[77] = 6
    identify = rule(6, 0, 1, 4096, data=bytes(captured), result=0)
    with machine(executable, image(large_page, identify, v2=True)) as proc:
        dev = Controller(proc)
        dev.admin(6, 0, 1)
        assert int(dev.call(f"readb {DATA + 77}"), 0) == 6

    # Interleave 8192 vendor reads and 8192 telemetry pages, each 4 KiB.
    def page(i):
        return struct.pack("<I", i) * 1024

    rules = []
    for i in reversed(range(8192)):
        rules.append(rule(0xC2, 1, i, 4096, data=page(i), result=i))
        rules.append(rule(2, ALL, 7, 4096, off=i * 4096, data=page(i + 8192), result=0))
    with machine(executable, image(*rules, v2=True)) as proc:
        dev = Controller(proc)
        for i in (0, 1, 255, 256, 4096, 8191):
            dev.admin(0xC2, 1, i, data=page(i), dw0=i)
            dev.admin(2, ALL, 1023 << 16 | 7, 0, i * 4096, data=page(i + 8192))
        dev.admin(0xC2, 1, 8192, status=7)
        dev.admin(2, ALL, 1023 << 16 | 7, 0, 8192 * 4096, status=7)

    rules[0] = rule(0xC2, 1, 8191, 4097, data=page(8191) + b"!", result=8191)
    with machine(executable, image(*rules, v2=True)) as proc:
        assert proc.wait(timeout=5) == 1
        assert "invalid or incomplete NVMe ssd-profile" in proc.stderr.read()


def verify_format(executable):
    # Captured namespace geometry and lists must not override the new format.
    profile = image(
        rule(6, 0, 1, 4096, data=bytes(4096)),
        rule(6, 1, 0, 4096, data=IDENTIFY),
        rule(6, 0, 2, 4096, data=IDENTIFY),
    )
    with machine(executable, profile) as proc:
        dev = Controller(proc)

        def geometry(lbaf):
            blocks = 2**18 if lbaf == 4 else 2**21
            dev.admin(6, 1, 0, data=struct.pack("<QQQ", blocks, blocks, blocks))
            assert int(dev.call(f"readb {DATA + 26}"), 0) == lbaf
            assert int(dev.call(f"readb {DATA + 130 + lbaf * 4}"), 0) == (12 if lbaf else 9)

        dev.admin(6, 0, 1)
        assert int(dev.call(f"readw {DATA + 256}"), 0) & 2
        dev.admin(6, 0, 2, data=struct.pack("<II", 1, 0))
        dev.admin(9, 0, 0x0B, 1)
        dev.admin(10, 0, 0x0B, dw0=1)
        dev.admin(9, 0, 0x0B, 0)
        dev.admin(10, 0, 0x0B, dw0=0)
        geometry(0)
        dev.admin(0x80, 1, 4)
        geometry(4)
        for unsupported in (1, 0x10, 0x20, 0x200, 0x1000):
            dev.admin(0x80, 1, unsupported, status=0x410A)
        dev.admin(0x80, 2, 0, status=0x400B)
        geometry(4)
        dev.admin(0x80, ALL, 0)
        geometry(0)

    # Withhold the CQ head update. Only one completion fits, so the second
    # request must remain pending and block changes to the namespace.
    with machine(executable, profile) as proc:
        dev = Controller(proc)
        dev.admin(5, 0, 1 << 16 | 1, 1, prp=IO_CQ)
        dev.admin(1, 0, 3 << 16 | 1, 1 << 16 | 1, prp=IO_SQ)
        for cid in (0, 1):
            read = struct.pack("<BBHI16xQ32x", 2, 0, cid, 1, DATA)
            dev.call(f"write {IO_SQ + 64 * cid} 64 0x{read.hex()}")
        dev.call(f"writel {BAR + 0x1008} 2")
        dev.call("clock_step 100000")
        dev.admin(0x80, 1, 4, status=0x400C)
        dev.admin(0x0D, 1, 1, status=0x400C)
        dev.admin(0x15, 1, 1, status=0x400C)
        dev.call(f"writel {BAR + 0x100C} 1")
        dev.call("clock_step 100000")
        dev.admin(0x80, 1, 4)

    # Raw wrapper over a disposable null-co node, no host drives involved.
    with machine(executable, profile, raw_wrapper=True) as proc:
        dev = Controller(proc)
        dev.admin(6, 0, 1)
        assert not int(dev.call(f"readw {DATA + 256}"), 0) & 2
        dev.admin(0x80, 1, 4, status=0x4001)
        dev.admin(0x0D, 1, 1, status=0x4001)
        dev.admin(0x15, 1, 1, status=0x4001)


def verify_smart(executable):
    for length in (4, 512):
        captured = b"\x01" + bytes(length - 1)
        with machine(executable, image(rule(2, ALL, 2, length, data=captured))) as proc:
            dev = Controller(proc)
            dev.admin(9, 0, 4, 1)
            dev.admin(2, ALL, (length // 4 - 1) << 16 | 2, data=b"\x03" + captured[1:])
            dev.admin(9, 0, 4, 400)
            dev.admin(2, ALL, (length // 4 - 1) << 16 | 2, data=captured)

    legacy = image(
        rule(2, 7, 2, 512, data=SMART, result=42),
        rule(2, 0, 2, 4, data=b"ZERO", result=7),
        rule(2, 1, 2, 512, data=SMART, result=0),
        rule(2, ALL, 5, 8, off=48, data=b"KEEP" + bytes(4), result=13),
        v2=True,
    )
    with machine(executable, legacy) as proc:
        dev = Controller(proc)
        dev.admin(2, ALL, 1 << 16 | 5, 0, 48, data=b"KEEP" + struct.pack("<I", 0x20009), dw0=13)
        dev.admin(2, 7, 127 << 16 | 2, data=SMART, dw0=42)
        dev.admin(2, 0, 2, data=b"ZERO", dw0=7)
        dev.admin(2, 7, 2, status=0x400B)
        dev.admin(0x0D, 1, 1)
        dev.admin(2, 1, 127 << 16 | 2, status=0x400B)
        dev.admin(2, 7, 127 << 16 | 2, data=SMART, dw0=42)

    partial = rule(2, ALL, 2, 16, off=64, data=(17).to_bytes(16, "little"), result=3)
    with machine(executable, image(partial, v2=True)) as proc:
        dev = Controller(proc)
        dev.admin(5, 0, 31 << 16 | 1, 1, prp=IO_CQ)
        dev.admin(1, 0, 31 << 16 | 1, 1 << 16 | 1, prp=IO_SQ)
        dev.command(1, 2, 1)
        dev.admin(2, ALL, 3 << 16 | 2, 0, 64, data=(18).to_bytes(16, "little"), dw0=3)
        dev.admin(9, 0, 4, 1)  # Set a high temperature threshold of 1 K.
        dev.admin(2, ALL, 2, data=b"\x02")

    saved = rule(2, ALL, 2, 512, status=2, payload=SMART, result=11)
    other = rule(2, ALL, 0x8002, 512, data=bytes(512), result=23)
    for invalid in (
        image(rule(2, ALL, 2, 512, status=2, payload=SMART)),
        image(rule(2, ALL, 3, 512, status=2, payload=SMART, result=0), v2=True),
        image(rule(2, ALL, 2, 512, status=2, payload=SMART, off=4, result=0), v2=True),
        image(rule(2, ALL, 2, 4, status=2, payload=b"abcd", result=0), v2=True),
        image(rule(2, ALL, 2, 512, status=2, payload=SMART[:-1], result=0), v2=True),
        image(rule(2, ALL, 2, 512, payload=SMART, data=SMART, result=0), v2=True),
        image(saved, rule(2, ALL, 2, 512, status=2, result=2), v2=True),
        image(saved, rule(2, ALL, 2, 512, status=2, payload=bytes(512), result=1), v2=True),
    ):
        with machine(executable, invalid) as proc:
            assert proc.wait(timeout=5) == 1
            assert "invalid or incomplete NVMe ssd-profile" in proc.stderr.read()
    for records, expected in (
        ((saved,), SMART),
        ((other, saved), SMART),
        ((saved, other), bytes(512)),
    ):
        with machine(executable, image(*records, v2=True)) as proc:
            dev = Controller(proc)
            dev.admin(2, ALL, 127 << 16 | 2, status=2, dw0=11)
            dev.admin(2, ALL, 127 << 16 | 0x8002, data=expected, dw0=23 if other in records else 0)
            baseline_dw0 = 23 if records[-1] == other else 0
            dev.admin(2, ALL, 3 << 16 | 2, 0, 64, data=expected[64:80], dw0=baseline_dw0)
            dev.admin(5, 0, 31 << 16 | 1, 1, prp=IO_CQ)
            dev.admin(1, 0, 31 << 16 | 1, 1 << 16 | 1, prp=IO_SQ)
            dev.command(1, 2, 1, 0, 0, 7)
            reads = int.from_bytes(expected[64:80], "little") + 1
            dev.admin(2, ALL, 3 << 16 | 2, 0, 64, data=reads.to_bytes(16, "little"))
            dev.admin(2, ALL, 127 << 16 | 2, status=2, dw0=11)

    for last in (2, 0x8002):
        profile = image(
            rule(2, ALL, last ^ 0x8000, 512, data=bytes(512)),
            rule(2, ALL, last, 512, data=SMART),
        )
        with machine(executable, profile) as proc:
            dev = Controller(proc)
            for variant in (2, 0x8002):
                dev.admin(2, ALL, 127 << 16 | variant, data=SMART)
                dev.admin(2, ALL, 3 << 16 | variant, 0, 64, data=SMART[64:80])
                for off in (65, 66, 67):
                    dev.admin(2, ALL, 3 << 16 | variant, 0, off, status=7, data=bytes(16))

    profile = image(
        rule(2, ALL, 2, 512, data=SMART),
        rule(2, ALL, 0x8002, 512, status=2),
    )
    with machine(executable, profile) as proc:
        dev = Controller(proc)
        dev.admin(2, ALL, 127 << 16 | 0x8002, status=2)
        dev.admin(2, ALL, 3 << 16 | 0x8002, 0, 64, data=SMART[64:80])

    base = bytearray(512)
    struct.pack_into("<QQ", base, 64, 2**64 - 1, 1)
    profile = image(
        rule(2, ALL, 2, 512, data=bytes(base)),
        rule(2, ALL, 2, 4, off=64, status=2),
    )
    with machine(executable, profile) as proc:
        dev = Controller(proc)
        dev.admin(5, 0, 31 << 16 | 1, 1, prp=IO_CQ)
        dev.admin(1, 0, 31 << 16 | 1, 1 << 16 | 1, prp=IO_SQ)
        dev.admin(2, ALL, 127 << 16 | 2, data=base)
        dev.command(1, 2, 1, 0, 0, 7)
        dev.command(1, 2, 1, 8, 0, 7)
        dev.command(1, 1, 1, 0, 0, 7, payload=b"W" * 4096)
        dev.call("clock_step 3600000000000")
        struct.pack_into("<QQQQQQQQ", base, 32, 1, 0, 1, 0, 1, 2, 1, 0)
        struct.pack_into("<Q", base, 128, 1)
        dev.admin(2, ALL, 127 << 16 | 2, data=base)
        dev.admin(2, ALL, 15 << 16 | 0x8002, 0, 32, data=base[32:96])
        dev.admin(2, 1, 15 << 16 | 2, 0, 32, data=base[32:96])
        dev.admin(2, ALL, 2, 0, 64, status=2)
        dev.admin(2, ALL, 127 << 16 | 2, data=base)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without Python optimization to enable verification")
    signal.alarm(30)
    verify(sys.argv[1])
    print("NVMe profile, serial, namespace, telemetry, SMART and Format checks passed")
