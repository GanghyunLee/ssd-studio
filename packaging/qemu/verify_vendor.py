"""State-dependent vendor replies on a diskless QEMU qtest machine."""

import sys

from verify import MIB, Controller, image, machine, rule


def verify_send_payload(executable):
    # The sole difference is at the end of the last PRP page.
    data = bytes(range(256)) * (MIB // 256)
    retry = data[:-1] + b"\x00"
    profile = image(
        rule(0xC1, 1, 42, MIB, payload=data, result=17),
        rule(0xC1, 1, 42, MIB, payload=retry, status=0x4102, result=23),
        v2=True,
    )
    with machine(executable, profile) as proc:
        ctrl = Controller(proc)
        ctrl.admin(0xC1, 1, 42, payload=data, dw0=17)
        ctrl.admin(0xC1, 1, 42, payload=retry, status=0x4102, dw0=23)
        ctrl.admin(0xC1, 1, 42, payload=data[:-1] + b"\x01", status=7)


def verify_vendor(executable):
    first = rule(0xC2, 1, 2, 4, data=b"lock", result=7, off=1)
    second = rule(0xC2, 1, 2, 4, data=b"open", result=8, off=2)
    unlock = rule(0xC1, 1, 3, 2, payload=b"ok", result=0, off=1 | (2 << 32))
    reset = rule(0xC0, 1, 4, 0, result=0, off=1 << 32)
    with machine(executable, image(first, second, unlock, reset, v2=True)) as proc:
        ctrl = Controller(proc)
        ctrl.admin(0xC2, 1, 2, data=b"lock", dw0=7)
        ctrl.admin(0xC1, 1, 3, payload=b"no", status=7)
        ctrl.admin(0xC2, 1, 2, data=b"lock", dw0=7)
        ctrl.admin(0xC1, 1, 3, payload=b"ok")
        ctrl.admin(0xC2, 1, 2, data=b"open", dw0=8)
        ctrl.admin(0xC1, 1, 3, payload=b"ok", status=7)
        ctrl.admin(0xC0, 1, 4)
        ctrl.admin(0xC2, 1, 2, data=b"lock", dw0=7)
    for guard in (0, 1, 65537):
        conflict = rule(0xC2, 1, 2, 4, data=b"test", result=0, off=guard)
        with machine(executable, image(first, conflict, v2=True)) as proc:
            assert proc.wait(timeout=5) != 0
            assert "invalid or incomplete" in proc.stderr.read()


if __name__ == "__main__":
    verify_send_payload(sys.argv[1])
    verify_vendor(sys.argv[1])
    print("NVMe vendor state checks passed")
