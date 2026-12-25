import errno
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deploy import caddy_manager as cm


class CaddyTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.stage = root / "stage"
        self.stage.mkdir()
        self.enterContext(patch.multiple(cm, ENV=root / "env", SERVICE=root / "service",
                                         PROXY=root / "proxy"))
        self.old = b"AZURE_MANAGER_ENTRY=example\nAZURE_MANAGER_SECURE_COOKIE=false\n"
        cm.ENV.write_bytes(self.old)
        self.system = self.enterContext(patch.object(cm.subprocess, "run"))
        self.system.return_value.returncode = 0

    def test_first_install_domain_or_skip(self):
        with patch.object(cm, "ROOT", self.stage), patch.object(cm, "configure") as configure, \
             patch.object(cm.sys, "argv", ["manager", "first-install"]), \
             patch.object(cm.runpy, "run_path", return_value={
                 "access_menu": lambda *args: None,
                 "site": lambda mode, *a: __import__("contextlib").nullcontext(mode)}) as helpers:
            cm.main()
            configure.assert_not_called()
            helpers.return_value["access_menu"] = lambda first, path, apply: apply("1", "Panel.example.org")
            cm.main()
            self.assertEqual(configure.call_args.args[1:], ("1", "panel.example.org"))

    def test_package_sources(self):
        with patch.object(cm.shutil, "which", side_effect=lambda name: name == "apt-get"), \
             patch.object(cm.os, "access", return_value=False):
            (self.stage / "caddy_test.deb").touch()
            self.assertEqual(cm.caddy_binary(self.stage), self.stage / "pkg/usr/bin/caddy")
        for manager in ("dnf", "zypper", "pacman"):
            self.system.reset_mock()
            with self.subTest(manager=manager), patch.object(cm.shutil, "which", side_effect=lambda name: name == manager), \
                 patch.object(Path, "is_file", side_effect=[False, False, True]):
                self.assertEqual(cm.caddy_binary(self.stage), Path("/usr/bin/caddy"))
                self.assertEqual(self.system.call_args.args[0][0], manager)

    def test_domain_and_config(self):
        self.assertIn("panel.example.org {", cm.caddyfile("Panel.Example.org"))
        self.assertIn("reverse_proxy 127.0.0.1:7777", cm.caddyfile("panel.example.org"))
        for value in ["*.test", "host", "127.0.0.1", "a..org", "example.org\nimport foo.org",
                      "https://example.org", "demo.org:8080", "a-.test", "a/b.net"]:
            with self.assertRaises(ValueError):
                cm.caddyfile(value)

    def test_busy_port_leaves_settings_untouched(self):
        with patch.object(cm.socket, "getaddrinfo"), patch.object(cm.socket, "socket") as sock:
            sock.return_value.__enter__.return_value.bind.side_effect = OSError()
            with self.assertRaisesRegex(RuntimeError, "TCP 80"):
                cm.configure(self.stage, "1", "panel.example.org")
        self.system.assert_not_called()
        self.assertEqual(cm.ENV.read_bytes(), self.old)

    def test_ipv6_disabled_does_not_block_ipv4(self):
        with patch.object(cm.socket, "has_ipv6", True), patch.object(cm.socket, "socket") as factory:
            sock = factory.return_value.__enter__.return_value
            disabled = OSError(errno.EADDRNOTAVAIL, "IPv6 disabled")
            sock.bind.side_effect = [None, disabled, None, disabled]
            cm.check_ports()
            self.assertEqual(sock.listen.call_count, 2)

    def test_port_errors_are_specific(self):
        for code, message in ((errno.EACCES, "拒绝绑定"), (errno.EADDRINUSE, "端口已被占用")):
            with self.subTest(code=code), patch.object(cm.socket, "socket") as factory:
                factory.return_value.__enter__.return_value.bind.side_effect = OSError(code, "failed")
                with self.assertRaisesRegex(RuntimeError, "IPv4 TCP 80 .*" + message):
                    cm.check_ports()

    def test_setup_and_disable(self):
        (self.stage / "new").mkdir()
        with patch.object(cm, "prepare"), patch.object(cm, "ready") as ready:
            cm.configure(self.stage, "1", "panel.example.org")
            ready.assert_called_with("panel.example.org", True)
            self.assertIn(b"AZURE_MANAGER_ORIGIN=https://panel.example.org", cm.ENV.read_bytes())
            self.assertIn(b"SECURE_COOKIE=true", cm.ENV.read_bytes())
            cm.configure(self.stage, "3", "")
            self.assertNotIn(b"ORIGIN=", cm.ENV.read_bytes())
            self.assertIn(b"TRUST_PROXY=false", cm.ENV.read_bytes())
            cm.remove_service(purge=True)
            self.assertFalse(cm.SERVICE.exists())
            self.assertNotIn("'caddy.service'", str(self.system.call_args_list))

    def test_certificate_failure_restores_previous_config(self):
        cm.SERVICE.write_bytes(b"previous")
        cm.PROXY.mkdir()
        (cm.PROXY / "Caddyfile").write_bytes(b"old")
        (self.stage / "new").mkdir()
        with patch.object(cm, "prepare"), patch.object(cm, "ready", side_effect=[None, RuntimeError("TLS")]):
            with self.assertRaisesRegex(RuntimeError, "TLS"):
                cm.configure(self.stage, "1", "panel.example.org")
        self.assertEqual(cm.ENV.read_bytes(), self.old)
        self.assertEqual((cm.PROXY / "Caddyfile").read_bytes(), b"old")
        self.assertEqual(cm.SERVICE.read_bytes(), b"previous")
        self.system.assert_called_with(("systemctl", "enable", "--now", cm.UNIT), check=True)
