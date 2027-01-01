"""Exercise only temporary offline fixtures. Never run the provisioning script."""

import base64
import os
from pathlib import Path
import tempfile
import unittest
from xml.etree import ElementTree

from windows.render import render


class TestRenderer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.target = Path(tmp.name)
        self.scripts = self.target / "Windows" / "Setup" / "Scripts"
        self.answer = self.target / "Windows" / "Panther" / "unattend.xml"
        self.password = "Xy2!@%-+" * 4
        self.settings = {
            "hostname": "WIN-TEST",
            "mac": "02:00:00:aa:bb:cc",
            "mode": "static",
            "address": "192.0.2.45/24",
            "gateway": "192.0.2.1",
            "dns": ["192.0.2.53", "192.0.2.54"],
            "rdp_scope": "198.51.100.0/24",
        }

    def make(self, **changes):
        render(self.target, dict(self.settings, **changes), self.password)
        return (self.scripts / "SetupComplete.cmd").read_text(encoding="ascii")

    def test_static(self):
        cmd = self.make(ipv6="2001:db8::2/64", gateway6="fe80::1")
        helper = (self.scripts / "Resolve-Nic.ps1").read_text(encoding="ascii")
        self.assertIn("02-00-00-AA-BB-CC", helper)
        self.assertIn("MACAddress='02:00:00:AA:BB:CC'", cmd)
        self.assertIn("name=%nic%", cmd)
        self.assertIn("address=192.0.2.45 mask=255.255.255.0 gateway=192.0.2.1", cmd)
        self.assertIn("source=static address=192.0.2.53 validate=no", cmd)
        self.assertIn("address=192.0.2.54 index=2 validate=no", cmd)
        self.assertIn("address=2001:db8::2/64 store=persistent", cmd)
        self.assertIn("nexthop=fe80::1 store=persistent", cmd)
        self.assertIn("TermService start= auto", cmd)
        self.assertIn("sc.exe start TermService", cmd)
        self.assertIn("UserAuthentication /t REG_DWORD /d 1", cmd)
        self.assertIn('group="Remote Desktop" new enable=no', cmd)
        self.assertIn("protocol=TCP localport=3389 remoteip=198.51.100.0/24", cmd)
        self.assertEqual(cmd.count("action=allow"), 1)
        self.assertLess(cmd.index("remoteip="), cmd.index("fDenyTSConnections"))
        self.assertNotIn("shutdown", cmd.lower())
        self.assertNotIn("Register-ScheduledTask", helper)

    def test_dhcp(self):
        cmd = self.make(mode="dhcp", rdp_scope="any")
        self.assertIn("set address name=%nic% source=dhcp", cmd)
        self.assertIn("set dnsservers name=%nic% source=dhcp", cmd)
        self.assertIn("remoteip=any", cmd)
        self.assertNotIn("192.0.2.", cmd)
        self.assertNotIn("source=static", cmd)
        self.assertNotIn("ipv6 add", cmd)

    def test_dhcp_without_lease(self):
        cmd = self.make(mode="dhcp", address="", gateway="", dns=[], rdp_scope="203.0.113.7")
        self.assertIn("remoteip=203.0.113.7 ", cmd)

    def test_answer_and_line_endings(self):
        cmd = self.make()
        root = ElementTree.parse(self.answer)
        ns = {"w": "urn:schemas-microsoft-com:unattend"}
        self.assertEqual(root.findtext(".//w:ComputerName", namespaces=ns), "WIN-TEST")
        section = root.find(".//w:AdministratorPassword", ns)
        self.assertEqual(section.findtext("w:PlainText", namespaces=ns), "false")
        hidden = section.findtext("w:Value", namespaces=ns)
        self.assertEqual(base64.b64decode(hidden).decode("utf-16le"),
                         self.password + "AdministratorPassword")
        self.assertNotIn(hidden, cmd)
        self.assertIn(r'del /f /q "%SystemRoot%\Panther\unattend.xml"', cmd)
        for path in [self.answer, *self.scripts.iterdir()]:
            data = path.read_bytes()
            self.assertNotIn(self.password.encode(), data)
            self.assertNotIn(b"\n", data.replace(b"\r\n", b""))
            self.assertNotIn(b"\r\r", data)
            self.assertNotIn(b"@NETWORK@", data)
            self.assertNotIn(b"@MAC@", data)
            self.assertNotIn(b"@SCOPE@", data)
            if os.name == "posix":
                self.assertEqual(path.stat().st_mode & 0o077, 0)

    def test_reject_before_writing(self):
        for field, bad in [
            ("hostname", "WIN&bad"), ("hostname", "1234"), ("hostname", "X" * 16),
            ("mac", "02:00:00:aa:bb:cc\nbad"), ("mac", "01:00:00:00:00:01"),
            ("mode", "auto"), ("address", "192.0.2.45/32"), ("address", "192.0.2.45/31"),
            ("address", "192.0.2.255/24"), ("gateway", "198.51.100.1"),
            ("gateway", "192.0.2.45"), ("gateway", "192.0.2.255"),
            ("dns", []), ("dns", ["127.0.0.53"]), ("dns", ["192.0.2.1 & whoami"]),
            ("rdp_scope", "any & whoami"), ("rdp_scope", "192.0.2.7/24"),
            ("rdp_scope", "0.0.0.0/0"), ("rdp_scope", "192.0.2.1,any"),
            ("ipv6", "2001:db8::2%a&bad/64"), ("gateway6", "fe80::1"),
        ]:
            with self.subTest(field=field, bad=bad):
                with self.assertRaises(ValueError):
                    self.make(**{field: bad})
                self.assertEqual(list(self.target.iterdir()), [])
        for pwd in ("short", "a" * 32, self.password[:-1] + "\n"):
            with self.assertRaises(ValueError) as caught:
                render(self.target, self.settings, pwd)
            self.assertNotIn(pwd, str(caught.exception))
        self.assertEqual(list(self.target.iterdir()), [])

    def test_refuse_existing_files(self):
        self.answer.parent.mkdir(parents=True)
        self.answer.write_bytes(b"existing")
        with self.assertRaises(FileExistsError):
            self.make()
        self.assertEqual(self.answer.read_bytes(), b"existing")
        self.assertFalse(self.scripts.exists())

    @unittest.skipUnless(os.name == "posix", "Linux image mount")
    def test_refuse_symlink_escape(self):
        other = self.target / "outside"
        other.mkdir()
        (self.target / "Windows").symlink_to(other, target_is_directory=True)
        with self.assertRaises(FileExistsError):
            self.make()
        self.assertEqual(list(other.iterdir()), [])
