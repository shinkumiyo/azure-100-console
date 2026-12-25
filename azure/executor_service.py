"""Isolated Azure executor daemon & IPC client (P0-1).

Security boundary:
- Communicates over a permission-restricted Unix domain socket (0600, dir 0700) in production,
  or an explicitly configured loopback TCP endpoint with a shared secret file (0600) for tests/Windows.
- Accepts ONLY allowlisted business operations with strict parameter validation.
- Rejects arbitrary commands, URLs, file paths, caller-supplied credentials, and flags like authenticated=true.
- Independently verifies subscription binding, security policy mode, resource protection, and single-use grants
  directly against the database before touching Azure SDK credentials.
- Honest boundary: if an attacker obtains root on the same VPS, OS user isolation cannot prevent compromise.
"""
import hashlib
import hmac
import json
import os
import re
import signal
import socket
import socketserver
import stat
import uuid
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import security_policy


ALLOWED_OPS = frozenset((
    "vm_start",
    "vm_stop",
    "vm_change_ip",
    "vm_nsg",
    "vm_ipv6",
    "vm_create",
    "vm_delete_rg",
    "disk_delete",
    "ip_delete",
))

OP_TO_ACTION = {
    "vm_start": "vm_power",
    "vm_stop": "vm_power",
    "vm_change_ip": "vm_network",
    "vm_nsg": "vm_network",
    "vm_ipv6": "vm_network",
    "vm_create": "create_vm",
    "vm_delete_rg": "delete_resource",
    "disk_delete": "delete_resource",
    "ip_delete": "delete_resource",
}

FORBIDDEN_KEYS = frozenset((
    "authenticated", "is_admin", "bypass", "skip_auth", "command", "cmd",
    "shell", "url", "endpoint", "file", "path", "client_secret", "token",
    "master_key", "credential", "credentials",
))

MAX_MESSAGE_BYTES = 128 * 1024
RG_RE = re.compile(r"^[A-Za-z0-9_.()\-]{1,90}$")
LOC_RE = re.compile(r"^[a-z0-9]{2,40}$")
SIZE_RE = re.compile(r"^[A-Za-z0-9_.\-]{2,64}$")


class ExecutorError(RuntimeError):
    def __init__(self, message, status_code=403):
        super().__init__(message)
        self.status_code = status_code


def _read_bounded_line(sock_file):
    data = sock_file.readline(MAX_MESSAGE_BYTES + 1)
    if len(data) > MAX_MESSAGE_BYTES:
        raise ExecutorError("IPC payload too large", 413)
    if not data:
        raise ExecutorError("Empty IPC request", 400)
    return json.loads(data.decode("utf-8"))


