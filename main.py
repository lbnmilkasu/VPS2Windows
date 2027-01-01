#!/usr/bin/env python3
"""Interactive preflight and isolated systemd worker for a one-shot installation."""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import string
import subprocess
import sys
import tempfile
import time

PROJECT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT))
from lib import boot, media, plan, preflight
from windows.render import render

UNIT = "vps2windows.service"
WEB = "https://lbnmilkasu.github.io/VPS2Windows/"
CONFIG = Path("/boot/grub/custom.cfg")


def check():
    if sys.version_info < (3, 8):
        raise RuntimeError("Python 3.8 or newer is required")
    for cmd in ("curl", "systemd-run", "systemctl", "journalctl", "ip", "findmnt", "lsblk",
                "apt-get", "grub-editenv", "grub-reboot", "grub-script-check"):
        if not shutil.which(cmd):
            raise RuntimeError("Missing command: " + cmd)
    if not Path("/run/systemd/system").is_dir():
        raise RuntimeError("Requires systemd as the running init system")
    if os.path.lexists(CONFIG):
        raise RuntimeError("Existing GRUB custom.cfg will not be overwritten")
    host = preflight.inspect_host()
    if subprocess.run(["systemctl", "is-active", "--quiet", UNIT]).returncode == 0:
        raise RuntimeError("An installation is already running. Check journalctl -fu " + UNIT)
    return host


def generated_password():
    groups = [string.ascii_lowercase, string.ascii_uppercase, string.digits, "!@#%_+-="]
    alphabet = "".join(groups)
    while True:
        password = "".join(secrets.choice(alphabet) for _ in range(32))
        if all(any(c in chars for c in password) for chars in groups):
            return password


def prompt(tty, label):
    print(label, file=tty, end=" ", flush=True)
    text = tty.readline()
    if not text:
        raise RuntimeError("No confirmation received")
    return text.strip()


def authorize(tty, host):
    disk = host["disk"]
    network = host["network"]
    print("\nWARNING: This replaces Linux and ERASES EVERY PARTITION on", disk,
          "\nKeep a backup outside the VPS and know how to restore it."
          "\nThis is experimental. A failed boot may require provider recovery."
          "\nWindows Server 2022 Standard Evaluation (English desktop), 180-day evaluation."
          "\nReview the Microsoft evaluation requirements and terms before continuing:"
          "\nhttps://www.microsoft.com/en-us/evalcenter/download-windows-server-2022"
          "\nhttps://www.microsoft.com/en-us/useterms"
          "\nConfirm your provider allows Windows, any required registration is complete,"
          "\nyou accept the applicable terms, and you have a recovery snapshot.", file=tty)
    if prompt(tty, "Continue? [y/N]") != "y":
        raise RuntimeError("Cancelled")
    print("\nRDP requires NLA. Press Enter to allow connections from the entire internet (TCP 3389)."
          "\nFor restricted access, type a trusted IPv4 address or CIDR instead.", file=tty)
    scope = prompt(tty, "RDP access [Enter = any network]:") or "any"
    password = generated_password()
    settings = dict(network, hostname="WIN-" + secrets.token_hex(5).upper(), rdp_scope=scope)
    with tempfile.TemporaryDirectory() as test:
        render(Path(test), settings, password)
    address = str(ipaddress.IPv4Interface(network["address"]).ip)
    print("\nSave these credentials now. The password will only be shown once."
          f"\nAddress: {address}:3389 (use provider public IPv4 for NAT)"
          f"\nUser: Administrator\nPassword: {password}\nAllowed from: {scope}"
          f"\nRDP file: {WEB}#{address}"
          "\nFor DHCP/NAT confirm the public IP and inbound port with your provider."
          "\nInstallation continues after SSH disconnects and reboots the VPS automatically.", file=tty)
    if prompt(tty, f"Erase ALL data on {disk} and install Windows? [y/N]") != "y":
        raise RuntimeError("Cancelled before staging")
    return settings, password


def follow_progress(work):
    # Filter by this run so a retry never displays the previous failure.
    journal = ["journalctl", "--no-pager", "--quiet", "--output=cat",
               "--identifier=" + work.name, "--cursor-file=" + str(work / "journal.cursor")]
    print("Live progress (Ctrl+C detaches the viewer and leaves installation running).", flush=True)
    try:
        while True:
            active = subprocess.run(["systemctl", "is-active", "--quiet", UNIT]).returncode == 0
            # Read after the state check to include errors from short-lived workers.
            subprocess.run(journal, check=True)
            if not active:
                print("The service has stopped. Check the last messages for a reboot or an error.")
                return
            time.sleep(2)
    except KeyboardInterrupt:
        print("\nDetached from live progress.")
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"Live progress unavailable: {exc}", file=sys.stderr)
    print("To follow again: journalctl -fu " + UNIT)


