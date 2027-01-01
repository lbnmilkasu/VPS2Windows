"""Verify the live viewer against systemd using an isolated, print-only unit."""
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main


def check(work):
    unit = work.name + ".service"
    log = work / "output"
    # No installer runs. Only the systemd service's standard output is tested.
    subprocess.run(["systemd-run", "--unit=" + unit, "--collect",
                    "--property=SyslogIdentifier=" + work.name,
                    "--property=DynamicUser=yes", "--property=PrivateDevices=yes",
                    "/bin/sh", "-c", "echo first-line; sleep 8; echo last-line"], check=True)
    command = [sys.executable, "-I", "-B", "-u", __file__, str(work)]
    with log.open("w") as out:
        with subprocess.Popen(command, stdout=out) as viewer:
            for _ in range(50):
                if "first-line" in log.read_text() and (work / "journal.cursor").exists():
                    break
                time.sleep(0.1)
            else:
                raise AssertionError("No live progress: " + log.read_text())
            viewer.send_signal(signal.SIGINT)
            if viewer.wait(timeout=5) != 0:
                raise AssertionError("Detaching failed")
        subprocess.run(["systemctl", "is-active", "--quiet", unit], check=True)
        subprocess.run(command, stdout=out, timeout=20, check=True)
    text = log.read_text()
    print(text)
    if text.count("first-line") != 1 or text.count("last-line") != 1:
        raise AssertionError("The viewer missed or repeated log messages")


if __name__ == "__main__":
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.getuid() != 0:
        raise SystemExit("For GitHub-hosted test runners only")
    if len(sys.argv) == 2:
        work = Path(sys.argv[1])
        main.UNIT = work.name + ".service"
        main.follow_progress(work)
    else:
        with tempfile.TemporaryDirectory(prefix="vps2windows-test-") as directory:
            check(Path(directory))
