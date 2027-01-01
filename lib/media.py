"""Pinned Microsoft Evaluation Center and Fedora virtio-win downloads."""
import hashlib
from pathlib import Path
import subprocess
import time

MIB = 1024 ** 2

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


def _download(temp: Path, url: str, size: int):
    filename = temp.stem

    def progress(count):
        # Use complete lines so the progress survives journalctl and SSH reconnects.
        print(f"Downloading {filename}  {count * 100 // size:3d}%  "
              f"{count / MIB:.1f} / {size / MIB:.1f} MiB", flush=True)

    command = ["curl", "-q", "--proto", "=https", "--proto-redir", "=https",
               "--fail", "--silent", "--show-error", "--location", "--retry", "3",
               "--max-filesize", str(size), "--connect-timeout", "30", "--speed-limit",
               "1024", "--speed-time", "90", "-o", str(temp), url]
    progress(0)
    previous, reported = 0, time.monotonic()
    with subprocess.Popen(command) as curl:
        try:
            while True:
                try:
                    status = curl.wait(timeout=0.5)
                    break
                except subprocess.TimeoutExpired:
                    try:
                        count = temp.stat().st_size
                    except FileNotFoundError:  # Still connecting.
                        count = 0
                    now = time.monotonic()
                    # A retry may truncate the partial file. Report the new count.
                    if count < size and (count < previous or (count - previous) * 20 >= size
                                         or now - reported >= 5):
                        progress(count)
                        previous, reported = count, now
        finally:
            if curl.poll() is None:
                curl.kill()  # Popen's context manager reaps the child on exit.
    if status:
        raise subprocess.CalledProcessError(status, command)
    if temp.stat().st_size != size:
        raise RuntimeError(f"Unexpected size for {filename}")
    progress(size)


def fetch(work: Path):
    for filename, (url, size, expected) in ISOS.items():
        temp = work / (filename + ".part")
        _download(temp, url, size)
        print(f"Verifying SHA-256 for {filename}...", flush=True)
        digest = hashlib.sha256()
        with temp.open("rb") as stream:
            for data in iter(lambda: stream.read(4 * 1024 * 1024), b""):
                digest.update(data)
        if digest.hexdigest() != expected:
            raise RuntimeError(f"SHA-256 mismatch for {filename}")
        temp.rename(work / filename)
        print(f"Verified {filename} (size and SHA-256)", flush=True)
