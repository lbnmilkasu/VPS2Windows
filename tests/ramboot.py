"""Exercise the production initramfs on a fake 48 GiB disk in networkless QEMU."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid

project = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(project))
from lib import boot
from lib.plan import layout

MIB = 1024**2
SIZE = 48 * 1024**3


def run(work):
    kernel = next(p for p in Path("/boot").glob("vmlinuz-*-generic") if p.is_file())
    root_id = uuid.uuid4()
    host = dict(kernel=kernel.name[8:], disk="/dev/sda", root="/dev/sda1",
                root_uuid=str(root_id), boot_uuid=str(root_id), machine_uuid=str(uuid.uuid4()),
                boot_prefix="/boot", disk_bytes=SIZE)
    (work / "busybox-pkg").mkdir()
    shutil.copyfile(shutil.which("busybox"), work / "busybox-pkg/busybox")
    (work / "busybox-pkg/busybox").chmod(0o755)
    boot.call("gcc", "-O2", "-static", "-o", str(work / "transfer"),
              str(project / "boot/transfer.c"), "-lcrypto", "-ldl", "-pthread")
    disk = work / "fake.raw"
    with disk.open("xb") as out:
        out.truncate(SIZE)
    boot.call("sfdisk", str(disk), input=b"label: dos\nstart=2048, type=83\n")
    data = [os.urandom(510)+b"\x55\xaa", os.urandom(MIB), os.urandom(MIB)]
    extents = [(2*MIB,0,512), (4*MIB,2*MIB,MIB), (3*MIB,4*MIB,MIB)]
    with disk.open("r+b") as out, (work / "plan").open("w") as plan:
        out.seek(MIB+1128)
        out.write(root_id.bytes)
        plan.write(f"VPS2W1 {SIZE} {MIB} {SIZE-MIB} {len(data)}\n")
        for (src,dst,tmp,size),buf in zip(layout(extents,SIZE),data):
            out.seek(src)
            out.write(buf)
            plan.write(f"{src} {dst} {tmp} {size} {hashlib.sha256(buf).hexdigest()}\n")
    token = boot.build(work, project, host, (MIB, SIZE-MIB))
    cmd = ["qemu-system-x86_64","-accel","tcg","-cpu","max","-machine","pc",
           "-m","768","-smp","2","-no-reboot","-display","none","-nic","none",
           "-serial","stdio","-monitor","none","-kernel",str(kernel),
           "-initrd",str(work / "initrd"),"-uuid",host["machine_uuid"],
           "-append","console=ttyS0,115200 quiet panic=5 vps2w="+token,
           "-device","virtio-scsi-pci,id=scsi0,disable-modern=on",
           "-drive",f"file={disk},format=raw,if=none,id=fake,discard=unmap,detect-zeroes=unmap",
           "-device","scsi-hd,bus=scsi0.0,drive=fake"]
    with (work/"boot.log").open("wb") as out:
        try:
            boot.call(*cmd,timeout=170,stdout=out,stderr=subprocess.STDOUT)
        finally:
            print((work / "boot.log").read_text(errors="replace")[-2000:])
    if b"Image verified." not in (work/"boot.log").read_bytes():
        raise RuntimeError("Guest transfer did not complete")
    with disk.open("rb") as inp:
        for (_,dst,size), buf in zip(extents, data):
            inp.seek(dst)
            if inp.read(size) != buf:
                raise RuntimeError("Bad disk contents")
        inp.seek(MIB+1128)
        if inp.read(16) != bytes(16):
            raise RuntimeError("Old data was not zeroed")


if __name__ == "__main__":
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.getuid() != 0:
        raise SystemExit("For GitHub-hosted test runners only")
    with tempfile.TemporaryDirectory() as temp:
        run(Path(temp))
