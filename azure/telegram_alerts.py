"""Outbound only. The destination is verified before it receives panel events."""
import http.client
import json
import queue
import re
import secrets
import threading
import time
from datetime import date, datetime
from zoneinfo import ZoneInfo

from flask import abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

OPTIONS = {
    "login": ("成功登录、验证失败和登录锁定", "Sign-ins, verification failures and lockouts"),
    "security": ("管理员和登录验证方式变更", "Account and sign-in factor changes"),
    "tasks": ("实例任务结果、Azure 授权异常", "VM task results and Azure authorization errors"),
    "budget": ("校准余额低于预留金额、赠金 7 天内到期", "Confirmed credit below reserve or expiring in 7 days"),
    "daily": ("每天 09:00 汇总订阅和任务", "Subscription and task summary at 09:00"),
    "quiet": ("22:00 至 08:00 静音送达", "Deliver silently from 22:00 to 08:00"),
}


def send(token, chat, message, silent=False):
    conn = http.client.HTTPSConnection("api.telegram.org", timeout=5)
    try:
        body = json.dumps(dict(chat_id=chat, text="Azure 100 Console\n" + message[:3500],
                               disable_notification=silent))
        conn.request("POST", f"/bot{token}/sendMessage", body, {"Content-Type": "application/json"})
        reply = conn.getresponse()
        return reply.status == 200 and json.loads(reply.read(65536)).get("ok") is True
    except Exception:
        # Never log exception text, which may contain the token.
        return False
    finally:
        conn.close()


def summary(panel, flags, today):
    lines = []
    if "daily" in flags:
        active = panel.OperationLog.query.filter(panel.OperationLog.status.in_(panel.ACTIVE_TASK_STATUSES)).count()
        lines.append(f"{today} · 共 {panel.Credential.query.count()} 个订阅，{active} 个任务进行中。")
    if "budget" in flags:
        for plan in panel.SubscriptionPlan.query:
            prefix = f"订阅 #{plan.credential_id}"
            if plan.balance_confirmed and plan.credit_balance < plan.safety_reserve:
                lines.append(f"{prefix} 上次校准余额 {plan.credit_balance:.2f} {plan.currency}，低于预留金额。")
            try:
                left = (date.fromisoformat(plan.reset_date) - today).days
            except (ValueError, TypeError):
                continue
            if 0 <= left <= 7:
                lines.append(f"{prefix} 规划赠金到期日 {plan.reset_date}。")
    return "\n".join(lines)


