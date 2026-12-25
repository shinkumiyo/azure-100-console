import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from deploy import console, caddy_manager


class MenuTests(unittest.TestCase):
    def test_login_summary_renders_once_after_entry_and_waits_only_on_interactive_install(self):
        import io
        import os
        cfg = {"AZURE_MANAGER_ORIGIN": "https://panel.example.org", "AZURE_MANAGER_ENTRY": "demo"}
        creds = "管理员：demo-user\n临时密码：example-only\n首次登录必须修改用户名和密码。"
        for mode, tty in (("原生", True), ("Docker", True), ("", True), ("原生", False), ("Docker", False)):
            with self.subTest(mode=mode, tty=tty), patch.dict(os.environ, {"TERM": "xterm"}, clear=True), \
                 patch.object(console, "read", return_value=cfg), patch("builtins.input") as wait, \
                 patch("sys.stdout", new_callable=io.StringIO) as out, patch("sys.stdin.isatty", return_value=tty):
                out.isatty = lambda: tty
                console.login_summary(None, creds, mode)
                result = out.getvalue()
                self.assertEqual(result.count("example-only"), 1)
                self.assertLess(result.index("https://panel.example.org/demo"), result.index("demo-user"))
                self.assertLess(result.index("demo-user"), result.index("example-only"))
                self.assertEqual(wait.call_count, int(tty and bool(mode)))
                if tty:
                    self.assertIn("\033[1;30;103mexample-only\033[0m", result)
                else:
                    self.assertNotIn("\033", result)
                    self.assertTrue(result.rstrip().endswith(creds))

    def test_narrow_terminal_stacks_actions_and_never_prints_a_secret_entry(self):
        import io
        import os
        with patch("sys.stdout", new_callable=io.StringIO) as out, patch.object(
                console.shutil, "get_terminal_size", return_value=os.terminal_size((40, 24))):
            console.draw_menu(False, "1234567890", True, "https://panel.example.org", False)
        lines = out.getvalue().splitlines()
        self.assertTrue(all(console.cells(line) <= 40 for line in lines))
        self.assertEqual(len([line for line in lines if "[" in line]), 9)

    def test_menu_shows_access_and_precise_actions_without_terminal_codes(self):
        from io import StringIO
        with patch("sys.stdout", new_callable=StringIO) as stdout:
            console.draw_menu(True, "abcd", True, "", True)
        result = stdout.getvalue()
        for i in range(9):
            self.assertEqual(result.count(f"[{i}]"), 1)
        for label in ("公网 HTTP", "检查并升级面板", "重置密码并清除验证方式", "完整卸载"):
            self.assertIn(label, result)
        self.assertNotIn("\033", result)

    def test_access_retries_bad_input_and_returns_on_success(self):
        apply = Mock(side_effect=[ValueError("Invalid"), None])
        with patch.object(console.sys.stdin, "isatty", return_value=True), \
             patch.object(console, "proxy_plan", return_value=("new", "", None)), \
             patch.object(console, "show") as show, patch("builtins.print"), patch.object(subprocess, "run"), \
             patch("builtins.input", side_effect=["3", "", "1", "invalid", "1", "panel.example.org", "0"]):
            console.access_menu(False, "env", apply)
        self.assertEqual(apply.call_count, 2)
        show.assert_called_once_with("env")

    def test_access_failure_returns_to_main_without_another_prompt(self):
        with patch.object(console.sys.stdin, "isatty", return_value=True), \
             patch.object(console, "access", side_effect=[("1", "panel.example.org")]), \
             patch("builtins.print"):
            console.access_menu(False, "env", Mock(side_effect=RuntimeError("conflict")))

    def test_managed_site_validation_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "Caddyfile"
            old = b"example.org {\n respond ok\n}\n"
            cfg.write_bytes(old)
            def replace(content, expected, path):
                self.assertEqual(path, cfg)
                self.assertEqual(cfg.read_bytes(), expected)
                cfg.write_bytes(content)

            def site():
                return console.site("1", "panel.example.org", caddy_manager.caddyfile, root)

            stat = Path.stat
            def owned(path, *args, **kwargs):
                result = stat(path, *args, **kwargs)
                return Mock(st_uid=0, st_mode=result.st_mode & ~0o022)

            with patch.object(console, "proxy_plan", return_value=("system", "Caddy", None)), \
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