def _validate_request(req):
    if not isinstance(req, dict):
        raise ExecutorError("Invalid request object", 400)
    bad = FORBIDDEN_KEYS.intersection(req.keys())
    if bad:
        raise ExecutorError("Forbidden request fields", 400)
    op = str(req.get("op") or "").strip()
    if op not in ALLOWED_OPS:
        raise ExecutorError("Operation not in allowlist", 403)
    try:
        user_id = int(req.get("user_id"))
        credential_id = int(req.get("credential_id"))
    except (TypeError, ValueError):
        raise ExecutorError("Invalid identity fields", 400)
    sub_id = str(req.get("subscription_id") or "").strip()
    if user_id <= 0 or credential_id <= 0 or not sub_id or len(sub_id) > 64:
        raise ExecutorError("Missing subscription binding", 400)
    params = req.get("params")
    if not isinstance(params, dict):
        raise ExecutorError("Invalid parameters", 400)
    bad_params = FORBIDDEN_KEYS.intersection(params.keys())
    if bad_params:
        raise ExecutorError("Forbidden parameter fields", 400)
    resource = str(req.get("resource") or "").strip()[:180]
    grant_token = str(req.get("grant_token") or "").strip()
    rg = str(params.get("resource_group") or "").strip()
    if op in ("vm_start", "vm_stop", "vm_change_ip", "vm_nsg", "vm_ipv6", "vm_delete_rg", "disk_delete", "ip_delete"):
        if not RG_RE.fullmatch(rg):
            raise ExecutorError("Invalid resource group name", 400)
    if op == "vm_delete_rg" and rg.casefold() == "networkwatcherrg":
        raise ExecutorError("Protected resource group cannot be deleted", 403)
    if op in ("disk_delete", "ip_delete"):
        field = "disk_name" if op == "disk_delete" else "ip_name"
        if not security_policy.valid_azure_resource_name(str(params.get(field) or "")):
            raise ExecutorError(f"Invalid {field}", 400)
    if op in ("vm_start", "vm_stop", "vm_change_ip", "vm_nsg", "vm_ipv6"):
        vm_name = str(params.get("vm_name") or "").strip()
        if not vm_name or len(vm_name) > 64 or "/" in vm_name or "\\" in vm_name:
            raise ExecutorError("Invalid vm_name", 400)
    if op in ("vm_start", "vm_stop", "vm_change_ip", "vm_nsg", "vm_ipv6"):
        if params.get("operation") != op:
            raise ExecutorError("Operation mismatch", 409)
    if op == "vm_create":
        custom = params.get("custom", "")
        if not isinstance(custom, str) or params.get("custom_sha256") != hashlib.sha256(custom.encode()).hexdigest():
            raise ExecutorError("Deployment script mismatch", 409)
        loc = str(params.get("location") or "").strip().lower()
        size = str(params.get("size") or "").strip()
        if not LOC_RE.fullmatch(loc) or not SIZE_RE.fullmatch(size):
            raise ExecutorError("Invalid VM location or size", 400)
        names = params.get("names")
        if not isinstance(names, list) or not (1 <= len(names) <= 10):
            raise ExecutorError("Invalid VM name list", 400)
        for name in names:
            if not isinstance(name, str) or not RG_RE.fullmatch(name.strip()):
                raise ExecutorError("Invalid VM name", 400)
    if op == "vm_ipv6":
        if str(params.get("mode") or "").strip().lower() not in ("enable_ipv6", "drop_ipv4", "upgrade_v4_standard"):
            raise ExecutorError("Invalid ipv6 mode", 400)
    return {
        "op": op,
        "action": ("open_ports" if op == "vm_nsg" and str(params.get("nsg_mode")).strip().lower() == "all"
                   else OP_TO_ACTION[op]),
        "session_digest": str(req.get("session_digest") or ""),
        "user_id": user_id,
        "credential_id": credential_id,
        "subscription_id": sub_id,
        "resource": resource,
        "params": params,
        "grant_token": grant_token,
        "ipc_mac": str(req.get("ipc_mac") or ""),
    }


