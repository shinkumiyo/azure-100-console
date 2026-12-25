"""Single-admin authentication. Challenges are process-local (one Gunicorn worker)."""
import base64
import hashlib
import os
import re
import secrets
import time
import unicodedata
from threading import Lock
from urllib.parse import urlsplit

import ipaddress
import click
import pyotp
import qrcode
import qrcode.image.svg
from fido2.server import Fido2Server
from fido2.webauthn import (AttestedCredentialData, PublicKeyCredentialRpEntity,
                            PublicKeyCredentialUserEntity, ResidentKeyRequirement,
                            UserVerificationRequirement)
from flask import abort, g, jsonify, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required


PASSWORD_RULE = "密码须为 12–256 位，至少含 6 个不同字符，并包含大写字母、小写字母、数字、符号中的至少三类。请勿重复相同片段。"


def strong_password(password):
    if not 12 <= len(password) <= 256:
        return False
    value = unicodedata.normalize("NFKC", password)
    if len(value) < 12 or len(set(value)) < 6 or not value.isprintable():
        return False
    classes = (any(c.isupper() for c in value), any(c.islower() for c in value),
               any(c.isdecimal() for c in value),
               any(unicodedata.category(c)[0] in "PS" for c in value))
    return sum(classes) >= 3 and value not in (value + value)[1:-1]


def factor_management_ready(origin):
    return bool(origin and request.is_secure and request.host_url.rstrip("/") == origin)


