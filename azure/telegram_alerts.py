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
    "bill_alert": ("每日错峰巡检账单，新增 VM / 磁盘扣费时推送一次", "Staggered daily bill check; alert once on new VM or disk charges"),
    "quiet": ("22:00 至 08:00 静音送达", "Deliver silently from 22:00 to 08:00"),
}
BILL_INTERVAL_OPTIONS = {"bills_7": 7, "bills_30": 30}
ALL_OPTIONS = frozenset(OPTIONS) | frozenset(BILL_INTERVAL_OPTIONS)
BILL_PUSH_CACHE_KEY = "telegram:last_bill_push"
BILL_STATE_CACHE_KEY = "telegram:bill_alert_state"
BILL_STAGGER_SECONDS = 30
BILL_REUSE_SECONDS = 12 * 3600


def bill_interval_days(flags):
    if "bills_7" in flags:
        return 7
    if "bills_30" in flags:
        return 30
    return 0


def _load_cache_json(panel, key):
    row = panel.db.session.get(panel.ApiCache, key)
    if not row:
        return {}
    try:
        data = json.loads(row.payload_json)
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError, AttributeError):
        return {}


def _save_cache_json(panel, key, data):
    row = panel.db.session.get(panel.ApiCache, key)
    payload = json.dumps(data, ensure_ascii=False)
    if row is None:
        row = panel.ApiCache(key=key, signature="", payload_json=payload, created_epoch=time.time())
        panel.db.session.add(row)
    else:
        row.payload_json = payload
        row.created_epoch = time.time()
    panel.db.session.commit()


def _load_bill_push_meta(panel):
    data = _load_cache_json(panel, BILL_PUSH_CACHE_KEY)
    legacy = str(data.get("date") or "")
    return {
        "digest_date": str(data.get("digest_date") or legacy),
        "alert_date": str(data.get("alert_date") or ""),
    }


def _save_bill_push_meta(panel, digest_date=None, alert_date=None):
    meta = _load_bill_push_meta(panel)
    if digest_date is not None:
        meta["digest_date"] = digest_date
    if alert_date is not None:
        meta["alert_date"] = alert_date
    _save_cache_json(panel, BILL_PUSH_CACHE_KEY, meta)


