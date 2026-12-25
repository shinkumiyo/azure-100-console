"""Unified security policy, three-mode authorization, atomic operation grants, session control, and audit."""
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from threading import Lock
from urllib.parse import urlsplit

import click
from flask import abort, g, jsonify, render_template, request, session
from flask_login import current_user, login_required
from sqlalchemy import text

import admin_security


SECURITY_MODES = ("standard", "strict", "readonly")
AUTH_MODES = ("none", "totp", "passkey")
AZURE_RESOURCE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,79}$")
GRANT_TTL_SECONDS = 120
SESSION_TOUCH_INTERVAL_SECONDS = 60
ANOMALY_WINDOW_SECONDS = 300
ANOMALY_FAILURE_THRESHOLD = 10
ANOMALY_PAUSE_SECONDS = 600

# Strict per-action factor requirements (P0-2).
# "always" actions always require re-auth; "write" actions require re-auth in strict mode only.
ACTION_RULES = {
    "create_vm": {
        "tier": "always",
        "none": ("password",),
        "totp": ("otp",),
        "passkey": ("passkey",),
    },
    "delete_resource": {
        "tier": "always",
        "none": ("password",),
        "totp": ("password", "otp"),
        "passkey": ("passkey",),
    },
    "export_backup": {
        "tier": "always",
        "none": ("password",),
        "totp": ("password", "otp"),
        "passkey": ("passkey",),
    },
    "restore_backup": {
        "tier": "always",
        "none": ("password",),
        "totp": ("password", "otp"),
        "passkey": ("passkey",),
    },
    "change_security": {
        "tier": "always",
        "none": ("password",),
        "totp": ("password", "otp"),
        "passkey": ("passkey",),
    },
    "view_receipt": {
        "tier": "always",
        "none": ("password",),
        "totp": ("password", "otp"),
        "passkey": ("passkey",),
    },
    "open_ports": {
        "tier": "always",
        "none": ("password",),
        "totp": ("password", "otp"),
        "passkey": ("passkey",),
    },
    "vm_power": {
        "tier": "write",
        "none": ("password",),
        "totp": ("otp",),
        "passkey": ("passkey",),
    },
    "vm_network": {
        "tier": "write",
        "none": ("password",),
        "totp": ("otp",),
        "passkey": ("passkey",),
    },
}

AZURE_WRITE_ACTIONS = frozenset(("create_vm", "delete_resource", "vm_power", "vm_network", "open_ports"))


