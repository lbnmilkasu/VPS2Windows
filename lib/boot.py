"""Build the self-contained rescue environment and arm one GRUB boot."""
import hashlib
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess


def call(*args, **opts):
    return subprocess.run(args, check=True, **opts)


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def modules(stage, kernel, disk):
    # Copy the exact running kernel's modules and all their dependencies in order.
    # Built-in drivers require no file. Loading needs neither udev nor rootfs.
    groups = {"s": ["sd_mod", "virtio_scsi"], "v": ["virtio_blk"], "n": ["nvme"]}
    names = groups[disk[0]]
    if disk[0] != "n":
        names = ["virtio_pci"] + names
    paths = []
    for name in names:
        lines = output("modprobe", "--show-depends", "--ignore-install", "-S", kernel, name)
        for row in lines.splitlines():
            if row.startswith("builtin "):
                continue
            fields = row.split()
            if fields[0] != "insmod" or len(fields) < 2:
                raise RuntimeError("Unsupported kernel module configuration")
            src = Path(fields[1]).resolve(strict=True)
            if kernel not in src.parts or not re.fullmatch(r"[\w.+-]+\.ko(?:\.(gz|xz|zst))?", src.name):
                raise RuntimeError("Unexpected kernel module path")
            if src not in paths:
                paths.append(src)
    mods = stage / "mods"
    mods.mkdir()
    with (stage / "drivers").open("w") as manifest:
        for i, src in enumerate(paths):
            dst = mods / (str(i) + ".ko")
            if src.suffix == ".ko":
                shutil.copyfile(src, dst)
            else:
                tool = {".xz": "xz", ".gz": "gzip", ".zst": "zstd"}[src.suffix]
                with dst.open("wb") as target:
                    call(tool, "-dc", str(src), stdout=target)
            manifest.write("/mods/" + dst.name + "\n")


def build(work, project, host, geometry):
    start, length = geometry
    stage = work / "stage"
    stage.mkdir()
    for d in ("bin", "dev", "proc", "sys"):
        (stage / d).mkdir()
    os.mknod(stage / "dev/console", stat.S_IFCHR | 0o600, os.makedev(5, 1))
    busybox = next((p for p in (work / "busybox-pkg").rglob("busybox")
                    if p.is_file() and os.access(p, os.X_OK)), None)
    if busybox is None:
        raise RuntimeError("The busybox-static package has no executable")
    tools = set(output(str(busybox), "--list").split())
    needed = set("sh mount cat grep tr sha256sum xxd dd touch insmod sleep reboot sync poweroff".split())
    if not needed <= tools:
        raise RuntimeError("Missing BusyBox tools: " + str(needed - tools))
    sample = bytes(range(16))
    if subprocess.check_output([str(busybox), "xxd", "-p"], input=sample).strip() != sample.hex().encode():
        raise RuntimeError("BusyBox cannot check the root UUID")
    for name in needed:
        (stage / "bin" / name).symlink_to("busybox")
    shutil.copyfile(busybox, stage / "bin/busybox")
    shutil.copyfile(project / "boot/init", stage / "init")
    shutil.copyfile(work / "transfer", stage / "transfer")
    shutil.copyfile(work / "plan", stage / "plan")
    for cmd in ("bin/busybox", "init", "transfer"):
        (stage / cmd).chmod(0o755)
    token = secrets.token_hex(12)
    disk = Path(host["disk"]).name
    values = dict(disk=disk, part=Path(host["root"]).name, token=token, dmi=host["machine_uuid"],
                  rootid=host["root_uuid"].replace("-", ""), sectors=host["disk_bytes"] // 512,
                  start=start // 512, length=length // 512)
    if not all(re.fullmatch("[0-9a-z-]+", str(v)) for v in values.values()):
        raise ValueError("Unexpected disk identifiers")
    (stage / "identity").write_text("".join(f"{k}={v}\n" for k, v in values.items()))
    modules(stage, host["kernel"], disk)
    with (stage / "manifest").open("w") as f:
        for name in ["identity", "plan", "drivers", "transfer"]:
            f.write(hashlib.sha256((stage / name).read_bytes()).hexdigest() + "  /" + name + "\n")
    image = work / "initrd"
    with image.open("xb") as out:
        call("bash", "-o", "pipefail", "-c",
             "find . -print0 | cpio --null -o -H newc --quiet | gzip -1", cwd=stage, stdout=out)
    call("gzip", "-t", str(image))
    if shutil.disk_usage("/boot").free < image.stat().st_size + 16 * 1024**2:
        raise RuntimeError("Not enough headroom in /boot")
    prefix = host["boot_prefix"]
    cfg = work / "custom.cfg"
    cfg.write_text(f"""menuentry 'VPS2Windows (one boot)' --id vps2w-{token} {{
    insmod part_gpt
    insmod part_msdos
    insmod ext2
    search --no-floppy --fs-uuid --set=root {host['boot_uuid']}
    linux {prefix}/vmlinuz-{host['kernel']} console=tty0 console=ttyS0,115200 vps2w={token} panic=15
    initrd {prefix}/vps2w-{token}.img
}}
""")
    call("grub-script-check", str(cfg))
    return token


def arm(work, token):
    cfg = Path("/boot/grub/custom.cfg")
    image = Path("/boot/vps2w-" + token + ".img")
    created = []
    try:
        for source, target in ((work / "initrd", image), (work / "custom.cfg", cfg)):
            with source.open("rb") as inp, target.open("xb") as out:
                created.append(target)
                shutil.copyfileobj(inp, out)
                out.flush()
                os.fsync(out.fileno())
            if target.read_bytes() != source.read_bytes():
                raise RuntimeError("Boot data readback failed")
        call("grub-reboot", "vps2w-" + token)
        if "next_entry=vps2w-" + token not in output("grub-editenv", "/boot/grub/grubenv", "list").splitlines():
            raise RuntimeError("GRUB did not select the one-time entry")
        os.sync()
        call("systemctl", "reboot")
    except BaseException:
        for target in reversed(created):
            target.unlink()
        if "next_entry=vps2w-" + token in output("grub-editenv", "/boot/grub/grubenv", "list").splitlines():
            call("grub-editenv", "/boot/grub/grubenv", "unset", "next_entry")
        raise
