"""Build an offline Windows image only on a disposable standard GitHub runner.

No host install, bootloader changes, real target device, guest networking,
release uploads or repository write permissions. Requires explicit dispatch.
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

project = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(project))
from lib import media, boot
from main import configure, generated_password

if __name__ == "__main__":
    firmware = sys.argv[1]
    if (os.getuid() != 0 or os.environ.get("GITHUB_ACTIONS") != "true"
            or firmware not in ("bios", "uefi")):
        raise SystemExit("Run via the isolated image workflow")
    with tempfile.TemporaryDirectory(prefix="vps2w-test-", dir="/var/tmp") as tmp:
        work = Path(tmp)
        (work / "ci-ocr").touch()
        if shutil.disk_usage(work).free < 18*1024**3:
            raise SystemExit("The runner needs at least 18 GiB free")
        host = {"firmware": firmware}
        os.environ.update(WORK=tmp, DISK_BYTES=str(64*1024**3), RAM_MIB="6144", FIRMWARE=firmware)
        media.fetch(work)
        try:
            boot.call("bash", str(project / "lib/image.sh"))
            configure(work, host, dict(hostname="WIN-TEST", mac="02:00:00:00:00:07", mode="dhcp",
                                      address="", gateway="", dns=[], rdp_scope="192.0.2.10"),
                      generated_password())
        except Exception:
            for name in ("apply.log", "build-pe.log", "logs/drivers.txt", "logs/boot.txt"):
                path = work / "image-build" / name
                if path.is_file():
                    print(path.read_text(errors="replace")[-900:])
            raise
        print("Verified isolated OS volume, DISM and boot files, and wrote synthetic first-boot settings.")
