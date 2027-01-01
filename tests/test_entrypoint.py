"""Exercise the interactive and cancellation paths without a real server."""
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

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

    def test_each_confirmation_requires_y(self):
        for phrase in ("", "yes", "YES", "n", "ERASE /dev/vda"):
            for lines in ([phrase+"\n", "\n", "y\n"], ["y\n", "\n", phrase+"\n"]):
                with self.subTest(lines=lines), self.assertRaisesRegex(RuntimeError, "Cancelled"):
                    main.authorize(Terminal(lines), self.host)

    def test_eof_never_grants_access_or_confirms(self):
        for lines in ([], ["y\n"], ["y\n", "\n"]):
            with self.subTest(lines=lines), self.assertRaisesRegex(RuntimeError, "No confirmation"):
                main.authorize(Terminal(lines), self.host)

    def test_secret_and_link(self):
        tty = Terminal(["y\n", "198.51.100.12\n", "y\n"])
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

    def test_blank_scope_means_any_with_or_without_ssh(self):
        for ssh in ("", "8.8.8.8 55777 192.0.2.123 22"):
            with self.subTest(ssh=ssh), patch.dict(os.environ, SSH_CONNECTION=ssh):
                tty = Terminal(["y\n", "\n", "y\n"])
                config, _ = main.authorize(tty, self.host)
                self.assertEqual(config["rdp_scope"], "any")
                text = tty.getvalue()
                self.assertIn("entire internet", text)
                self.assertIn("Allowed from: any", text)
                self.assertIn("Erase ALL data on /dev/vda", text)
                self.assertTrue(text.isascii())

    def test_follow_reads_current_run_through_failure(self):
        with patch.object(main.subprocess, "run", side_effect=[
                Mock(returncode=0), Mock(), Mock(returncode=3), Mock()]) as run, \
                patch.object(main.time, "sleep"):
            main.follow_progress(Path("/tmp/vps2windows-fixture"))
        commands = [c.args[0] for c in run.call_args_list]
        self.assertEqual([c[0] for c in commands], ["systemctl", "journalctl"] * 2)
        self.assertEqual(commands[1], commands[3])
        self.assertIn("--identifier=vps2windows-fixture", commands[1])
        self.assertIn("--cursor-file=/tmp/vps2windows-fixture/journal.cursor", commands[1])

    def test_detaching_does_not_stop_worker(self):
        with patch.object(main.subprocess, "run", side_effect=KeyboardInterrupt) as run:
            main.follow_progress(Path("/tmp/vps2windows-fixture"))
        run.assert_called_once_with(["systemctl", "is-active", "--quiet", main.UNIT])
