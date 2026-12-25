"""Offline SQLite key rotation with a recoverable database/file handoff."""
import hashlib
import json
import os
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path

import click
from sqlalchemy import text

from credential_security import CredentialCipher, MASTER_KEY_FILE, validate_master_key


def _write_private(path, content):
    with os.fdopen(os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as dst:
        dst.write(content)
        dst.flush()
        os.fsync(dst.fileno())


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def finish_pending(db_path):
    """Only publish a staged key if this database committed its matching marker."""
    key = Path.cwd() / MASTER_KEY_FILE
    pending = key.with_name(".master-key.pending")
    if not pending.exists():
        return
    if not db_path or not Path(db_path).is_file():
        raise RuntimeError("密钥轮换未完成。请核对原数据库路径，再启动面板。")
    with closing(sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        marker = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='key_rotation'").fetchone()
        row = conn.execute("SELECT fingerprint FROM key_rotation WHERE id=1").fetchone() if marker else None
    if row and row[0] == _digest(pending.read_text(encoding="utf-8").strip()):
        os.replace(pending, key)
    else:
        raise RuntimeError("检测到未提交的密钥轮换。请在停服状态核实备份和 .master-key.pending，保留原密钥。")


def keep_lock(exclusive):
    # Linux services and maintenance commands must never use different active keys.
    if os.name != "posix":
        return None
    import fcntl
    handle = os.open(".master-key.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(handle, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
    except OSError as exc:
        os.close(handle)
        raise RuntimeError("密钥轮换与面板不能同时运行。请先停服再轮换。") from exc
    return handle


def rotate(panel, key_path, db_path, new_key):
    db = panel.db
    old = panel.credential_cipher
    new = CredentialCipher(new_key)
    key_bytes = key_path.read_bytes()
    installed = validate_master_key(key_bytes.decode().strip())
    if installed == new_key:
        raise click.ClickException("新旧密钥必须不同。")
    if CredentialCipher(installed).decrypt(old.encrypt("check")) != "check":
        raise click.ClickException("当前密钥已变化，请重新启动轮换命令。")
    suffix = secrets.token_hex(8)
    snapshot = db_path.with_name(f"{db_path.name}.pre-key-rotate-{suffix}.bak")
    saved_key = key_path.with_name(f".master-key.bak-{suffix}")
    pending = key_path.with_name(".master-key.pending")
    if pending.exists():
        raise click.ClickException("请先处理上次未完成的轮换。")
    _write_private(snapshot, b"")
    with closing(sqlite3.connect(str(db_path))) as src, closing(sqlite3.connect(str(snapshot))) as dest:
        src.backup(dest)
    _write_private(saved_key, key_bytes)
    click.echo(f"轮换前快照：{snapshot.name} / {saved_key.name}。请分别安全保存。")
    _write_private(pending, (new_key + "\n").encode())
    try:
        db.session.execute(text("BEGIN IMMEDIATE"))
        for model, field in ((panel.Credential, "client_secret"), (panel.User, "default_vm_script"),
                             (panel.OperationLog, "_detail"), (panel.SecurityProfile, "otp"),
                             (panel.TelegramSettings, "destination")):
            column = getattr(model, field)
            for row in model.query.filter(column.isnot(None), column != "").yield_per(100):
                setattr(row, field, new.encrypt(old.decrypt(getattr(row, field))))
        for cached in panel.ApiCache.query.filter(panel.ApiCache.key.startswith("deploy_receipts:", autoescape=True)):
            items = json.loads(cached.payload_json)
            if not isinstance(items, list):
                raise ValueError("invalid receipt cache")
            for item in items:
                raw = item.pop("password", None)
                enc = item.get("password_enc")
                if enc:
                    item["password_enc"] = new.encrypt(old.decrypt(enc))
                elif raw:
                    item["password_enc"] = new.encrypt(str(raw))
            cached.payload_json = json.dumps(items, ensure_ascii=False)
        panel.AdminSession.query.delete()
        panel.OperationGrant.query.delete()
        db.session.execute(text("CREATE TABLE IF NOT EXISTS key_rotation (id INTEGER PRIMARY KEY, fingerprint TEXT NOT NULL)"))
        db.session.execute(text("INSERT OR REPLACE INTO key_rotation (id, fingerprint) VALUES (1, :value)"),
                           {"value": _digest(new_key)})
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        pending.unlink(missing_ok=True)
        raise click.ClickException("轮换未提交，已回滚。请检查快照和原密钥。") from exc
    try:
        finish_pending(db_path)
    except Exception as exc:
        raise click.ClickException("数据库已更新，密钥尚未启用。保留 .master-key.pending，修复目录权限后重启。") from exc
    click.echo("主密钥轮换完成，所有会话已注销。请重新启动面板。")
