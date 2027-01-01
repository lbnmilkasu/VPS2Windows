"""Pinned Microsoft Evaluation Center and Fedora virtio-win downloads."""
import hashlib
from pathlib import Path
import subprocess

ISOS = {
    "server.iso": (
        "https://software-static.download.prss.microsoft.com/sg/download/"
        "888969d5-f34g-4e03-ac9d-1f9786c66749/SERVER_EVAL_x64FRE_en-us.iso",
        5044094976, "3e4fa6d8507b554856fc9ca6079cc402df11a8b79344871669f0251535255325"),
    "driver.iso": (
        "https://fedorapeople.org/groups/virt/virtio-win/direct-downloads/"
        "archive-virtio/virtio-win-0.1.302-1/virtio-win-0.1.302.iso",
        877373440, "303f7ae40dad495d6ae474fdc571df58958a4dbc5c37a522d80f9a203867949d")
}


def fetch(work: Path):
    for filename, (url, size, expected) in ISOS.items():
        print(f"Downloading and checking {filename} ({size // 1048576} MiB)", flush=True)
        temp = work / (filename + ".part")
        subprocess.run(["curl", "-q", "--proto", "=https", "--proto-redir", "=https",
                        "--fail", "--silent", "--show-error", "--location", "--retry", "3",
                        "--max-filesize", str(size), "--connect-timeout", "30", "--speed-limit",
                        "1024", "--speed-time", "90", "-o", str(temp), url], check=True)
        digest = hashlib.sha256()
        if temp.stat().st_size != size:
            raise RuntimeError(f"Unexpected size for {filename}")
        with temp.open("rb") as stream:
            for data in iter(lambda: stream.read(4 * 1024 * 1024), b""):
                digest.update(data)
        if digest.hexdigest() != expected:
            raise RuntimeError(f"SHA-256 mismatch for {filename}")
        temp.rename(work / filename)
