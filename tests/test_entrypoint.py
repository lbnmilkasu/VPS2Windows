"""Exercise the interactive and cancellation paths without a real server."""
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

if sys.platform == "linux":
    import main


class Terminal(io.StringIO):
    def __init__(self, lines):
        super().__init__()
        self.lines = iter(lines)

    def readline(self):
        return next(self.lines, "")


@unittest.skipUnless(sys.platform == "linux", "Linux installer")
class EntryTests(unittest.TestCase):
    def setUp(self):
        self.host = dict(disk="/dev/vda", firmware="bios", disk_bytes=64*1024**3,
                         ram_mib=4000, network=dict(address="192.0.2.123/24", gateway="192.0.2.1",
                         mode="static", mac="02:01:02:03:04:05", dns=["192.0.2.53"]))

    def test_explicit_target_required(self):
        for phrase in ("", "YES", "ERASE /dev/sda", "ERASE /dev/vda1"):
            with self.subTest(phrase=phrase), self.assertRaises(RuntimeError):
                main.authorize(Terminal(["YES\n", "any\n", phrase+"\n"]), self.host)

    def test_secret_and_link(self):
        tty = Terminal(["YES\n", "198.51.100.12\n", "ERASE /dev/vda\n"])
        config, pw = main.authorize(tty, self.host)
        self.assertEqual(len(pw), 32)
        self.assertEqual(tty.getvalue().count(pw), 1)
        self.assertEqual(config["rdp_scope"], "198.51.100.12")
        self.assertIn(main.WEB+"#192.0.2.123\n", tty.getvalue())
        self.assertNotIn(pw, str(config))
        for group in ("[a-z]", "[A-Z]", "[0-9]", "[^a-zA-Z0-9]"):
            self.assertRegex(pw, group)

    def test_preflight_has_no_install_side_effects(self):
        with patch.object(sys, "argv", ["main.py", "--check"]), \
                patch.object(main, "check", return_value=self.host), \
                patch.object(main, "start_worker") as start, patch.object(main, "authorize") as auth:
            previous = os.umask(0o077)
            try:
                main.main()
            finally:
                os.umask(previous)
            start.assert_not_called()
            auth.assert_not_called()

    def test_revalidation_catches_network_change(self):
        changed = dict(self.host, network=dict(self.host["network"], gateway="192.0.2.254"))
        with patch.object(main.preflight, "inspect_host", return_value=changed), self.assertRaises(RuntimeError):
            main.same_target(self.host)

    def test_worker_does_not_accept_an_arbitrary_working_directory(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "cwd", return_value=Path(tmp)):
            with self.assertRaisesRegex(RuntimeError, "authorized private"):
                main.worker()

    def test_default_scope_absent(self):
        with patch.dict(os.environ, SSH_CONNECTION=""):
            self.assertEqual(main.default_scope(), "")
            with self.assertRaises(ValueError):
                main.authorize(Terminal(["YES\n", "\n"]), self.host)
