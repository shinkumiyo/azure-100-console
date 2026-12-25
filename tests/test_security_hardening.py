"""Security regression tests for P0/P1 hardening and isolated executor IPC."""
import importlib.util
import json
import os
import secrets
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pyotp
from sqlalchemy import create_engine

ROOT = Path(__file__).resolve().parents[1]
AZURE_DIR = ROOT / "azure"
if str(AZURE_DIR) not in sys.path:
    sys.path.insert(0, str(AZURE_DIR))

# Never initialize a real panel database when this suite is run by itself.
os.environ["AZURE_MANAGER_DATABASE_URI"] = "sqlite:///:memory:"
os.environ["AZURE_MANAGER_MASTER_KEY"] = secrets.token_urlsafe(48)
import app as app_module  # noqa: E402
import executor_service  # noqa: E402
import security_policy  # noqa: E402


def _load_console_module():
    spec = importlib.util.spec_from_file_location("deploy_console", ROOT / "deploy" / "console.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class SecurityHardeningTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "test.db"
        self.orig_cwd = os.getcwd()
        os.chdir(self.tmpdir.name)
        self.orig_config = {key: app_module.app.config[key] for key in
                            ("TESTING", "SQLALCHEMY_DATABASE_URI", "SESSION_COOKIE_SECURE")}
        app_module.app.config.update(
            TESTING=True,
            SQLALCHEMY_DATABASE_URI="sqlite:///" + self.db_path.as_posix(),
            SESSION_COOKIE_SECURE=False,
        )
        app_module.executor_client = None
        with app_module.app.app_context():
            # Flask-SQLAlchemy 3 creates the engine once at init_app, before this fixture.
            self.orig_engine = app_module.db.engine
            app_module.db.engines[None] = create_engine(app_module.app.config["SQLALCHEMY_DATABASE_URI"])
            app_module.db.drop_all()
            app_module.ensure_database_schema()
            user = app_module.User(username="admin")
            user.set_password("Strong-Pass-1234!")
            app_module.db.session.add(user)
            app_module.db.session.commit()
            self.user_id = user.id
        self.client = app_module.app.test_client()
        self.pw = "Strong-Pass-1234!"

    def tearDown(self):
        app_module.executor_client = None
        with app_module.app.app_context():
            app_module.db.session.remove()
            app_module.db.engine.dispose()
            app_module.db.engines[None] = self.orig_engine
        app_module.app.config.update(self.orig_config)
        os.chdir(self.orig_cwd)
        self.tmpdir.cleanup()

    def csrf(self):
        with self.client.session_transaction() as sess:
            token = sess.get("_csrf_token")
            if not token:
                token = secrets.token_hex(16)
                sess["_csrf_token"] = token
            return token

    def login(self, otp=""):
        self.client.get("/login")
        return self.client.post("/login", data={
            "username": "admin",
            "password": self.pw,
            "otp": otp,
            "csrf_token": self.csrf(),
        })

    def add_cred(self, name="sub-a", sub_id="11111111-1111-1111-1111-111111111111"):
        with app_module.app.app_context():
            c = app_module.Credential(
                account=name,
                auth_type="service_principal",
                client_id="22222222-2222-2222-2222-222222222222",
                tenant_id="33333333-3333-3333-3333-333333333333",
                subscription_id=sub_id,
            )
            c.set_client_secret("fake-azure-secret")
            app_module.db.session.add(c)
            app_module.db.session.commit()
            return c.id, sub_id

    def enable_totp(self):
        secret = pyotp.random_base32()
        with app_module.app.app_context():
            prof = app_module.SecurityProfile.query.get(self.user_id) or app_module.SecurityProfile(user_id=self.user_id)
            prof.otp = app_module.credential_cipher.encrypt(secret)
            prof.passkey = None
            prof.last_step = -1
            app_module.db.session.add(prof)
            app_module.db.session.commit()
        return secret

    def enable_passkey_stub(self):
        with app_module.app.app_context():
            prof = app_module.SecurityProfile.query.get(self.user_id) or app_module.SecurityProfile(user_id=self.user_id)
            prof.passkey = b"fake-registered-passkey"
            prof.otp = None
            app_module.db.session.add(prof)
            app_module.db.session.commit()

    def _create_vm_form(self, sub_id, **extra):
        data = {
            "csrf_token": self.csrf(),
            "expected_subscription": sub_id,
            "tag": "lab-vm",
            "location": "eastasia",
            "size": "Standard_B2ats_v2",
            "os": "Debian_12_X64",
            "disk": "64",
            "disk_type": "Standard_LRS",
            "count": "1",
        }
        data.update(extra)
        return data

    # --- P0-2 / P0-3: Three-mode auth & single-use grants ---

    def test_opening_or_cancelling_create_never_counts_as_bad_credentials(self):
        cid, sub = self.add_cred()
        self.login()
        url = f"/account/{cid}/vm/create"
        headers = {"Accept": "application/json"}
        for _ in range(6):
            challenge = self.client.post(url, data=self._create_vm_form(sub), headers=headers)
            self.assertTrue(challenge.get_json()["auth_required"])
        with app_module.app.app_context():
            self.assertEqual(app_module.LoginLimit.query.count(), 0)
        with patch.object(app_module, "queue_operation") as queued:
            wrong = self.client.post(url, data=self._create_vm_form(sub, admin_password="bad"), headers=headers)
            self.assertFalse(wrong.get_json()["auth_required"])
            self.assertEqual(self.client.post(url, data=self._create_vm_form(""), headers=headers).status_code, 409)
            queued.assert_not_called()
        with app_module.app.app_context():
            self.assertEqual(app_module.LoginLimit.query.filter_by(key="ip:127.0.0.1").count(), 1)

    def test_verify_saved_login_receipt_with_subscription_grant(self):
        cid, sub = self.add_cred()
        self.login()
        with app_module.app.app_context():
            row = app_module.OperationLog(credential_id=cid, action="创建 VM", account="demo", target="lab", status="成功")
            app_module.db.session.add(row)
            app_module.db.session.commit()
            rid = row.id
            app_module._save_deploy_receipt(cid, {"log_id": rid, "password": "demo-value", "subscription_id": sub})
        grant = self.client.post("/security/authorize", json=dict(
            action="view_receipt", resource=f"receipt:{rid}", credential_id=cid, subscription_id=sub,
            params={"subscription_id": sub}, password=self.pw), headers={"X-CSRFToken": self.csrf()})
        fields = dict(expected_subscription=sub, grant_token=grant.get_json()["grant_token"], csrf_token=self.csrf())
        url = f"/account/{cid}/receipt/{rid}/password"
        self.assertEqual(self.client.post(url, data=fields).get_json()["password"], "demo-value")
        self.assertEqual(self.client.post(url, data=fields).status_code, 403)

    def test_create_vm_requires_reauth_for_password_mode(self):
        cid, sub_id = self.add_cred()
        self.login()
        with patch.object(app_module, "queue_operation", return_value=11):
            denied = self.client.post(f"/account/{cid}/vm/create", data=self._create_vm_form(sub_id),
                                      headers={"Accept": "application/json"})
            self.assertEqual(denied.status_code, 403)
            self.assertTrue(denied.get_json()["auth_required"])
            ok = self.client.post(f"/account/{cid}/vm/create",
                                  data=self._create_vm_form(sub_id, admin_password=self.pw),
                                  headers={"Accept": "application/json"})
            self.assertEqual(ok.status_code, 202)

    def test_totp_mode_create_requires_otp_delete_requires_password_and_otp(self):
        secret = self.enable_totp()
        totp = pyotp.TOTP(secret)
        cid, sub_id = self.add_cred()
        base_step = int(time.time() // 30) * 30 + 40
        with patch("time.time", return_value=base_step):
            self.assertEqual(self.login(otp=totp.at(base_step)).status_code, 302)
        with patch("time.time", return_value=base_step + 30), patch.object(app_module, "queue_operation", return_value=22):
            # create_vm without OTP fails even with password
            self.assertEqual(self.client.post(f"/account/{cid}/vm/create",
                                              data=self._create_vm_form(sub_id, admin_password=self.pw),
                                              headers={"Accept": "application/json"}).status_code, 403)
            # create_vm with OTP only succeeds (per P0-2)
            self.assertEqual(self.client.post(f"/account/{cid}/vm/create",
                                              data=self._create_vm_form(sub_id, otp=totp.at(base_step + 30)),
                                              headers={"Accept": "application/json"}).status_code, 202)
        with patch("time.time", return_value=base_step + 60), patch.object(app_module, "queue_operation", return_value=23):
            # delete without password fails even with OTP
            del_url = f"/account/{cid}/vm/delete"
            r1 = self.client.post(del_url, data={
                "csrf_token": self.csrf(), "expected_subscription": sub_id,
                "resource_group": "rg-1", "vm_name": "vm-1", "otp": totp.at(base_step + 60),
            }, headers={"Accept": "application/json"})
            self.assertEqual(r1.status_code, 403)
            # JSON error body (audit fix!)
            self.assertIn("error", r1.get_json())
            # delete with password + fresh OTP succeeds
            r2 = self.client.post(del_url, data={
                "csrf_token": self.csrf(), "expected_subscription": sub_id,
                "resource_group": "rg-1", "vm_name": "vm-1",
                "admin_password": self.pw, "otp": totp.at(base_step + 60),
            }, headers={"Accept": "application/json"})
            self.assertEqual(r2.status_code, 202)

    def test_passkey_cannot_downgrade_to_password_anywhere(self):
        self.login()
        cid, sub_id = self.add_cred()
        self.enable_passkey_stub()
        with patch.object(app_module, "queue_operation") as queue:
            self.assertEqual(self.client.post(f"/account/{cid}/vm/create",
                                              data=self._create_vm_form(sub_id, admin_password=self.pw),
                                              headers={"Accept": "application/json"}).status_code, 403)
            self.assertEqual(self.client.post(f"/account/{cid}/vm/delete", data={
                "csrf_token": self.csrf(), "expected_subscription": sub_id,
                "resource_group": "rg-1", "vm_name": "vm-1", "admin_password": self.pw,
            }, headers={"Accept": "application/json"}).status_code, 403)
            self.assertEqual(self.client.post("/security/policy", data={
                "csrf_token": self.csrf(), "mode": "readonly", "idle_timeout_minutes": "30",
                "max_session_hours": "12", "max_concurrent_creates": "2", "daily_create_limit": "10",
                "high_price_threshold": "50", "admin_password": self.pw,
            }, headers={"Accept": "application/json"}).status_code, 403)
            self.assertEqual(self.client.post("/settings/backup", data={
                "csrf_token": self.csrf(), "action": "create", "current_password": self.pw,
                "backup_password": "Backup-Password-999!", "backup_confirm": "Backup-Password-999!",
            }, follow_redirects=True).status_code, 200)
            queue.assert_not_called()

    def test_single_use_grant_replay_and_param_tamper_rejected(self):
        self.login()
        cid, sub_id = self.add_cred()
        grant_res = self.client.post("/security/authorize", json={
            "action": "delete_resource",
            "credential_id": cid,
            "subscription_id": sub_id,
            "resource": "rg-alpha",
            "params": {"resource_group": "rg-alpha"},
            "password": self.pw,
        }, headers={"X-CSRFToken": self.csrf()})
        self.assertEqual(grant_res.status_code, 200)
        token = grant_res.get_json()["grant_token"]

        with patch.object(app_module, "queue_operation", return_value=77):
            # Tampered resource group invalidates grant
            tampered = self.client.post(f"/account/{cid}/vm/delete", data={
                "csrf_token": self.csrf(), "expected_subscription": sub_id,
                "resource_group": "rg-beta", "vm_name": "vm", "grant_token": token,
            }, headers={"Accept": "application/json"})
            self.assertEqual(tampered.status_code, 403)
            # Original resource group succeeds once
            ok = self.client.post(f"/account/{cid}/vm/delete", data={
                "csrf_token": self.csrf(), "expected_subscription": sub_id,
                "resource_group": "rg-alpha", "vm_name": "vm", "grant_token": token,
            }, headers={"Accept": "application/json"})
            self.assertEqual(ok.status_code, 202)
            # Replay rejected
            replay = self.client.post(f"/account/{cid}/vm/delete", data={
                "csrf_token": self.csrf(), "expected_subscription": sub_id,
                "resource_group": "rg-alpha", "vm_name": "vm", "grant_token": token,
            }, headers={"Accept": "application/json"})
            self.assertEqual(replay.status_code, 403)

    # --- Audit fixes ---

    @patch("admin_security.factor_management_ready", new=lambda origin: True)
    def test_passkey_registration_prefers_resident_key(self):
        from fido2.server import Fido2Server
        from fido2.webauthn import PublicKeyCredentialRpEntity
        self.assertEqual(self.login().status_code, 302)
        test_server = Fido2Server(PublicKeyCredentialRpEntity(id="panel.example.test", name="Azure 100 Console"))
        with patch.object(app_module, "webauthn_server", test_server):
            resp = self.client.post("/security/factor", json={"action": "passkey", "password": self.pw},
                                    headers={"X-CSRFToken": self.csrf()})
        self.assertEqual(resp.status_code, 200)
        sel = resp.get_json()["publicKey"]["authenticatorSelection"]
        self.assertEqual(sel["residentKey"], "preferred")
        self.assertEqual(sel["userVerification"], "required")

    @patch("admin_security.factor_management_ready", new=lambda origin: True)
    def test_confirm_totp_keeps_qr_on_bad_code_and_accepts_adjacent_window(self):
        self.assertEqual(self.login().status_code, 302)
        setup = self.client.post("/security/factor", json={"action": "totp", "password": self.pw},
                                 headers={"X-CSRFToken": self.csrf()}).get_json()
        self.assertIsNotNone(setup)
        base_step = int(time.time() // 30) * 30 + 40
        totp = pyotp.TOTP(setup["secret"])
        with patch("time.time", return_value=base_step):
            bad = self.client.post("/security/factor", json={"action": "confirm-totp", "code": "000000"},
                                   headers={"X-CSRFToken": self.csrf()})
            self.assertEqual(bad.status_code, 403, f"location={bad.location}")
            # Adjacent previous window still accepted because secret was preserved
            prev_code = totp.at(base_step - 30)
            ok = self.client.post("/security/factor", json={"action": "confirm-totp", "code": prev_code},
                                  headers={"X-CSRFToken": self.csrf()})
            self.assertEqual(ok.status_code, 200)
            self.assertTrue(ok.get_json()["ok"])

    def test_recover_clears_setup_pending(self):
        with app_module.app.app_context():
            prof = app_module.SecurityProfile(user_id=self.user_id, setup_pending=True)
            app_module.db.session.add(prof)
            app_module.db.session.commit()
        runner = app_module.app.test_cli_runner()
        result = runner.invoke(args=["bootstrap-admin", "--recover"])
        self.assertEqual(result.exit_code, 0)
        with app_module.app.app_context():
            prof = app_module.SecurityProfile.query.get(self.user_id)
            self.assertTrue(prof.must_change)
            self.assertFalse(prof.setup_pending)

    def test_ipv6_host_allowed_in_gate_when_bound_all(self):
        with patch.dict(os.environ, {"AZURE_MANAGER_BIND": "0.0.0.0:7777"}):
            with app_module.app.test_client() as client:
                resp = client.get("/login", base_url="http://[::1]:7777")
                self.assertEqual(resp.status_code, 200)

    def test_orphan_disk_and_ip_name_validation(self):
        self.login()
        cid, sub_id = self.add_cred()
        with patch.object(app_module, "queue_operation") as queue:
            r1 = self.client.post(f"/account/{cid}/disk/delete", data={
                "csrf_token": self.csrf(), "expected_subscription": sub_id,
                "resource_group": "rg-1", "disk_name": "../etc/passwd", "admin_password": self.pw,
            })
            r2 = self.client.post(f"/account/{cid}/ip/delete", data={
                "csrf_token": self.csrf(), "expected_subscription": sub_id,
                "resource_group": "rg-1", "ip_name": "a" * 90, "admin_password": self.pw,
            })
            self.assertEqual(r1.status_code, 400)
            self.assertEqual(r2.status_code, 400)
            queue.assert_not_called()

    # --- P1: Security modes, sessions, IP whitelist, quotas ---

    def test_security_modes_strict_and_readonly_and_cli_freeze(self):
        self.login()
        cid, sub_id = self.add_cred()
        runner = app_module.app.test_cli_runner()
        # Readonly blocks both ordinary start and delete
        self.assertEqual(runner.invoke(args=["security-policy", "--mode", "readonly"]).exit_code, 0)
        with patch.object(app_module, "queue_operation") as queue:
            r_start = self.client.post(f"/account/{cid}/vm/start", data={
                "csrf_token": self.csrf(), "expected_subscription": sub_id,
                "resource_group": "rg-1", "vm_name": "vm-1",
            }, headers={"Accept": "application/json"})
            self.assertEqual(r_start.status_code, 403)
            queue.assert_not_called()
        # Strict mode requires re-auth even for start_vm
        self.assertEqual(runner.invoke(args=["security-policy", "--mode", "strict"]).exit_code, 0)
        with patch.object(app_module, "queue_operation", return_value=5):
            self.assertEqual(self.client.post(f"/account/{cid}/vm/start", data={
                "csrf_token": self.csrf(), "expected_subscription": sub_id,
                "resource_group": "rg-1", "vm_name": "vm-1",
            }, headers={"Accept": "application/json"}).status_code, 403)
            self.assertEqual(self.client.post(f"/account/{cid}/vm/start", data={
                "csrf_token": self.csrf(), "expected_subscription": sub_id,
                "resource_group": "rg-1", "vm_name": "vm-1", "admin_password": self.pw,
            }, headers={"Accept": "application/json"}).status_code, 302)

    def test_action_grant_is_specific_to_the_selected_power_operation(self):
        cid, sub = self.add_cred()
        self.login()
        with app_module.app.app_context():
            app_module.get_security_policy().mode = "strict"
            app_module.db.session.commit()
        fields = dict(resource_group="rg1", vm_name="demo", expected_subscription=sub, csrf_token=self.csrf())
        spec = dict(action="vm_power", credential_id=cid, subscription_id=sub, resource="rg1/demo",
                    password=self.pw, params=dict(resource_group="rg1", vm_name="demo", operation="vm_start"))
        grant = self.client.post("/security/authorize", json=spec, headers={"X-CSRFToken": self.csrf()})
        fields["grant_token"] = grant.get_json()["grant_token"]
        with patch.object(app_module, "queue_operation", return_value=11) as queue:
            self.assertEqual(self.client.post(f"/account/{cid}/vm/stop", data=fields).status_code, 403)
            queue.assert_not_called()
            self.assertEqual(self.client.post(f"/account/{cid}/vm/start", data=fields).status_code, 302)
            queue.assert_called_once()

    def test_session_idle_timeout_and_revoke_others(self):
        self.login()
        other_client = app_module.app.test_client()
        other_client.get("/login")
        with other_client.session_transaction() as sess:
            tok = secrets.token_hex(16)
            sess["_csrf_token"] = tok
        other_client.post("/login", data={"username": "admin", "password": self.pw, "csrf_token": tok})
        self.assertEqual(other_client.get("/settings?tab=security").status_code, 200)
        # Revoke others keeps current session alive
        self.client.post("/security/sessions/revoke", data={"csrf_token": self.csrf(), "target": "others"})
        self.assertEqual(self.client.get("/settings?tab=security").status_code, 200)
        self.assertEqual(other_client.get("/settings?tab=security").status_code, 302)
        # Idle timeout expires session
        with app_module.app.app_context():
            for row in app_module.AdminSession.query.all():
                row.last_seen_at = datetime.utcnow() - timedelta(minutes=31)
            app_module.db.session.commit()
        self.assertEqual(self.client.get("/settings?tab=security").status_code, 302)

    def test_ip_whitelist_and_cli_recovery(self):
        self.login()
        with app_module.app.app_context():
            pol = app_module.get_security_policy()
            pol.ip_whitelist = "198.51.100.0/24"
            app_module.db.session.commit()
        blocked = self.client.get("/settings", environ_base={"REMOTE_ADDR": "203.0.113.5"})
        self.assertEqual(blocked.status_code, 403)
        allowed = self.client.get("/settings", environ_base={"REMOTE_ADDR": "198.51.100.8"})
        self.assertEqual(allowed.status_code, 200)
        runner = app_module.app.test_cli_runner()
        self.assertEqual(runner.invoke(args=["security-policy", "--clear-ip-whitelist"]).exit_code, 0)
        self.assertEqual(self.client.get("/settings", environ_base={"REMOTE_ADDR": "203.0.113.5"}).status_code, 200)

    def test_create_concurrency_limit(self):
        self.login()
        cid, sub_id = self.add_cred()
        with app_module.app.app_context():
            for idx in range(3):
                app_module.db.session.add(app_module.OperationLog(
                    credential_id=cid, account="sub-a", action="创建 VM",
                    target=f"vm-{idx}", status="排队中",
                ))
            app_module.db.session.commit()
        res = self.client.post(f"/account/{cid}/vm/create",
                               data=self._create_vm_form(sub_id, admin_password=self.pw),
                               headers={"Accept": "application/json"})
        self.assertEqual(res.status_code, 429)

    def test_rotate_master_key_requires_confirm_and_reencrypts(self):
        cid, _ = self.add_cred()
        key_file = Path(self.tmpdir.name) / ".master-key"
        key_file.write_text("old-master-key-material-that-is-over-32-chars\n", encoding="utf-8")
        orig_cipher = app_module.credential_cipher
        app_module.credential_cipher = app_module.CredentialCipher("old-master-key-material-that-is-over-32-chars")
        try:
            with app_module.app.app_context():
                cred = app_module.Credential.query.get(cid)
                cred.set_client_secret("top-secret-sp")
                app_module._save_deploy_receipt(cid, {"log_id": 11, "password": "receipt-demo"})
                app_module.db.session.commit()
            with patch.dict(os.environ, {"AZURE_MANAGER_MASTER_KEY": ""}):
                runner = app_module.app.test_cli_runner()
                self.assertNotEqual(runner.invoke(args=["rotate-master-key"]).exit_code, 0)
                ok = runner.invoke(args=["rotate-master-key", "--confirm"])
                self.assertEqual(ok.exit_code, 0, ok.output)
            new_key = key_file.read_text(encoding="utf-8").strip()
            self.assertNotEqual(new_key, "old-master-key-material-that-is-over-32-chars")
            new_cipher = app_module.CredentialCipher(new_key)
            with app_module.app.app_context():
                cred = app_module.Credential.query.get(cid)
                self.assertEqual(new_cipher.decrypt(cred.client_secret), "top-secret-sp")
                data, ok = app_module._l2_cache_get(f"deploy_receipts:{cid}")
                self.assertTrue(ok)
                self.assertEqual(new_cipher.decrypt(data[0]["password_enc"]), "receipt-demo")
                self.assertFalse(key_file.with_name(".master-key.pending").exists())
        finally:
            app_module.credential_cipher = orig_cipher

    # --- P0-1: Isolated Executor IPC ---

    def test_executor_ipc_allowlist_tamper_and_grant_consumption(self):
        cid, sub_id = self.add_cred()
        secret = secrets.token_bytes(32)
        executed = []

        def fake_handler(req):
            executed.append(req["op"])
            return {"operation_id": 99}

        server = executor_service.create_tcp_server("127.0.0.1", 0, str(self.db_path), fake_handler, secret)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = executor_service.ExecutorClient(tcp_addr=("127.0.0.1", port), tcp_secret=secret)
            # Rejects non-allowlisted op
            with self.assertRaises(executor_service.ExecutorError):
                client.dispatch("shell_exec", self.user_id, cid, sub_id, "x", {})
            # Rejects forbidden field (authenticated=true)
            with self.assertRaises(executor_service.ExecutorError):
                client.dispatch("vm_start", self.user_id, cid, sub_id, "rg/vm",
                                {"resource_group": "rg", "vm_name": "vm", "authenticated": True})
            # Rejects NetworkWatcherRG deletion
            with self.assertRaises(executor_service.ExecutorError):
                client.dispatch("vm_delete_rg", self.user_id, cid, sub_id, "NetworkWatcherRG",
                                {"resource_group": "NetworkWatcherRG"})
            # Privileged delete without grant rejected
            with self.assertRaises(executor_service.ExecutorError):
                client.dispatch("vm_delete_rg", self.user_id, cid, sub_id, "rg-del",
                                {"resource_group": "rg-del"})
            # Issue real single-use grant
            with app_module.app.app_context():
                user = app_module.User.query.get(self.user_id)
                grant = app_module.issue_operation_grant(
                    user, "sess-1", cid, sub_id, "delete_resource", "rg-del", {"resource_group": "rg-del"},
                )
            # Succeeds once
            reply = client.dispatch("vm_delete_rg", self.user_id, cid, sub_id, "rg-del",
                                    {"resource_group": "rg-del"}, grant_token=grant, session_digest="sess-1")
            self.assertEqual(reply["result"]["operation_id"], 99)
            self.assertEqual(executed, ["vm_delete_rg"])
            # Replay rejected
            with self.assertRaises(executor_service.ExecutorError):
                client.dispatch("vm_delete_rg", self.user_id, cid, sub_id, "rg-del",
                                {"resource_group": "rg-del"}, grant_token=grant, session_digest="sess-1")
        finally:
            server.shutdown()
            server.server_close()

    def test_executor_split_db_prevents_web_replay_and_policy_downgrade(self):
        cid, sub_id = self.add_cred()
        exec_db = Path(self.tmpdir.name) / "exec.db"
        secret = secrets.token_bytes(32)
        executed = []
        server = executor_service.create_tcp_server(
            "127.0.0.1", 0, str(self.db_path),
            lambda req: (executed.append(req["op"]), {"operation_id": 123})[1],
            secret,
            executor_db_path=str(exec_db),
        )
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = executor_service.ExecutorClient(tcp_addr=("127.0.0.1", port), tcp_secret=secret)
            with app_module.app.app_context():
                user = app_module.User.query.get(self.user_id)
                grant = app_module.issue_operation_grant(
                    user, "sess-split", cid, sub_id, "delete_resource", "rg-split", {"resource_group": "rg-split"},
                )
            # First dispatch consumes grant in BOTH web.db and exec.db ledger
            self.assertEqual(client.dispatch(
                "vm_delete_rg", self.user_id, cid, sub_id, "rg-split",
                {"resource_group": "rg-split"}, grant_token=grant, session_digest="sess-split",
            )["result"]["operation_id"], 123)
            # Even if compromised Web resets consumed_at in web.db, exec.db ledger blocks replay
            with app_module.app.app_context():
                app_module.OperationGrant.query.update({"consumed_at": None})
                app_module.db.session.commit()
            with self.assertRaises(executor_service.ExecutorError):
                client.dispatch(
                    "vm_delete_rg", self.user_id, cid, sub_id, "rg-split",
                    {"resource_group": "rg-split"}, grant_token=grant, session_digest="sess-split",
                )
            # Executor-local readonly cannot be overridden by setting web.db mode to standard
            executor_service.set_executor_policy_mode(str(exec_db), "readonly")
            with app_module.app.app_context():
                pol = app_module.get_security_policy()
                pol.mode = "standard"
                app_module.db.session.commit()
                fresh = app_module.issue_operation_grant(
                    app_module.User.query.get(self.user_id), "sess-split", cid, sub_id,
                    "delete_resource", "rg-split", {"resource_group": "rg-split"},
                )
            with self.assertRaises(executor_service.ExecutorError):
                client.dispatch(
                    "vm_delete_rg", self.user_id, cid, sub_id, "rg-split",
                    {"resource_group": "rg-split"}, grant_token=fresh, session_digest="sess-split",
                )
            self.assertEqual(executed, ["vm_delete_rg"])
        finally:
            server.shutdown()
            server.server_close()

    # --- Deployment script fix ---

    def test_console_caddy_collision_ignores_subdomain_substring(self):
        console = _load_console_module()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            caddy = root / "Caddyfile"
            caddy.write_text("beta.example.com {\n    respond ok\n}\n", encoding="utf-8")
            with patch.object(console, "CADDY", caddy), \
                 patch.object(console, "output", return_value=""), \
                 patch.object(console.subprocess, "run") as run_mock:
                run_mock.return_value.returncode = 0
                with console.site("2", "a.example.com", lambda h: "{\n    admin off\n}\n" + h + " {\n    respond ok\n}\n", root) as mode:
                    self.assertEqual(mode, "2")
                self.assertEqual(caddy.read_text(encoding="utf-8"), "beta.example.com {\n    respond ok\n}\n")

    def test_createvm_form_has_only_grid_and_cost_aside_as_visible_children(self):
        html = (ROOT / "azure" / "templates" / "createvm.html").read_text(encoding="utf-8")
        self.assertNotIn('id="preset-list"', html)
        form_start = html.index('id="create-vm-form"')
        grid_start = html.index('<div class="row app-form-grid">', form_start)
        aside_start = html.index('<aside id="create-vm-cost-preview"', form_start)
        self.assertLess(grid_start, aside_start)
        self.assertNotIn("<details", html[form_start:grid_start])

    def test_coin_sound_resolution_uses_coin_name(self):
        with app_module.app.test_request_context("/"):
            url = app_module.resolve_custom_coin_sound_url()
            css_url = app_module.url_for("static", filename="deploy.css")
        self.assertRegex(url, r"^/static/coin\.m4a\?v=[0-9a-f]{10}$")
        self.assertRegex(css_url, r"^/static/deploy\.css\?v=[0-9a-f]{10}$")

    def test_storage_summary_flags_has_data_when_only_logs_exist(self):
        with app_module.app.app_context():
            app_module.OperationLog.query.delete()
            app_module.SubscriptionPlan.query.delete()
            app_module.Credential.query.delete()
            app_module.db.session.add(app_module.OperationLog(
                account="old", action="创建 VM", target="rg-old", status="成功"
            ))
            app_module.db.session.commit()
            summary = app_module.storage_summary()
            self.assertEqual(summary["accounts"], 0)
            self.assertTrue(summary["has_data"])

    def test_key_rotation_handles_legacy_plaintext_receipt(self):
        import json as _json
        from credential_security import CredentialCipher
        import key_rotation
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            key_path = td_path / ".master-key"
            old_key = "old-test-key-" + "x" * 32
            new_key = "new-test-key-" + "y" * 32
            key_path.write_text(old_key + "\n", encoding="utf-8")
            with app_module.app.app_context():
                db_path = Path(app_module.sqlite_path())
                orig_cipher = app_module.credential_cipher
                try:
                    app_module.credential_cipher = CredentialCipher(old_key)
                    app_module.SecurityProfile.query.update({"otp": None})
                    app_module.Credential.query.delete()
                    app_module.OperationLog.query.delete()
                    app_module.TelegramSettings.query.delete()
                    app_module.User.query.update({"default_vm_script": ""})
                    app_module.ApiCache.query.filter_by(key="deploy_receipts:99").delete()
                    app_module.db.session.add(app_module.ApiCache(
                        key="deploy_receipts:99",
                        payload_json=_json.dumps([{"log_id": 1, "password": "legacy-plain-password"}]),
                        created_epoch=0.0,
                    ))
                    app_module.db.session.commit()
                    with patch.object(key_rotation, "finish_pending"):
                        key_rotation.rotate(app_module, key_path, db_path, new_key)
                    row = app_module.ApiCache.query.filter_by(key="deploy_receipts:99").first()
                    items = _json.loads(row.payload_json)
                    self.assertNotIn("password", items[0])
                    self.assertEqual(CredentialCipher(new_key).decrypt(items[0]["password_enc"]), "legacy-plain-password")
                finally:
                    app_module.db.session.rollback()
                    app_module.credential_cipher = orig_cipher
                    app_module.ApiCache.query.filter_by(key="deploy_receipts:99").delete()
                    app_module.db.session.commit()

    def test_executor_quota_counts_across_duplicate_subscription_bindings(self):
        sub_id = "22222222-3333-4444-5555-666666666666"
        with app_module.app.app_context():
            c1 = app_module.Credential(
                account="dup-1", subscription_id=sub_id, tenant_id=sub_id,
                client_id=sub_id, auth_type="service_principal",
            )
            c1.set_client_secret("s1")
            c2 = app_module.Credential(
                account="dup-2", subscription_id=sub_id.upper(), tenant_id=sub_id,
                client_id=sub_id, auth_type="service_principal",
            )
            c2.set_client_secret("s2")
            app_module.db.session.add_all([c1, c2])
            app_module.db.session.flush()
            cid1, cid2 = c1.id, c2.id
            pol = app_module.get_security_policy()
            pol.max_concurrent_creates = 2
            pol.daily_create_limit = 2
            app_module.db.session.add_all([
                app_module.OperationLog(credential_id=cid1, account="dup-1", action="创建 VM", target="vm1", status="执行中"),
                app_module.OperationLog(credential_id=cid2, account="dup-2", action="创建 VM", target="vm2", status="排队中"),
            ])
            app_module.db.session.commit()
            user = app_module.User.query.get(self.user_id)
            params = {"names": ["vm3"], "location": "eastasia", "size": "Standard_B1s", "custom_sha256": __import__("hashlib").sha256(b"").hexdigest()}
            grant = app_module.issue_operation_grant(user, "sess-dup", cid1, sub_id, "create_vm", "vm_create", params)
            db_path = str(app_module.sqlite_path())
        req = executor_service._validate_request({
            "op": "vm_create", "user_id": self.user_id, "credential_id": cid1,
            "subscription_id": sub_id, "resource": "vm_create", "grant_token": grant,
            "session_digest": "sess-dup", "params": {**params, "custom": ""},
        })
        with self.assertRaises(executor_service.ExecutorError) as ctx:
            executor_service.verify_and_consume_sqlite(db_path, req)
        self.assertEqual(ctx.exception.status_code, 429)
