"""Exercise the download log and verification without making network requests."""
from contextlib import redirect_stdout
import hashlib
import io
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from lib import media


class DownloadTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.output = io.StringIO()
        self.payload = b"x" * media.MIB
        self.spec = ("https://example.invalid/test.iso", len(self.payload),
                     hashlib.sha256(self.payload).hexdigest())
        self.partial = self.work / "server.iso.part"
        self.final = self.work / "server.iso"

    def fetch(self, wait, names=("server.iso",), running=False):
        self.child = MagicMock()
        self.child.wait.side_effect = wait
        self.child.poll.return_value = None if running else 0
        self.process = MagicMock()
        self.process.return_value.__enter__.return_value = self.child
        with patch.dict(media.ISOS, dict.fromkeys(names, self.spec), clear=True), \
                patch.object(media.subprocess, "Popen", self.process), \
                redirect_stdout(self.output):
            media.fetch(self.work)

    def test_immediate_download_shows_both_endpoints_and_validation(self):
        def fast(timeout):
            command = self.process.call_args.args[0]
            self.assertEqual(command[:6], ["curl", "-q", "--proto", "=https", "--proto-redir", "=https"])
            self.assertIn("--fail", command)
            self.assertEqual(command[command.index("--max-filesize") + 1], str(len(self.payload)))
            Path(command[command.index("-o") + 1]).write_bytes(self.payload)
            return 0

        self.fetch(fast, ("server.iso", "driver.iso"))
        for name in ("server.iso", "driver.iso"):
            self.assertEqual((self.work / name).read_bytes(), self.payload)
            lines = [line for line in self.output.getvalue().splitlines() if name in line]
            self.assertEqual(len(lines), 4)
            self.assertIn("0%  0.0 / 1.0 MiB", lines[0])
            self.assertIn("100%  1.0 / 1.0 MiB", lines[1])
            self.assertIn("Verifying SHA-256", lines[2])
            self.assertIn("Verified", lines[3])

    def test_live_progress_uses_current_file_length_including_retries(self):
        sizes = iter([None, media.MIB // 2, 0, 3 * media.MIB // 4, media.MIB])

        def transfer(timeout):
            count = next(sizes)
            if count is not None:
                self.partial.write_bytes(self.payload[:count])
            if count == media.MIB:
                self.assertIn("75%", self.output.getvalue())
                self.assertNotIn("100%", self.output.getvalue())
                return 0
            raise subprocess.TimeoutExpired("curl", timeout)

        self.fetch(transfer)
        percentages = [line.split()[2] for line in self.output.getvalue().splitlines()
                       if line.startswith("Downloading")]
        self.assertEqual(percentages, ["0%", "50%", "0%", "75%", "100%"])

    def test_time_based_update_for_slow_download(self):
        self.partial.write_bytes(self.payload[:len(self.payload) // 32])
        with patch.object(media, "time") as clock:
            clock.monotonic.side_effect = [0, 1, 5]
            with self.assertRaises(subprocess.CalledProcessError):
                self.fetch([subprocess.TimeoutExpired("curl", 0.5),
                            subprocess.TimeoutExpired("curl", 0.5), 28])
        self.assertEqual(self.output.getvalue().count("3%"), 1)

    def test_curl_failure_never_announces_completion(self):
        def failed(timeout):
            self.partial.write_bytes(self.payload)
            return 22

        with self.assertRaises(subprocess.CalledProcessError) as error:
            self.fetch(failed)
        self.assertEqual(error.exception.returncode, 22)
        self.assertNotIn("100%", self.output.getvalue())
        self.assertNotIn("Verified", self.output.getvalue())
        self.assertFalse(self.final.exists())

    def test_verification_failure_never_publishes_iso(self):
        for data, message in [(b"short", "Unexpected size"), (b"y" * media.MIB, "SHA-256 mismatch")]:
            with self.subTest(message=message):
                self.partial.write_bytes(data)
                with self.assertRaisesRegex(RuntimeError, message):
                    self.fetch([0])
                self.assertFalse(self.final.exists())
                self.assertNotIn("Verified", self.output.getvalue())

    def test_interruption_stops_child_and_exits_context(self):
        with self.assertRaises(KeyboardInterrupt):
            self.fetch(KeyboardInterrupt(), running=True)
        self.child.kill.assert_called_once_with()
        self.process.return_value.__exit__.assert_called_once()
