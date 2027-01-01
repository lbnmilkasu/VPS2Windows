"""Synthetic disks ONLY. Test binary rejects block devices even as root."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

if sys.platform == "linux":
    from lib import plan

MB = 1024**2
ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sys.platform == "linux", "Linux FIEMAP and block APIs")
class TransferTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cwd = Path(tmp.name)
        self.device = self.cwd / "disk.bin"
        self.script = self.cwd / "plan"
        self.bin = self.cwd / "sim"
        subprocess.run(["gcc", "-O2", "-static", "-DTEST_FILE", "-Wall", "-Wextra", "-Werror",
                        str(ROOT / "boot/transfer.c"), "-lmd", "-o", str(self.bin)], check=True)
        self.data = bytearray(b"\x33" * (12 * MB))
        self.data[2 * MB:3 * MB] = b"A" * MB
        self.data[2 * MB + 510:2 * MB + 512] = b"\x55\xaa"
        self.data[4 * MB:5 * MB] = b"B" * MB
        # Outputs overlap input. A naive forward copy corrupts the second half.
        self.ranges = [(2 * MB, 0, MB), (4 * MB, 2 * MB, MB), (3 * MB, 4 * MB, MB)]
        self.rows = list(plan.layout(self.ranges, len(self.data)))

    def simulate(self, expected):
        self.device.write_bytes(self.data)
        with self.script.open("w") as out:
            out.write(f"VPS2W1 {len(self.data)} {MB} {10*MB} {len(self.rows)}\n")
            for src, dst, scratch, size in self.rows:
                digest = hashlib.sha256(self.data[src:src+size]).hexdigest()
                if expected == "corrupt" and src == self.rows[-1][0]:
                    digest = "0"*64
                out.write(f"{src} {dst} {scratch} {size} {digest}\n")
        p = subprocess.run([str(self.bin), str(self.script), str(self.device)], capture_output=True)
        self.assertEqual(p.returncode, 0 if expected == "success" else 1, p.stderr)
        if expected != "success":
            self.assertEqual(self.data, self.device.read_bytes())

    def test_round_trip_including_zero_gaps(self):
        self.simulate("success")
        expected = bytearray(len(self.data))
        for src, dst, size in self.ranges:
            expected[dst:dst+size] = self.data[src:src+size]
        self.assertEqual(expected, self.device.read_bytes())

    def test_corrupt_source_no_writes(self):
        self.simulate("corrupt")

    def test_alias_no_writes(self):
        a,b,_,c = self.rows[0]
        self.rows[0] = (a,b,self.rows[-1][0],c)
        self.simulate("alias")

    def test_bounds_no_writes(self):
        a,b,_,c = self.rows[-1]
        self.rows[-1] = (a,b,len(self.data),c)
        self.simulate("bounds")

    def test_scratch_exhaustion(self):
        with self.assertRaises(ValueError):
            list(plan.layout([(0, 0, 7*MB)], 10*MB))

    def test_sparse_layout(self):
        with self.device.open('w+b') as f:
            f.truncate(128*MB)
            f.write(b"1"*4096)
            f.seek(80*MB)
            f.write(b"2"*4096)
            f.flush()
            os.fsync(f.fileno())
            extents=list(plan.file_ranges(f.fileno(), 0, 1<<60))
            self.assertEqual([p[1] for p in extents], [0,80*MB])
