"""Backward-compatible SQLite/SQLAlchemy schema migrations extracted from app.py."""
import json
from datetime import datetime

from sqlalchemy import inspect, text


def migrate_credential_secrets(panel):
    encrypted_values_present = False
    try:
        for credential in panel.Credential.query.yield_per(50):
            if panel.credential_cipher.is_encrypted(credential.client_secret):
                encrypted_values_present = True
                credential.get_client_secret()
            else:
                credential.set_client_secret(credential.client_secret)
        panel.db.session.commit()
    except Exception:
        panel.db.session.rollback()
        if panel.master_key_source == "generated" and encrypted_values_present and panel.generated_key_path:
            panel.generated_key_path.unlink(missing_ok=True)
        raise


def migrate_credential_updated_at(panel):
    engine = panel.db.engine
    columns = {column["name"] for column in inspect(engine).get_columns(panel.Credential.__tablename__)}
    if "updated_at" in columns:
        return
    with engine.begin() as connection:
        if engine.dialect.name in {"sqlite", "mysql"}:
            connection.execute(text("ALTER TABLE credential ADD COLUMN updated_at DATETIME"))
        else:
            connection.execute(text("ALTER TABLE credential ADD COLUMN updated_at TIMESTAMP"))
        connection.execute(text(
            "UPDATE credential SET updated_at = CURRENT_TIMESTAMP WHERE updated_at IS NULL"
        ))


def migrate_credential_cost_api_status(panel):
    engine = panel.db.engine
    columns = {column["name"] for column in inspect(engine).get_columns(panel.Credential.__tablename__)}
    if "cost_api_status" in columns:
        return
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE credential ADD COLUMN cost_api_status VARCHAR(20)"))


def migrate_credential_auth_type(panel):
    engine = panel.db.engine
    columns = {column["name"] for column in inspect(engine).get_columns(panel.Credential.__tablename__)}
    if "auth_type" not in columns:
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE credential ADD COLUMN auth_type VARCHAR(32)"))
    with engine.begin() as connection:
        connection.execute(text(
            "UPDATE credential SET auth_type = 'service_principal' WHERE auth_type IS NULL OR auth_type = ''"
        ))


def migrate_subscription_plan_allowed_locations(panel):
    engine = panel.db.engine
    inspector = inspect(engine)
    if panel.SubscriptionPlan.__tablename__ not in inspector.get_table_names():
        return
    columns = {column["name"] for column in inspector.get_columns(panel.SubscriptionPlan.__tablename__)}
    with engine.begin() as connection:
        if "balance_confirmed" not in columns:
            connection.execute(text("ALTER TABLE subscription_plan ADD COLUMN balance_confirmed BOOLEAN NOT NULL DEFAULT FALSE"))
        if "free_until" not in columns:
            connection.execute(text("ALTER TABLE subscription_plan ADD COLUMN free_until VARCHAR(16) NOT NULL DEFAULT ''"))
        if "credit_effective_date" not in columns:
            connection.execute(text("ALTER TABLE subscription_plan ADD COLUMN credit_effective_date VARCHAR(16) NOT NULL DEFAULT ''"))
        if "grant_history_note" not in columns:
            connection.execute(text("ALTER TABLE subscription_plan ADD COLUMN grant_history_note VARCHAR(64) NOT NULL DEFAULT ''"))
        if "allowed_locations" not in columns:
            connection.execute(text("ALTER TABLE subscription_plan ADD COLUMN allowed_locations TEXT"))
        if "safety_reserve" not in columns:
            connection.execute(text("ALTER TABLE subscription_plan ADD COLUMN safety_reserve FLOAT"))
        if "currency" not in columns:
            connection.execute(text("ALTER TABLE subscription_plan ADD COLUMN currency VARCHAR(8) NOT NULL DEFAULT 'USD'"))
        connection.execute(text("UPDATE subscription_plan SET allowed_locations = '' WHERE allowed_locations IS NULL"))
        connection.execute(text("UPDATE subscription_plan SET safety_reserve = 5.0 WHERE safety_reserve IS NULL"))
        connection.execute(text("UPDATE subscription_plan SET currency = 'USD' WHERE currency IS NULL OR currency = ''"))
    for plan in panel.SubscriptionPlan.query.filter_by(currency="USD").all():
        if getattr(plan, "grant_history_note", ""):
            continue
        cache_row = panel.ApiCache.query.get(f"cost:{plan.credential_id}")
        if not cache_row or not cache_row.payload_json:
            continue
        try:
            cached_payload = json.loads(cache_row.payload_json)
        except Exception:
            continue
        bill_curr = str(cached_payload.get("currency") or "").strip().upper()
        if len(bill_curr) == 3 and bill_curr.isalpha() and bill_curr != "USD":
            panel.apply_plan_currency(plan, bill_curr)
    if panel.db.session.dirty:
        panel.db.session.commit()


def migrate_user_timezone(panel):
    engine = panel.db.engine
    columns = {column["name"] for column in inspect(engine).get_columns(panel.User.__tablename__)}
    if "timezone" not in columns:
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE user ADD COLUMN timezone VARCHAR(64)"))
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE user SET timezone = :timezone WHERE timezone IS NULL OR timezone = ''"),
            {"timezone": panel.DEFAULT_TIMEZONE},
        )


def migrate_user_default_vm_script(panel):
    engine = panel.db.engine
    columns = {column["name"] for column in inspect(engine).get_columns(panel.User.__tablename__)}
    if "default_vm_script" in columns:
        return
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE user ADD COLUMN default_vm_script TEXT"))


def migrate_user_vm_cache_days(panel):
    engine = panel.db.engine
    columns = {column["name"] for column in inspect(engine).get_columns(panel.User.__tablename__)}
    if "vm_cache_days" not in columns:
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE user ADD COLUMN vm_cache_days INTEGER"))
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE user SET vm_cache_days = :cache_days "
                "WHERE vm_cache_days IS NULL "
                "OR vm_cache_days < :minimum "
                "OR vm_cache_days > :maximum"
            ),
            {
                "cache_days": panel.DEFAULT_VM_CACHE_DAYS,
                "minimum": panel.MIN_VM_CACHE_DAYS,
                "maximum": panel.MAX_VM_CACHE_DAYS,
            },
        )


def mark_interrupted_operations(panel):
    now = datetime.utcnow()
    stale_operations = panel.OperationLog.query.filter(
        panel.OperationLog.status.in_(panel.ACTIVE_TASK_STATUSES)
    ).all()
    for operation_log in stale_operations:
        operation_log.status = "中断"
        operation_log.detail = "应用重启，任务执行结果未知，请检查 Azure 中的实际状态"
        operation_log.finished_at = now
    if stale_operations:
        panel.db.session.commit()


def run_all(panel):
    migrate_credential_updated_at(panel)
    migrate_credential_cost_api_status(panel)
    migrate_credential_auth_type(panel)
    migrate_subscription_plan_allowed_locations(panel)
    migrate_user_timezone(panel)
    migrate_user_default_vm_script(panel)
    migrate_user_vm_cache_days(panel)
    migrate_credential_secrets(panel)
