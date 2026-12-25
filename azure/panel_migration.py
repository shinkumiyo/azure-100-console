"""Portable, encrypted data export. Never load another server's SQL or session keys."""
import hashlib
import io
import secrets
import uuid
import json
import os
import time
import zlib
from datetime import datetime, timezone

from cryptography.exceptions import InvalidTag
from flask import Request, abort, flash, jsonify, redirect, request, send_file, session, url_for
from flask_login import current_user, login_required
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

import admin_security
import panel_backup as archive

MAGIC = b"AZ100MV1"
LIMIT = 64 * 1024 * 1024
MAX_JSON = 128 * 1024 * 1024
ACCOUNT_FIELDS = ("id", "account", "auth_type", "client_id", "client_secret", "tenant_id",
                  "subscription_id", "cost_api_status", "updated_at")


class PanelRequest(Request):
    @property
    def max_content_length(self):
        if self.endpoint == "import_migration" and current_user.is_authenticated:
            return LIMIT + 65536
        return super().max_content_length


def export_data(panel, user, password):
    def row(obj):
        return {c.name: getattr(obj, c.name) for c in obj.__table__.columns}

    accounts = []
    for record in panel.Credential.query.yield_per(50):
        fields = {name: getattr(record, name) for name in ACCOUNT_FIELDS}
        fields["client_secret"] = record.get_client_secret()
        accounts.append(fields)
    ids = {account["id"] for account in accounts}
    data = dict(accounts=accounts, plans=[row(p) for p in panel.SubscriptionPlan.query.yield_per(50)
                                         if p.credential_id in ids],
                timezone=user.timezone, vm_cache_days=user.vm_cache_days,
                cache={k: panel.cache_ttl(k) // 60 for k in panel.CACHE_FIELDS})
    raw = json.dumps(data, default=panel._json_default, allow_nan=False).encode()
    if len(raw) > MAX_JSON:
        raise OverflowError
    packed = zlib.compress(raw)
    del accounts, data, raw
    salt, nonce = os.urandom(16), os.urandom(12)
    encrypted = archive.cipher(password, salt).encrypt(nonce, packed, MAGIC)
    result = archive.migration_archive(MAGIC + salt + nonce + encrypted)
    if len(result) > LIMIT:
        raise OverflowError
    return result


def validate_row(model, row):
    if not isinstance(row, dict) or set(row) != set(model.__table__.columns.keys()):
        raise ValueError
    for column in model.__table__.columns:
        value = row[column.name]
        if value is None and column.nullable:
            continue
        if type(value) is not column.type.python_type:
            raise ValueError
        if isinstance(value, str) and len(value) > (getattr(column.type, "length", None) or 8 * 1024 * 1024):
            raise ValueError
        if isinstance(value, (int, float)) and not 0 <= value < 2**63:
            raise ValueError
    if row["id"] <= 0:
        raise ValueError


def unpack(panel, raw, password):
    if not 1 <= len(password) <= 256:
        raise ValueError
    data = archive.unwrap(raw)
    if data[:8] != MAGIC or len(data) < 52:
        raise ValueError
    packed = archive.cipher(password, bytes(data[8:24])).decrypt(bytes(data[24:36]), data[36:], MAGIC)
    stream = zlib.decompressobj()
    plain = stream.decompress(packed, MAX_JSON + 1)
    if not stream.eof or stream.unused_data or len(plain) > MAX_JSON:
        raise ValueError
    info = json.loads(plain, object_hook=panel._json_object_hook)
    if not isinstance(info, dict) or info["timezone"] not in dict(panel.TIMEZONE_OPTIONS):
        raise ValueError
    if type(info["vm_cache_days"]) is not int or not panel.MIN_VM_CACHE_DAYS <= info["vm_cache_days"] <= panel.MAX_VM_CACHE_DAYS:
        raise ValueError
    for key, (_, low, high, _) in panel.CACHE_FIELDS.items():
        if type(info["cache"][key]) is not int or not low <= info["cache"][key] <= high:
            raise ValueError
    ids, planned = set(), set()
    for key, model in (("accounts", panel.Credential), ("plans", panel.SubscriptionPlan)):
        if not isinstance(info[key], list):
            raise ValueError
        for row in info[key]:
            validate_row(model, row)
            if key == "accounts":
                if row["id"] in ids or not row["client_secret"] or not row["account"].strip():
                    raise ValueError
                if row["auth_type"] not in ("service_principal", "device_token"):
                    raise ValueError
                for field in ("client_id", "tenant_id", "subscription_id"):
                    if field == "tenant_id" and row["auth_type"] == "device_token" and row[field] == "common":
                        continue
                    uuid.UUID(row[field])
                ids.add(row["id"])
            elif row["credential_id"] not in ids or row["credential_id"] in planned:
                raise ValueError
            else:
                planned.add(row["credential_id"])
    return info


def install(panel):
    db = panel.db

    @panel.app.post("/settings/backup")
    @login_required
    def manage_backup():
        path = panel.sqlite_path()
        if not path:
            abort(400)
        folder = path.parent / "panel-backups"
        action = request.form.get("action")
        if action not in ("create", "delete", "download"):
            abort(400)
        def back(message):
            flash(message)
            return redirect(url_for("system_settings", tab="storage"))
        password = request.form.get("current_password", "")
        grant_token = request.form.get("grant_token", "").strip()
        auth_action = "export_backup" if action == "create" else "change_security"
        if not panel.reauthenticate(
            password, request.form.get("otp", "").strip(),
            action=auth_action, resource=f"backup:{action}",
            params={"file": request.form.get("file", "")} if action != "create" else {},
            grant_token=grant_token,
        ):
            return back("身份验证失败，请核对当前验证方式")
        if not archive.LOCK.acquire(blocking=False):
            return back("正在处理备份，请稍后重试")
        try:
            if action == "create":
                secret = request.form.get("backup_password", "")
                if not admin_security.strong_password(secret) or current_user.validate_password(secret):
                    return back("请使用不同于登录密码的强备份密码")
                if secret != request.form.get("backup_confirm"):
                    return back("两次输入的备份密码不一致")
                if panel.OperationLog.query.filter(panel.OperationLog.status.in_(panel.ACTIVE_TASK_STATUSES)).first():
                    return back("请等待当前任务结束后再导出")
                try:
                    data = export_data(panel, current_user, secret)
                except OverflowError:
                    return back("迁移数据超过大小限制")
                filename = datetime.now(timezone.utc).strftime("az100-%Y%m%d-%H%M%S-") + secrets.token_hex(4) + ".rar"
                panel.record_login_audit(current_user.username, panel.login_client_ip(), "成功", "下载加密备份")
                return send_file(io.BytesIO(data), as_attachment=True, download_name=filename,
                                 mimetype="application/vnd.rar", conditional=False, etag=False)
            else:
                target = next((p for p in archive.files(folder) if p.name == request.form.get("file")), None)
                if not target:
                    return back("备份文件不存在")
                if action == "download":
                    panel.record_login_audit(current_user.username, panel.login_client_ip(), "成功", "下载加密备份")
                    return send_file(target, as_attachment=True, mimetype="application/octet-stream",
                                     conditional=False, etag=False)
                if request.form.get("confirm_delete") != "yes":
                    return back("请确认删除所选备份")
                target.unlink()
                message = "已删除备份"
            panel.record_login_audit(current_user.username, panel.login_client_ip(), "成功", message)
            return back(message)
        except (ValueError, OSError, SQLAlchemyError):
            return back("无法处理备份，请检查磁盘空间和目录权限")
        finally:
            archive.LOCK.release()


    @panel.app.post("/settings/migration")
    @login_required
    def import_migration():
        if not panel.sqlite_path():
            return jsonify(error="仅文件型 SQLite 数据库支持在线恢复"), 400
        if not request.content_length or request.content_length > LIMIT + 65536:
            return jsonify(error="备份文件不能超过 64 MB"), 413
        if not archive.LOCK.acquire(blocking=False):
            return jsonify(error="正在处理备份，请稍后重试"), 409
        try:
            action = request.form.get("action")
            upload = request.files.get("archive")
            if not upload or action not in ("preview", "restore"):
                return jsonify(error="请选择面板导出的 RAR 备份文件"), 400
            raw = upload.read(LIMIT + 1)
            if len(raw) > LIMIT:
                return jsonify(error="备份文件不能超过 64 MB"), 413
            digest = hashlib.sha256(raw).hexdigest()
            if action == "restore":
                ticket = session.pop("migration_preview", {})
                if ticket.get("digest") != digest or ticket.get("until", 0) < time.time():
                    return jsonify(error="请重新预览备份"), 403
                if not panel.reauthenticate(
                    request.form.get("current_password", ""), request.form.get("otp", "").strip(),
                    action="restore_backup", resource="migration",
                    params={"digest": digest},
                    grant_token=request.form.get("grant_token", "").strip(),
                ):
                    return jsonify(error="身份验证失败，请核对当前验证方式"), 403
            info = unpack(panel, raw, request.form.get("backup_password", ""))
            if action == "restore":
                db.session.rollback()
                db.session.execute(text("BEGIN IMMEDIATE"))
            if any(model.query.first() for model in (panel.Credential, panel.SubscriptionPlan, panel.OperationLog)):
                return jsonify(error="当前已有订阅、成本规划或任务记录。为防止覆盖，只能在空面板恢复。"), 409
            if action == "preview":
                session["migration_preview"] = {"digest": digest, "until": time.time() + 300}
                return jsonify(accounts=len(info["accounts"]), plans=len(info["plans"]))
            for fields in info["accounts"]:
                account = panel.Credential(**fields)
                account.set_client_secret(fields["client_secret"])
                db.session.add(account)
            for fields in info["plans"]:
                db.session.add(panel.SubscriptionPlan(**fields))
            current_user.timezone = info["timezone"]
            current_user.vm_cache_days = info["vm_cache_days"]
            for kind in panel.CACHE_FIELDS:
                db.session.merge(panel.CachePreference(kind=kind, minutes=info["cache"][kind]))
            db.session.commit()
            panel.record_login_audit(current_user.username, panel.login_client_ip(), "成功", "备份已恢复")
            flash("备份已恢复")
            return jsonify(ok=True)
        except (InvalidTag, ValueError, TypeError, KeyError, AttributeError, OverflowError,
                RecursionError, zlib.error, SQLAlchemyError):
            return jsonify(error="无法恢复，请检查备份密码、文件完整性和版本"), 400
        finally:
            db.session.rollback()
            archive.LOCK.release()