def _sign_ipc(secret_bytes, payload_dict):
    body = json.dumps(payload_dict, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hmac.new(secret_bytes, body, hashlib.sha256).hexdigest()


def _ensure_executor_tables(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS executor_policy ("
        "id INTEGER PRIMARY KEY CHECK (id = 1), "
        "mode TEXT NOT NULL DEFAULT 'standard', "
        "max_concurrent_creates INTEGER NOT NULL DEFAULT 3, "
        "daily_create_limit INTEGER NOT NULL DEFAULT 10)"
    )
    conn.execute("INSERT OR IGNORE INTO executor_policy (id, mode, max_concurrent_creates, daily_create_limit) VALUES (1, 'standard', 3, 10)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS executor_consumed_grants ("
        "token_hash TEXT PRIMARY KEY, "
        "consumed_at REAL NOT NULL, "
        "action TEXT NOT NULL, "
        "subscription_id TEXT NOT NULL)"
    )


def set_executor_policy_mode(executor_db_path, mode):
    """Local root CLI helper only. Never exposed over IPC."""
    if mode not in ("standard", "strict", "readonly"):
        raise ValueError("Invalid executor policy mode")
    conn = sqlite3.connect(executor_db_path, timeout=5.0, isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _ensure_executor_tables(conn)
        conn.execute("UPDATE executor_policy SET mode = ? WHERE id = 1", (mode,))
        conn.execute("COMMIT")
    finally:
        conn.close()


def verify_and_consume_sqlite(db_path, req, now=None, executor_db_path=None):
    """Independent DB-side check executed by the executor process (never trusting Web).

    When executor_db_path is distinct from db_path (split-DB mode), executor_policy
    and executor_consumed_grants live solely inside the executor-owned database so Web
    cannot flip readonly back to standard or reset consumed_at to replay a grant.
    """
    now = time.time() if now is None else now
    own_db = executor_db_path or db_path
    split_mode = os.path.abspath(own_db) != os.path.abspath(db_path)

    exec_conn = sqlite3.connect(own_db, timeout=5.0, isolation_level=None)
    exec_conn.row_factory = sqlite3.Row
    web_conn = sqlite3.connect(db_path, timeout=5.0, isolation_level=None) if split_mode else exec_conn
    web_conn.row_factory = sqlite3.Row
    try:
        exec_conn.execute("BEGIN IMMEDIATE")
        _ensure_executor_tables(exec_conn)
        if split_mode:
            web_conn.execute("BEGIN IMMEDIATE")

        exec_pol = exec_conn.execute(
            "SELECT mode, max_concurrent_creates, daily_create_limit FROM executor_policy WHERE id = 1"
        ).fetchone()
        exec_mode = exec_pol["mode"] if exec_pol else "standard"

        cred_conn = exec_conn if exec_conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='credential'"
        ).fetchone() else web_conn
        cred = cred_conn.execute(
            "SELECT id, subscription_id FROM credential WHERE id = ?",
            (req["credential_id"],),
        ).fetchone()
        if not cred or str(cred["subscription_id"]).lower() != req["subscription_id"].lower():
            raise ExecutorError("Subscription binding mismatch", 409)

        pol = web_conn.execute(
            "SELECT mode, anomaly_pause_until, max_concurrent_creates, daily_create_limit "
            "FROM security_policy WHERE id = 1"
        ).fetchone()
        web_mode = pol["mode"] if pol else "standard"
        # Strictest policy between executor-local and web-configured wins; Web cannot relax executor readonly/strict.
        rank = {"standard": 0, "strict": 1, "readonly": 2}
        mode = exec_mode if rank.get(exec_mode, 0) >= rank.get(web_mode, 0) else web_mode
        pause_until = float(pol["anomaly_pause_until"] or 0.0) if pol else 0.0
        if mode == "readonly":
            raise ExecutorError("Executor policy is readonly", 403)
        if pause_until > now:
            raise ExecutorError("Executor paused due to anomaly detection", 429)

        rule = security_policy.ACTION_RULES[req["action"]]
        must_have_grant = (rule["tier"] == "always") or (mode == "strict")
        if must_have_grant:
            if not req["grant_token"]:
                raise ExecutorError("Single-use authorization grant required", 403)
            digest = security_policy.hash_grant_token(req["grant_token"])
            if exec_conn.execute(
                "SELECT 1 FROM executor_consumed_grants WHERE token_hash = ?",
                (digest,),
            ).fetchone():
                raise ExecutorError("Grant already consumed by executor ledger", 403)
            if not req["session_digest"]:
                raise ExecutorError("Missing session binding", 403)
            signed_params = dict(req["params"])
            if req["op"] == "vm_create":
                signed_params.pop("custom", None)
            phash = security_policy.canonical_params_digest(signed_params)
            cur = web_conn.execute(
                "UPDATE operation_grant SET consumed_at = ? "
                "WHERE token_hash = ? AND user_id = ? AND session_digest = ? AND credential_id = ? "
                "AND subscription_id = ? AND action = ? AND resource = ? "
                "AND params_hash = ? AND consumed_at IS NULL AND expires_at > ?",
                (
                    now,
                    digest,
                    req["user_id"],
                    req["session_digest"],
                    req["credential_id"],
                    req["subscription_id"].lower(),
                    req["action"],
                    req["resource"],
                    phash,
                    now,
                ),
            )
            if cur.rowcount != 1:
                raise ExecutorError("Invalid, expired, replayed, or tampered grant", 403)
            exec_conn.execute(
                "INSERT INTO executor_consumed_grants (token_hash, consumed_at, action, subscription_id) VALUES (?, ?, ?, ?)",
                (digest, now, req["action"], req["subscription_id"].lower()),
            )

        if req["op"] == "vm_create":
            max_cc = min(
                int(exec_pol["max_concurrent_creates"] or 3) if exec_pol else 3,
                int(pol["max_concurrent_creates"] or 3) if pol else 3,
            )
            daily_cap = min(
                int(exec_pol["daily_create_limit"] or 10) if exec_pol else 10,
                int(pol["daily_create_limit"] or 10) if pol else 10,
            )
            requested = len(req["params"]["names"])
            cred_rows = cred_conn.execute(
                "SELECT id FROM credential WHERE lower(subscription_id) = ?",
                (req["subscription_id"].lower(),),
            ).fetchall()
            cred_ids = [int(r["id"]) for r in cred_rows] or [req["credential_id"]]
            log_conn = exec_conn if exec_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='operation_log'"
            ).fetchone() else web_conn
            active = sum(
                log_conn.execute(
                    "SELECT COUNT(*) FROM operation_log WHERE credential_id = ? "
                    "AND action = '创建 VM' AND status IN ('排队中', '执行中')",
                    (cid,),
                ).fetchone()[0]
                for cid in cred_ids
            )
            if active + requested > max_cc:
                raise ExecutorError(f"Concurrent create limit exceeded ({max_cc})", 429)
            day_start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0).strftime("%Y-%m-%d %H:%M:%S")
            today = sum(
                log_conn.execute(
                    "SELECT COUNT(*) FROM operation_log WHERE credential_id = ? "
                    "AND action = '创建 VM' AND created_at >= ? AND status != '中断'",
                    (cid, day_start),
                ).fetchone()[0]
                for cid in cred_ids
            )
            if today + requested > daily_cap:
                raise ExecutorError(f"Daily create limit exceeded ({daily_cap})", 429)

        if split_mode:
            web_conn.execute("COMMIT")
        exec_conn.execute("COMMIT")
        return True
    except ExecutorError:
        for c in ((web_conn, exec_conn) if split_mode else (exec_conn,)):
            try:
                c.execute("ROLLBACK")
            except Exception:
                pass
        raise
    except Exception as exc:
        for c in ((web_conn, exec_conn) if split_mode else (exec_conn,)):
            try:
                c.execute("ROLLBACK")
            except Exception:
                pass
        raise ExecutorError(f"Executor policy verification failed ({type(exc).__name__})", 500)
    finally:
        if split_mode:
            web_conn.close()
        exec_conn.close()