def install(panel):
    db = panel.db

    class TelegramSettings(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        destination = db.Column(db.Text, nullable=False)
        options = db.Column(db.Text, nullable=False)
        last_day = db.Column(db.String(10), nullable=False, default="")

    panel.TelegramSettings = TelegramSettings
    pending = {}
    inbox = queue.Queue(maxsize=32)
    lock = threading.Lock()
    worker = None
    generation = 0
    initialized = False
    enabled = False
    last_test = 0

    def prepare(event):
        row = db.session.get(TelegramSettings, 1)
        if not row:
            return
        flags = row.options.split()
        now = datetime.now(ZoneInfo(panel.user_timezone_name(panel.User.query.first())))
        if event:
            version, kind, message = event
            if version != generation or kind not in flags:
                return
        else:
            day = now.date().isoformat()
            if now.hour < 9 or row.last_day == day or not {"daily", "budget"}.intersection(flags):
                return
            message = summary(panel, flags, now.date())
            claimed = TelegramSettings.query.filter_by(id=1, destination=row.destination).filter(
                TelegramSettings.last_day != day).update({"last_day": day})
            db.session.commit()
            if not claimed or not message:
                return
        token, chat = json.loads(panel.credential_cipher.decrypt(row.destination))
        return token, chat, message, "quiet" in flags and (now.hour >= 22 or now.hour < 8)

    def deliver():
        deadline = 0
        while True:
            try:
                try:
                    event = inbox.get(timeout=max(0, deadline - time.monotonic()))
                except queue.Empty:
                    event = None
                    deadline = time.monotonic() + 60
                if not enabled:
                    continue
                with panel.app.app_context():
                    args = prepare(event)
                if args:
                    if not send(*args):
                        panel.app.logger.warning("Telegram 通知发送失败")
                    time.sleep(1)
            except Exception:
                panel.app.logger.warning("Telegram 通知处理失败")
                time.sleep(1)

    def notify(kind, message):
        if enabled:
            try:
                inbox.put_nowait((generation, kind, message))
            except queue.Full:
                pass

    panel.notify = notify

    @panel.app.before_request
    def start_notifications():
        nonlocal initialized, enabled, worker
        if initialized:
            return
        with lock:
            if initialized:
                return
            enabled = db.session.get(TelegramSettings, 1) is not None
            if enabled and not worker:
                worker = threading.Thread(target=deliver, daemon=True, name="telegram")
                worker.start()
            initialized = True

    @panel.app.route("/telegram", methods=["GET", "POST"])
    @login_required
    def telegram():
        nonlocal initialized, enabled, generation, last_test
        current = panel.session_digest()
        now = time.monotonic()
        row = db.session.get(TelegramSettings, 1)
        with lock:
            for key in list(pending):
                if pending[key][0] < now:
                    pending.pop(key)
            candidate = pending.get(current)
        secure = request.is_secure or panel.login_client_ip() in ("127.0.0.1", "::1")
        if request.method == "GET":
            return render_template("telegram.html", configured=bool(row), pending=bool(candidate),
                                   secure=secure, auth_mode=panel.auth_mode_for(current_user),
                                   options=OPTIONS, tz=panel.user_timezone_name(current_user),
                                   selected=row.options.split() if row else ["login", "security", "tasks"])
        if not secure:
            abort(403)

        def back(message):
            flash(message)
            return redirect(url_for("telegram"))

        form = request.form
        command = form.get("command")
        if command == "confirm":
            with lock:
                item = pending.pop(current, None)
            if not item or item[0] < time.monotonic() or not secrets.compare_digest(
                    item[1].encode(), form.get("code", "").strip().encode()):
                return back("验证码无效或已过期，请重新发送。")
            row = row or TelegramSettings(id=1)
            row.destination, row.options = item[2:]
            db.session.add(row)
        else:
            if command not in ("bind", "save", "test", "disable"):
                abort(400)
            chat = form.get("chat", "").strip() if command == "bind" else ""
            flags = sorted(set(form.getlist("options")).intersection(OPTIONS))
            params = dict(command=command, chat=chat, options=flags)
            if not panel.reauthenticate(form.get("current_password", ""), form.get("otp", "").strip(),
                                        action="change_security", resource="telegram", params=params,
                                        grant_token=form.get("grant_token", "")):
                return back("身份验证失败，请核对当前验证方式")
            if command in ("bind", "save") and not set(flags) - {"quiet"}:
                return back("请至少选择一种通知。")
            if command in ("test", "bind"):
                with lock:
                    if now - last_test < 15:
                        return back("请间隔 15 秒再发送。")
                    last_test = now
            if command == "bind":
                token = form.get("token", "").strip()
                if not re.fullmatch(r"[0-9]{5,16}:[A-Za-z0-9_-]{25,128}", token) or not re.fullmatch(r"-?[1-9][0-9]{0,18}", chat):
                    return back("请检查 Bot Token 和数字 Chat ID。")
                code = f"{secrets.randbelow(1000000):06d}"
                if not send(token, chat, f"绑定验证码 {code} · 3 分钟内有效。请勿转发。"):
                    return back("发送失败，请检查机器人、会话 ID 和服务器网络。")
                encrypted = panel.credential_cipher.encrypt(json.dumps([token, chat]))
                with lock:
                    pending[current] = (time.monotonic() + 180, code, encrypted, " ".join(flags))
                return back("请在 Telegram 查收验证码。")
            if not row:
                abort(409)
            if command == "test":
                token, chat = json.loads(panel.credential_cipher.decrypt(row.destination))
                return back("已发送测试消息。" if send(token, chat, "测试消息 · 连接正常") else "未能发送测试消息。")
            if command == "disable":
                db.session.delete(row)
            else:
                row.options = " ".join(flags)
        db.session.commit()
        with lock:
            pending.clear()
            generation += 1
            initialized = enabled = False
        start_notifications()
        panel.record_security_event("policy", "telegram", "已解除 Telegram 绑定" if command == "disable" else "已更新 Telegram 设置")
        return back("已解除绑定并删除连接信息。" if command == "disable" else "Telegram 通知已启用。")
