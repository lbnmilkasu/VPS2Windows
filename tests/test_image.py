"""Exercise planning and simulated WinPE results without mounting any disk."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")
if os.name == "nt":
    git_bash = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/bin/bash.exe"
    if git_bash.exists():
        BASH = str(git_bash)


@unittest.skipUnless(BASH, "Bash is required")
class ImageTest(unittest.TestCase):
    def plan(self, firmware, script, *, size=200 << 30, ram=4096, success=True):
        env = dict(os.environ, FIRMWARE=firmware, DISK_BYTES=str(size), RAM_MIB=str(ram))
        # Only call the named pure helpers. The mounting/build entry point is
        # intentionally never executed, even if the tests happen to run as root.
        with tempfile.TemporaryDirectory() as tmp:
            env["FIXTURE_DIR"] = Path(tmp).as_posix()
            result = subprocess.run(
                [BASH, "-c", 'source lib/image.sh; cd "$FIXTURE_DIR"; plan_layout; ' + script],
                cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=15,
            )
        self.assertEqual(result.returncode == 0, success, result.stderr.decode(errors="replace"))
        return result.stdout

    def test_bios(self):
        table = self.plan("bios", "partition_table").decode()
        self.assertIn("label: dos", table)
        self.assertIn("start=2048, size=1126400, type=7, bootable", table)
        self.assertIn("start=1128448, size=418301952, type=7", table)

    def test_uefi(self):
        table = self.plan("uefi", "partition_table").decode()
        self.assertIn("label: gpt", table)
        self.assertNotIn("bootable", table)
        entries = re.findall(r"start=(\d+), size=(\d+), type=([0-9A-F-]+)", table)
        self.assertEqual(len(entries), 3)
        self.assertEqual([guid[:8] for _, _, guid in entries], ["C12A7328", "E3C9E316", "EBD0A0A2"])
        self.assertEqual(int(entries[1][1]) * 512, 16 << 20)
        next_sector = 2048
        for start, count, _ in entries:
            self.assertEqual(int(start), next_sector)
            next_sector += int(count)
        self.assertEqual(next_sector + 33, (200 << 30) // 512)

    def test_reject_bad_inputs(self):
        for fw, size, ram in [
            ("bios", 47 << 30, 4096),
            ("bios", (2 << 40) + 512, 4096),
            ("efi?", 64 << 30, 4096),
            ("uefi", (64 << 30) + 1, 4096),
            ("uefi", 64 << 30, 3599),
            ("bios", "1+234", 4096),
        ]:
            with self.subTest(fw=fw, size=size, ram=ram):
                self.plan(fw, "partition_table", size=size, ram=ram, success=False)

    def test_guest_memory(self):
        for ram, expected in ((3600, b"2048"), (16384, b"3072")):
            self.assertEqual(self.plan("bios", 'printf %s "$GUEST_MIB"', ram=ram), expected)

    def test_pe_launcher_and_success_marker(self):
        for firmware, number in (("bios", "2"), ("uefi", "3")):
            result = self.plan(firmware, "render_launcher; cat winpeshl.ini startnet.cmd")
            self.assertNotIn(b"\n", result.replace(b"\r\n", b""))
            self.assertNotIn(b"\r\r", result)
            text = result.decode("ascii")
            self.assertTrue(text.startswith("[LaunchApps]\r\n"))
            self.assertIn(r"cmd.exe, /c X:\Windows\System32\startnet.cmd", text)
            self.assertIn(f"echo select partition {number}\r\n", text)
            self.assertNotIn("@FIRMWARE@", text)
            self.assertNotIn("@OS_PART@", text)
            self.assertNotIn("COM1", text)
            self.assertIn("VPS2WINDOWS-2022-" + firmware.upper(), text)
            self.assertLess(text.index("bcdedit.exe"), text.index("ready.txt"))

    def test_media_and_boot_wim_index(self):
        fixture = r"""
            wiminfo() {
                [[ $2 == 2 ]] || return 1
                if [[ $1 == dvd/sources/boot.wim ]]; then
                    echo 'Name: Microsoft Windows Setup (amd64)'
                else
                    echo 'Name: Windows Server 2022 SERVERSTANDARD'
                    echo 'Display Name: Windows Server 2022 Standard Evaluation (Desktop Experience)'
                    echo 'Edition ID: ServerStandardEval'
                    echo 'Default Language: en-US'
                    echo 'Architecture: x86_64'
                fi
            }
            wimexport() { echo "$*"; }
            wimupdate() { echo "$*"; cat; }
            genisoimage() { test ! -f pe/boot/bootfix.bin; }
            mkdir -p dvd/boot
            touch dvd/bootmgr dvd/boot/bootfix.bin
            for d in NetKVM vioscsi viostor vioserial Balloon; do
                name=${d,,}
                if [[ $d == vioserial ]]; then name=vioser; fi
                mkdir -p "virtio/$d/2k22/amd64"
                for ext in inf cat sys; do
                    echo data > "virtio/$d/2k22/amd64/$name.$ext"
                done
            done
            check_media
            build_pe
        """
        result = self.plan("bios", fixture)
        self.assertIn(b"dvd/sources/boot.wim 2 pe/sources/boot.wim --boot", result)
        self.assertIn(b"pe/sources/boot.wim 1\n", result)
        self.assertIn(b"add winpeshl.ini /Windows/System32/winpeshl.ini", result)
        self.plan("bios", fixture.replace("SERVERSTANDARD", "SERVERSTANDARDCORE"), success=False)
        self.plan("bios", fixture.replace("for ext in inf cat sys", "for ext in inf sys"), success=False)

    def test_offline_checks_reject_missing_marker_or_driver(self):
        fixture = r"""
            attach_image() { SYSTEM_VOL=fake; WINDOWS_VOL=fake; }
            detach_image() { :; }
            mount() { :; }
            umount() { :; }
            mkdir -p os/VPS2Windows os/Windows/System32/drivers system/Boot system/EFI/{Boot,Microsoft/Boot}
            for file in os/Windows/explorer.exe os/Windows/System32/winload.{efi,exe} \
                os/Windows/System32/drivers/{viostor,vioscsi}.sys system/bootmgr system/Boot/BCD \
                system/EFI/Boot/bootx64.efi system/EFI/Microsoft/Boot/{BCD,bootmgfw.efi}; do
                echo data > "$file"
            done
            printf '%s\r\n' '\Windows\system32\winload.exe' '\Windows\system32\winload.efi' > os/VPS2Windows/bcdcheck.txt
            printf '%s\r\n' "VPS2WINDOWS-2022-${FIRMWARE^^}" > os/VPS2Windows/ready.txt
            printf '%s\r\n' {netkvm,vioscsi,viostor,vioser,balloon}.inf > os/VPS2Windows/drivercheck.txt
        """
        self.plan("bios", fixture + "verify_image")
        self.plan("uefi", fixture + "verify_image")
        for bad in ("os/VPS2Windows/ready.txt", "os/VPS2Windows/drivercheck.txt",
                    "system/EFI/Boot/bootx64.efi", "os/Windows/System32/drivers/viostor.sys"):
            with self.subTest(missing=bad):
                self.plan("uefi", fixture + f": > {bad}; verify_image", success=False)

    @unittest.skipUnless(sys.platform == "linux" and shutil.which("sfdisk"), "Linux sfdisk required")
    def test_sfdisk_on_temporary_regular_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            for fw, count in [("bios", 2), ("uefi", 3)]:
                image = Path(tmp) / (fw + ".raw")
                with image.open("xb") as f:
                    f.truncate(48 << 30)
                spec = self.plan(fw, "partition_table", size=48 << 30)
                subprocess.run(["sfdisk", str(image)], input=spec, check=True, stdout=subprocess.PIPE)
                info = json.loads(subprocess.check_output(["sfdisk", "-J", str(image)]))
                partitions = info["partitiontable"]["partitions"]
                self.assertEqual(len(partitions), count)
                for line, actual in zip(re.findall(rb"start=(\d+), size=(\d+)", spec), partitions):
                    self.assertEqual(tuple(map(int, line)), (actual["start"], actual["size"]))
