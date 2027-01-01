"""Report offline WinPE progress. Only a local, private QEMU monitor is used."""
import json
from pathlib import Path
import socket
import subprocess
import sys
import time


def report():
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(5)
        sock.connect("winpe.sock")
        with sock.makefile("rb") as stream:
            def request(name, **kwargs):
                sock.sendall(json.dumps(dict(execute=name, arguments=kwargs)).encode()+b"\n")
                while True:
                    reply = json.loads(stream.readline())
                    if "error" in reply:
                        raise RuntimeError(reply["error"])
                    if "return" in reply:
                        return reply["return"]
            json.loads(stream.readline())
            request("qmp_capabilities")
            drives = request("query-blockstats")
            for drive in drives:
                if drive.get("device") == "win":
                    stats = drive["stats"]
                    print("Disk I/O (MiB) read %d, written %d" %
                          (stats["rd_bytes"] >> 20, stats["wr_bytes"] >> 20))
            request("screendump", filename="winpe.ppm")
    # The CI image is disposable. No passwords are generated until after PE shuts down.
    if Path("ci-ocr").is_file():
        result = subprocess.run(["tesseract","winpe.ppm","stdout","--psm","6"],
                                capture_output=True, text=True, timeout=12)
        print("WinPE display:", " ".join(result.stdout.split())[:400])


def run():
    start = time.monotonic()
    with subprocess.Popen([*sys.argv[1:], "-qmp", "unix:winpe.sock,server=on,wait=off"]) as guest:
        try:
            while guest.poll() is None:
                try:
                    guest.wait(timeout=60)
                except subprocess.TimeoutExpired:
                    elapsed = int(time.monotonic() - start)
                    print(f"Windows PE elapsed: {elapsed} s")
                    if elapsed >= 2700:
                        raise RuntimeError("WinPE timed out. Check image-build/winpe.ppm")
                    try:
                        report()
                    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                        print("Monitor not ready:", exc)
            return guest.returncode
        finally:
            if guest.poll() is None:
                guest.terminate()
                try:
                    guest.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    guest.kill()


if __name__ == "__main__":
    sys.exit(run())