def refresh_and_summarize_bills(panel, today, prev_states=None, pause=time.sleep):
    creds = panel.Credential.query.order_by(panel.Credential.id.asc()).all()
    if not creds:
        return [], [], False, dict(prev_states or {})
    prev_states = dict(prev_states or {})
    next_states = dict(prev_states)
    current_month = today.strftime("%Y-%m")
    digest_lines = []
    alert_lines = []
    ok_count = 0
    queried_any = False
    rate_limited = False
    for idx, cred in enumerate(creds):
        label = (cred.account or f"订阅 #{cred.id}").strip()[:32]
        is_device_token = getattr(cred, "auth_type", "service_principal") == "device_token"
        if cred.cost_api_status == panel.COST_API_UNSUPPORTED and not is_device_token:
            digest_lines.append(f"[跳过] {label}：订阅不支持账单接口")
            continue
        overview = None
        cache_row = panel.db.session.get(panel.ApiCache, f"cost:{cred.id}")
        if cache_row and (time.time() - float(cache_row.created_epoch or 0)) < BILL_REUSE_SECONDS:
            overview = panel.cached_cost_overview(cred, time.monotonic(), allow_expired=True)
        if overview is None:
            if queried_any:
                pause(BILL_STAGGER_SECONDS)
            queried_any = True
            try:
                overview = panel.get_cached_cost_overview(cred, force_refresh=True)
                target_status = "consumption" if overview.get("_source") == "consumption" else panel.COST_API_SUPPORTED
                if cred.cost_api_status != target_status:
                    cred.cost_api_status = target_status
                    panel.db.session.commit()
            except panel.cost_management.CostManagementUnsupportedError:
                panel.db.session.rollback()
                if cred.cost_api_status != panel.COST_API_UNSUPPORTED:
                    cred.cost_api_status = panel.COST_API_UNSUPPORTED
                    panel.db.session.commit()
                digest_lines.append(f"[跳过] {label}：订阅不支持账单接口")
                continue
            except panel.cost_management.CostManagementError as error:
                panel.db.session.rollback()
                if error.status_code == 429:
                    rate_limited = True
                    left = len(creds) - idx
                    digest_lines.append(f"[暂停] 遇到 Azure 限流，剩余 {left} 个订阅留待下次核查")
                    break
                digest_lines.append(f"[失败] {label}：未能读取最新账单")
                continue
            except Exception:
                panel.db.session.rollback()
                digest_lines.append(f"[失败] {label}：未能读取最新账单")
                continue

        ok_count += 1
        currency = str(overview.get("currency") or "USD")
        mtd = float(overview.get("month_to_date") or 0.0)
        ev = panel.cost_management.overview_evidence(overview) or {}
        status = str(ev.get("status") or "inconclusive")
        state_key = str(cred.id)
        prev = prev_states.get(state_key) if isinstance(prev_states.get(state_key), dict) else {}

        if overview.get("is_stale"):
            tag = "[缓存]"
            detail = f"本月 {mtd:.2f} {currency}（网络异常，暂用旧快照）"
        elif status == "paid_detected":
            tag = "[扣费告警]"
            detail = f"本月 {mtd:.2f} {currency} · {ev.get('summary') or '检测到计算或磁盘扣费'}"
            if not (prev.get("status") == "paid_detected" and prev.get("month") == current_month):
                alert_lines.append(
                    f"[扣费告警] {label}：本月 {mtd:.2f} {currency} · {ev.get('summary') or '检测到计算或磁盘扣费'}"
                    "（第二年续约学生号若误扣双 P6 盘或免费机型，可尝试在 Azure 门户取消订阅后重新激活）"
                )
        elif status == "paid_recovered":
            tag = "[已恢复免扣]"
            since = ev.get("recovered_since") or "近期"
            detail = f"本月 {mtd:.2f} {currency} · {since} 起算力/盘为 0"
            if prev.get("status") == "paid_detected" and prev.get("month") == current_month:
                alert_lines.append(f"[已恢复免扣] {label}：本月 {mtd:.2f} {currency} · {since} 起算力/盘为 0")
        elif status == "free_verified_in_bill":
            tag = "[正常免扣]"
            detail = f"本月 {mtd:.2f} {currency}"
        else:
            tag = "[账单]"
            detail = f"本月 {mtd:.2f} {currency}"
        if not overview.get("is_stale"):
            next_states[state_key] = {"status": status, "month": current_month}
        digest_lines.append(f"{tag} {label}：{detail}")

    header = f"账单自动核查（{today.isoformat()} · 已更新 {ok_count}/{len(creds)}）"
    record_push = (not rate_limited) or ok_count > 0
    return [header, *digest_lines], alert_lines, record_push, next_states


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
            interval = bill_interval_days(flags)
            wants_alert = "bill_alert" in flags
            scheduled = {"daily", "budget"}.intersection(flags) or interval or wants_alert
            if now.hour < 9 or row.last_day == day or not scheduled:
                return
            claimed = TelegramSettings.query.filter_by(id=1, destination=row.destination).filter(
                TelegramSettings.last_day != day).update({"last_day": day})
            db.session.commit()
            if not claimed:
                return
            lines = []
            base = summary(panel, flags, now.date())
            if base:
                lines.append(base)
            if interval or wants_alert:
                meta = _load_bill_push_meta(panel)
                digest_due = False
                if interval:
                    last_digest = meta.get("digest_date") or ""
                    if not last_digest:
                        digest_due = True
                    else:
                        try:
                            digest_due = (now.date() - date.fromisoformat(last_digest)).days >= interval
                        except ValueError:
                            digest_due = True
                alert_due = wants_alert and meta.get("alert_date") != day
                if digest_due or alert_due:
                    prev_states = _load_cache_json(panel, BILL_STATE_CACHE_KEY)
                    digest_lines, alert_lines, record_push, next_states = refresh_and_summarize_bills(
                        panel, now.date(), prev_states=prev_states,
                    )
                    if next_states != prev_states:
                        _save_cache_json(panel, BILL_STATE_CACHE_KEY, next_states)
                    if record_push:
                        _save_bill_push_meta(
                            panel,
                            digest_date=day if digest_due else None,
                            alert_date=day if alert_due else None,
                        )
                    if digest_due and digest_lines:
                        lines.extend(digest_lines)
                    elif alert_due and alert_lines:
                        lines.extend(alert_lines)
            message = "\n".join(lines).strip()
            if not message:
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
            selected = row.options.split() if row else ["login", "security", "tasks"]
            cycle = "bills_7" if "bills_7" in selected else ("bills_30" if "bills_30" in selected else "")
            meta = _load_bill_push_meta(panel)
            return render_template("telegram.html", configured=bool(row), pending=bool(candidate),
                                   secure=secure, auth_mode=panel.auth_mode_for(current_user),
                                   options=OPTIONS, tz=panel.user_timezone_name(current_user),
                                   selected=selected, bill_cycle=cycle,
                                   last_digest_date=meta["digest_date"],
                                   last_alert_date=meta["alert_date"])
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
            flags = sorted(set(form.getlist("options")).intersection(ALL_OPTIONS))
            if "bills_7" in flags and "bills_30" in flags:
                flags.remove("bills_30")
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
