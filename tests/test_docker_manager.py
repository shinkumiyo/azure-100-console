import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, call

from deploy import docker_manager as dm


class DockerManagerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        def use(p):
            value = p.start()
            self.addCleanup(p.stop)
            return value
        use(patch.multiple(dm, HOME=root, ENV=root/"env", STATE=root/"state",
                           MENU=root/"menu", PROFILE=root/"profile"))
        dm.STATE.mkdir()
        self.key = "a" * 43
        dm.save_config(self.key)
        self.docker = use(patch.object(dm, "docker", return_value=""))
        self.obj = {"Image": "old", "Id": "abc"}
        self.owned = use(patch.object(dm, "owned", return_value=self.obj))
        self.inspect = use(patch.object(dm, "inspect", return_value=None))
        self.ready = use(patch.object(dm, "ready"))

    def test_caddy_and_manual(self):
        with patch.object(dm, "retire", side_effect=[None, "prev"]):
            dm.configure("1", "Panel.Example.org")
        self.assertEqual(dm.config()["AZURE_MANAGER_ORIGIN"], "https://panel.example.org")
        self.assertEqual(dm.config()["AZURE_MANAGER_SECURE_COOKIE"], "true")
        self.assertEqual(dm.config()["AZURE_MANAGER_ENTRY"], self.key)
        self.ready.assert_called_with("panel.example.org", True)
        self.assertIn("reverse_proxy 127.0.0.1:7777", dm.caddyfile("panel.example.org"))
        self.assertNotIn("docker.sock", str(self.docker.call_args_list))
        with patch("builtins.input", return_value="SSH"):
            dm.configure("3", "")
        self.assertNotIn("AZURE_MANAGER_ORIGIN", dm.config())
        self.assertEqual(dm.config()["AZURE_MANAGER_TRUST_PROXY"], "false")

    def test_certificate_rollback(self):
        before = dm.ENV.read_bytes()
        self.ready.side_effect = [None, RuntimeError("certificate failed")]
        with patch.object(dm, "restore") as restore, self.assertRaises(RuntimeError):
            dm.configure("1", "panel.example.org")
        self.assertEqual(dm.ENV.read_bytes(), before)
        self.assertEqual(restore.call_args_list, [call(dm.NAME, "abc"), call(dm.PROXY, "abc")])

    def test_bad_domain(self):
        for value in ["a", "a.example\nimport x", "1.2.3.4", "https://x.test", "*.example.org"]:
            with self.assertRaises(RuntimeError):
                dm.configure("1", value)
        self.docker.assert_not_called()

    def test_upgrade_rollback(self):
        db = dm.STATE / "database.db"
        db.write_text("before")
        def fail(*args):
            self.assertFalse((dm.HOME / "backups").exists())
            raise RuntimeError("migration failed")
        self.ready.side_effect = fail
        with patch.object(dm, "build", return_value="image"), \
             patch.object(dm, "active_tasks", return_value=[]), \
             patch.object(dm, "backup_db", return_value=None), \
             self.assertRaises(RuntimeError):
            dm.upgrade(dm.HOME, "a" * 40)
        self.assertEqual(db.read_text(), "before")
        self.docker.assert_called_with("start", "abc")

    def test_reset_restarts_on_failure(self):
        with patch("builtins.input", return_value="Y"), \
             patch.object(dm, "cli", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            dm.menu(["7"])
        self.docker.assert_called_with("start", "abc")

    def test_cancel_uninstall(self):
        for answer in ("", "n", "N", "no", "yes", "UNINSTALL", "1"):
            with self.subTest(answer=answer), patch("builtins.input", return_value=answer):
                dm.menu(["8"])
        self.docker.assert_not_called()
        self.assertTrue(dm.ENV.exists())

    def test_unlock_and_restart(self):
        self.owned.side_effect = [{"State": {"Status": "running"}, "Id": "abc"}, None, self.obj]
        dm.menu(["5", "192.0.2.1"])
        self.docker.assert_called_with("exec", "abc", "flask", "--app", "app", "unlock-ip", "--", "192.0.2.1")
        with patch("builtins.input", return_value="y"):
            dm.menu(["6"])
        self.ready.assert_called_once()

    def test_existing_install_blocked(self):
        with self.assertRaises(RuntimeError):
            dm.install(dm.HOME, "a" * 40)
        self.docker.assert_not_called()


class ContainerOwnershipTests(unittest.TestCase):
    def test_unrelated_container(self):
        foreign = {"Config": {"Labels": {}}, "Mounts": []}
        with patch.object(dm, "inspect", return_value=foreign):
            for role in (dm.NAME, dm.PROXY):
                with self.assertRaises(RuntimeError):
                    dm.owned(role, role)

    def test_domain_accepts_punycode_tld(self):
        self.assertEqual(dm.domain("Panel.XN--FIQS8S"), "panel.xn--fiqs8s")

    def test_ready_tls_passes_cacert_and_reports_last_reason(self):
        import os
        import subprocess
        with tempfile.TemporaryDirectory() as td:
            ca = Path(td) / "root.crt"
            ca.write_text("cert")
            seen = []

            def fake_run(cmd, text=True, capture_output=True):
                seen.append(cmd)
                return subprocess.CompletedProcess(cmd, 60, "", "curl: (60) SSL certificate problem")

            with patch.dict(os.environ, CURL_CA_BUNDLE=str(ca)), \
                 patch.object(dm.subprocess, "run", side_effect=fake_run), \
                 patch.object(dm.time, "monotonic", side_effect=[0, 0, 200]), \
                 patch.object(dm.time, "sleep"):
                with self.assertRaises(RuntimeError) as ctx:
                    dm.ready("panel.example.test", tls=True)
            self.assertIn("--cacert", seen[0])
            self.assertIn(str(ca), seen[0])
            self.assertIn("curl=60", str(ctx.exception))

    def test_active_tasks_and_backup_db_and_prune_images(self):
        import sqlite3
        import time
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "database.db"
            conn = sqlite3.connect(str(db_path))
            conn.execute("CREATE TABLE operation_log (id INTEGER PRIMARY KEY, action TEXT, target TEXT, status TEXT)")
            conn.execute("INSERT INTO operation_log (action, target, status) VALUES ('创建 VM', 'rg-live', '执行中')")
            conn.commit()
            conn.close()
            self.assertEqual(dm.active_tasks(db_path), [("创建 VM", "rg-live")])
            s1 = dm.backup_db(db_path)
            self.assertTrue(s1.is_file())
            time.sleep(0.01)
            snap_dir = db_path.parent / "pre-upgrade-backups"
            (snap_dir / "database.db.pre-upgrade-20000101T000000Z.bak").write_bytes(b"old1")
            (snap_dir / "database.db.pre-upgrade-20000101T000001Z.bak").write_bytes(b"old2")
            dm.backup_db(db_path)
            self.assertEqual(len(list(snap_dir.glob("database.db.pre-upgrade-*.bak"))), 2)
        tag_keep_cur = "az100-local:" + "a" * 40
        tag_keep_prev = "az100-local:" + "b" * 40
        tag_drop = "az100-local:" + "c" * 40
        listing = "\n".join([
            f"sha256:cur {tag_keep_cur}",
            f"sha256:prev {tag_keep_prev}",
            f"sha256:old {tag_drop}",
        ])
        with patch.object(dm, "docker", return_value=listing) as mock_docker:
            dm.prune_old_images({"sha256:cur", "sha256:prev"})
        mock_docker.assert_any_call("image", "rm", tag_drop)
        self.assertEqual([c.args for c in mock_docker.call_args_list if c.args[:2] == ("image", "rm")],
                         [("image", "rm", tag_drop)])

    def test_ready_tls_fails_fast_on_caddy_port_conflict(self):
        import subprocess

        def fake_run(cmd, text=True, capture_output=True, **kwargs):
            if cmd[0] == "curl":
                return subprocess.CompletedProcess(cmd, 7, "", "curl: (7) Failed to connect")
            if cmd[:2] == ["docker", "inspect"]:
                return subprocess.CompletedProcess(cmd, 0, "restarting 2\n", "")
            if cmd[:2] == ["docker", "logs"]:
                return subprocess.CompletedProcess(cmd, 0, "", "listen tcp :443: bind: address already in use")
            raise AssertionError(f"unexpected cmd: {cmd}")

        with patch.object(dm.subprocess, "run", side_effect=fake_run), \
             patch.object(dm.time, "sleep") as sleep_mock:
            with self.assertRaisesRegex(RuntimeError, "80 / 443"):
                dm.ready("panel.example.test", tls=True)
        sleep_mock.assert_not_called()