def canonical_params_digest(params):
    """Stable SHA-256 hash of canonical operation parameters."""
    if not params:
        payload = "{}"
    else:
        payload = json.dumps(params, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def hash_grant_token(raw_token):
    return hashlib.sha256((raw_token or "").encode("utf-8")).hexdigest()


def parse_ip_whitelist(raw_text):
    """Parse newline/comma separated IPv4/IPv6 addresses or CIDR networks."""
    entries = []
    for chunk in re.split(r"[\s,;]+", (raw_text or "").strip()):
        if not chunk:
            continue
        net = ipaddress.ip_network(chunk, strict=False)
        entries.append(str(net))
    if len(entries) > 64:
        raise ValueError("IP 白名单最多允许 64 条规则")
    return entries


def ip_matches_whitelist(ip_str, whitelist_text):
    entries = parse_ip_whitelist(whitelist_text)
    if not entries:
        return True
    try:
        addr = ipaddress.ip_address((ip_str or "").strip())
        addr = getattr(addr, "ipv4_mapped", None) or addr
    except ValueError:
        return False
    return any(addr in ipaddress.ip_network(rule, strict=False) for rule in entries)


def valid_azure_resource_name(name):
    return bool(name and AZURE_RESOURCE_NAME_RE.fullmatch(name.strip()))


def safe_error_json_wanted():
    return (
        request.headers.get("X-Requested-With") == "fetch"
        or request.is_json
        or "application/json" in (request.headers.get("Accept") or "")
        or bool(request.headers.get("X-CSRFToken"))
    )


def device_summary(user_agent):
    ua = (user_agent or "").strip()
    if not ua:
        return "未知设备"
    browser = "浏览器"
    for marker, label in (("Edg/", "Edge"), ("Chrome/", "Chrome"), ("Firefox/", "Firefox"), ("Safari/", "Safari"), ("curl/", "curl")):
        if marker in ua:
            browser = label
            break
    os_name = "未知系统"
    for marker, label in (("Windows", "Windows"), ("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Mac OS X", "macOS"), ("Linux", "Linux")):
        if marker in ua:
            os_name = label
            break
    return f"{os_name} · {browser}"


def _deny(message, status=403):
    if safe_error_json_wanted():
        return jsonify(ok=False, error=message), status
    return render_template("500.html", message=message), status


def install(panel):
    # Server memory only. A restart or a worker change requires a fresh assertion.
    recent_creates = {}
    recent_lock = Lock()

    def recent_scope(digest, cid, subscription, params):
        return (digest, panel.login_client_ip(), cid, subscription.lower(),
                canonical_params_digest({k: v for k, v in params.items() if k != "names"}))

    app, db = panel.app, panel.db
    User, AdminSession = panel.User, panel.AdminSession

    class SecurityPolicy(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        mode = db.Column(db.String(16), nullable=False, default="standard")
        idle_timeout_minutes = db.Column(db.Integer, nullable=False, default=30)
        max_session_hours = db.Column(db.Integer, nullable=False, default=12)
        ip_whitelist = db.Column(db.Text, nullable=False, default="")
        max_concurrent_creates = db.Column(db.Integer, nullable=False, default=3)
        daily_create_limit = db.Column(db.Integer, nullable=False, default=10)
        high_price_threshold = db.Column(db.Float, nullable=False, default=50.0)
        allow_batch_delete = db.Column(db.Boolean, nullable=False, default=False)
        anomaly_pause_until = db.Column(db.Float, nullable=False, default=0.0)
        updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    class OperationGrant(db.Model):
        token_hash = db.Column(db.String(64), primary_key=True)
        user_id = db.Column(db.Integer, nullable=False, index=True)
        session_digest = db.Column(db.String(64), nullable=False, index=True)
        credential_id = db.Column(db.Integer, nullable=False, default=0)
        subscription_id = db.Column(db.String(64), nullable=False, default="")
        action = db.Column(db.String(40), nullable=False)
        resource = db.Column(db.String(180), nullable=False, default="")
        params_hash = db.Column(db.String(64), nullable=False)
        auth_mode = db.Column(db.String(16), nullable=False)
        created_at = db.Column(db.Float, nullable=False)
        expires_at = db.Column(db.Float, nullable=False, index=True)
        consumed_at = db.Column(db.Float, nullable=True)

    class SecurityEvent(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        category = db.Column(db.String(24), nullable=False, index=True)
        severity = db.Column(db.String(16), nullable=False, default="info")
        username = db.Column(db.String(120), nullable=False, default="")
        ip_address = db.Column(db.String(45), nullable=False, default="")
        subscription_id = db.Column(db.String(64), nullable=False, default="")
        action = db.Column(db.String(40), nullable=False, default="")
        target = db.Column(db.String(180), nullable=False, default="")
        detail = db.Column(db.String(240), nullable=False, default="")
        created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, index=True)

    panel.SecurityPolicy = SecurityPolicy
    panel.OperationGrant = OperationGrant
    panel.SecurityEvent = SecurityEvent

    _failure_times = {}
    _failure_lock = Lock()

    def ensure_schema():
        db.create_all()
        inspector = db.inspect(db.engine)
        if "admin_session" in inspector.get_table_names():
            cols = {c["name"] for c in inspector.get_columns("admin_session")}
            with db.engine.begin() as conn:
                if "ip_address" not in cols:
                    conn.execute(text("ALTER TABLE admin_session ADD COLUMN ip_address VARCHAR(45) NOT NULL DEFAULT ''"))
                if "user_agent" not in cols:
                    conn.execute(text("ALTER TABLE admin_session ADD COLUMN user_agent VARCHAR(255) NOT NULL DEFAULT ''"))
                if "created_at" not in cols:
                    conn.execute(text("ALTER TABLE admin_session ADD COLUMN created_at DATETIME"))
                if "last_seen_at" not in cols:
                    conn.execute(text("ALTER TABLE admin_session ADD COLUMN last_seen_at DATETIME"))
                if "revoked_at" not in cols:
                    conn.execute(text("ALTER TABLE admin_session ADD COLUMN revoked_at DATETIME"))
        if SecurityPolicy.query.get(1) is None:
            db.session.add(SecurityPolicy(id=1))
            db.session.commit()

    panel.ensure_security_policy_schema = ensure_schema

    def get_policy():
        row = SecurityPolicy.query.get(1)
        if row is None:
            row = SecurityPolicy(id=1)
            db.session.add(row)
            db.session.commit()
        return row

    panel.get_security_policy = get_policy

    def auth_mode_for(user):
        p = panel.SecurityProfile.query.get(user.id) if user else None
        if p and p.passkey:
            return "passkey"
        if p and p.otp:
            return "totp"
        return "none"

    panel.auth_mode_for = auth_mode_for

    def required_factors(action, mode_name):
        rule = ACTION_RULES.get(action)
        if not rule:
            return ("password", "otp") if mode_name == "totp" else ((mode_name,) if mode_name == "passkey" else ("password",))
        return rule[mode_name]

    panel.required_factors = required_factors

    def action_requires_reauth(action, policy=None):
        rule = ACTION_RULES.get(action)
        if not rule:
            return True
        if rule["tier"] == "always":
            return True
        active_policy = policy or get_policy()
        return active_policy.mode == "strict"

    panel.action_requires_reauth = action_requires_reauth

    def record_event(category, action, detail, severity="info", username=None, ip_address=None,
                     subscription_id="", target=""):
        try:
            actor = username
            if actor is None:
                actor = current_user.username if getattr(current_user, "is_authenticated", False) else ""
            source_ip = ip_address
            if source_ip is None:
                source_ip = panel.login_client_ip() if request else ""
            db.session.add(SecurityEvent(
                category=(category or "authz")[:24],
                severity=(severity or "info")[:16],
                username=(actor or "")[:120],
                ip_address=(source_ip or "")[:45],
                subscription_id=(subscription_id or "")[:64],
                action=(action or "")[:40],
                target=(target or "")[:180],
                detail=(str(detail) or "")[:240],
            ))
            db.session.flush()
            cutoff = db.session.query(SecurityEvent.id).order_by(SecurityEvent.id.desc()).offset(500).limit(1).scalar()
            if cutoff is not None:
                SecurityEvent.query.filter(SecurityEvent.id <= cutoff).delete(synchronize_session=False)
            db.session.commit()
        except Exception:
            db.session.rollback()
            app.logger.warning("写入安全审计事件失败")

    panel.record_security_event = record_event

    def record_anomaly_failure(action, detail, subscription_id="", target=""):
        now = time.time()
        bucket_key = app.config.get("SQLALCHEMY_DATABASE_URI", "default")
        with _failure_lock:
            bucket = [t for t in _failure_times.get(bucket_key, []) if now - t < ANOMALY_WINDOW_SECONDS]
            bucket.append(now)
            triggered = len(bucket) >= ANOMALY_FAILURE_THRESHOLD
            _failure_times[bucket_key] = [] if triggered else bucket
        if triggered:
            policy = get_policy()
            policy.anomaly_pause_until = max(policy.anomaly_pause_until or 0.0, now + ANOMALY_PAUSE_SECONDS)
            db.session.commit()
            record_event("anomaly", action, f"短时间异常验证失败过多，已暂停写操作 {ANOMALY_PAUSE_SECONDS // 60} 分钟",
                         severity="high", subscription_id=subscription_id, target=target)
        else:
            record_event("authz", action, detail, severity="warning", subscription_id=subscription_id, target=target)

    panel.record_anomaly_failure = record_anomaly_failure

    def issue_grant(user, sess_digest, credential_id, subscription_id, action, resource, params, ttl=GRANT_TTL_SECONDS):
        now = time.time()
        OperationGrant.query.filter(OperationGrant.expires_at <= now).delete(synchronize_session=False)
        raw_token = secrets.token_urlsafe(32)
        db.session.add(OperationGrant(
            token_hash=hash_grant_token(raw_token),
            user_id=user.id,
            session_digest=sess_digest or "",
            credential_id=int(credential_id or 0),
            subscription_id=(subscription_id or "").lower(),
            action=action,
            resource=resource or "",
            params_hash=canonical_params_digest(params),
            auth_mode=auth_mode_for(user),
            created_at=now,
            expires_at=now + ttl,
            consumed_at=None,
        ))
        db.session.commit()
        return raw_token

    panel.issue_operation_grant = issue_grant

    def consume_grant(raw_token, user_id, sess_digest, credential_id, subscription_id, action, resource, params):
        if not raw_token or not isinstance(raw_token, str) or len(raw_token) > 128:
            return False
        now = time.time()
        digest = hash_grant_token(raw_token.strip())
        updated = OperationGrant.query.filter_by(
            token_hash=digest,
            user_id=int(user_id),
            session_digest=sess_digest or "",
            credential_id=int(credential_id or 0),
            subscription_id=(subscription_id or "").lower(),
            action=action,
            resource=resource or "",
            params_hash=canonical_params_digest(params),
            auth_mode=auth_mode_for(current_user),
        ).filter(
            OperationGrant.consumed_at.is_(None),
            OperationGrant.expires_at > now,
        ).update({"consumed_at": now}, synchronize_session=False)
        db.session.commit()
        return updated == 1

    panel.consume_operation_grant = consume_grant

    def verify_inline_factors(user, action, password="", code=""):
        """Verify inline password/OTP according to auth mode. Never allows Passkey downgrade."""
        mode_name = auth_mode_for(user)
        if mode_name == "passkey":
            return False, "已绑定 Passkey，必须使用 Passkey 验证，不能降级为密码"
        ip, account = panel.login_client_ip(), user.username
        if panel.login_retry_after(ip, account):
            abort(429)
        needed = required_factors(action, mode_name)
        # Requesting a challenge is not a failed login. Count only supplied factors.
        if ("password" in needed and not password) or ("otp" in needed and not code):
            return False, "请完成身份验证后继续。"
        if "password" in needed:
            if not user.validate_password(password):
                panel.register_login_failure(ip, account)
                panel.record_login_audit(account, ip, "失败", f"操作验证失败:{action}")
                record_anomaly_failure(action, "管理员密码校验失败")
                return False, "管理员密码不正确"
        if "otp" in needed:
            if not panel.verify_totp(user, code):
                panel.register_login_failure(ip, account)
                panel.record_login_audit(account, ip, "失败", f"动态码验证失败:{action}")
                record_anomaly_failure(action, "验证器动态码不正确")
                return False, "验证器动态码不正确"
        return True, ""

    panel.verify_inline_factors = verify_inline_factors

    panel.verify_removal_factors = verify_inline_factors

    def check_policy_allows_action(action, subscription_id="", target=""):
        policy = get_policy()
        if action in AZURE_WRITE_ACTIONS:
            if policy.mode == "readonly" or policy.mode not in SECURITY_MODES:
                record_event("policy", action, "只读模式已阻止 Azure 写入操作", severity="warning",
                             subscription_id=subscription_id, target=target)
                return False, "当前处于只读模式，已冻结全部 Azure 资源修改操作。", 403
            if (policy.anomaly_pause_until or 0.0) > time.time():
                remaining = max(1, int(policy.anomaly_pause_until - time.time()))
                record_event("anomaly", action, "异常暂停期内已阻止写操作", severity="warning",
                             subscription_id=subscription_id, target=target)
                return False, f"检测到异常操作，写入已临时暂停（约 {remaining} 秒后恢复）。", 429
        return True, "", 200

    panel.check_policy_allows_action = check_policy_allows_action

    def enforce_action_auth(action, credential_record=None, resource="", params=None,
                            require_subscription=False, grant_token="", password="", code="",
                            require_secure_transport=False):
        """Unified server-side enforcement for P0-2 / P0-3 / P0-5 / P1-2."""
        sub_id = credential_record.subscription_id if credential_record else ""
        cid = credential_record.id if credential_record else 0
        allowed, msg, code_num = check_policy_allows_action(action, sub_id, resource)
        if not allowed:
            return False, msg, code_num

        if require_subscription and credential_record is not None:
            expected_list = request.form.getlist("expected_subscription")
            if not expected_list and request.is_json:
                raw_json = request.get_json(silent=True) or {}
                if isinstance(raw_json, dict) and raw_json.get("expected_subscription"):
                    expected_list = [str(raw_json.get("expected_subscription"))]
            if not expected_list and request.headers.get("X-Expected-Subscription"):
                expected_list = [request.headers.get("X-Expected-Subscription")]
            if len(expected_list) != 1 or expected_list[0].strip().lower() != credential_record.subscription_id.lower():
                record_event("authz", action, "订阅绑定校验失败", severity="warning",
                             subscription_id=sub_id, target=resource)
                return False, "订阅绑定已改变或缺失，请刷新页面后重试。", 409

        if require_secure_transport and not request.is_secure and panel.login_client_ip() not in ("127.0.0.1", "::1"):
            record_event("policy", action, "非 HTTPS 远程敏感操作被拒绝", severity="warning",
                         subscription_id=sub_id, target=resource)
            return False, "远程敏感操作需要 HTTPS 连接。", 403

        policy = get_policy()
        if not action_requires_reauth(action, policy):
            return True, "", 200

        token = (grant_token or request.form.get("grant_token") or request.headers.get("X-Action-Grant") or "").strip()
        if token:
            ok = consume_grant(token, current_user.id, panel.session_digest(), cid, sub_id, action, resource, params)
            if not ok:
                record_anomaly_failure(action, "敏感操作授权票据无效、过期、已消费或参数不匹配",
                                       subscription_id=sub_id, target=resource)
                return False, "操作授权已失效或参数已变更，请重新验证。", 403
            record_event("authz", action, "一次性授权票据校验通过", subscription_id=sub_id, target=resource)
            return True, "", 200

        mode_name = auth_mode_for(current_user)
        if mode_name == "passkey":
            record_event("authz", action, "Passkey 用户缺少一次性 Passkey 授权票据", severity="warning",
                         subscription_id=sub_id, target=resource)
            return False, "已绑定 Passkey，请完成 Passkey 验证后再执行此操作。", 403

        pw = password if password != "" else request.form.get("admin_password", "")
        otp_val = code if code != "" else request.form.get("otp", "").strip()
        ok, err = verify_inline_factors(current_user, action, password=pw, code=otp_val)
        if not ok:
            return False, err, 403
        record_event("authz", action, f"{mode_name} 内联二次验证通过", subscription_id=sub_id, target=resource)
        return True, "", 200

    panel.enforce_action_auth = enforce_action_auth

    def check_create_quotas(credential_id, requested_count):
        policy = get_policy()
        subscription = panel.Credential.query.get(credential_id)
        if not subscription:
            return False, "订阅已移除，请刷新后重试。"
        ids = db.session.query(panel.Credential.id).filter(
            db.func.lower(panel.Credential.subscription_id) == subscription.subscription_id.lower())
        active_creates = panel.OperationLog.query.filter(
            panel.OperationLog.credential_id.in_(ids),
            panel.OperationLog.action == "创建 VM",
            panel.OperationLog.status.in_(panel.ACTIVE_TASK_STATUSES),
        ).count()
        if active_creates + requested_count > policy.max_concurrent_creates:
            return False, f"单订阅并发创建上限为 {policy.max_concurrent_creates}（当前执行/排队中 {active_creates} 个）。"
        day_start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        created_today = panel.OperationLog.query.filter(
            panel.OperationLog.credential_id.in_(ids),
            panel.OperationLog.action == "创建 VM",
            panel.OperationLog.created_at >= day_start,
            panel.OperationLog.status != "中断",
        ).count()
        if created_today + requested_count > policy.daily_create_limit:
            return False, f"单订阅每日创建上限为 {policy.daily_create_limit}（今日已提交 {created_today} 个）。"
        return True, ""

    panel.check_create_quotas = check_create_quotas

    @app.before_request
    def enforce_ip_whitelist():
        if request.endpoint == "static":
            return None
        ip_addr = panel.login_client_ip()
        # Always allow loopback CLI/local recovery checks to avoid locking out local health probes.
        if ip_addr in ("127.0.0.1", "::1"):
            return None
        policy = get_policy()
        if policy.ip_whitelist and not ip_matches_whitelist(ip_addr, policy.ip_whitelist):
            record_event("policy", "ip_whitelist", "非白名单 IP 访问被拦截", severity="warning", ip_address=ip_addr)
            return _deny("当前来源 IP 不在管理员允许列表中。", 403)
        return None

    @app.context_processor
    def security_center_context():
        if not current_user.is_authenticated:
            return {}
        policy = get_policy()
        mode_name = g.removal_auth_mode if hasattr(g, "removal_auth_mode") else auth_mode_for(current_user)
        return {
            "security_policy": policy,
            "current_auth_mode": mode_name,
            "required_create_factors": required_factors("create_vm", mode_name),
            "required_delete_factors": required_factors("delete_resource", mode_name),
            "required_security_factors": required_factors("change_security", mode_name),
        }

    # Process-local step-up WebAuthn challenges bound to browser session & exact operation digest.
    grant_challenges = {}
    grant_lock = Lock()

    def _put_grant_challenge(key, state, meta):
        now = time.monotonic()
        with grant_lock:
            for existing in list(grant_challenges):
                if grant_challenges[existing][0] <= now:
                    grant_challenges.pop(existing, None)
            if len(grant_challenges) >= 256 and key not in grant_challenges:
                abort(429)
            grant_challenges[key] = (now + GRANT_TTL_SECONDS, state, meta)

    def _pop_grant_challenge(key):
        now = time.monotonic()
        with grant_lock:
            item = grant_challenges.pop(key, None)
        if not item or item[0] <= now:
            return None, None
        return item[1], item[2]

    @app.post("/security/authorize")
    @login_required
    def authorize_operation():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify(ok=False, error="请求格式不正确"), 400
        action = str(data.get("action") or "").strip()
        if action not in ACTION_RULES:
            return jsonify(ok=False, error="不支持的操作类型"), 400
        raw_cid = data.get("credential_id", 0)
        try:
            cid = int(raw_cid or 0)
        except (TypeError, ValueError):
            return jsonify(ok=False, error="无效订阅"), 400
        sub_id = str(data.get("subscription_id") or "").strip()
        if action in AZURE_WRITE_ACTIONS or action == "view_receipt":
            if not 0 < cid < 2**63 or not sub_id:
                return jsonify(ok=False, error="请刷新页面并重新选择订阅"), 409
        elif cid or sub_id:
            return jsonify(ok=False, error="此操作无需订阅信息"), 400
        if cid:
            record = panel.Credential.query.get_or_404(cid)
            if sub_id and sub_id.lower() != record.subscription_id.lower():
                return jsonify(ok=False, error="订阅绑定已改变，请刷新页面后重试。"), 409
            sub_id = record.subscription_id
        resource = str(data.get("resource") or "").strip()
        if len(resource) > 180:
            return jsonify(ok=False, error="操作目标过长"), 400
        params = data.get("params") if isinstance(data.get("params"), dict) else {}
        allowed, msg, status = check_policy_allows_action(action, sub_id, resource)
        if not allowed:
            return jsonify(ok=False, error=msg), status

        mode_name = auth_mode_for(current_user)
        sess_digest = panel.session_digest()
        params_hash = canonical_params_digest(params)

        if mode_name == "passkey":
            server = getattr(panel, "webauthn_server", None)
            if not server:
                return jsonify(ok=False, error="当前未配置 HTTPS 域名，无法执行 Passkey 验证。"), 403
            p = panel.SecurityProfile.query.get(current_user.id)
            if not p or not p.passkey:
                return jsonify(ok=False, error="Passkey 状态异常"), 403
            from fido2.webauthn import AttestedCredentialData, AuthenticationResponse, UserVerificationRequirement
            key = AttestedCredentialData(p.passkey)
            step = str(data.get("step") or "begin")
            routine = (action == "create_vm" and resource == "vm_create"
                       and get_policy().mode == "standard" and request.is_secure
                       and isinstance(params.get("names"), list) and len(params["names"]) == 1
                       and params.get("size") in ("Standard_B1s", "Standard_B2ats_v2", "Standard_B2pts_v2")
                       and isinstance(params.get("disk"), int) and 0 < params["disk"] <= 64)
            scope = recent_scope(sess_digest, cid, sub_id, params) if routine else None
            if step == "begin" and action in AZURE_WRITE_ACTIONS:
                with recent_lock:
                    previous = recent_creates.get(sess_digest)
                    if previous and previous[0][2:4] != (cid, sub_id.lower()):
                        recent_creates.pop(sess_digest, None)
                    reuse = scope and previous and previous[0] == scope and previous[1] > time.monotonic()
                if reuse and not panel.login_retry_after(panel.login_client_ip(), current_user.username):
                    grant = issue_grant(current_user, sess_digest, cid, sub_id, action, resource, params)
                    record_event("authz", action, "同一订阅和配置，已使用近期 Passkey 验证",
                                 subscription_id=sub_id, target=resource)
                    return jsonify(ok=True, mode="passkey", grant_token=grant)
            bind_key = (current_user.id, sess_digest, panel.csrf_token(), action, cid, sub_id.lower(), resource, params_hash)
            if step == "begin":
                options, state = server.authenticate_begin([key], user_verification=UserVerificationRequirement.REQUIRED)
                _put_grant_challenge(bind_key, state, {"action": action, "cid": cid, "sub_id": sub_id, "resource": resource, "params": params})
                return jsonify(ok=True, mode="passkey", options=dict(options))
            if step != "finish":
                return jsonify(ok=False, error="无效验证步骤"), 400
            state, meta = _pop_grant_challenge(bind_key)
            if not state or not meta:
                return jsonify(ok=False, error="验证已过期或操作参数已变更，请重新验证。"), 403
            ip = panel.login_client_ip()
            if panel.login_retry_after(ip, current_user.username):
                abort(429)
            try:
                response = AuthenticationResponse.from_dict(data.get("credential"))
                server.authenticate_complete(state, [key], response)
                count = response.response.authenticator_data.counter
                if count or p.counter:
                    if count <= p.counter:
                        raise ValueError("Invalid counter")
                    p.counter = count
                db.session.commit()
            except (ValueError, TypeError, KeyError, AttributeError):
                panel.register_login_failure(ip, current_user.username)
                record_anomaly_failure(action, "Passkey 敏感操作验证失败", subscription_id=sub_id, target=resource)
                return jsonify(ok=False, error="Passkey 验证失败"), 403
            grant = issue_grant(current_user, sess_digest, cid, sub_id, action, resource, params)
            with recent_lock:
                recent_creates.pop(sess_digest, None)
                if routine:
                    if len(recent_creates) >= 64:
                        recent_creates.pop(next(iter(recent_creates)))
                    recent_creates[sess_digest] = (scope, time.monotonic() + 600)
            record_event("authz", action, "已签发 Passkey 一次性授权票据", subscription_id=sub_id, target=resource)
            return jsonify(ok=True, mode="passkey", grant_token=grant, expires_in=GRANT_TTL_SECONDS)

        pw = str(data.get("password") or "")
        otp_val = str(data.get("otp") or "").strip()
        ok, err = verify_inline_factors(current_user, action, password=pw, code=otp_val)
        if not ok:
            return jsonify(ok=False, error=err), 403
        grant = issue_grant(current_user, sess_digest, cid, sub_id, action, resource, params)
        record_event("authz", action, f"已签发 {mode_name} 一次性授权票据", subscription_id=sub_id, target=resource)
        return jsonify(ok=True, mode=mode_name, grant_token=grant, expires_in=GRANT_TTL_SECONDS)

    @app.post("/security/policy")
    @login_required
    def update_security_policy():
        params = {
            "mode": str(request.form.get("mode") or "").strip().lower(),
            "idle_timeout_minutes": str(request.form.get("idle_timeout_minutes") or "").strip(),
            "max_session_hours": str(request.form.get("max_session_hours") or "").strip(),
            "ip_whitelist": str(request.form.get("ip_whitelist") or "").strip(),
            "max_concurrent_creates": str(request.form.get("max_concurrent_creates") or "").strip(),
            "daily_create_limit": str(request.form.get("daily_create_limit") or "").strip(),
            "high_price_threshold": str(request.form.get("high_price_threshold") or "").strip(),
            "allow_batch_delete": False,
        }
        ok, err, status = enforce_action_auth("change_security", resource="security_policy", params=params)
        if not ok:
            return _deny(err, status)
        if params["mode"] not in SECURITY_MODES:
            return _deny("安全模式无效", 400)
        try:
            idle = int(params["idle_timeout_minutes"])
            max_h = int(params["max_session_hours"])
            max_cc = int(params["max_concurrent_creates"])
            daily = int(params["daily_create_limit"])
            high_price = float(params["high_price_threshold"])
            if not (5 <= idle <= 1440 and 1 <= max_h <= 168 and 1 <= max_cc <= 10 and 1 <= daily <= 100 and 1.0 <= high_price <= 10000.0):
                raise ValueError("参数超出允许范围")
            if idle > max_h * 60:
                raise ValueError("闲置超时不能大于最长登录时间")
            normalized_wl = "\n".join(parse_ip_whitelist(params["ip_whitelist"]))
            if normalized_wl and not ip_matches_whitelist(panel.login_client_ip(), normalized_wl):
                raise ValueError("为防止将自己锁在面板外，IP 白名单必须包含当前来源 IP。")
        except ValueError as exc:
            return _deny(str(exc), 400)

        policy = get_policy()
        old_mode = policy.mode
        policy.mode = params["mode"]
        policy.idle_timeout_minutes = idle
        policy.max_session_hours = max_h
        policy.ip_whitelist = normalized_wl
        policy.max_concurrent_creates = max_cc
        policy.daily_create_limit = daily
        policy.high_price_threshold = round(high_price, 2)
        policy.allow_batch_delete = params["allow_batch_delete"]
        policy.updated_at = datetime.utcnow()
        db.session.commit()
        record_event("policy", "update_policy", f"安全策略已更新：{old_mode} → {policy.mode}，闲置 {idle} 分钟 / 最长 {max_h} 小时",
                     severity="info" if policy.mode != "standard" else "warning")
        if safe_error_json_wanted() and request.accept_mimetypes.best == "application/json":
            return jsonify(ok=True, mode=policy.mode)
        from flask import flash, redirect, url_for
        flash("安全策略已更新")
        return redirect(url_for("system_settings", tab="security"))

    @app.post("/security/sessions/revoke")
    @login_required
    def revoke_admin_sessions():
        target = str(request.form.get("target") or "").strip()
        current_digest = panel.session_digest()
        now = datetime.utcnow()
        if target == "others":
            count = AdminSession.query.filter(
                AdminSession.user_id == current_user.id,
                AdminSession.digest != current_digest,
                AdminSession.revoked_at.is_(None),
            ).update({"revoked_at": now}, synchronize_session=False)
            db.session.commit()
            record_event("session", "revoke_others", f"已注销其他在线设备 {count} 台")
            msg = f"已注销其他 {count} 个在线会话"
        elif re.fullmatch(r"[a-f0-9]{12,64}", target):
            row = AdminSession.query.filter(
                AdminSession.user_id == current_user.id,
                AdminSession.digest.startswith(target, autoescape=True),
                AdminSession.digest != current_digest,
                AdminSession.revoked_at.is_(None),
            ).first()
            if not row:
                return _deny("未找到指定的其他在线会话", 404)
            row.revoked_at = now
            db.session.commit()
            record_event("session", "revoke_one", f"已注销设备会话 {row.ip_address}")
            msg = "已注销指定设备会话"
        else:
            return _deny("无效会话目标", 400)
        if safe_error_json_wanted() and request.accept_mimetypes.best == "application/json":
            return jsonify(ok=True, message=msg)
        from flask import flash, redirect, url_for
        flash(msg)
        return redirect(url_for("system_settings", tab="security"))

    def active_sessions_for(user):
        now = datetime.utcnow()
        policy = get_policy()
        idle_cutoff = now - timedelta(minutes=policy.idle_timeout_minutes)
        current_digest = panel.session_digest()
        rows = AdminSession.query.filter(
            AdminSession.user_id == user.id,
            AdminSession.revoked_at.is_(None),
            AdminSession.expires_at > now,
        ).order_by(AdminSession.last_seen_at.desc(), AdminSession.expires_at.desc()).all()
        items = []
        for row in rows:
            last_seen = row.last_seen_at or row.created_at
            if last_seen and last_seen < idle_cutoff:
                continue
            items.append({
                "id": row.digest[:16],
                "ip_address": row.ip_address or "未知",
                "device": device_summary(row.user_agent),
                "user_agent": row.user_agent or "未知",
                "created_at": row.created_at or row.expires_at,
                "last_seen_at": last_seen or row.expires_at,
                "expires_at": row.expires_at,
                "is_current": hmac.compare_digest(row.digest, current_digest),
            })
        return items

    panel.active_sessions_for = active_sessions_for

    @app.cli.command("security-policy")
    @click.option("--mode", type=click.Choice(SECURITY_MODES), help="Set security mode (standard/strict/readonly).")
    @click.option("--clear-ip-whitelist", is_flag=True, help="Clear administrator IP whitelist.")
    @click.option("--clear-anomaly-pause", is_flag=True, help="Clear temporary anomaly pause.")
    @click.option("--show", is_flag=True, help="Show current policy.")
    def security_policy_cli(mode, clear_ip_whitelist, clear_anomaly_pause, show):
        """Local VPS emergency freeze and recovery for security policy."""
        policy = get_policy()
        changed = []
        if mode:
            policy.mode = mode
            changed.append(f"mode={mode}")
        if clear_ip_whitelist:
            policy.ip_whitelist = ""
            changed.append("ip_whitelist=cleared")
        if clear_anomaly_pause:
            policy.anomaly_pause_until = 0.0
            changed.append("anomaly_pause=cleared")
        if changed:
            policy.updated_at = datetime.utcnow()
            db.session.commit()
            record_event("policy", "cli_policy", "本地 CLI 更新安全策略: " + ", ".join(changed),
                         severity="warning", username="local-cli", ip_address="127.0.0.1")
        if show or not changed:
            click.echo(
                f"mode={policy.mode}\n"
                f"idle_timeout_minutes={policy.idle_timeout_minutes}\n"
                f"max_session_hours={policy.max_session_hours}\n"
                f"ip_whitelist={'set' if policy.ip_whitelist else 'empty'}\n"
                f"max_concurrent_creates={policy.max_concurrent_creates}\n"
                f"daily_create_limit={policy.daily_create_limit}\n"
                f"high_price_threshold={policy.high_price_threshold}\n"
                f"allow_batch_delete={policy.allow_batch_delete}\n"
                f"anomaly_paused={bool((policy.anomaly_pause_until or 0.0) > time.time())}"
            )

    @app.cli.command("rotate-master-key")
    @click.option("--new-key-file", type=click.Path(dir_okay=False), required=False,
                  help="Path to write/read the new master key (0600). Generated if omitted.")
    @click.option("--confirm", is_flag=True, help="Confirm rotating the master key after backup.")
    def rotate_master_key_cli(new_key_file, confirm):
        """Rotate encrypted data offline. Restart completes an interrupted key handoff."""
        from pathlib import Path
        from credential_security import MASTER_KEY_FILE, validate_master_key
        from key_rotation import rotate
        if not confirm:
            raise click.ClickException("主密钥轮换需要显式传入 --confirm，且不会静默覆盖现有密钥。")
        if os.environ.get("AZURE_MANAGER_MASTER_KEY", "").strip():
            raise click.ClickException("当前使用环境变量 AZURE_MANAGER_MASTER_KEY，请通过部署环境轮换。")
        old_key_path = Path.cwd() / MASTER_KEY_FILE
        if not old_key_path.exists():
            raise click.ClickException("未找到现有 .master-key 文件。")
        db_path = panel.sqlite_path()
        if not db_path:
            raise click.ClickException("当前仅支持文件型 SQLite 数据库轮换。")
        if new_key_file:
            target = Path(new_key_file).resolve()
            if target.exists():
                new_key = validate_master_key(target.read_text(encoding="utf-8").strip())
            else:
                new_key = secrets.token_urlsafe(48)
                fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fp:
                    fp.write(new_key + "\n")
        else:
            new_key = secrets.token_urlsafe(48)
        rotate(panel, old_key_path, db_path, new_key)
        record_event("key", "rotate_master_key", "主密钥已轮换，已注销所有会话",
                     severity="warning", username="local-cli", ip_address="127.0.0.1")