class ExecutorClient:
    """Thin client used by the Web process when executor isolation is enabled."""

    def __init__(self, socket_path=None, tcp_addr=None, tcp_secret=None, timeout=30.0):
        self.socket_path = socket_path
        self.tcp_addr = tcp_addr
        self.tcp_secret = tcp_secret
        self.timeout = timeout

    @classmethod
    def from_env(cls):
        sock = os.environ.get("AZURE_MANAGER_EXECUTOR_SOCKET", "").strip()
        if sock:
            return cls(socket_path=sock)
        tcp_raw = os.environ.get("AZURE_MANAGER_EXECUTOR_TCP_ADDR", "").strip()
        token_file = os.environ.get("AZURE_MANAGER_EXECUTOR_TCP_TOKEN_FILE", "").strip()
        if tcp_raw and token_file:
            host, _, port_str = tcp_raw.rpartition(":")
            if host not in ("127.0.0.1", "localhost"):
                raise RuntimeError("Executor TCP fallback only allows loopback addresses")
            secret = Path(token_file).read_bytes().strip()
            if len(secret) < 32:
                raise RuntimeError("Executor IPC token too short")
            return cls(tcp_addr=(host, int(port_str)), tcp_secret=secret)
        return None

    def dispatch(self, op, user_id, credential_id, subscription_id, resource, params, grant_token="", session_digest=""):
        payload = {
            "op": op,
            "user_id": int(user_id),
            "credential_id": int(credential_id),
            "subscription_id": str(subscription_id),
            "resource": str(resource or ""),
            "params": dict(params or {}),
            "grant_token": str(grant_token or ""),
            "session_digest": session_digest,
        }
        if self.tcp_secret:
            payload["ipc_mac"] = _sign_ipc(self.tcp_secret, payload)
        encoded = (json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
        if len(encoded) > MAX_MESSAGE_BYTES:
            raise ExecutorError("IPC request exceeds size limit", 413)
        if self.socket_path:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(self.timeout)
            try:
                sock.connect(self.socket_path)
            except OSError as exc:
                sock.close()
                raise ExecutorError("执行服务暂不可用，请检查本机服务状态。", 503) from exc
        else:
            sock = socket.create_connection(self.tcp_addr, timeout=self.timeout)
            sock.settimeout(self.timeout)
        try:
            sock.sendall(encoded)
            with sock.makefile("rb") as reader:
                reply = _read_bounded_line(reader)
        finally:
            sock.close()
        if not reply.get("ok"):
            raise ExecutorError(str(reply.get("error") or "Executor rejected request"), int(reply.get("status_code") or 403))
        return reply


def _make_handler(db_path, handler_fn, tcp_secret=None, executor_db_path=None):
    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            try:
                raw = _read_bounded_line(self.rfile)
                if tcp_secret is not None:
                    claimed = str(raw.get("ipc_mac") or "")
                    unsigned = {k: v for k, v in raw.items() if k != "ipc_mac"}
                    expected = _sign_ipc(tcp_secret, unsigned)
                    if not hmac.compare_digest(claimed, expected):
                        raise ExecutorError("Invalid IPC authentication", 403)
                req = _validate_request(raw)
                verify_and_consume_sqlite(db_path, req, executor_db_path=executor_db_path)
                result = handler_fn(req)
                response = {"ok": True, "result": result}
            except ExecutorError as exc:
                response = {"ok": False, "error": str(exc), "status_code": exc.status_code}
            except Exception as exc:
                response = {"ok": False, "error": f"Executor error ({type(exc).__name__})", "status_code": 500}
            self.wfile.write((json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8"))
            self.wfile.flush()

    return Handler


def create_tcp_server(host, port, db_path, handler_fn, tcp_secret, executor_db_path=None):
    if host != "127.0.0.1":
        raise ValueError("Executor TCP server may only bind to 127.0.0.1")
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    return socketserver.ThreadingTCPServer(
        (host, port),
        _make_handler(db_path, handler_fn, tcp_secret=tcp_secret, executor_db_path=executor_db_path),
    )


def run_unix_server(socket_path, db_path, handler_fn, executor_db_path=None):
    path = Path(socket_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    group = os.environ.get("AZURE_MANAGER_SOCKET_GROUP")
    if group:
        import grp
        gid = grp.getgrnam(group).gr_gid
        os.chown(path.parent, -1, gid)
    path.parent.chmod(0o710 if group else 0o700)
    if path.exists():
        path.unlink()
    server = socketserver.ThreadingUnixStreamServer(
        str(path),
        _make_handler(db_path, handler_fn, executor_db_path=executor_db_path),
    )
    if group:
        os.chown(path, -1, gid)
    os.chmod(str(path), 0o660 if group else 0o600)

    def _stop(_sig, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _stop)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        path.unlink(missing_ok=True)


def writer_credentials(path, record, factory):
    """Read a fixed, owner-only mount in the executor. Never accept a path over IPC."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_size > 1048576
                or info.st_uid not in (0, os.geteuid())):
            raise ExecutorError("执行凭据文件权限或类型不正确", 403)
        try:
            mapping = json.load(stream)
            writer = mapping[str(uuid.UUID(record.subscription_id))]
            tenant = str(uuid.UUID(writer["tenant_id"]))
            client = str(uuid.UUID(writer["client_id"]))
            secret = writer["client_secret"]
            if (tenant != record.tenant_id.lower() or record.auth_type != "service_principal"
                    or client == record.client_id.lower() or not isinstance(secret, str) or not secret):
                raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError):
            raise ExecutorError("当前订阅缺少独立写入凭据或租户不匹配", 403) from None
    return factory(tenant, client, secret)


def _default_azure_handler(req):
    """Run an allowlisted Azure operation using executor-owned credentials and DB."""
    # Lazy import keeps unit tests lightweight and avoids loading Flask inside the IPC loop unnecessarily.
    import app as panel
    writer_file = os.environ.get("AZURE_MANAGER_WRITER_FILE", "")
    if writer_file:
        panel.executor_writer_file = writer_file
    with panel.app.app_context():
        record = panel.Credential.query.get(req["credential_id"])
        if not record or record.subscription_id.lower() != req["subscription_id"].lower():
            raise ExecutorError("Subscription binding mismatch", 409)
        op = req["op"]
        p = req["params"]
        if op == "vm_start":
            log_id = panel.queue_operation(record, "启动 VM", f"{p['resource_group']}/{p['vm_name']}",
                                           panel.function.start_vm, (p["resource_group"], p["vm_name"]))
        elif op == "vm_stop":
            log_id = panel.queue_operation(record, "停止 VM", f"{p['resource_group']}/{p['vm_name']}",
                                           panel.function.stop_vm, (p["resource_group"], p["vm_name"]))
        elif op == "vm_change_ip":
            log_id = panel.queue_operation(record, "更换 IP", f"{p['resource_group']}/{p['vm_name']}",
                                           panel.function.change_ip, (p["resource_group"], p["vm_name"]))
        elif op == "vm_nsg":
            ports = panel.function.resolve_nsg_ports(str(p.get("nsg_mode") or ""), p.get("nsg_ports"))
            log_id = panel.queue_operation(record, "放行安全组", f"{p['resource_group']}/{p['vm_name']}",
                                           panel.function.update_vm_nsg_ports, (p["resource_group"], p["vm_name"], ports))
        elif op == "vm_ipv6":
            mode = str(p["mode"]).strip().lower()
            label = {"enable_ipv6": "配置双栈 IPv6", "drop_ipv4": "卸载公网 IPv4", "upgrade_v4_standard": "升级 Standard IPv4"}[mode]
            log_id = panel.queue_operation(record, label, f"{p['resource_group']}/{p['vm_name']}",
                                           panel.function.manage_vm_dual_stack_ipv6, (p["resource_group"], p["vm_name"], mode))
        elif op == "vm_delete_rg":
            log_id = panel.queue_operation(record, "删除资源组", p["resource_group"],
                                           panel.function.delete_vm, (p["resource_group"],))
        elif op == "disk_delete":
            log_id = panel.queue_operation(record, "删除孤儿磁盘", f"{p['resource_group']}/{p['disk_name']}",
                                           panel.fleet.delete_unattached_disk, (p["resource_group"], p["disk_name"]))
        elif op == "ip_delete":
            log_id = panel.queue_operation(record, "删除闲置公网 IP", f"{p['resource_group']}/{p['ip_name']}",
                                           panel.fleet.delete_unattached_ip, (p["resource_group"], p["ip_name"]))
        elif op == "vm_create":
            names = list(p["names"])
            log_ids = []
            os_meta = panel.function.IMAGES.get(p["os"], {})
            os_family = os_meta.get("os_family", "linux")
            os_label = os_meta.get("label", p["os"])
            created_now = datetime.now(timezone.utc)
            created_epoch = created_now.timestamp()
            created_str = panel.format_local_datetime(created_now)
            expires_str = panel.format_local_datetime(
                datetime.fromtimestamp(created_epoch + panel.DEPLOY_RECEIPT_RETENTION_SECONDS, timezone.utc),
                date_format="%m-%d %H:%M",
            )
            for name in names:
                username, password = panel.generate_vm_credentials()
                op_args = (
                    name,
                    p["location"],
                    username,
                    password,
                    p["size"],
                    p["os"],
                    p.get("custom") or "",
                    int(p["disk"]),
                )
                extra_kwargs = {
                    "with_public_ip": bool(p.get("with_public_ip", True)),
                    "disk_type": str(p.get("disk_type") or "Standard_LRS"),
                    "use_spot": bool(p.get("use_spot", False)),
                    "with_ipv6": bool(p.get("with_ipv6", False)),
                    "nsg_ports": p.get("nsg_ports"),
                }

                def _save_receipt_before_start(lid, _name=name, _user=username, _pw=password, _extra=extra_kwargs):
                    panel._save_deploy_receipt(record.id, {
                        "log_id": lid,
                        "subscription_id": record.subscription_id,
                        "subscription_account": record.account,
                        "resource_group": _name,
                        "name": _name,
                        "username": _user,
                        "password": _pw,
                        "location": p["location"],
                        "size": p["size"],
                        "os": p["os"],
                        "os_label": os_label,
                        "os_family": os_family,
                        "disk_gb": int(p["disk"]),
                        "quote_monthly": "",
                        "balance_after": "",
                        "created_at": created_str,
                        "created_epoch": created_epoch,
                        "retention_days": panel.DEPLOY_RECEIPT_RETENTION_DAYS,
                        "expires_at": expires_str,
                        "remaining_days": panel.DEPLOY_RECEIPT_RETENTION_DAYS,
                        "status": "排队中",
                        "billing_bound": False,
                        **_extra,
                    })

                log_id = panel.queue_operation(
                    record, "创建 VM", name, panel.create_vm_operation, op_args, extra_kwargs,
                    on_queued=_save_receipt_before_start,
                )
                log_ids.append(log_id)
            return {"operation_ids": log_ids}
        else:
            raise ExecutorError("Unsupported operation", 400)
        return {"operation_id": log_id}


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--set-mode":
        exec_db = os.environ.get("AZURE_MANAGER_EXECUTOR_DB", "").strip()
        if not exec_db:
            db_uri = os.environ.get("AZURE_MANAGER_DATABASE_URI", "")
            exec_db = db_uri[len("sqlite:///"):] if db_uri.startswith("sqlite:///") else ""
        if not exec_db:
            sys.exit("AZURE_MANAGER_EXECUTOR_DB or sqlite:/// AZURE_MANAGER_DATABASE_URI is required")
        set_executor_policy_mode(exec_db, sys.argv[2])
        print("Executor policy mode updated to", sys.argv[2])
        sys.exit(0)
    sock_env = os.environ.get("AZURE_MANAGER_EXECUTOR_SOCKET", "").strip()
    db_uri = os.environ.get("AZURE_MANAGER_DATABASE_URI", "")
    if not sock_env:
        sys.exit("AZURE_MANAGER_EXECUTOR_SOCKET is required")
    if not db_uri.startswith("sqlite:///"):
        sys.exit("Executor currently requires sqlite:/// AZURE_MANAGER_DATABASE_URI")
    db_file = db_uri[len("sqlite:///"):]
    exec_db_env = os.environ.get("AZURE_MANAGER_EXECUTOR_DB", "").strip() or None
    if os.environ.get("AZURE_MANAGER_WRITER_FILE") and (
            not exec_db_env or Path(exec_db_env).resolve() == Path(db_file).resolve()):
        sys.exit("独立写入凭据需要独立的执行策略数据库。")
    run_unix_server(sock_env, db_file, _default_azure_handler, executor_db_path=exec_db_env)
