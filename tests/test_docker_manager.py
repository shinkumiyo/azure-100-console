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
        with patch.object(dm, "build", return_value="image"), self.assertRaises(RuntimeError):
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