def start_worker(host, settings, password):
    work = Path(tempfile.mkdtemp(prefix="vps2windows-", dir="/root"))
    src = work / "src"
    src.mkdir()
    for folder in ("lib", "boot", "windows"):
        shutil.copytree(PROJECT / folder, src / folder, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copyfile(PROJECT / "main.py", src / "main.py")
    auth = work / "request"
    try:
        with auth.open("x") as f:
            json.dump([host, settings, password], f)
        subprocess.run(["systemd-run", "--unit=" + UNIT, "--collect",
                        "--setenv=LC_ALL=C.UTF-8",
                        "--property=SyslogIdentifier=" + work.name,
                        "--property=WorkingDirectory=" + str(work), "--property=UMask=0077",
                        "--property=TimeoutStopSec=90", "/usr/bin/python3", "-I", "-B", "-u",
                        str(src / "main.py"), "--worker"], check=True)
    except BaseException:
        auth.unlink(missing_ok=True)
        raise
    print("Started. You can disconnect."
          f"\nFollow on reconnect: journalctl -fu {UNIT}\nPrivate staging directory: {work}")
    follow_progress(work)


def same_target(initial):
    latest = preflight.inspect_host(check_space=False)
    if latest != initial or os.path.lexists(CONFIG):
        raise RuntimeError("The host, disk, network or boot configuration changed. Aborting.")


def configure(work, host, settings, password):
    raw = work / "windows.raw"
    target = work / "os"
    target.mkdir()
    dev = boot.output("losetup", "--find", "--show", "--partscan", str(raw))
    if not re.fullmatch("/dev/loop[0-9]+", dev) or boot.output("losetup", "-ln", "-O", "BACK-FILE", dev) != str(raw):
        raise RuntimeError("Unexpected image loop device")
    try:
        boot.call("udevadm", "settle", "--timeout=30")
        part = dev + ("p2" if host["firmware"] == "bios" else "p3")
        if not Path(part).is_block_device() or Path(part).is_symlink():
            raise RuntimeError("Missing Windows image partition")
        boot.call("mount", "-t", "ntfs-3g", "-o", "windows_names,nodev,nosuid,noexec", part, str(target))
        try:
            marker = (target / "VPS2Windows/ready.txt").read_text().strip()
            if marker != "VPS2WINDOWS-2022-" + host["firmware"].upper():
                raise RuntimeError("Missing DISM/boot confirmation")
            render(target, settings, password)
            os.sync()
        finally:
            boot.call("umount", str(target))
    finally:
        boot.call("losetup", "-d", dev)
    boot.call("udevadm", "settle", "--timeout=30")
    if boot.output("losetup", "-j", str(raw)):
        raise RuntimeError("Disk image is still attached")
    raw.chmod(0o400)


def worker():
    work = Path.cwd()
    if (not re.fullmatch("/root/vps2windows-[a-z0-9_]{8}", str(work))
            or PROJECT != work / "src" or not os.environ.get("INVOCATION_ID")
            or work.stat().st_uid != 0 or work.stat().st_mode & 0o077):
        raise RuntimeError("Worker requires the authorized private staging directory")
    auth = work / "request"
    host, settings, password = json.loads(auth.read_text())
    auth.unlink()
    same_target(host)
    os.environ.update(WORK=str(work), DISK_BYTES=str(host["disk_bytes"]),
                      FIRMWARE=host["firmware"], RAM_MIB=str(host["ram_mib"]))
    print("Installing build dependencies")
    boot.call("bash", str(PROJECT / "lib/depends.sh"))
    media.fetch(work)
    boot.call("bash", str(PROJECT / "lib/image.sh"))
    print("Preparing Windows networking and RDP")
    configure(work, host, settings, password)
    print("Planning and verifying the offline transfer. Linux is still intact.")
    geometry = plan.build(work, host)
    token = boot.build(work, PROJECT, host, geometry)
    same_target(host)
    print("Ready. Selecting one GRUB boot and restarting now.")
    boot.arm(work, token)


def main():
    parser = argparse.ArgumentParser(description="VPS2Windows — Windows Server 2022 Evaluation")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="read-only compatibility check")
    group.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    os.umask(0o077)
    if args.worker:
        worker()
        return
    host = check()
    print(f"VPS2Windows | {host['firmware'].upper()} | {host['ram_mib']} MiB RAM | "
          f"{host['disk']} | {host['disk_bytes'] // 1024**3} GiB")
    route = host["network"]
    print(f"IPv4: {route['address']} ({route['mode']}) via {route['gateway']} | MAC {route['mac']}")
    if args.check:
        print("Basic preflight passed. No installation started. Boot compatibility is not guaranteed.")
        return
    # Piped installers read confirmations from the controlling terminal only.
    with open("/dev/tty", "rb+", buffering=0) as raw:
        import io
        with io.TextIOWrapper(raw, encoding="utf-8", line_buffering=True) as tty:
            settings, password = authorize(tty, host)
    start_worker(host, settings, password)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        print("Stopped:", exc, file=sys.stderr)
        sys.exit(1)
