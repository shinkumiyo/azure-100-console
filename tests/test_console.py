import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from deploy import console, caddy_manager


class MenuTests(unittest.TestCase):
    def test_access_retries_until_explicit_return(self):
        apply = Mock(side_effect=[ValueError("Invalid"), None])
        with patch.object(console.sys.stdin, "isatty", return_value=True), \
             patch.object(console, "output", return_value=""), \
             patch.object(console, "show") as show, patch("builtins.print"), \
             patch("builtins.input", side_effect=["3", "", "1", "invalid", "1", "panel.example.org", "0"]):
            console.access_menu(False, "env", apply)
        self.assertEqual(apply.call_count, 2)
        show.assert_called_once_with("env")

    def test_managed_site_validation_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "Caddyfile"
            old = b"example.org {\n respond ok\n}\n"
            cfg.write_bytes(old)
            def replace(content, expected):
                self.assertEqual(cfg.read_bytes(), expected)
                cfg.write_bytes(content)

            def site():
                return console.site("1", "panel.example.org", caddy_manager.caddyfile, root)

            stat = Path.stat
            def owned(path, *args, **kwargs):
                result = stat(path, *args, **kwargs)
                return Mock(st_uid=0, st_mode=result.st_mode & ~0o022)

            with patch.object(console, "system_caddy", return_value=True), \
                 patch.object(console, "CADDY", cfg), patch.object(console, "output", return_value="caddy"), \
                 patch.object(console, "put", side_effect=replace), patch.object(Path, "stat", owned), \
                 patch.object(subprocess, "run", return_value=Mock(returncode=1)) as run:
                with self.assertRaisesRegex(RuntimeError, "校验"):
                    with site():
                        self.fail()
                self.assertEqual(cfg.read_bytes(), old)
                run.return_value.returncode = 0
                with self.assertRaisesRegex(RuntimeError, "TLS"):
                    with site() as mode:
                        self.assertEqual(mode, "2")
                        self.assertIn(b"panel.example.org", cfg.read_bytes())
                        raise RuntimeError("TLS")
                self.assertEqual(cfg.read_bytes(), old)
                self.assertFalse((root / "managed-site").exists())