def install(panel):
    app, db = panel.app, panel.db
    User, AdminSession = panel.User, panel.AdminSession
    cipher = panel.credential_cipher
    entry = os.getenv("AZURE_MANAGER_ENTRY", "")
    if os.getenv("AZURE_MANAGER_REQUIRE_ENTRY") == "true" and not entry:
        raise RuntimeError("Missing AZURE_MANAGER_ENTRY")
    if entry and not re.fullmatch(r"[A-Za-z0-9_-]{24,128}", entry):
        raise RuntimeError("安全入口须为 24–128 位随机 URL 安全字符")
    entry_digest = hashlib.sha256(entry.encode()).hexdigest()
    origin = os.getenv("AZURE_MANAGER_ORIGIN", "").rstrip("/")
    parsed = urlsplit(origin)
    if origin and (parsed.scheme != "https" or not parsed.hostname or parsed.username
                   or parsed.path or parsed.query or parsed.fragment or not app.config["SESSION_COOKIE_SECURE"]):
        raise RuntimeError("请配置固定 HTTPS 来源并启用 Secure Cookie")
    server = Fido2Server(PublicKeyCredentialRpEntity(id=parsed.hostname, name="Azure 100 Console"),
                         verify_origin=lambda value: value == origin) if origin else None
    panel.webauthn_server = server

    class SecurityProfile(db.Model):
        user_id = db.Column(db.Integer, primary_key=True)
        must_change = db.Column(db.Boolean, nullable=False, default=False)
        must_rename = db.Column(db.Boolean, nullable=False, default=False)
        setup_pending = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
        otp = db.Column(db.Text)
        last_step = db.Column(db.Integer, nullable=False, default=-1)
        passkey = db.Column(db.LargeBinary)
        counter = db.Column(db.Integer, nullable=False, default=0)
        __table_args__ = (db.CheckConstraint("otp IS NULL OR passkey IS NULL"),)

    panel.SecurityProfile = SecurityProfile
    app.jinja_env.globals["password_rule"] = PASSWORD_RULE
    app.config["ENTRY_REQUIRED"] = bool(entry)

    def profile(user):
        return SecurityProfile.query.get(user.id)

    def mode(user):
        p = profile(user)
        return "totp" if p and p.otp else "passkey" if p and p.passkey else "none"

    def passkey_required(user):
        return mode(user) == "passkey"

    panel.passkey_required = passkey_required

    def verify_totp(user, code):
        p = profile(user)
        if not p or not p.otp:
            return True
        step = int(time.time() // 30)
        if not re.fullmatch("[0-9]{6}", code or ""):
            return False
        otp = pyotp.TOTP(cipher.decrypt(p.otp))
        matched = next((s for s in (step, step - 1, step + 1)
                        if secrets.compare_digest(otp.at(s * 30), code)), None)
        if matched is None:
            return False
        used = SecurityProfile.query.filter_by(user_id=user.id, otp=p.otp).filter(
            SecurityProfile.last_step < matched).update({"last_step": matched}, synchronize_session=False)
        db.session.commit()
        return used == 1

    panel.verify_totp = verify_totp

    def reauthenticate(password, code="", action="change_security", resource="", params=None, grant_token="", credential_record=None):
        if hasattr(panel, "enforce_action_auth"):
            ok, _err, _status = panel.enforce_action_auth(
                action,
                credential_record=credential_record,
                resource=resource,
                params=params,
                grant_token=grant_token,
                password=password,
                code=code,
            )
            return ok
        if passkey_required(current_user):
            return False
        ip, account = panel.login_client_ip(), current_user.username
        if panel.login_retry_after(ip, account):
            abort(429)
        if not current_user.validate_password(password) or not verify_totp(current_user, code):
            panel.register_login_failure(ip, account)
            panel.record_login_audit(account, ip, "失败", "安全操作验证失败")
            return False
        return True

    panel.reauthenticate = reauthenticate

    @app.context_processor
    def security_context():
        if request.endpoint not in ("login", "system_settings"):
            return {}
        user = current_user if current_user.is_authenticated else User.query.first()
        p = profile(user) if user else None
        return dict(auth_mode="totp" if p and p.otp else "passkey" if p and p.passkey else "none",
                    initial_login=bool(p and p.must_rename), passkey_ready=factor_management_ready(origin))

    def _host_without_port(host_header):
        parsed_host = urlsplit("//" + (host_header or ""))
        return (parsed_host.hostname or "").lower()

    def gate():
        host_name = _host_without_port(request.host)
        if entry and not origin and host_name not in ("127.0.0.1", "localhost", "::1"):
            if os.getenv("AZURE_MANAGER_BIND") != "0.0.0.0:7777":
                return "Not Found", 404
            try:
                ipaddress.ip_address(host_name)
            except ValueError:
                return "Not Found", 404
        if origin and (not request.is_secure or request.host_url.rstrip("/") != origin):
            return "Not Found", 404
        if entry and session.get("entry_digest") != entry_digest:
            if request.method == "GET" and secrets.compare_digest(request.path.encode(), ("/" + entry).encode()):
                session.clear()
                session["entry_digest"] = entry_digest
                return redirect(url_for("login"))
            if request.method in ("GET", "HEAD") and request.path in ("/", "/login"):
                return render_template("entry_help.html"), 404, {"X-Console-Entry": "required"}
            return "Not Found", 404
        if entry and request.path == "/" + entry:
            return redirect(url_for("login"))
        if request.endpoint in ("static", "logout", "first_password"):
            return
        if current_user.is_authenticated:
            p = profile(current_user)
            g.removal_totp = bool(p and p.otp)
            g.removal_passkey = bool(p and p.passkey)
            g.removal_auth_mode = "passkey" if g.removal_passkey else ("totp" if g.removal_totp else "none")
            g.removal_secure = request.is_secure or panel.login_client_ip() in ("127.0.0.1", "::1")
            if p and p.must_change:
                if request.is_json or request.headers.get("X-CSRFToken"):
                    return jsonify(error="请先修改临时密码"), 403
                return redirect(url_for("first_password"))
            if p and p.setup_pending and request.endpoint not in ("first_security", "factor"):
                if request.is_json or request.headers.get("X-CSRFToken"):
                    return jsonify(error="请先选择登录保护方式，或跳过此步骤。"), 403
                return redirect(url_for("first_security"))

    # Verify the entry before CSRF or any handler can expose the login page.
    app.before_request_funcs.setdefault(None, []).insert(0, gate)

    @app.route("/first-password", methods=["GET", "POST"])
    @login_required
    def first_password():
        p = profile(current_user)
        if not p or not p.must_change:
            return redirect(url_for("index"))
        initial = p.must_rename or p.setup_pending
        error = None
        username = "" if p.must_rename else current_user.username
        if request.method == "POST":
            username = request.form.get("username", username).strip()
            password = request.form.get("password", "")
            if not username or len(username) > 20 or not username.isprintable():
                error = "用户名须为 1–20 个可显示字符。"
            elif p.must_rename and username.casefold() == current_user.username.casefold():
                error = "请使用不同于初始用户名的新用户名。"
            elif not strong_password(password):
                error = PASSWORD_RULE
            elif password != request.form.get("confirm"):
                error = "两次输入的新密码不一致"
            elif current_user.validate_password(password):
                error = "不能继续使用临时密码"
            else:
                updated = SecurityProfile.query.filter_by(user_id=current_user.id, must_change=True).update(
                    {"must_change": False, "must_rename": False, "setup_pending": initial}, synchronize_session=False)
                if updated != 1:
                    db.session.rollback()
                    abort(403)
                current_user.username = username
                current_user.set_password(password)
                rotate()
                if initial:
                    return redirect(url_for("first_security"))
                return redirect(url_for("system_settings", tab="account"))
        return render_template("first_password.html", username=username, must_rename=p.must_rename, error=error)

    @app.route("/first-security", methods=["GET", "POST"])
    @login_required
    def first_security():
        p = profile(current_user)
        if not p or not p.setup_pending:
            return redirect(url_for("index"))
        if request.method == "POST":
            if request.form.get("action") != "skip":
                abort(400)
            p.setup_pending = False
            # Rotate the session so an unfinished enrollment challenge cannot be reused.
            rotate()
            return redirect(url_for("index"))
        return render_template("first_security.html", passkey_ready=factor_management_ready(origin))

    def rotate():
        AdminSession.query.filter_by(user_id=current_user.id).delete()
        panel.issue_admin_session(current_user._get_current_object())

    @app.cli.command("login-info")
    @click.option("--offer", is_flag=True)
    def login_info(offer):
        """Print a username only. An unclaimed installation can issue a fresh password."""
        user = User.query.first()
        if not user:
            raise click.ClickException("未找到管理员。")
        p = profile(user)
        click.echo("  管理员    " + "".join(c for c in user.username if c.isprintable()))
        if not (p and p.must_change and p.must_rename and not p.passkey and not p.otp):
            click.echo("  请使用现有登录方式。忘记密码可在主菜单选 7 重置。")
            return
        click.echo("  尚未完成首次登录。可使用安装时的临时密码。")
        if not offer or not click.confirm("  遗失临时密码？重新生成后旧密码立即失效", default=False):
            return
        previous = user.password_hash
        password = secrets.token_urlsafe(24)
        while not strong_password(password):
            password = secrets.token_urlsafe(24)
        fresh = User()
        fresh.set_password(password)
        changed = User.query.filter_by(id=user.id, password_hash=previous).filter(
            SecurityProfile.query.filter_by(user_id=user.id, must_change=True, must_rename=True,
                                            passkey=None, otp=None).exists()
        ).update({"password_hash": fresh.password_hash}, synchronize_session=False)
        if changed != 1:
            db.session.rollback()
            raise click.ClickException("账号状态已改变，请重新查看登录入口。")
        AdminSession.query.delete()
        db.session.commit()
        panel.record_security_event("auth", "renew_initial", "本机重新生成首次登录临时密码",
                                    username=user.username, ip_address="127.0.0.1")
        click.echo("  新临时密码（仅显示一次）  " + password)
        click.echo("  首次登录必须修改用户名和密码。")

    @app.cli.command("bootstrap-admin")
    @click.option("--recover", is_flag=True, help="Reset password, authentication factors and sessions.")
    def bootstrap_admin(recover):
        user = User.query.first()
        first_install = user is None
        if user and not recover:
            raise click.ClickException("已有管理员，拒绝覆盖。")
        if not user:
            user = User(username="admin_" + secrets.token_hex(4))
            db.session.add(user)
            db.session.flush()
        password = secrets.token_urlsafe(24)
        while not strong_password(password):
            password = secrets.token_urlsafe(24)
        user.set_password(password)
        p = profile(user) or SecurityProfile(user_id=user.id)
        if first_install:
            p.must_rename = True
        p.must_change, p.setup_pending, p.otp, p.passkey, p.last_step, p.counter = True, False, None, None, -1, 0
        db.session.add(p)
        AdminSession.query.delete()
        panel.LoginLimit.query.delete()
        db.session.commit()
        if recover and hasattr(panel, "record_security_event"):
            panel.record_security_event(
                "auth",
                "recover_admin",
                "通过 VPS 本地 CLI 重置管理员密码、清除验证方式并注销全部会话",
                severity="warning",
                username=user.username,
                ip_address="127.0.0.1",
            )
        instruction = "首次登录必须修改用户名和密码。" if p.must_rename else "登录后必须修改临时密码。"
        import sys
        if sys.stdout.isatty() and "NO_COLOR" not in os.environ and os.getenv("TERM") != "dumb":
            rule = "\033[33m" + ("═" * 58) + "\033[0m"
            click.echo(
                f"\n{rule}\n"
                f"  \033[1;33m请立即保存以下初始登录凭据（仅显示一次）\033[0m\n"
                f"  \033[1;36m管理员：\033[0m\033[1;37m{user.username}\033[0m\n"
                f"  \033[1;36m临时密码：\033[0m\033[1;32m{password}\033[0m\n"
                f"  {instruction}\n"
                f"{rule}\n"
            )
        else:
            click.echo(f"管理员：{user.username}\n临时密码：{password}\n{instruction}")

    # Store secrets/challenges only in memory, bound to the originating browser.
    pending, lock = {}, Lock()

    def challenge(kind, user, value=None, consume=True):
        now = time.monotonic()
        binding = (kind, user.id, user.password_hash, panel.csrf_token(), session.get("admin_token"))
        with lock:
            for key in list(pending):
                if pending[key][0] <= now:
                    pending.pop(key)
            if value is not None:
                if len(pending) >= 256 and binding not in pending:
                    abort(429)
                pending[binding] = (now + 180, value)
                return
            result = pending.pop(binding, None) if consume else pending.get(binding)
        if not result:
            abort(403)
        return result[1]

    @app.post("/security/factor")
    @login_required
    def factor():
        if not factor_management_ready(origin):
            return jsonify(error="请通过已配置的 HTTPS 域名管理验证器和 Passkey。"), 403
        data = request.get_json()
        if not isinstance(data, dict) or not all(isinstance(data.get(k, ""), str) for k in ("password", "code", "grant_token")):
            abort(400)
        action = data.get("action")
        if action not in ("totp", "passkey", "disable", "confirm-totp", "confirm-passkey"):
            abort(400)
        if not action.startswith("confirm-") and not reauthenticate(
            data.get("password", ""), data.get("code", ""),
            action="change_security", resource=f"factor:{action}",
            grant_token=data.get("grant_token", ""),
        ):
            return jsonify(error="身份验证失败，请核对当前验证方式"), 403
        p = profile(current_user) or SecurityProfile(user_id=current_user.id)
        if action == "disable":
            p.otp, p.passkey, p.last_step, p.counter = None, None, -1, 0
        elif p.otp or p.passkey:
            return jsonify(error="请先关闭当前验证方式"), 409
        elif action == "totp":
            secret = pyotp.random_base32()
            challenge("totp", current_user, secret)
            uri = pyotp.TOTP(secret).provisioning_uri(current_user.username, issuer_name="Azure 100 Console")
            svg = qrcode.make(uri, image_factory=qrcode.image.svg.SvgPathImage).to_string()
            return jsonify(qr="data:image/svg+xml;base64," + base64.b64encode(svg).decode(), secret=secret)
        elif action == "confirm-totp":
            secret = challenge("totp", current_user, consume=False)
            submitted = data.get("code", "").strip()
            step = int(time.time() // 30)
            otp = pyotp.TOTP(secret)
            matched = next(
                (s for s in (step, step - 1, step + 1)
                 if re.fullmatch(r"[0-9]{6}", submitted) and secrets.compare_digest(otp.at(s * 30), submitted)),
                None,
            )
            if matched is None:
                return jsonify(error="验证码不正确，请确认手机时间准确后重试（二维码仍有效）。"), 403
            challenge("totp", current_user, consume=True)
            p.otp, p.last_step = cipher.encrypt(secret), matched
        elif not getattr(panel, "webauthn_server", None):
            return jsonify(error="请先配置 HTTPS 和固定域名"), 400
        elif action == "passkey":
            options, state = panel.webauthn_server.register_begin(
                PublicKeyCredentialUserEntity(id=secrets.token_bytes(32), name=current_user.username, display_name=current_user.username),
                resident_key_requirement=ResidentKeyRequirement.PREFERRED,
                user_verification=UserVerificationRequirement.REQUIRED)
            challenge("register", current_user, state)
            return jsonify(dict(options))
        else:
            state = challenge("register", current_user)
            try:
                auth = panel.webauthn_server.register_complete(state, data["credential"])
                p.passkey, p.counter = bytes(auth.credential_data), auth.counter
            except (ValueError, TypeError, KeyError, AttributeError):
                return jsonify(error="Passkey 注册失败"), 400
        if action != "disable":
            p.setup_pending = False
        db.session.add(p)
        rotate()
        panel.record_login_audit(current_user.username, panel.login_client_ip(), "成功", "已更改验证方式")
        return jsonify(ok=True)

    @app.post("/security/passkey")
    def passkey_login():
        user = User.query.first()
        if current_user.is_authenticated or not server or not user or mode(user) != "passkey":
            abort(403)
        ip = panel.login_client_ip()
        if panel.login_retry_after(ip, user.username):
            abort(429)
        p = profile(user)
        key = AttestedCredentialData(p.passkey)
        data = request.get_json()
        if not isinstance(data, dict):
            abort(400)
        if data.get("action") == "begin":
            options, state = server.authenticate_begin([key], user_verification=UserVerificationRequirement.REQUIRED)
            challenge("login", user, state)
            return jsonify(dict(options))
        state = challenge("login", user)
        try:
            from fido2.webauthn import AuthenticationResponse
            response = AuthenticationResponse.from_dict(data["credential"])
            server.authenticate_complete(state, [key], response)
            count = response.response.authenticator_data.counter
            if count or p.counter:
                if count <= p.counter:
                    raise ValueError("Invalid counter")
                p.counter = count
        except (ValueError, TypeError, KeyError, AttributeError):
            panel.register_login_failure(ip, user.username)
            panel.record_login_audit(user.username, ip, "失败", "Passkey 验证失败")
            return jsonify(error="Passkey 验证失败"), 403
        panel.clear_login_failures(ip, user.username)
        panel.issue_admin_session(user)
        panel.record_login_audit(user.username, ip, "成功", "Passkey 登录")
        return jsonify(ok=True)
