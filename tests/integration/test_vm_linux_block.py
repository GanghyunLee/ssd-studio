"""Opt-in QEMU test using a fresh, file-backed loop device in an isolated Linux lab.

Run with SSD_STUDIO_VM_LINUX_BLOCK_LIVE=1 and permission to set up a loop device.
No supplied disk path is accepted. This also runs with just the Python standard library.
"""

from __future__ import annotations

import errno
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch


@unittest.skipUnless(
    sys.platform == "linux" and os.environ.get("SSD_STUDIO_VM_LINUX_BLOCK_LIVE") == "1",
    "requires an isolated Linux lab with loop devices and QEMU",
)
class TestLinuxBlockDevice(unittest.TestCase):
    def test_qemu_holds_the_claim_until_exit(self):
        source = Path(__file__).resolve().parents[2] / "src/ssd_studio/services"
        host = {}
        for module in ("vm_host.py", "vm_linux.py", "vm_win11.py"):
            exec((source / module).read_bytes(), host)

        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(home)))
        self.addCleanup(os.chdir, Path.cwd())
        self.addCleanup(os.umask, os.umask(0o077))
        host["enter_run_dir"]()
        backing = home / "test.raw"
        with backing.open("xb") as stream:
            stream.truncate(32 * 1024**2)
        loop = subprocess.check_output(
            ["losetup", "--find", "--show", str(backing)], text=True, timeout=10
        ).strip()
        self.assertRegex(loop, r"^/dev/loop[0-9]+$")
        self.addCleanup(subprocess.run, ["losetup", "-d", loop], check=True, timeout=10)
        # Only this test's loop device appears in the synthetic inventory. All
        # remaining checks use the kernel's real sysfs and block device descriptor.
        tree = home / "devices"
        tree.mkdir()
        entry = tree / Path(loop).name
        entry.symlink_to(Path("/sys/class/block") / entry.name)
        host.update(_SYS_DEVICES=Path("/sys/devices/virtual"), _BLOCK_CLASS=tree)
        (host["ISOS"] / "test.iso").write_bytes(bytes(2048))
        host["save_machine"](
            dict(iso="test.iso", name="test", memory_mb=512, cpus=1, disk_gb=1, boot="disk"),
            create=True,
        )
        config = host["machine"](host["inventory"]()[0]["machine_id"])
        caps = host["probe"]()
        # The normal helper exits after launch. Here it shares the test process,
        # so keep the child object alive, reap it, and handle a failed QMP check.
        popen = subprocess.Popen

        def spawn(argv, **options):
            process = popen(argv, **options)
            if argv[0] == host["QEMU"]:
                self.addCleanup(process.wait, timeout=5)
                self.addCleanup(process.kill)
            return process

        for guest in ("linux", host["SERVER"]):
            with self.subTest(guest=guest):
                self.assertEqual((entry / "loop/backing_file").read_text().strip(), str(backing))
                (disk,) = host["physical_disks"]()
                self.assertEqual(disk["path"], loop)
                self.assertFalse(disk.get("blocked_reason"))
                with patch.object(subprocess, "Popen", spawn):
                    record = host["launch"](None, dict(config, guest=guest), caps, disk["id"])
                with host["monitor"](record["vm_id"]) as qmp:
                    try:
                        self.assertEqual(host["mounted_iso"](qmp, record), "test.iso")
                        self.assertTrue(host["command"](qmp, "query-status")["running"])
                        with self.assertRaises(OSError) as caught:
                            os.close(os.open(loop, os.O_RDWR | os.O_EXCL))
                        self.assertEqual(caught.exception.errno, errno.EBUSY)
                    finally:
                        host["command"](qmp, "quit")
                for _ in range(100):
                    if host["current"]() is None:
                        break
                    time.sleep(0.05)
                self.assertIsNone(host["current"]())
                self.assertEqual(host["physical_disks"](), [disk])


if __name__ == "__main__":
    unittest.main()
