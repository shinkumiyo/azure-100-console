import base64
import binascii
import json
import os
import re
import secrets
import hashlib
import sys
import ipaddress
import admin_security
import executor_service
import key_rotation
import extra_routes
import migrations
import panel_backup
import panel_migration
import security_policy
from task_helpers import (
    capacity_miss_reason as _capacity_miss_reason,
    extract_ips_from_detail as _extract_ips_from_detail,
    redact_task_tree,
    safe_task_text,
    troubleshoot_hints as _troubleshoot_hints,
)
from pathlib import Path
from flask import g, has_app_context
import string
import time
PROCESS_STARTED = time.monotonic()
import uuid
from math import ceil, isfinite
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Lock, RLock
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import click
from azure.core.exceptions import ClientAuthenticationError, HttpResponseError, ServiceRequestError, ServiceResponseError
from requests.exceptions import ConnectionError as RequestsConnectionError, Timeout as RequestsTimeout
from flask import Flask, abort, flash, has_request_context, jsonify, redirect, render_template, request, session, url_for
from flask_login import LoginManager, UserMixin, current_user, login_required, login_user, logout_user
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import event, inspect, or_, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import defer
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.middleware.proxy_fix import ProxyFix

import azure_auth
import function
import cost_management
import fleet
import planner
import pacing
from credential_security import (
    CredentialCipher,
    derive_session_key,
    load_master_key,
)


VM_LOCATIONS = [
    ("eastasia", "香港"),
    ("southeastasia", "新加坡"),
    ("indonesiacentral", "印度尼西亚中部"),
    ("malaysiawest", "马来西亚西部"),
    ("japanwest", "日本大阪"),
    ("japaneast", "日本东京"),
    ("koreacentral", "韩国中部"),
    ("koreasouth", "韩国南部"),
    ("newzealandnorth", "新西兰北部"),
    ("northcentralus", "美国中北部"),
    ("westus", "美国西部"),
    ("westus2", "美国西部 2"),
    ("westus3", "美国西部 3"),
    ("centralus", "美国中部"),
    ("westcentralus", "美国中西部"),
    ("eastus", "美国东部"),
    ("eastus2", "美国东部 2"),
    ("southcentralus", "美国中南部"),
    ("mexicocentral", "墨西哥中部"),
    ("chilecentral", "智利中部"),
    ("australiaeast", "澳大利亚东部"),
    ("northeurope", "欧洲北部"),
    ("westeurope", "欧洲西部"),
    ("uksouth", "英国南部"),
    ("southafricanorth", "南非北部"),
    ("canadacentral", "加拿大中部"),
    ("austriaeast", "奥地利东部"),
    ("belgiumcentral", "比利时中部"),
    ("denmarkeast", "丹麦东部"),
    ("francecentral", "法国中部"),
    ("germanywestcentral", "德国中西部"),
    ("italynorth", "意大利北部"),
    ("norwayeast", "挪威东部"),
    ("polandcentral", "波兰中部"),
    ("spaincentral", "西班牙中部"),
    ("swedencentral", "瑞典中部"),
    ("switzerlandnorth", "瑞士北部"),
    ("switzerlandwest", "瑞士西部"),
    ("israelcentral", "以色列中部"),
    ("uaenorth", "阿联酋北部"),
    ("qatarcentral", "卡塔尔中部"),
    ("brazilsouth", "巴西南部"),
    ("australiacentral", "澳大利亚中部"),
    ("australiasoutheast", "澳大利亚东南部"),
    ("centralindia", "印度中部"),
    ("indiasouthcentral", "印度中南部"),
    ("southindia", "印度南部"),
    ("westindia", "印度西部"),
    ("ukwest", "英国西部"),
    ("canadaeast", "加拿大东部"),
]
VM_SIZES = [(sku, info["label"]) for sku, info in planner.SKU_CATALOG.items()]
DISK_SIZES = (64, 32, 128, 256)
DISK_TYPES = (
    ("Premium_LRS", "Premium SSD"),
    ("StandardSSD_LRS", "Standard SSD"),
    ("Standard_LRS", "Standard HDD"),
)
ACCOUNT_PAGE_SIZE = 10
PAGE_SIZE_OPTIONS = (10, 20, 50)
DEFAULT_VM_CACHE_DAYS = 1
MIN_VM_CACHE_DAYS = 1
MAX_VM_CACHE_DAYS = 30
SECONDS_PER_DAY = 24 * 60 * 60
MAX_REQUEST_BYTES = 256 * 1024
SESSION_LIFETIME_HOURS = 168
LOGIN_IP_FAILURE_LIMIT = 5
LOGIN_IP_WINDOW_SECONDS = 5 * 60
LOGIN_ACCOUNT_FAILURE_LIMIT = 10
LOGIN_ACCOUNT_WINDOW_SECONDS = 15 * 60
LOGIN_LOCK_SECONDS = 999 * 60
LOGIN_ACCOUNT_LOCK_SECONDS = 15 * 60
LOGIN_AUDIT_MAX_RECORDS = 2000
TASK_STATUSES = ("排队中", "执行中", "成功", "失败", "中断")
ACTIVE_TASK_STATUSES = ("排队中", "执行中")
RESOURCE_GROUP_PATTERN = re.compile(r"^[A-Za-z0-9_.()\-]{1,90}$")
VM_USERNAME_ALPHABET = string.ascii_lowercase + string.digits
VM_PASSWORD_ALPHABET = string.ascii_letters + string.digits + "!@#%_-"


database_uri = os.environ.get(
    "AZURE_MANAGER_DATABASE_URI", "sqlite:///" + str(Path(__file__).with_name("database.db")))
if not os.getenv("AZURE_MANAGER_MASTER_KEY", "").strip():
    _key_lock = key_rotation.keep_lock("rotate-master-key" in sys.argv)
    if Path(".master-key.pending").exists():
        from sqlalchemy.engine import make_url
        key_rotation.finish_pending(make_url(database_uri).database)
master_key, master_key_source, generated_key_path = load_master_key()
credential_cipher = CredentialCipher(master_key)


def environment_flag(name, default):
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


app = Flask(__name__)
app.request_class = panel_migration.PanelRequest
_STATIC_VERSION_CACHE = {}
_STATIC_VERSION_LOCK = Lock()


@app.url_defaults
def _version_static_assets(endpoint, values):
    if endpoint != "static" or "v" in values:
        return
    filename = values.get("filename")
    static_root = app.static_folder
    if not filename or not static_root or not isinstance(filename, str):
        return
    base_real = os.path.realpath(static_root)
    target_real = os.path.realpath(os.path.join(base_real, filename))
    if not (target_real == base_real or target_real.startswith(base_real + os.sep)):
        return
    try:
        st = os.stat(target_real)
    except OSError:
        return
    sig = (st.st_mtime_ns, st.st_size)
    with _STATIC_VERSION_LOCK:
        cached = _STATIC_VERSION_CACHE.get(filename)
        if cached and cached[0] == sig:
            values["v"] = cached[1]
            return
    try:
        digest = hashlib.sha256()
        with open(target_real, "rb") as fp:
            for chunk in iter(lambda: fp.read(65536), b""):
                digest.update(chunk)
        ver = digest.hexdigest()[:10]
    except OSError:
        return
    with _STATIC_VERSION_LOCK:
        _STATIC_VERSION_CACHE[filename] = (sig, ver)
    values["v"] = ver
if environment_flag("AZURE_MANAGER_TRUST_PROXY", False):
    direct_app = app.wsgi_app
    proxied_app = ProxyFix(direct_app, x_for=1, x_proto=1)

    def trusted_proxy(environ, start_response):
        if environ.get("REMOTE_ADDR") not in ("127.0.0.1", "::1"):
            return direct_app(environ, start_response)
        return proxied_app(environ, start_response)

    app.wsgi_app = trusted_proxy
app.config["SQLALCHEMY_DATABASE_URI"] = database_uri
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"hide_parameters": True}
app.config["SECRET_KEY"] = derive_session_key(master_key)
app.config["SESSION_COOKIE_SECURE"] = environment_flag(
    "AZURE_MANAGER_SECURE_COOKIE",
    True,
)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=SESSION_LIFETIME_HOURS)
app.config["MAX_CONTENT_LENGTH"] = MAX_REQUEST_BYTES
db = SQLAlchemy(app)
login_manager = LoginManager(app)
login_manager.login_view = "login"
login_manager.login_message = "请先登录后再访问此页面"
login_manager.needs_refresh_message = "请重新登录后再访问此页面"
task_executor = ThreadPoolExecutor(max_workers=max(1, int(os.environ.get("AZURE_MANAGER_WORKERS", "4"))))
cost_cache = {}
cost_rate_limit_cooldowns = {}
cost_query_locks = {}
cost_cache_lock = Lock()
vm_cache = {}
vm_query_locks = {}
vm_cache_lock = Lock()
inventory_cache = {}
inventory_query_locks = {}
inventory_cache_lock = Lock()
region_availability_cache = {}
region_availability_lock = Lock()
INVENTORY_CACHE_SECONDS = 6 * 3600
REGION_CHECK_CACHE_SECONDS = 6 * 3600
ARM_RATE_LIMIT_COOLDOWN_SECONDS = 60
arm_rate_limit_cooldowns = {}
arm_cooldown_lock = Lock()
login_attempts_lock = Lock()
COST_CACHE_SECONDS = 1800
COST_RATE_LIMIT_COOLDOWN_SECONDS = 60
COST_API_SUPPORTED = "supported"
COST_API_UNSUPPORTED = "unsupported"
DEFAULT_TIMEZONE = "Asia/Shanghai"
TIMEZONE_OPTIONS = (
    ("Asia/Shanghai", "上海（Asia/Shanghai）"),
    ("Asia/Hong_Kong", "香港（Asia/Hong_Kong）"),
    ("Asia/Tokyo", "东京（Asia/Tokyo）"),
    ("Asia/Seoul", "首尔（Asia/Seoul）"),
    ("Asia/Singapore", "新加坡（Asia/Singapore）"),
    ("Australia/Sydney", "悉尼（Australia/Sydney）"),
    ("Europe/London", "伦敦（Europe/London）"),
    ("Europe/Paris", "巴黎（Europe/Paris）"),
    ("America/New_York", "纽约（America/New_York）"),
    ("America/Los_Angeles", "洛杉矶（America/Los_Angeles）"),
    ("UTC", "协调世界时（UTC）"),
)


class ErrorReferenceException(RuntimeError):
    """携带已记录的公开错误编号，避免异常上抛时重复生成编号。"""


def friendly_error_message(error, context="操作失败"):
    """将常见 Azure 异常转换为可直接展示的中文提示。"""
    if isinstance(error, (ErrorReferenceException, pacing.CloudBusy)):
        return str(error)

    if isinstance(error, (RequestsConnectionError, RequestsTimeout, ServiceRequestError, ServiceResponseError)):
        app.logger.warning("%s: %s", context, type(error).__name__)
        return "无法连接微软登录或 Azure 服务，请检查面板服务器的网络后重试。"

    error_text = str(error)
    message = None
    if "AADSTS7000222" in error_text:
        message = "Azure 客户端密钥已过期，请编辑该管理账户并更新凭据"
    elif "without authenticating through MFA" in error_text or "MFAforAzure" in error_text:
        message = (
            "微软强制要求通过 MFA（双重验证）认证才能创建、修改或删除 Azure 资源。"
            "请先为该微软账号开启 Authenticator / 双重验证，并用「登录微软账号」（勾选强制 MFA 或用无痕窗口）重新覆盖导入，"
            "或改用服务主体（Service Principal）接入。"
        )
    elif "AADSTS7000215" in error_text:
        message = "Azure 客户端密钥无效，请确认填写的是密钥值而不是密钥 ID"
    elif "AADSTS700016" in error_text:
        message = "Azure 应用不存在或租户不匹配，请检查客户端 ID 和租户 ID"
    elif isinstance(error, ClientAuthenticationError):
        message = "Azure 身份验证失败，请检查客户端 ID、客户端密钥和租户 ID"
    elif isinstance(error, HttpResponseError):
        response = getattr(error, "response", None)
        status_code = getattr(error, "status_code", None) or getattr(response, "status_code", None)
        messages = {
            401: "Azure 身份验证失败，请更新该管理账户的凭据",
            403: "Azure 权限不足，请检查应用权限和订阅授权",
            404: "Azure 资源不存在或已被删除，请刷新后重试",
            409: "Azure 资源当前状态不允许此操作，请稍后重试",
            429: "Azure 请求过于频繁，请稍后重试",
        }
        message = messages.get(status_code, "Azure 操作失败，请查看应用日志了解详细原因")

    if message is not None:
        app.logger.warning("%s: %s", context, type(error).__name__)
        return message

    error_reference = uuid.uuid4().hex[:10].upper()
    app.logger.error(
        "%s，错误编号=%s",
        context,
        error_reference,
        exc_info=(type(error), error, error.__traceback__),
    )
    return "操作失败，请联系管理员并提供错误编号：{}".format(error_reference)


def csrf_token():
    token = session.get("_csrf_token")
    if token is None:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


app.jinja_env.globals["csrf_token"] = csrf_token
app.jinja_env.tests["ipv4"] = lambda address: bool(address) and ":" not in address
app.jinja_env.tests["ipv6"] = lambda address: bool(address) and ":" in address


def user_timezone_name(user=None):
    if user is None:
        if not has_request_context() or not current_user.is_authenticated:
            return DEFAULT_TIMEZONE
        user = current_user
    timezone_name = getattr(user, "timezone", None)
    try:
        ZoneInfo(timezone_name or DEFAULT_TIMEZONE)
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        return DEFAULT_TIMEZONE
    return timezone_name or DEFAULT_TIMEZONE


def format_local_datetime(value, timezone_name=None, date_format="%Y-%m-%d %H:%M:%S"):
    if value is None:
        return ""
    if not isinstance(value, datetime):
        return str(value)
    source = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    target_timezone = user_timezone_name() if timezone_name is None else timezone_name
    try:
        return source.astimezone(ZoneInfo(target_timezone)).strftime(date_format)
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        return source.astimezone(ZoneInfo(DEFAULT_TIMEZONE)).strftime(date_format)


app.jinja_env.filters["local_datetime"] = format_local_datetime


@app.before_request
def validate_csrf_token():
    if request.method != "POST":
        return None
    expected = session.get("_csrf_token", "")
    provided = request.headers.get("X-CSRFToken", "")
    if not provided and request.endpoint != "import_migration":
        provided = request.form.get("csrf_token", "")
    if expected and provided and provided.isascii() and secrets.compare_digest(expected, provided):
        return None
    if request.accept_mimetypes.best == "application/json" or request.is_json or request.headers.get("X-CSRFToken"):
        return jsonify(error="页面已过期，请刷新后重试"), 403
    flash("页面已过期，请刷新后重新提交")
    return redirect(url_for("index" if current_user.is_authenticated else "login"))


@app.errorhandler(ClientAuthenticationError)
@app.errorhandler(HttpResponseError)
def azure_request_failed(error):
    flash(friendly_error_message(error, context="Azure 请求失败"))
    return redirect(url_for("index"))


@app.errorhandler(400)
def bad_request(error):
    return render_template("500.html", message="请求参数不正确"), 400


@app.errorhandler(401)
def unauthorized(error):
    return redirect(url_for("login"))


@app.errorhandler(404)
def page_not_found(error):
    return render_template("404.html"), 404


@app.errorhandler(413)
def request_too_large(error):
    if request.endpoint == "import_migration":
        return jsonify(error="备份文件不能超过 64 MB"), 413
    return render_template(
        "500.html",
        message="请求内容过大，不能超过 256 KB",
    ), 413


@app.errorhandler(500)
def internal_server_error(error):
    original_error = getattr(error, "original_exception", None) or error
    message = friendly_error_message(original_error, context="未处理请求异常")
    if request.accept_mimetypes.best == "application/json" or request.is_json:
        return jsonify(error=message), 500
    return render_template("500.html", message=message), 500


class Credential(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    account = db.Column(db.String(120), nullable=False)
    auth_type = db.Column(db.String(32), nullable=False, default="service_principal")
    client_id = db.Column(db.String(60), nullable=False)
    client_secret = db.Column(db.Text, nullable=False)
    tenant_id = db.Column(db.String(60), nullable=False)
    subscription_id = db.Column(db.String(60), nullable=False)
    cost_api_status = db.Column(db.String(20), nullable=True)
    updated_at = db.Column(
        db.DateTime,
        nullable=False,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )

    def get_client_secret(self):
        return credential_cipher.decrypt(self.client_secret)

    def set_client_secret(self, plaintext):
        self.client_secret = credential_cipher.encrypt(plaintext)


class SubscriptionPlan(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    credential_id = db.Column(db.Integer, unique=True, nullable=False, index=True)
    plan_type = db.Column(db.String(32), nullable=False, default="student_100")
    currency = db.Column(db.String(8), nullable=False, default="USD")
    credit_balance = db.Column(db.Float, nullable=False, default=100.0)
    balance_confirmed = db.Column(db.Boolean, nullable=False, default=False)
    balance_updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    reset_date = db.Column(db.String(16), nullable=False, default="")
    credit_effective_date = db.Column(db.String(16), nullable=False, default="")
    grant_history_note = db.Column(db.String(64), nullable=False, default="")
    free_until = db.Column(db.String(16), nullable=False, default="")
    enable_free_tier = db.Column(db.Boolean, nullable=False, default=True)
    free_compute_hours = db.Column(db.Float, nullable=False, default=750.0)
    free_compute_skus = db.Column(
        db.Text,
        nullable=False,
        default="Standard_B1s,Standard_B2ats_v2,Standard_B2pts_v2",
    )
    free_disks_count = db.Column(db.Integer, nullable=False, default=2)
    free_disk_max_gb = db.Column(db.Integer, nullable=False, default=64)
    public_ip_hourly_rate = db.Column(db.Float, nullable=False, default=0.005)
    disk_64_monthly_rate = db.Column(db.Float, nullable=False, default=5.28)
    extra_monthly_budget = db.Column(db.Float, nullable=False, default=0.0)
    safety_reserve = db.Column(db.Float, nullable=False, default=5.0)
    sku_rate_overrides = db.Column(db.Text, nullable=False, default="{}")
    allowed_locations = db.Column(db.Text, nullable=False, default="")


class User(db.Model, UserMixin):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(20))
    password_hash = db.Column(db.String(128))
    timezone = db.Column(db.String(64), nullable=False, default=DEFAULT_TIMEZONE)
    vm_cache_days = db.Column(db.Integer, nullable=False, default=DEFAULT_VM_CACHE_DAYS)
    default_vm_script = db.Column(db.Text, nullable=True)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password, method="pbkdf2:sha256")

    def validate_password(self, password):
        return check_password_hash(self.password_hash, password)

    def get_default_vm_script(self):
        return credential_cipher.decrypt(self.default_vm_script) if self.default_vm_script else ""

    def set_default_vm_script(self, base64_script):
        self.default_vm_script = (
            credential_cipher.encrypt(base64_script) if base64_script else None
        )


class EntryState(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    digest = db.Column(db.String(64), nullable=False)


class TaskBinding(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    subscription = db.Column(db.String(60), nullable=False)
    checked_at = db.Column(db.DateTime)


class OperationLog(db.Model):
    __table_args__ = (db.Index("ix_operation_target", "credential_id", "status", "created_at"),)
    id = db.Column(db.Integer, primary_key=True)
    credential_id = db.Column(db.Integer, nullable=True)
    account = db.Column(db.String(120), nullable=False)
    action = db.Column(db.String(30), nullable=False)
    target = db.Column(db.String(180), nullable=False)
    status = db.Column(db.String(20), nullable=False)
    _detail = db.Column("detail", db.Text, nullable=True)

    @property
    def detail(self):
        if not self._detail:
            return self._detail
        return safe_task_text(credential_cipher.decrypt(self._detail))

    @detail.setter
    def detail(self, value):
        self._detail = credential_cipher.encrypt(safe_task_text(value)) if value else value

    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    finished_at = db.Column(db.DateTime, nullable=True)

    @property
    def duration_seconds(self):
        end_time = self.finished_at or datetime.utcnow()
        return max(0, int((end_time - self.created_at).total_seconds()))


class LoginLimit(db.Model):
    key = db.Column(db.String(100), primary_key=True)
    failures = db.Column(db.Text, nullable=False, default="[]")
    locked_until = db.Column(db.Float, nullable=False, default=0)
    expires = db.Column(db.Float, nullable=False, index=True)


class AdminSession(db.Model):
    digest = db.Column(db.String(64), primary_key=True)
    user_id = db.Column(db.Integer, nullable=False, index=True)
    expires_at = db.Column(db.DateTime, nullable=False)
    ip_address = db.Column(db.String(45), nullable=False, default="")
    user_agent = db.Column(db.String(255), nullable=False, default="")
    created_at = db.Column(db.DateTime, nullable=True, default=datetime.utcnow)
    last_seen_at = db.Column(db.DateTime, nullable=True, default=datetime.utcnow)
    revoked_at = db.Column(db.DateTime, nullable=True)


class LoginAudit(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(120), nullable=False)
    ip_address = db.Column(db.String(45), nullable=False)
    status = db.Column(db.String(20), nullable=False)
    detail = db.Column(db.String(120), nullable=False)
    user_agent = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)


class CachePreference(db.Model):
    kind = db.Column(db.String(24), primary_key=True)
    minutes = db.Column(db.Integer, nullable=False)


CACHE_FIELDS = {
    "cost": ("实际费用", 15, 1440, COST_CACHE_SECONDS),
    "inventory": ("公网 IP、磁盘与 AI 资源", 30, 1440, INVENTORY_CACHE_SECONDS),
    "region": ("可用区域与配额", 30, 1440, REGION_CHECK_CACHE_SECONDS),
}


def cache_ttl(kind):
    _, minimum, maximum, default = CACHE_FIELDS[kind]
    if not has_app_context():
        return default
    if not hasattr(g, "cache_preferences"):
        g.cache_preferences = {r.kind: r.minutes for r in CachePreference.query.all()}
    minutes = g.cache_preferences.get(kind, default // 60)
    return minutes * 60 if minimum <= minutes <= maximum else default


class ApiCache(db.Model):
    key = db.Column(db.String(160), primary_key=True)
    signature = db.Column(db.String(200), nullable=False, default="")
    payload_json = db.Column(db.Text, nullable=False)
    created_epoch = db.Column(db.Float, nullable=False)


@event.listens_for(Engine, "connect")
def _configure_sqlite_wal(dbapi_connection, connection_record):
    module_name = getattr(type(dbapi_connection), "__module__", "")
    if "sqlite3" in module_name:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA busy_timeout=5000")
        finally:
            cursor.close()


def _sqlite_file_path_from_uri(uri):
    if uri.startswith("sqlite:///") and ":memory:" not in uri:
        return uri[len("sqlite:///"):]
    return None


def migrate_credential_secrets():
    return migrations.migrate_credential_secrets(sys.modules[__name__])


def migrate_credential_updated_at():
    return migrations.migrate_credential_updated_at(sys.modules[__name__])


def migrate_credential_cost_api_status():
    return migrations.migrate_credential_cost_api_status(sys.modules[__name__])


def migrate_credential_auth_type():
    return migrations.migrate_credential_auth_type(sys.modules[__name__])


def migrate_user_timezone():
    return migrations.migrate_user_timezone(sys.modules[__name__])


def migrate_user_default_vm_script():
    return migrations.migrate_user_default_vm_script(sys.modules[__name__])


def migrate_user_vm_cache_days():
    return migrations.migrate_user_vm_cache_days(sys.modules[__name__])


def mark_interrupted_operations():
    return migrations.mark_interrupted_operations(sys.modules[__name__])


def _json_default(value):
    if isinstance(value, datetime):
        return {"__iso_dt__": value.isoformat()}
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _json_object_hook(obj):
    if isinstance(obj, dict) and "__iso_dt__" in obj and len(obj) == 1:
        try:
            return datetime.fromisoformat(obj["__iso_dt__"])
        except ValueError:
            return obj["__iso_dt__"]
    return obj


def _l2_cache_get(key, signature=None, ttl_seconds=None, allow_expired=False, metadata=None):
    sig_str = json.dumps(signature) if signature is not None else ""
    try:
        batch = getattr(g, "fleet_cache_rows", None)
        if batch is not None and key in batch:
            row = batch.pop(key)
        else:
            with db.engine.connect() as connection:
                row = connection.execute(
                    text("SELECT signature, payload_json, created_epoch FROM api_cache WHERE key = :key"),
                    {"key": key},
                ).fetchone()
        if row is None or (signature is not None and row[0] != sig_str):
            return None, False
        age = max(0.0, time.time() - float(row[2]))
        expired = ttl_seconds is not None and age >= ttl_seconds
        if expired and not allow_expired:
            return None, False
        data = json.loads(row[1], object_hook=_json_object_hook)
        if metadata is not None:
            metadata.update(created_at=time.monotonic() - age, epoch=float(row[2]), expired=expired)
        return data, True
    except Exception:
        return None, False


def _l2_cache_set(key, payload, signature=None, epoch_override=None):
    sig_str = json.dumps(signature) if signature is not None else ""
    try:
        serialized = json.dumps(payload, default=_json_default, ensure_ascii=False)
        ts = float(epoch_override) if epoch_override is not None else time.time()
        with db.engine.begin() as connection:
            if connection.dialect.name == "sqlite":
                connection.execute(text(
                    "INSERT INTO api_cache (key, signature, payload_json, created_epoch) "
                    "VALUES (:key, :sig, :payload, :ts) ON CONFLICT(key) DO UPDATE SET "
                    "signature = excluded.signature, payload_json = excluded.payload_json, "
                    "created_epoch = excluded.created_epoch"
                ), {"key": key, "sig": sig_str, "payload": serialized, "ts": ts})
                return
            updated = connection.execute(
                text(
                    "UPDATE api_cache SET signature = :sig, payload_json = :payload, created_epoch = :ts "
                    "WHERE key = :key"
                ),
                {"key": key, "sig": sig_str, "payload": serialized, "ts": ts},
            ).rowcount
            if not updated:
                connection.execute(
                    text(
                        "INSERT INTO api_cache (key, signature, payload_json, created_epoch) "
                        "VALUES (:key, :sig, :payload, :ts)"
                    ),
                    {"key": key, "sig": sig_str, "payload": serialized, "ts": ts},
                )
    except Exception as error:
        app.logger.warning("缓存写入失败 %s (%s)", key.split(":")[0], type(error).__name__)


def escape_like(value):
    return value.replace("!", "!!").replace("%", "!%").replace("_", "!_")


def _l2_cache_delete(*keys, prefix=None):
    try:
        with db.engine.begin() as connection:
            for k in keys:
                connection.execute(text("DELETE FROM api_cache WHERE key = :key"), {"key": k})
            if prefix:
                connection.execute(
                    text("DELETE FROM api_cache WHERE key LIKE :pat ESCAPE '!'"),
                    {"pat": escape_like(prefix) + "%"},
                )
    except Exception:
        pass


def _planner_l2_load(key, ttl_seconds):
    meta = {}
    data, ok = _l2_cache_get(key, ttl_seconds=ttl_seconds, metadata=meta)
    if ok and isinstance(data, dict):
        data["_captured_mono"] = meta["created_at"]
    return data if ok else None


def _planner_l2_save(key, payload):
    _l2_cache_set(key, payload)


def ensure_database_schema():
    with app.app_context():
        db.create_all()
        ensure_security_policy_schema()
        for index in OperationLog.__table__.indexes:
            index.create(db.engine, checkfirst=True)
        entry = os.environ.get("AZURE_MANAGER_ENTRY")
        if entry:
            digest = hashlib.sha256(entry.encode()).hexdigest()
            previous = db.session.get(EntryState, 1)
            if not previous or previous.digest != digest:
                AdminSession.query.delete()
                OperationGrant.query.delete()
                db.session.merge(EntryState(id=1, digest=digest))
                db.session.commit()
        security_columns = {c["name"] for c in inspect(db.engine).get_columns("security_profile")}
        if "setup_pending" not in security_columns:
            with db.engine.begin() as connection:
                connection.execute(text("ALTER TABLE security_profile ADD COLUMN setup_pending BOOLEAN NOT NULL DEFAULT FALSE"))
        if "must_rename" not in security_columns:
            with db.engine.begin() as connection:
                connection.execute(text("ALTER TABLE security_profile ADD COLUMN must_rename BOOLEAN NOT NULL DEFAULT FALSE"))
        migrations.run_all(sys.modules[__name__])
        if os.getenv("AZURE_MANAGER_REQUIRE_ENTRY") == "true":
            existing = User.query.first()
            if existing and SecurityProfile.query.get(existing.id) is None:
                db.session.add(SecurityProfile(user_id=existing.id, must_change=True))
                AdminSession.query.delete()
                db.session.commit()
        if not {"unlock-ip", "access-report", "security-policy", "rotate-master-key", "login-info", "bootstrap-admin", "executor_service.py"}.intersection(
                Path(arg).name for arg in sys.argv):
            mark_interrupted_operations()
        if "login-info" in sys.argv:
            return
        for cached in ApiCache.query.filter(or_(ApiCache.key.startswith("op_audit:", autoescape=True),
                                               ApiCache.key.startswith("deploy_receipts:", autoescape=True))).yield_per(100):
            try:
                value = json.loads(cached.payload_json)
                cleaned = redact_task_tree(value)
                if cached.key.startswith("deploy_receipts:"):
                    keep, _ = _prune_expired_deploy_receipts(cleaned)
                    cleaned = [_encrypt_receipt_record(r) for r in keep]
                if cleaned != value:
                    cached.payload_json = json.dumps(cleaned, ensure_ascii=False)
            except (TypeError, ValueError):
                app.logger.warning("无法读取一条旧任务缓存，已跳过")
        db.session.commit()
        # Encrypt legacy operation details in small batches, including generated VM logins.
        last_id = 0
        while True:
            rows = OperationLog.query.filter(OperationLog.id > last_id, OperationLog._detail.isnot(None),
                                             OperationLog._detail != "").order_by(OperationLog.id).limit(200).all()
            if not rows:
                break
            last_id = rows[-1].id
            for row in rows:
                if not credential_cipher.is_encrypted(row._detail):
                    row.detail = row._detail
            db.session.commit()
    sqlite_file = _sqlite_file_path_from_uri(app.config.get("SQLALCHEMY_DATABASE_URI", ""))
    if sqlite_file:
        pacing.configure_sqlite(sqlite_file)
    planner.configure_price_cache(_planner_l2_load, _planner_l2_save)




def session_digest():
    return hashlib.sha256(session.get("admin_token", "").encode()).hexdigest()


def issue_admin_session(user):
    entry_digest = session.get("entry_digest")
    session.clear()
    if entry_digest:
        session["entry_digest"] = entry_digest
    session["admin_token"] = secrets.token_urlsafe(32)
    now = datetime.utcnow()
    policy = get_security_policy()
    AdminSession.query.filter(AdminSession.expires_at <= now).delete(synchronize_session=False)
    db.session.add(AdminSession(
        digest=session_digest(),
        user_id=user.id,
        expires_at=now + timedelta(hours=policy.max_session_hours),
        ip_address=(login_client_ip() if has_request_context() else "")[:45],
        user_agent=(request.headers.get("User-Agent", "") if has_request_context() else "")[:255],
        created_at=now,
        last_seen_at=now,
        revoked_at=None,
    ))
    db.session.commit()
    login_user(user)
    session.permanent = True


@login_manager.user_loader
def load_user(user_id):
    if not session.get("admin_token") or not str(user_id).isdigit():
        return None
    grant = AdminSession.query.get(session_digest())
    now = datetime.utcnow()
    if not grant or grant.user_id != int(user_id) or grant.revoked_at is not None or grant.expires_at <= now:
        return None
    policy = get_security_policy()
    last_seen = grant.last_seen_at or grant.created_at or now
    if ((grant.created_at and grant.created_at + timedelta(hours=policy.max_session_hours) <= now)
            or last_seen + timedelta(minutes=policy.idle_timeout_minutes) <= now):
        grant.revoked_at = now
        db.session.commit()
        return None
    if not grant.last_seen_at or (now - grant.last_seen_at).total_seconds() >= security_policy.SESSION_TOUCH_INTERVAL_SECONDS:
        grant.last_seen_at = now
        db.session.commit()
    return User.query.get(grant.user_id)


def _persist_msal_cache(credential_id, new_cache_json, previous):
    try:
        encrypted = credential_cipher.encrypt(new_cache_json)
        with db.engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE credential SET client_secret = :secret, updated_at = :updated_at "
                    "WHERE id = :credential_id AND auth_type = 'device_token' AND client_secret = :previous"
                ),
                {
                    "secret": encrypted,
                    "previous": previous,
                    "updated_at": datetime.utcnow(),
                    "credential_id": credential_id,
                },
            )
        return encrypted
    except Exception:
        app.logger.exception("保存刷新后的 Azure 令牌缓存失败")
        return previous


executor_writer_file = None


def azure_credential(credential_record):
    if getattr(credential_record, "auth_type", "service_principal") == "device_token":
        previous = credential_record.client_secret
        cid = credential_record.id

        def persist(cache_json):
            nonlocal previous
            previous = _persist_msal_cache(cid, cache_json, previous)

        return azure_auth.MsalCacheCredential(
            credential_record.tenant_id,
            credential_record.client_id,
            credential_record.get_client_secret(),
            on_cache_update=persist,
        )
    return function.create_credential_object(
        credential_record.tenant_id,
        credential_record.client_id,
        credential_record.get_client_secret(),
    )


plan_creation_lock = Lock()


def get_or_create_plan(credential_id):
    plan = SubscriptionPlan.query.filter_by(credential_id=credential_id).first()
    if plan is not None:
        return plan
    with plan_creation_lock:
        plan = SubscriptionPlan.query.filter_by(credential_id=credential_id).first()
        if plan is None:
            plan = SubscriptionPlan(credential_id=credential_id)
            db.session.add(plan)
            db.session.commit()
        return plan


def apply_plan_currency(plan, new_currency, convert_amounts=False):
    """Switch SubscriptionPlan currency cleanly; optionally convert balances/budgets/rates by FX ratio."""
    old_curr = planner.normalize_currency(getattr(plan, "currency", "USD"))
    target_curr = planner.normalize_currency(new_currency)
    plan.currency = target_curr
    if old_curr == target_curr:
        return 1.0
    old_ip, old_disk = planner.default_currency_rates(old_curr)
    new_ip, new_disk = planner.default_currency_rates(target_curr)
    ratio = planner.fx_ratio(old_curr, target_curr)
    if convert_amounts:
        plan.credit_balance = round(float(plan.credit_balance or 0.0) * ratio, 2)
        plan.safety_reserve = round(float(getattr(plan, "safety_reserve", 5.0) or 0.0) * ratio, 2)
        plan.extra_monthly_budget = round(float(getattr(plan, "extra_monthly_budget", 0.0) or 0.0) * ratio, 2)
        if abs(float(plan.public_ip_hourly_rate or 0.0) - old_ip) < 1e-6:
            plan.public_ip_hourly_rate = new_ip
        else:
            plan.public_ip_hourly_rate = round(float(plan.public_ip_hourly_rate or 0.0) * ratio, 4)
        if abs(float(plan.disk_64_monthly_rate or 0.0) - old_disk) < 1e-2:
            plan.disk_64_monthly_rate = new_disk
        else:
            plan.disk_64_monthly_rate = round(float(plan.disk_64_monthly_rate or 0.0) * ratio, 2)
        return ratio
    if abs(float(plan.public_ip_hourly_rate or 0.0) - old_ip) < 1e-6:
        plan.public_ip_hourly_rate = new_ip
    if abs(float(plan.disk_64_monthly_rate or 0.0) - old_disk) < 1e-3:
        plan.disk_64_monthly_rate = new_disk
    return ratio


def plan_to_dict(plan):
    currency = planner.normalize_currency(getattr(plan, "currency", "USD"))
    return {
        "plan_type": plan.plan_type,
        "currency": currency,
        "currency_symbol": planner.currency_symbol(currency),
        "credit_balance": plan.credit_balance,
        "balance_confirmed": plan.balance_confirmed,
        "balance_updated_at": plan.balance_updated_at,
        "reset_date": plan.reset_date or "",
        "credit_effective_date": getattr(plan, "credit_effective_date", "") or "",
        "grant_history_note": getattr(plan, "grant_history_note", "") or "",
        "free_until": plan.free_until or "",
        "enable_free_tier": bool(plan.enable_free_tier),
        "free_compute_hours": plan.free_compute_hours,
        "free_compute_skus": plan.free_compute_skus,
        "free_disks_count": plan.free_disks_count,
        "free_disk_max_gb": plan.free_disk_max_gb,
        "public_ip_hourly_rate": plan.public_ip_hourly_rate,
        "disk_64_monthly_rate": plan.disk_64_monthly_rate,
        "extra_monthly_budget": plan.extra_monthly_budget,
        "safety_reserve": float(plan.safety_reserve) if getattr(plan, "safety_reserve", None) is not None else 5.0,
        "sku_rate_overrides": planner.parse_overrides(plan.sku_rate_overrides),
        "allowed_locations": [loc.strip() for loc in (plan.allowed_locations or "").split(",") if loc.strip()],
    }


def sync_allowed_locations_for_record(record, plan=None, force=False):
    key = ("policy", record.id, vm_cache_signature(record))
    l2_key = f"policy_locs:{record.id}"
    sig = vm_cache_signature(record)
    if not force:
        persisted, ok = _l2_cache_get(l2_key, sig, cache_ttl("region"))
        if ok and isinstance(persisted, list):
            return persisted
    with refresh_lock:
        now = time.monotonic()
        if not force and refresh_times.get(key, 0) > now:
            return plan_to_dict(plan or get_or_create_plan(record.id)).get("allowed_locations") or []
        refresh_times[key] = now + 300
    plan = plan or get_or_create_plan(record.id)
    credential = azure_credential(record)
    try:
        locs = azure_auth.discover_allowed_locations(record.subscription_id, credential)
    finally:
        if hasattr(credential, "close"):
            credential.close()
    joined = ",".join(locs or [])
    if plan.allowed_locations != joined:
        plan.allowed_locations = joined
        db.session.commit()
    _l2_cache_set(l2_key, list(locs or []), sig)
    return locs


def clear_cost_cache(credential_id):
    with cost_cache_lock:
        cost_cache.pop(credential_id, None)
        cost_rate_limit_cooldowns.pop(credential_id, None)
    _l2_cache_delete(f"cost:{credential_id}", f"cd_cost:{credential_id}")


def clear_vm_cache(credential_id):
    with vm_cache_lock:
        vm_cache.pop(credential_id, None)
    _l2_cache_delete(f"vms:{credential_id}", f"vms_v2:{credential_id}")


def clear_inventory_cache(credential_id):
    with inventory_cache_lock:
        inventory_cache.pop(credential_id, None)
    with region_availability_lock:
        for key in [k for k in region_availability_cache if k[0] == credential_id]:
            region_availability_cache.pop(key, None)
    _l2_cache_delete(f"inv:{credential_id}", prefix=f"region:{credential_id}:")


refresh_lock = Lock()
refresh_times = {}


@app.after_request
def private_responses(response):
    if request.endpoint != "static":
        response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'none'; "
        "form-action 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; media-src 'self' blob:; connect-src 'self'"
    )
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["X-Frame-Options"] = "DENY"
    return response


@app.before_request
def pace_manual_requests():
    if request.endpoint == "static":
        return None
    if not current_user.is_authenticated:
        return None
    if (request.method == "POST" or request.headers.get("X-Expected-Subscription")) and "credential_id" in (request.view_args or {}):
        expected = request.form.get("expected_subscription") or request.headers.get("X-Expected-Subscription")
        if expected:
            record = Credential.query.get_or_404(request.view_args["credential_id"])
            if expected.lower() != record.subscription_id.lower():
                message = "订阅绑定已改变，请刷新页面后重试。"
                if request.is_json or request.headers.get("X-CSRFToken") or request.method == "GET":
                    return jsonify(error=message), 409
                return render_template("500.html", message=message), 409
    is_refresh = request.args.get("refresh") == "1"
    if not is_refresh and request.endpoint not in ("azure_login_start", "sync_education_credit", "scan_allowed_regions"):
        return None
    account_id = (request.view_args or {}).get("credential_id")
    if request.endpoint == "planner_data":
        raw_id = request.args.get("credential_id", "").strip()
        if raw_id:
            if not re.fullmatch(r"[0-9]{1,18}", raw_id):
                return jsonify(error="无效订阅"), 400
            account_id = Credential.query.get_or_404(int(raw_id)).id
    key = (request.endpoint, account_id)
    now = time.monotonic()
    with refresh_lock:
        remaining = refresh_times.get(key, 0) - now
        if remaining > 0:
            return jsonify(error=f"请等待 {ceil(remaining)} 秒后再同步", retry_after=ceil(remaining)), 429
        refresh_times[key] = now + (30 if request.endpoint == "azure_login_start" else 60)


def _arm_cooldown_remaining(credential_id):
    now = time.monotonic()
    with arm_cooldown_lock:
        until = arm_rate_limit_cooldowns.get(credential_id, 0)
        if until <= now:
            arm_rate_limit_cooldowns.pop(credential_id, None)
            until = 0
        if until > now:
            return max(1, ceil(until - now))
    persisted, ok = _l2_cache_get(f"cd_arm:{credential_id}")
    if ok and isinstance(persisted, dict):
        rem = float(persisted.get("until", 0)) - time.time()
        if rem > 0:
            with arm_cooldown_lock:
                arm_rate_limit_cooldowns[credential_id] = time.monotonic() + rem
            return max(1, ceil(rem))
    return 0


def _record_arm_rate_limit_if_429(credential_id, error):
    status_code = getattr(error, "status_code", None)
    resp = getattr(error, "response", None)
    if status_code is None and resp is not None:
        status_code = getattr(resp, "status_code", None)
    if status_code != 429:
        return 0
    retry_after = ARM_RATE_LIMIT_COOLDOWN_SECONDS
    if resp is not None and hasattr(resp, "headers"):
        try:
            retry_after = max(ARM_RATE_LIMIT_COOLDOWN_SECONDS, ceil(float(resp.headers.get("Retry-After", 0))))
        except (TypeError, ValueError):
            pass
    with arm_cooldown_lock:
        arm_rate_limit_cooldowns[credential_id] = time.monotonic() + retry_after
    _l2_cache_set(f"cd_arm:{credential_id}", {"until": time.time() + retry_after})
    return retry_after


def cached_inventory_only(credential_record):
    now = time.monotonic()
    signature = vm_cache_signature(credential_record)
    with inventory_cache_lock:
        if credential_record.id in inventory_cache:
            cached = inventory_cache[credential_record.id]
            ttl = 60 if cached["data"].get("errors") else cache_ttl("inventory")
            if cached["signature"] == signature and now - cached["created_at"] < ttl:
                return cached["data"]
            return None
    meta = {}
    persisted, ok = _l2_cache_get(f"inv:{credential_record.id}", signature, cache_ttl("inventory"), metadata=meta)
    if ok and persisted is not None and not persisted.get("errors"):
        with inventory_cache_lock:
            inventory_cache[credential_record.id] = {
                "signature": signature,
                "created_at": meta["created_at"],
                "data": persisted,
            }
        return persisted
    return None


def get_cached_inventory(credential_record, force_refresh=False):
    with inventory_cache_lock:
        prior = inventory_cache.get(credential_record.id)
    signature = vm_cache_signature(credential_record)
    if not force_refresh:
        cached = cached_inventory_only(credential_record)
        if cached is not None:
            return cached

    cooldown = _arm_cooldown_remaining(credential_record.id)
    if cooldown:
        with inventory_cache_lock:
            cached = inventory_cache.get(credential_record.id)
            if cached and cached["signature"] == signature:
                return cached["data"]
        stale, ok = _l2_cache_get(f"inv:{credential_record.id}", signature, allow_expired=True)
        if ok and stale is not None:
            return stale
        raise ErrorReferenceException(f"Azure 接口触发限流保护，请 {cooldown} 秒后再刷新")

    with inventory_cache_lock:
        lock = inventory_query_locks.setdefault(credential_record.id, Lock())
    with lock:
        with inventory_cache_lock:
            joined = inventory_cache.get(credential_record.id) is not prior
        if not force_refresh or joined:
            cached = cached_inventory_only(credential_record)
            if cached is not None:
                return cached
        credential = azure_credential(credential_record)
        try:
            data = fleet.inventory(credential_record.subscription_id, credential)
        except Exception as error:
            cooldown = _record_arm_rate_limit_if_429(credential_record.id, error)
            if cooldown:
                with inventory_cache_lock:
                    cached = inventory_cache.get(credential_record.id)
                    if cached and cached["signature"] == signature:
                        return cached["data"]
                raise ErrorReferenceException(f"Azure 接口请求过于频繁，请 {cooldown} 秒后再试") from error
            raise
        finally:
            if hasattr(credential, "close"):
                credential.close()
        with inventory_cache_lock:
            inventory_cache[credential_record.id] = {
                "signature": signature,
                "created_at": time.monotonic(),
                "data": data,
            }
        if not data.get("errors"):
            _l2_cache_set(f"inv:{credential_record.id}", data, signature)
        return data


region_locks = {}


def get_cached_region_availability(credential_record, location, force_refresh=False):
    with region_availability_lock:
        prior = region_availability_cache.get((credential_record.id, location))
        lock = region_locks.setdefault((credential_record.id, location), Lock())
    with lock:
        with region_availability_lock:
            joined = region_availability_cache.get((credential_record.id, location)) is not prior
        return _read_region(credential_record, location, force_refresh and not joined)


def _read_region(credential_record, location, force_refresh):
    now = time.monotonic()
    cache_key = (credential_record.id, location)
    l2_key = f"region:{credential_record.id}:{location}"
    signature = vm_cache_signature(credential_record)
    if not force_refresh:
        with region_availability_lock:
            if cache_key in region_availability_cache:
                cached = region_availability_cache[cache_key]
                if cached.get("signature") == signature and now - cached["created_at"] < cache_ttl("region"):
                    return cached["data"]
                cached_l2 = None
            else:
                cached_l2 = True
        if cached_l2:
            meta = {}
            persisted, ok = _l2_cache_get(l2_key, signature, cache_ttl("region"), metadata=meta)
            if ok and persisted is not None:
                with region_availability_lock:
                    region_availability_cache[cache_key] = {"created_at": meta["created_at"], "data": persisted, "signature": signature}
                return persisted

    cooldown = _arm_cooldown_remaining(credential_record.id)
    if cooldown:
        with region_availability_lock:
            cached = region_availability_cache.get(cache_key)
            if cached and cached.get("signature") == signature:
                return cached["data"]
        stale, ok = _l2_cache_get(l2_key, signature, allow_expired=True)
        if ok and stale is not None:
            return stale
        raise ErrorReferenceException(f"Azure 接口触发限流保护，请 {cooldown} 秒后再刷新")

    credential = azure_credential(credential_record)
    try:
        data = function.get_region_availability(credential_record.subscription_id, credential, location)
    except Exception as error:
        cooldown = _record_arm_rate_limit_if_429(credential_record.id, error)
        if cooldown:
            raise ErrorReferenceException(f"Azure 接口请求过于频繁，请 {cooldown} 秒后再试") from error
        raise
    finally:
        if hasattr(credential, "close"):
            credential.close()
    with region_availability_lock:
        region_availability_cache[cache_key] = {
            "signature": signature,
            "created_at": time.monotonic(),
            "data": data,
        }
    _l2_cache_set(l2_key, data, signature)
    return data


def vm_query_lock(credential_id):
    with vm_cache_lock:
        return vm_query_locks.setdefault(credential_id, Lock())


def vm_cache_signature(credential_record):
    return (
        credential_record.client_id,
        credential_record.tenant_id,
        credential_record.subscription_id,
    )


def _is_incomplete_vm_cache(vms):
    if not isinstance(vms, list):
        return True
    for vm in vms:
        if isinstance(vm, dict):
            err = vm.get("details_error")
            size = vm.get("size")
            location = vm.get("location")
        else:
            err = getattr(vm, "details_error", None)
            size = getattr(vm, "size", None)
            location = getattr(vm, "location", None)
        if not err and (size in (None, "", "-") or location in (None, "", "-")):
            return True
    return False


def cached_vm_list(credential_record, now, cache_seconds):
    signature = vm_cache_signature(credential_record)
    with vm_cache_lock:
        if credential_record.id in vm_cache:
            cached = vm_cache[credential_record.id]
            if not cached or cached.get("signature") != signature or _is_incomplete_vm_cache(cached.get("vms")):
                vm_cache.pop(credential_record.id, None)
                return None
            if now - cached["created_at"] >= cache_seconds:
                vm_cache.pop(credential_record.id, None)
                return None
            return cached["vms"]
    meta = {}
    persisted, ok = _l2_cache_get(f"vms_v2:{credential_record.id}", signature, cache_seconds, metadata=meta)
    if ok and persisted is not None and not _is_incomplete_vm_cache(persisted):
        with vm_cache_lock:
            vm_cache[credential_record.id] = {
                "signature": signature,
                "created_at": meta["created_at"],
                "vms": persisted,
            }
        return persisted
    return None


def get_cached_vm_list(credential_record, cache_days, force_refresh=False):
    with vm_cache_lock:
        prior = vm_cache.get(credential_record.id)
    cache_seconds = cache_days * SECONDS_PER_DAY
    if not force_refresh:
        cached = cached_vm_list(credential_record, time.monotonic(), cache_seconds)
        if cached is not None:
            return cached

    with vm_query_lock(credential_record.id):
        with vm_cache_lock:
            joined = vm_cache.get(credential_record.id) is not prior
        if not force_refresh or joined:
            cached = cached_vm_list(credential_record, time.monotonic(), cache_seconds)
            if cached is not None:
                return cached

        cooldown = _arm_cooldown_remaining(credential_record.id)
        if cooldown:
            raise ErrorReferenceException(f"Azure 接口触发限流保护，请 {cooldown} 秒后再刷新")
        credential = azure_credential(credential_record)
        try:
            vms = function.list_vms(credential_record.subscription_id, credential)
        except Exception as error:
            cooldown = _record_arm_rate_limit_if_429(credential_record.id, error)
            if cooldown:
                raise ErrorReferenceException(f"Azure 接口请求过于频繁，请 {cooldown} 秒后再试") from error
            raise
        finally:
            if hasattr(credential, "close"):
                credential.close()
        signature = vm_cache_signature(credential_record)
        with vm_cache_lock:
            vm_cache[credential_record.id] = {
                "signature": signature,
                "created_at": time.monotonic(),
                "vms": vms,
            }
        _l2_cache_set(f"vms_v2:{credential_record.id}", vms, signature)
        return vms


def cost_query_lock(credential_id):
    with cost_cache_lock:
        return cost_query_locks.setdefault(credential_id, Lock())


def cost_cache_signature(credential_record):
    return (
        credential_record.client_id,
        credential_record.tenant_id,
        credential_record.subscription_id,
    )


def cached_cost_overview(credential_record, now, allow_expired=False):
    signature = cost_cache_signature(credential_record)
    with cost_cache_lock:
        if credential_record.id in cost_cache:
            cached = cost_cache[credential_record.id]
            if not cached or cached.get("signature") != signature:
                return None
            if not allow_expired and now - cached["created_at"] >= cache_ttl("cost"):
                return None
            return cached["overview"]
    meta = {}
    persisted, ok = _l2_cache_get(f"cost:{credential_record.id}", signature, cache_ttl("cost"), allow_expired=allow_expired, metadata=meta)
    if ok and persisted is not None:
        with cost_cache_lock:
            cost_cache[credential_record.id] = {
                "signature": signature,
                "created_at": meta["created_at"],
                "overview": persisted,
            }
        return persisted
    return None


def _set_cost_cooldown(credential_id, cooldown):
    with cost_cache_lock:
        cost_rate_limit_cooldowns[credential_id] = time.monotonic() + cooldown
    _l2_cache_set(f"cd_cost:{credential_id}", {"until": time.time() + cooldown})


def rate_limit_remaining(credential_id, now):
    with cost_cache_lock:
        if credential_id in cost_rate_limit_cooldowns:
            cooldown_until = cost_rate_limit_cooldowns[credential_id]
            if cooldown_until <= now:
                cost_rate_limit_cooldowns.pop(credential_id, None)
                return 0
            return max(1, ceil(cooldown_until - now))
    persisted, ok = _l2_cache_get(f"cd_cost:{credential_id}")
    if ok and isinstance(persisted, dict):
        rem = float(persisted.get("until", 0)) - time.time()
        if rem > 0:
            with cost_cache_lock:
                cost_rate_limit_cooldowns[credential_id] = time.monotonic() + rem
            return max(1, ceil(rem))
    return 0


def stale_cost_overview(overview, retry_after):
    stale = dict(overview)
    stale["warnings"] = list(overview.get("warnings", [])) + [
        "Azure 费用接口正在限流，当前显示缓存数据，可在 {} 秒后刷新".format(retry_after)
    ]
    stale["is_stale"] = True
    return stale


def get_cached_cost_overview(credential_record, force_refresh=False):
    network_errors = (RequestsConnectionError, RequestsTimeout, ServiceRequestError, ServiceResponseError)
    try:
        return _load_cost_overview(credential_record, force_refresh)
    except (*network_errors, cost_management.CostManagementError) as error:
        if not isinstance(error, network_errors) and not isinstance(error.__cause__, network_errors):
            raise
        message = "面板无法连接微软登录或费用服务，请检查服务器的出站网络。"
        cached = cached_cost_overview(credential_record, time.monotonic(), allow_expired=True)
        if cached is None:
            raise cost_management.CostManagementError(message) from error
        return dict(cached, is_stale=True, warnings=[
            *(cached.get("warnings") or []), message + " 当前显示上次成功读取的账单，未更新。"
        ])


def _load_cost_overview(credential_record, force_refresh=False):
    now = time.monotonic()
    cached = cached_cost_overview(credential_record, now)
    if cached is not None and not force_refresh:
        return cached

    retry_after = rate_limit_remaining(credential_record.id, now)
    if retry_after:
        stale = cached_cost_overview(credential_record, now, allow_expired=True)
        if stale is not None:
            return stale_cost_overview(stale, retry_after)
        raise cost_management.CostManagementError(
            "Azure 费用接口正在限流，请在 {} 秒后重试".format(retry_after),
            status_code=429,
            error_code="429",
            retry_after=retry_after,
        )

    with cost_query_lock(credential_record.id):
        now = time.monotonic()
        cached = cached_cost_overview(credential_record, now)
        if cached is not None and not force_refresh:
            return cached
        retry_after = rate_limit_remaining(credential_record.id, now)
        if retry_after:
            stale = cached_cost_overview(credential_record, now, allow_expired=True)
            if stale is not None:
                return stale_cost_overview(stale, retry_after)
            raise cost_management.CostManagementError(
                "Azure 费用接口正在限流，请在 {} 秒后重试".format(retry_after),
                status_code=429,
                error_code="429",
                retry_after=retry_after,
            )

        credential = azure_credential(credential_record)
        is_device_token = getattr(credential_record, "auth_type", "service_principal") == "device_token"
        if is_device_token and credential_record.cost_api_status == "consumption":
            try:
                overview = cost_management.get_consumption_usage_overview(
                    credential_record.subscription_id,
                    credential,
                )
                overview["_source"] = "consumption"
            except pacing.CloudBusy as busy_err:
                stale = cached_cost_overview(credential_record, time.monotonic(), allow_expired=True)
                if stale is not None:
                    return stale_cost_overview(stale, COST_RATE_LIMIT_COOLDOWN_SECONDS)
                raise cost_management.CostManagementError(
                    str(busy_err), status_code=429, retry_after=COST_RATE_LIMIT_COOLDOWN_SECONDS
                ) from busy_err
            except cost_management.CostManagementError as error:
                if error.status_code != 429:
                    raise
                cooldown = max(error.retry_after or COST_RATE_LIMIT_COOLDOWN_SECONDS, COST_RATE_LIMIT_COOLDOWN_SECONDS)
                _set_cost_cooldown(credential_record.id, cooldown)
                stale = cached_cost_overview(credential_record, time.monotonic(), allow_expired=True)
                if stale is not None:
                    return stale_cost_overview(stale, cooldown)
                raise
        else:
            try:
                overview = cost_management.get_cost_overview(
                    credential_record.subscription_id,
                    credential,
                )
            except pacing.CloudBusy as busy_err:
                stale = cached_cost_overview(credential_record, time.monotonic(), allow_expired=True)
                if stale is not None:
                    return stale_cost_overview(stale, COST_RATE_LIMIT_COOLDOWN_SECONDS)
                raise cost_management.CostManagementError(
                    str(busy_err), status_code=429, retry_after=COST_RATE_LIMIT_COOLDOWN_SECONDS
                ) from busy_err
            except cost_management.CostManagementError as error:
                if (
                    is_device_token
                    and (isinstance(error, cost_management.CostManagementUnsupportedError) or error.status_code in (400, 403, 404))
                ):
                    try:
                        overview = cost_management.get_consumption_usage_overview(
                            credential_record.subscription_id,
                            credential,
                        )
                        overview["_source"] = "consumption"
                    except cost_management.CostManagementError as fallback_err:
                        if fallback_err.status_code != 429:
                            raise error
                        cooldown = max(
                            fallback_err.retry_after or COST_RATE_LIMIT_COOLDOWN_SECONDS,
                            COST_RATE_LIMIT_COOLDOWN_SECONDS,
                        )
                        _set_cost_cooldown(credential_record.id, cooldown)
                        stale = cached_cost_overview(credential_record, time.monotonic(), allow_expired=True)
                        if stale is not None:
                            return stale_cost_overview(stale, cooldown)
                        raise fallback_err
                    except pacing.CloudBusy as busy_err:
                        stale = cached_cost_overview(credential_record, time.monotonic(), allow_expired=True)
                        if stale is not None:
                            return stale_cost_overview(stale, COST_RATE_LIMIT_COOLDOWN_SECONDS)
                        raise cost_management.CostManagementError(
                            str(busy_err), status_code=429, retry_after=COST_RATE_LIMIT_COOLDOWN_SECONDS
                        ) from busy_err
                    except Exception:
                        raise error
                else:
                    if error.status_code != 429:
                        raise
                    cooldown = max(
                        error.retry_after or COST_RATE_LIMIT_COOLDOWN_SECONDS,
                        COST_RATE_LIMIT_COOLDOWN_SECONDS,
                    )
                    _set_cost_cooldown(credential_record.id, cooldown)
                    stale = cached_cost_overview(
                        credential_record,
                        time.monotonic(),
                        allow_expired=True,
                    )
                    if stale is not None:
                        return stale_cost_overview(stale, cooldown)
                    raise cost_management.CostManagementError(
                        "Azure 费用接口正在限流，请在 {} 秒后重试".format(cooldown),
                        status_code=429,
                        error_code=error.error_code,
                        retry_after=cooldown,
                    ) from error

        with cost_cache_lock:
            cost_rate_limit_cooldowns.pop(credential_record.id, None)
            cost_cache[credential_record.id] = {
                "signature": cost_cache_signature(credential_record),
                "created_at": time.monotonic(),
                "overview": overview,
            }
        _l2_cache_delete(f"cd_cost:{credential_record.id}")
        _l2_cache_set(f"cost:{credential_record.id}", overview, cost_cache_signature(credential_record))
        return overview


def validate_uuid(value, label, errors):
    try:
        return str(uuid.UUID(value))
    except (AttributeError, TypeError, ValueError):
        errors.append("{}格式不正确".format(label))
        return value


def credential_form_data(form, require_secret=True):
    values = {
        "account": form.get("account", "").strip(),
        "client_id": form.get("client_id", "").strip(),
        "client_secret": form.get("client_secret", "").strip(),
        "tenant_id": form.get("tenant_id", "").strip(),
        "subscription_id": form.get("subscription_id", "").strip(),
    }
    errors = []
    if not values["account"]:
        errors.append("账号名称不能为空")
    elif len(values["account"]) > 120:
        errors.append("账号名称不能超过 120 个字符")
    values["client_id"] = validate_uuid(values["client_id"], "客户端 ID", errors)
    values["tenant_id"] = validate_uuid(values["tenant_id"], "租户 ID", errors)
    values["subscription_id"] = validate_uuid(values["subscription_id"], "订阅 ID", errors)
    if require_secret and not values["client_secret"]:
        errors.append("客户端密钥不能为空")
    if len(values["client_secret"]) > 512:
        errors.append("客户端密钥长度不正确")
    return values, errors


def create_operation_log(credential_record, action, target):
    operation_log = OperationLog(
        credential_id=credential_record.id,
        account=credential_record.account,
        action=action,
        target=target,
        status="排队中",
        detail="任务等待执行",
    )
    db.session.add(operation_log)
    db.session.flush()
    db.session.add(TaskBinding(id=operation_log.id, subscription=credential_record.subscription_id.lower()))
    db.session.commit()
    return operation_log.id


def update_operation_log(log_id, status, detail, finished=False):
    operation_log = OperationLog.query.get(log_id)
    if operation_log is None:
        return
    operation_log.status = status
    operation_log.detail = detail[:2000]
    operation_log.finished_at = datetime.utcnow() if finished else None
    label = operation_log.action if operation_log.action in ("更换 IP", "创建 VM", "停止 VM", "启动 VM", "删除资源组") else "云端任务"
    db.session.commit()
    if finished:
        notify("tasks", f"#{log_id} {label} · " + ("成功" if status == "成功" else "未成功，请查看任务记录"))


def _save_op_audit(log_id, payload):
    if not log_id:
        return
    try:
        _l2_cache_set(f"op_audit:{log_id}", redact_task_tree(payload))
    except Exception:
        pass


def _load_op_audit(log_id):
    if not log_id:
        return None
    data, ok = _l2_cache_get(f"op_audit:{log_id}", None, 30 * SECONDS_PER_DAY, allow_expired=True)
    return data if ok and isinstance(data, dict) else None


def _load_cleanup_impact(credential_id):
    data, ok = _l2_cache_get(f"cleanup_impact:{credential_id}", None, 7 * SECONDS_PER_DAY)
    return data if ok and isinstance(data, dict) else None


deploy_receipt_lock = RLock()
SKU_STOCK_MISS_SECONDS = 2 * 3600
DEPLOY_RECEIPT_RETENTION_DAYS = 7
DEPLOY_RECEIPT_RETENTION_SECONDS = DEPLOY_RECEIPT_RETENTION_DAYS * SECONDS_PER_DAY


def _record_sku_stock_miss(location, size, spot=False, reason="AllocationFailed"):
    loc = str(location or "").strip().lower()
    sku = str(size or "").strip()
    if not loc or not sku:
        return
    with deploy_receipt_lock:
        data, ok = _l2_cache_get(f"sku_stock_miss:{loc}", None, SKU_STOCK_MISS_SECONDS)
        bucket = dict(data) if ok and isinstance(data, dict) else {}
        key = f"{sku}|{'spot' if spot else 'ondemand'}"
        bucket[key] = {
            "sku": sku,
            "spot": bool(spot),
            "reason": reason or "AllocationFailed",
            "at": format_local_datetime(datetime.now(timezone.utc)),
        }
        _l2_cache_set(f"sku_stock_miss:{loc}", bucket)


def _clear_sku_stock_miss(location, size, spot=False):
    loc = str(location or "").strip().lower()
    sku = str(size or "").strip()
    if not loc or not sku:
        return
    with deploy_receipt_lock:
        data, ok = _l2_cache_get(f"sku_stock_miss:{loc}", None, SKU_STOCK_MISS_SECONDS)
        if not ok or not isinstance(data, dict):
            return
        key = f"{sku}|{'spot' if spot else 'ondemand'}"
        if key in data:
            bucket = dict(data)
            bucket.pop(key, None)
            _l2_cache_set(f"sku_stock_miss:{loc}", bucket)


def _load_region_stock_misses(location):
    loc = str(location or "").strip().lower()
    if not loc:
        return {}
    with deploy_receipt_lock:
        data, ok = _l2_cache_get(f"sku_stock_miss:{loc}", None, SKU_STOCK_MISS_SECONDS)
    return dict(data) if ok and isinstance(data, dict) else {}


def _encrypt_receipt_record(receipt):
    stored = dict(receipt)
    raw_pw = stored.pop("password", None)
    if raw_pw:
        stored["password_enc"] = credential_cipher.encrypt(str(raw_pw))
    return stored


def _decrypt_receipt_record(stored):
    item = dict(stored)
    enc_pw = item.pop("password_enc", None)
    if enc_pw and not item.get("password"):
        try:
            item["password"] = credential_cipher.decrypt(enc_pw)
        except Exception:
            item["password"] = ""
    return item


def _prune_expired_deploy_receipts(items, now_ts=None):
    now_val = time.time() if now_ts is None else float(now_ts)
    kept = []
    changed = False
    for entry in (items or []):
        if not isinstance(entry, dict):
            changed = True
            continue
        created_epoch = entry.get("created_epoch")
        try:
            age = now_val - float(created_epoch)
        except (TypeError, ValueError):
            age = -1
        if not 0 <= age < DEPLOY_RECEIPT_RETENTION_SECONDS:
            changed = True
            continue
        kept.append(entry)
    return kept, changed


def _save_deploy_receipt(credential_id, receipt):
    if not credential_id or not isinstance(receipt, dict) or not isinstance(receipt.get("log_id"), int):
        return
    now_ts = time.time()
    payload = dict(receipt)
    payload.setdefault("created_epoch", now_ts)
    payload.setdefault("retention_days", DEPLOY_RECEIPT_RETENTION_DAYS)
    with deploy_receipt_lock:
        existing, ok = _l2_cache_get(f"deploy_receipts:{credential_id}", None, DEPLOY_RECEIPT_RETENTION_SECONDS)
        items = list(existing) if ok and isinstance(existing, list) else []
        items, _ = _prune_expired_deploy_receipts(items, now_ts=now_ts)
        log_id = payload.get("log_id")
        items = [r for r in items if not (log_id is not None and r.get("log_id") == log_id)]
        items.insert(0, _encrypt_receipt_record(payload))
        _l2_cache_set(f"deploy_receipts:{credential_id}", items[:15])


def _update_deploy_receipt(credential_id, log_id, patch):
    if not credential_id or not log_id or not isinstance(patch, dict):
        return
    with deploy_receipt_lock:
        existing, ok = _l2_cache_get(f"deploy_receipts:{credential_id}", None, DEPLOY_RECEIPT_RETENTION_SECONDS)
        if not ok or not isinstance(existing, list):
            return
        pruned, changed = _prune_expired_deploy_receipts(existing)
        updated = []
        for item in pruned:
            if item.get("log_id") == log_id:
                merged = dict(item)
                merged.update({k: v for k, v in patch.items() if k != "password"})
                updated.append(merged)
                changed = True
            else:
                updated.append(item)
        if changed:
            if updated:
                _l2_cache_set(f"deploy_receipts:{credential_id}", updated)
            else:
                _l2_cache_delete(f"deploy_receipts:{credential_id}")


def invalidate_binding(credential_id):
    # SQLite can reuse the primary key of a deleted credential.
    OperationLog.query.filter_by(credential_id=credential_id).update({"credential_id": None})
    ApiCache.query.filter(ApiCache.key.in_([f"deploy_receipts:{credential_id}",
                                           f"cleanup_impact:{credential_id}"])).delete(synchronize_session=False)


@app.post("/account/<int:credential_id>/receipt/<int:operation_id>/password")
@login_required
def receipt_password(credential_id, operation_id):
    record = Credential.query.get_or_404(credential_id)
    if request.form.get("expected_subscription") != record.subscription_id:
        abort(409)
    OperationLog.query.filter_by(id=operation_id, credential_id=credential_id, action="创建 VM").first_or_404()
    if not reauthenticate(
        request.form.get("password", ""), request.form.get("otp", "").strip(),
        action="view_receipt", credential_record=record, resource=f"receipt:{operation_id}",
        params={"subscription_id": record.subscription_id},
        grant_token=request.form.get("grant_token", "").strip(),
    ):
        return jsonify(error="身份验证失败，请核对当前验证方式"), 403
    items, ok = _l2_cache_get(f"deploy_receipts:{credential_id}", None, DEPLOY_RECEIPT_RETENTION_SECONDS)
    for item in _prune_expired_deploy_receipts(items if ok else [])[0]:
        if item.get("log_id") == operation_id and item.get("subscription_id") == record.subscription_id:
            password = _decrypt_receipt_record(item).get("password")
            if password:
                record_login_audit(current_user.username, login_client_ip(), "成功", f"查看凭条 #{operation_id}")
                return jsonify(password=password)
    return jsonify(error="凭条已过期或不存在"), 404


def _load_deploy_receipts(credential_id, limit=8):
    if not credential_id:
        return []
    now_ts = time.time()
    with deploy_receipt_lock:
        existing, ok = _l2_cache_get(f"deploy_receipts:{credential_id}", None, DEPLOY_RECEIPT_RETENTION_SECONDS)
        if not ok or not isinstance(existing, list):
            return []
        pruned, changed = _prune_expired_deploy_receipts(existing, now_ts=now_ts)
        if changed:
            if pruned:
                _l2_cache_set(f"deploy_receipts:{credential_id}", pruned)
            else:
                _l2_cache_delete(f"deploy_receipts:{credential_id}")
    raw_items = [{k: v for k, v in item.items() if k not in ("password", "password_enc")}
                 for item in pruned[:limit]]
    log_ids = [item.get("log_id") for item in raw_items if isinstance(item.get("log_id"), int)]
    logs_by_id = {}
    if log_ids:
        for row in OperationLog.query.filter(OperationLog.id.in_(log_ids), OperationLog.credential_id == credential_id).all():
            logs_by_id[row.id] = row
    hydrated = []
    for item in raw_items:
        lid = item.get("log_id")
        op_row = logs_by_id.get(lid)
        audit = _load_op_audit(lid) if lid else None
        created_epoch = item.get("created_epoch")
        if created_epoch is None and op_row is not None and op_row.created_at is not None:
            dt_src = op_row.created_at if op_row.created_at.tzinfo else op_row.created_at.replace(tzinfo=timezone.utc)
            created_epoch = dt_src.timestamp()
        created_epoch = float(created_epoch) if created_epoch is not None else now_ts
        remaining_sec = int(created_epoch + DEPLOY_RECEIPT_RETENTION_SECONDS - now_ts)
        if remaining_sec <= 0:
            continue
        expires_epoch = created_epoch + DEPLOY_RECEIPT_RETENTION_SECONDS
        item["created_epoch"] = created_epoch
        item["retention_days"] = DEPLOY_RECEIPT_RETENTION_DAYS
        item["expires_at"] = format_local_datetime(
            datetime.fromtimestamp(expires_epoch, timezone.utc),
            date_format="%m-%d %H:%M",
        )
        item["remaining_days"] = max(1, (remaining_sec + SECONDS_PER_DAY - 1) // SECONDS_PER_DAY)
        if op_row is not None:
            item["status"] = op_row.status
            item["finished"] = op_row.status not in ACTIVE_TASK_STATUSES
            detail_v4, detail_v6 = _extract_ips_from_detail(op_row.detail)
            if detail_v4:
                item["ipv4"] = detail_v4
            if detail_v6:
                item["ipv6"] = detail_v6
            if op_row.status == "失败" and op_row.detail:
                item["error"] = op_row.detail
                item["auto_cleaned"] = "已自动清理本次新建的资源组" in (op_row.detail or "")
            if op_row.finished_at:
                item["finished_at"] = format_local_datetime(op_row.finished_at)
        if isinstance(audit, dict):
            if audit.get("ipv4") and not item.get("ipv4"):
                item["ipv4"] = audit["ipv4"]
            if audit.get("ipv6") and not item.get("ipv6"):
                item["ipv6"] = audit["ipv6"]
            if audit.get("live_stage"):
                item["live_stage"] = audit["live_stage"]
            if audit.get("live_note"):
                item["live_note"] = audit["live_note"]
            if isinstance(audit.get("steps"), list):
                item["steps"] = audit["steps"]
        if "status_url" not in item:
            item["status_url"] = (url_for("vm_create_status", credential_id=credential_id, operation_id=lid) if has_request_context() else f"/account/{credential_id}/vm/create/{lid}/status") if lid else ""
        if "receipt_url" not in item:
            item["receipt_url"] = (url_for("create_vm", credential_id=credential_id, receipt=lid) if has_request_context() else f"/account/{credential_id}/vm/create?receipt={lid}") if lid else ""
        if "logs_url" not in item:
            item["logs_url"] = url_for("operation_logs", credential_id=credential_id) if has_request_context() else f"/logs?credential_id={credential_id}"
        if "vms_url" not in item:
            item["vms_url"] = url_for("vm_list", credential_id=credential_id) if has_request_context() else f"/account/{credential_id}/vms"
        item["billing_bound"] = item.get("status") == "成功"
        hydrated.append(item)
    return hydrated


def _prune_cached_after_cleanup(credential_record, action, target, before_analysis, summary_text):
    """Update cached VM/Inventory snapshots right after verified Azure cleanup and compute bill savings."""
    cid = credential_record.id
    sig = vm_cache_signature(credential_record)
    now_mono = time.monotonic()
    with vm_cache_lock:
        vm_cache.pop(cid, None)
    with inventory_cache_lock:
        inventory_cache.pop(cid, None)
    with region_availability_lock:
        for key in [k for k in region_availability_cache if k[0] == cid]:
            region_availability_cache.pop(key, None)
    _l2_cache_delete(prefix=f"region:{cid}:")

    vms, _ = _l2_cache_get(f"vms_v2:{cid}", sig, user_vm_cache_days() * SECONDS_PER_DAY, allow_expired=True)
    inv, _ = _l2_cache_get(f"inv:{cid}", sig, cache_ttl("inventory"), allow_expired=True)
    rg_target = target.split("/", 1)[0].strip() if target else ""
    item_target = target.split("/", 1)[1].strip() if ("/" in str(target or "")) else ""

    if action == "删除资源组" and rg_target:
        if isinstance(vms, list):
            vms = [v for v in vms if str(v.get("resource_group") or "").lower() != rg_target.lower()]
            _l2_cache_set(f"vms_v2:{cid}", vms, sig)
        if isinstance(inv, dict):
            inv = {
                **inv,
                "disks": [d for d in (inv.get("disks") or []) if str(d.get("resource_group") or "").lower() != rg_target.lower()],
                "ips": [ip for ip in (inv.get("ips") or []) if str(ip.get("resource_group") or "").lower() != rg_target.lower()],
                "resource_groups": [g for g in (inv.get("resource_groups") or []) if str(g.get("name") or "").lower() != rg_target.lower()],
            }
            _l2_cache_set(f"inv:{cid}", inv, sig)
    elif action == "删除闲置公网 IP" and rg_target and item_target:
        if isinstance(inv, dict):
            inv = {
                **inv,
                "ips": [
                    ip for ip in (inv.get("ips") or [])
                    if not (str(ip.get("resource_group") or "").lower() == rg_target.lower()
                            and str(ip.get("name") or "").lower() == item_target.lower())
                ],
            }
            _l2_cache_set(f"inv:{cid}", inv, sig)
    elif action == "删除未挂载磁盘" and rg_target and item_target:
        if isinstance(inv, dict):
            inv = {
                **inv,
                "disks": [
                    d for d in (inv.get("disks") or [])
                    if not (str(d.get("resource_group") or "").lower() == rg_target.lower()
                            and str(d.get("name") or "").lower() == item_target.lower())
                ],
            }
            _l2_cache_set(f"inv:{cid}", inv, sig)
    elif action == "卸载公网 IPv4" and rg_target and item_target:
        if isinstance(vms, list):
            vms = [
                {**v, "public_ips": [addr for addr in (v.get("public_ips") or []) if ":" in str(addr)]}
                if (str(v.get("resource_group") or "").lower() == rg_target.lower() and str(v.get("name") or "").lower() == item_target.lower())
                else v
                for v in vms
            ]
            _l2_cache_set(f"vms_v2:{cid}", vms, sig)
        if isinstance(inv, dict):
            # Force next read or remove attached v4 matching rg if identifiable later
            _l2_cache_delete(f"inv:{cid}")
    else:
        clear_vm_cache(cid)
        clear_inventory_cache(cid)
        return None

    _, after_analysis = cached_planner_summary(credential_record)
    before_m = round(float((before_analysis or {}).get("monthly_burn") or 0.0), 2)
    after_m = round(float((after_analysis or {}).get("monthly_burn") or 0.0), 2)
    saved_m = round(max(0.0, before_m - after_m), 2)
    curr = (after_analysis or {}).get("currency") or "USD"
    sym = (after_analysis or {}).get("currency_symbol") or "$"
    impact = {
        "action": action,
        "target": target,
        "summary": str(summary_text or f"已完成 {action}：{target}"),
        "before_monthly": before_m,
        "after_monthly": after_m,
        "saved_monthly": saved_m,
        "currency": curr,
        "currency_symbol": sym,
        "verified_at": format_local_datetime(datetime.now(timezone.utc)),
        "verified_epoch": time.time(),
    }
    _l2_cache_set(f"cleanup_impact:{cid}", impact)
    return impact


def task_error_detail(error):
    """返回仅供登录管理员查看的任务原始错误内容，并附带常见策略阻断的可操作中文说明。"""
    raw = str(error) or error.__class__.__name__
    if "without authenticating through MFA" in raw or "MFAforAzure" in raw:
        return (
            "【微软强制 MFA 拦截（RequestDisallowedByAzure）】\n"
            "原因：当前订阅的微软登录令牌未包含 MFA 二次验证凭证（仅支持查看余额/费用，不能新建或修改资源）。\n"
            "解决办法（任选其一）：\n"
            "1. 给该微软账号开启双重验证（如 Microsoft Authenticator / 手机或通行密钥，注意单步邮箱验证码不算 MFA），"
            "然后在首页点「登录微软账号」→ 勾选「要求本次登录通过 MFA 二次验证」→ 用无痕窗口完成登录并覆盖原订阅。\n"
            "2. 或在 Azure Portal / Cloud Shell 为该订阅创建服务主体（Contributor 角色）并编辑切换为「服务主体」接入（完全不受人类 MFA 限制）。\n\n"
            f"原始报错：{raw}"
        )
    return raw


def run_operation(log_id, credential_id, operation, args, kwargs=None, expected_identity=None):
    with app.app_context():
        started_utc = datetime.now(timezone.utc)
        log_row = OperationLog.query.get(log_id)
        action = log_row.action if log_row else "云端任务"
        target = log_row.target if log_row else ""
        steps = [
            {"stage": "凭据与订阅校验", "status": "ok", "at": format_local_datetime(started_utc), "note": "订阅绑定一致，准备连接 Azure"},
            {"stage": f"执行 {action}", "status": "running", "at": format_local_datetime(started_utc), "note": f"目标：{target or '-'}"},
        ]
        audit_meta = {"action": action, "target": target, "steps": steps}
        _save_op_audit(log_id, audit_meta)
        is_vm_create = operation is create_vm_operation

        def on_deploy_progress(stage_key, label, extra):
            now_str = format_local_datetime(datetime.now(timezone.utc))
            steps.append({"stage": label, "status": "ok", "at": now_str, "note": stage_key})
            audit_meta["live_stage"] = stage_key
            audit_meta["live_note"] = label
            if isinstance(extra, dict):
                if extra.get("ipv4"):
                    audit_meta["ipv4"] = extra["ipv4"]
                if extra.get("ipv6"):
                    audit_meta["ipv6"] = extra["ipv6"]
            _save_op_audit(log_id, audit_meta)
            _update_deploy_receipt(credential_id, log_id, {
                "status": "执行中",
                "live_stage": stage_key,
                "live_note": label,
                "ipv4": audit_meta.get("ipv4", ""),
                "ipv6": audit_meta.get("ipv6", ""),
                "steps": list(steps),
            })

        before_analysis = None
        cleanup_actions = {"删除资源组", "删除闲置公网 IP", "删除未挂载磁盘", "卸载公网 IPv4"}
        try:
            update_operation_log(log_id, "执行中", "任务正在执行")
            policy_row = get_security_policy()
            if policy_row.mode == "readonly":
                raise RuntimeError("当前处于只读模式，已取消待执行的写入任务")
            credential_record = Credential.query.get(credential_id)
            if credential_record is None:
                raise RuntimeError("关联的 Azure 管理账户已被删除")
            if expected_identity and expected_identity != (vm_cache_signature(credential_record), credential_record.auth_type):
                raise RuntimeError("账户绑定已变更，任务取消，请核对目标订阅")
            if action in cleanup_actions:
                try:
                    _, before_analysis = cached_planner_summary(credential_record)
                except Exception:
                    before_analysis = None
            if executor_writer_file:
                credential = executor_service.writer_credentials(executor_writer_file, credential_record,
                                                                  function.create_credential_object)
            else:
                credential = azure_credential(credential_record)
            prev_cb = getattr(function._deploy_progress_local, "cb", None)
            if is_vm_create:
                function._deploy_progress_local.cb = on_deploy_progress
            try:
                success_detail = operation(credential_record.subscription_id, credential, *args, **(kwargs or {}))
            finally:
                if is_vm_create:
                    function._deploy_progress_local.cb = prev_cb
                if hasattr(credential, "close"):
                    credential.close()
        except Exception as error:
            clear_vm_cache(credential_id)
            clear_inventory_cache(credential_id)
            if isinstance(error, ClientAuthenticationError) or "AADSTS7000222" in str(error):
                notify("tasks", f"订阅 #{credential_id} 验证失败，请检查 Azure 授权是否过期。")
            app.logger.error("任务日志 %s 执行失败 (%s)", log_id, type(error).__name__)
            err_text = task_error_detail(error)
            if is_vm_create and len(args) >= 4 and args[3]:
                err_text = err_text.replace(str(args[3]), "[已隐藏]")
            if is_vm_create and expected_identity and "credential_record" in locals() and credential_record and (
                    vm_cache_signature(credential_record), credential_record.auth_type) == expected_identity:
                report = reconcile.inspect_group(sys.modules[__name__], credential_record, target)
                err_text = err_text[:1300] + " · " + report
            steps[1].update(status="fail", at=format_local_datetime(datetime.now(timezone.utc)), note=err_text[:240])
            if is_vm_create and len(args) >= 5:
                miss_reason = _capacity_miss_reason(err_text)
                if miss_reason:
                    vm_loc = args[1]
                    vm_size = args[4]
                    vm_spot = bool((kwargs or {}).get("use_spot"))
                    _record_sku_stock_miss(vm_loc, vm_size, spot=vm_spot, reason=miss_reason)
            audit_meta.update({
                "status": "失败",
                "steps": steps,
                "live_stage": "failed",
                "live_note": err_text[:180],
                "hint": _troubleshoot_hints(error),
                "raw_error": err_text,
            })
            _save_op_audit(log_id, audit_meta)
            if is_vm_create:
                _update_deploy_receipt(credential_id, log_id, {
                    "status": "失败",
                    "finished": True,
                    "live_stage": "failed",
                    "live_note": err_text[:180],
                    "error": err_text,
                    "auto_cleaned": "已自动清理本次新建的资源组" in err_text,
                    "steps": list(steps),
                    "finished_at": format_local_datetime(datetime.now(timezone.utc)),
                    "billing_bound": False,
                })
            update_operation_log(
                log_id,
                "失败",
                err_text,
                finished=True,
            )
        else:
            steps[1].update(
                status="ok",
                at=format_local_datetime(datetime.now(timezone.utc)),
                note=str(success_detail or "操作已完成")[:240],
            )
            billing_impact = None
            if action in cleanup_actions:
                billing_impact = _prune_cached_after_cleanup(credential_record, action, target, before_analysis, success_detail)
                if billing_impact:
                    sym = billing_impact["currency_symbol"]
                    steps.append({
                        "stage": "二次核验与账单联动",
                        "status": "ok",
                        "at": format_local_datetime(datetime.now(timezone.utc)),
                        "note": (
                            f"已确认从 Azure 移除并同步本地库存；预计订阅月费 "
                            f"{sym}{billing_impact['before_monthly']:.2f} → {sym}{billing_impact['after_monthly']:.2f}"
                            + (f"（每月省 {sym}{billing_impact['saved_monthly']:.2f}）" if billing_impact["saved_monthly"] > 0 else "")
                        ),
                    })
            else:
                clear_vm_cache(credential_id)
                clear_inventory_cache(credential_id)
                steps.append({
                    "stage": "刷新本地实例缓存标记",
                    "status": "ok",
                    "at": format_local_datetime(datetime.now(timezone.utc)),
                    "note": "已清除旧实例快照，下次读取或刷新即同步最新状态",
                })
            detail_v4, detail_v6 = _extract_ips_from_detail(success_detail)
            if is_vm_create and len(args) >= 5:
                _clear_sku_stock_miss(args[1], args[4], spot=bool((kwargs or {}).get("use_spot")))
            if detail_v4:
                audit_meta["ipv4"] = detail_v4
            if detail_v6:
                audit_meta["ipv6"] = detail_v6
            audit_meta.update({
                "status": "成功",
                "steps": steps,
                "live_stage": "done",
                "live_note": "已完成 Azure 建机与凭据入账关联",
                "billing_impact": billing_impact,
            })
            _save_op_audit(log_id, audit_meta)
            if is_vm_create:
                _update_deploy_receipt(credential_id, log_id, {
                    "status": "成功",
                    "finished": True,
                    "live_stage": "done",
                    "live_note": "已上线并完成订阅账单绑定",
                    "ipv4": audit_meta.get("ipv4", ""),
                    "ipv6": audit_meta.get("ipv6", ""),
                    "steps": list(steps),
                    "finished_at": format_local_datetime(datetime.now(timezone.utc)),
                    "billing_bound": True,
                })
            update_operation_log(log_id, "成功", success_detail or "操作已完成", finished=True)
        finally:
            db.session.remove()


operation_lock = RLock()


@app.errorhandler(pacing.CloudBusy)
def operation_busy(error):
    if request.is_json or request.method == "GET":
        return jsonify(error=str(error)), 429
    flash(str(error))
    return redirect(url_for("operation_logs"))


def queue_operation(credential_record, action, target, operation, args, kwargs=None, on_queued=None):
    with operation_lock:
        identity = (vm_cache_signature(credential_record), credential_record.auth_type)
        current = Credential.query.filter_by(id=credential_record.id).populate_existing().first()
        if current is None or identity != (vm_cache_signature(current), current.auth_type):
            raise pacing.CloudBusy("账户已更改，请刷新后重新选择。")
        subscription_ids = db.session.query(Credential.id).filter(
            db.func.lower(Credential.subscription_id) == credential_record.subscription_id.lower())
        # Recheck inside the queue lock after any interactive authorization.
        if action == "创建 VM":
            permitted, reason = check_create_quotas(current.id, 1)
            if not permitted:
                raise pacing.CloudBusy(reason)
        group = target.split("/", 1)[0].lower()
        group_actions = ("创建 VM", "删除资源组")
        active = OperationLog.query.filter(OperationLog.credential_id.in_(subscription_ids),
                                           OperationLog.status.in_(ACTIVE_TASK_STATUSES))
        if action not in group_actions:
            active = active.filter(OperationLog.action.in_(group_actions))
        if active.filter(db.or_(db.func.lower(OperationLog.target) == group,
                                db.func.lower(OperationLog.target).startswith(group + "/", autoescape=True))).first():
            raise pacing.CloudBusy(f"{group} 中有冲突的资源组任务，请等待完成。")
        previous = OperationLog.query.filter(
            OperationLog.credential_id.in_(subscription_ids),
            db.func.lower(OperationLog.target) == target.lower(),
        )
        if previous.filter(OperationLog.status.in_(ACTIVE_TASK_STATUSES)).first():
            raise pacing.CloudBusy(f"{target} 已有待完成任务，请查看任务日志。")
        if action == "创建 VM":
            interrupted = previous.filter_by(action=action).order_by(OperationLog.id.desc()).first()
            if interrupted and interrupted.status == "中断":
                state = db.session.get(TaskBinding, interrupted.id)
                if state and not state.checked_at:
                    raise pacing.CloudBusy("上次开机中断，正在核对资源。请勿重复提交。")
        cooldown = 300 if action == "更换 IP" else 30
        cutoff = datetime.utcnow() - timedelta(seconds=cooldown)
        if previous.filter(OperationLog.action == action, OperationLog.created_at > cutoff).first():
            raise pacing.CloudBusy(f"{target} 已提交过相同操作，间隔至少 {cooldown} 秒。")
        log_id = create_operation_log(credential_record, action, target)
    if on_queued is not None:
        on_queued(log_id)
    try:
        task_executor.submit(run_operation, log_id, credential_record.id, operation, args, kwargs, identity)
    except Exception as error:
        public_message = friendly_error_message(
            error,
            context="任务日志 {} 入队失败".format(log_id),
        )
        update_operation_log(
            log_id,
            "失败",
            task_error_detail(error),
            finished=True,
        )
        raise ErrorReferenceException(public_message) from error
    return log_id


def create_vm_operation(subscription_id, credential, name, location, username, password, size, os_name, custom, disk,
                        with_public_ip=True, disk_type=None, use_spot=False, with_ipv6=False, nsg_ports=None):
    function.create_resource_group(subscription_id, credential, name, location)
    function._emit_deploy_progress("rg_ready", f"已创建资源组 {name}（{location}）")
    kwargs = {}
    if not with_public_ip:
        kwargs["with_public_ip"] = False
    if disk_type:
        kwargs["disk_type"] = disk_type
    if use_spot:
        kwargs["use_spot"] = True
    if with_ipv6:
        kwargs["with_ipv6"] = True
    if nsg_ports:
        kwargs["nsg_ports"] = nsg_ports
    try:
        vm_info = function.create_or_update_vm(
            subscription_id,
            credential,
            name,
            location,
            username,
            password,
            size,
            os_name,
            custom,
            disk,
            **kwargs,
        )
    except function.PreVmCreationError as pre_err:
        # We created this brand-new group right above and failed before Azure provisioned any VM.
        function._emit_deploy_progress("cleanup_unallocated", f"Azure 未创建实例（{str(pre_err)[:60]}），正在自动回收新建资源组 {name} 与公网 IP…")
        try:
            function.delete_vm(subscription_id, credential, name)
        except Exception as del_err:
            raise RuntimeError(
                f"建机未落地即被 Azure 拒绝，且自动清理资源组 {name} 失败（可在页面一键删除）：{pre_err}（清理异常：{del_err}）"
            ) from pre_err
        function._emit_deploy_progress("cleanup_done", f"已自动清理本次新建的资源组 {name} 与未用公网 IP，避免多余扣费")
        raise RuntimeError(f"建机未落地即被 Azure 拒绝，已自动清理本次新建的资源组 {name}（已释放 IP 避免扣费）：{pre_err}") from pre_err
    suffix = ""
    if isinstance(vm_info, dict):
        if vm_info.get("ipv4"):
            suffix += "（公网 IPv4：" + vm_info["ipv4"] + "）"
        if vm_info.get("ipv6"):
            suffix += "（公网 IPv6：" + vm_info["ipv6"] + "）"
        if vm_info.get("zone"):
            suffix += f"（可用区 Zone {vm_info['zone']}）"
    if use_spot:
        suffix += "（Spot 竞价实例）"
    if with_ipv6:
        suffix += "（公网 IPv6" + (" + 无公网 IPv4）" if not with_public_ip else " + 公网 IPv4）")
    elif not with_public_ip:
        suffix += "（无公网 IP）"
    if nsg_ports:
        suffix += "（安全组：" + nsg_ports + "）"
    return "VM 已创建，登录信息请查看凭条" + suffix


def generate_vm_credentials():
    username = "vmuser" + "".join(secrets.choice(VM_USERNAME_ALPHABET) for _ in range(8))
    password = "Aa1!" + "".join(secrets.choice(VM_PASSWORD_ALPHABET) for _ in range(24))
    return username, password


def build_vm_names(base_name, count):
    if count == 1:
        return [base_name]
    return ["{}-{}".format(base_name, index) for index in range(1, count + 1)]


def is_windows_image(os_name):
    return function.IMAGES.get(os_name, {}).get("os_family") == "windows"


def validate_vm_name(name, os_name):
    max_length = 15 if is_windows_image(os_name) else 64
    return (
        len(name) <= max_length
        and re.fullmatch(r"[A-Za-z][A-Za-z0-9-]*", name) is not None
        and not name.endswith("-")
    )


def vm_form_data(form, allowed_locations=None):
    if "with_public_ip_present" in form and "with_public_ip" not in form:
        with_public_ip = False
    else:
        with_public_ip = form.get("with_public_ip", "1") not in {"0", "false", "no", "off", ""}
    values = {
        "tag": form.get("tag", "").strip(),
        "location": form.get("location", "").strip(),
        "size": form.get("size", "").strip(),
        "sku_arch": form.get("sku_arch", "").strip().lower(),
        "count": form.get("count", "1"),
        "os": form.get("os", ""),
        "custom": form.get("custom", "").strip(),
        "disk": form.get("disk", ""),
        "disk_type": form.get("disk_type", "Premium_LRS").strip() or "Premium_LRS",
        "with_public_ip": with_public_ip,
        "with_ipv6": form.get("with_ipv6", "0") in {"1", "true", "yes", "on"},
        "use_spot": form.get("use_spot", "0") in {"1", "true", "yes", "on"},
        "nsg_mode": (form.get("nsg_mode", "common") or "common").strip().lower(),
        "nsg_ports": form.get("nsg_ports", "").strip(),
    }
    errors = []
    try:
        count = int(values["count"])
    except (TypeError, ValueError):
        count = 0
    if count not in range(1, 6):
        errors.append("创建数量必须在 1 到 5 之间")
    names = build_vm_names(values["tag"], count) if 1 <= count <= 5 else []
    if not names or any(not validate_vm_name(name, values["os"]) for name in names):
        errors.append("VM 名称必须以字母开头，只能包含字母、数字和连字符，并符合系统长度限制")
    allowed_set = {loc.lower() for loc in (allowed_locations or [])}
    valid_known = values["location"] in dict(VM_LOCATIONS) or values["location"].lower() in allowed_set
    if not valid_known:
        errors.append("位置选项无效")
    elif allowed_set and values["location"].lower() not in allowed_set:
        errors.append(f"所选区域不在当前订阅允许部署的 {len(allowed_set)} 个区域范围内")
    valid_sku_name = bool(re.fullmatch(r"Standard_[A-Za-z0-9_]{2,64}", values["size"]))
    if values["size"] not in dict(VM_SIZES) and not valid_sku_name:
        errors.append("机型选项无效")
    if values["os"] not in function.IMAGES:
        errors.append("系统镜像选项无效")
    else:
        known_arch = function.infer_size_architecture(values["size"]) or (
            values["sku_arch"] if values["sku_arch"] in {"x64", "arm64"} else None
        )
        if known_arch and not function.is_size_image_compatible(values["size"], values["os"], known_arch=known_arch):
            errors.append("所选机型（{}）与镜像（{}）架构不兼容".format(
                known_arch, function.IMAGES[values["os"]].get("architecture", "?")
            ))
    try:
        disk = int(values["disk"])
    except (TypeError, ValueError):
        disk = 0
    if disk not in DISK_SIZES:
        errors.append("系统磁盘大小无效")
    else:
        min_disk = int(function.IMAGES.get(values["os"], {}).get("min_disk_gb") or 0)
        if min_disk and disk < min_disk:
            errors.append("所选完整版 Windows 镜像要求系统盘至少 {} GB，请调大系统盘容量或改选精简盘版本".format(min_disk))
    if values["disk_type"] not in dict(DISK_TYPES):
        errors.append("磁盘类型选项无效")
    try:
        values["resolved_nsg_ports"] = function.resolve_nsg_ports(
            values["nsg_mode"], values["nsg_ports"], windows=is_windows_image(values["os"]))
    except ValueError as err:
        errors.append(str(err))
        values["resolved_nsg_ports"] = None
    validate_base64_script(values["custom"], errors, "自定义脚本")
    values["count"] = count
    values["disk"] = disk
    values["names"] = names
    return values, errors


def validate_base64_script(value, errors, label):
    if not value:
        return
    try:
        decoded = base64.b64decode(value, validate=True)
        if len(decoded) > 65535:
            errors.append("{}解码后不能超过 64 KB".format(label))
    except (binascii.Error, ValueError):
        errors.append("{}不是有效的 Base64 内容".format(label))


def validate_vm_target(form):
    resource_group = form.get("resource_group", "").strip()
    vm_name = form.get("vm_name", "").strip()
    if not RESOURCE_GROUP_PATTERN.fullmatch(resource_group) or not vm_name or len(vm_name) > 64:
        abort(400)
    return resource_group, vm_name


HOT_FULL_REGION_LOCATIONS = (
    "eastasia",
    "southeastasia",
    "japaneast",
    "koreacentral",
    "eastus2",
    "swedencentral",
)


def build_student_quota_summary(availability, curated_rows, spot_bargains, is_full_region=False):
    """Turn verbose Azure compute usage counters into plain Chinese guidance for Azure Student $100 accounts."""
    quotas = availability.get("quotas") or []
    cores_entry = next((q for q in quotas if str(q.get("name") or "").lower() == "cores"), None)
    cores_current = int(cores_entry["current"]) if cores_entry else 0
    cores_limit = int(cores_entry["limit"]) if cores_entry else 0
    cores_remaining = int(cores_entry["remaining"]) if cores_entry else 0

    free_avail = [s["name"].replace("Standard_", "") for s in curated_rows if s.get("available")]
    badges = []
    if is_full_region:
        badges.append({"text": "全区号 · 无区域策略限制", "tone": "primary"})

    if cores_entry is not None:
        badges.append({
            "text": f"本区核数余量：剩 {cores_remaining}/{cores_limit} 核（已用 {cores_current} 核）",
            "tone": "ok" if cores_remaining > 0 else "danger",
        })
    else:
        badges.append({"text": "本区核数：未返回区域上限", "tone": "neutral"})

    if free_avail:
        badges.append({"text": f"免费机型可开：{' / '.join(free_avail)}", "tone": "ok"})
    elif cores_entry is not None and cores_remaining <= 0:
        badges.append({"text": "免费机型：本区核数已耗尽", "tone": "danger"})
    else:
        badges.append({"text": "免费机型：本区暂缺货或受限", "tone": "warn"})

    badges.append({
        "text": f"低价 Spot 备选：{len(spot_bargains)} 款可开" if spot_bargains else "低价 Spot：本区暂无推荐",
        "tone": "ok" if spot_bargains else "neutral",
    })
    badges.append({"text": "学生规则：免费机各 750h/月 + 双 64G P6 盘", "tone": "neutral"})

    if cores_entry is not None and cores_remaining <= 0:
        headline = f"本区总算力配额已用完（0/{cores_limit} 核），请直接点上方切换其他区域。"
    elif free_avail:
        free_room = (
            f"；若计划开满 2 台 2C 免费机（占 4 核），则本区仅余 {max(0, cores_remaining - 4)} 核给其他机型"
            if cores_entry is not None and cores_remaining <= 10 else ""
        )
        headline = (
            f"本区还剩 {cores_remaining}/{cores_limit} 核（最多开 ≤{cores_remaining} 核）；"
            f"学生免费机型可开 {'、'.join(free_avail)}，建议配 64G P6 免费系统盘{free_room}。"
        )
    elif spot_bargains:
        headline = (
            f"本区还剩 {cores_remaining}/{cores_limit} 核（最多开 ≤{cores_remaining} 核），免费机型当前在区域受限，"
            f"可切换到「Spot 抢占式专场」挑 {len(spot_bargains)} 款低价高配机型。"
        )
    else:
        headline = f"本区还剩 {cores_remaining}/{cores_limit} 核，但免费与主流低价机型均受限，建议换区。"

    return {
        "is_full_region": is_full_region,
        "has_cores_quota": cores_entry is not None,
        "cores_current": cores_current,
        "cores_limit": cores_limit,
        "cores_remaining": cores_remaining,
        "free_available": free_avail,
        "spot_count": len(spot_bargains),
        "badges": badges,
        "headline": headline,
    }


def resolve_custom_coin_sound_url():
    """Return static URL if user placed custom coin.(mp3|wav|m4a|ogg|webm) in azure/static/."""
    static_dir = app.static_folder or ""
    for ext in ("mp3", "wav", "m4a", "ogg", "webm"):
        fname = f"coin.{ext}"
        if os.path.isfile(os.path.join(static_dir, fname)):
            return url_for("static", filename=fname)
    return ""


def create_vm_template(credential_record, values=None, errors=None):
    plan, linked_analysis = cached_planner_summary(credential_record)
    allowed_locs = plan.get("allowed_locations") or []
    is_full_region = not bool(allowed_locs)
    quick_locations = allowed_locs or list(HOT_FULL_REGION_LOCATIONS)
    hours_by_sku = linked_analysis.get("hours_by_sku") or {}
    default_free_sku = next(
        (sku_name for sku_name in planner.SKU_CATALOG if hours_by_sku.get(sku_name, 0) < 20),
        "Standard_B2ats_v2",
    )
    if values is None:
        values = {
            "custom": current_user.get_default_vm_script(),
            "with_public_ip": True,
            "with_ipv6": False,
            "disk_type": "Premium_LRS",
            "disk": 64,
            "size": default_free_sku,
            "location": allowed_locs[0] if allowed_locs else "eastasia",
        }
    else:
        if not values.get("location"):
            values["location"] = allowed_locs[0] if allowed_locs else "eastasia"
        if not values.get("size"):
            values["size"] = default_free_sku
    existing_vms = [item for item in (linked_analysis.get("vm_breakdown") or []) if not item.get("simulated")]
    all_credentials = Credential.query.order_by(Credential.account).all()
    recent_receipts = _load_deploy_receipts(credential_record.id)
    open_receipt_raw = request.args.get("receipt", "").strip()
    open_receipt_id = int(open_receipt_raw) if open_receipt_raw.isdigit() else None
    return render_template(
        "createvm.html",
        credential=credential_record,
        all_credentials=all_credentials,
        values=values,
        errors=errors or [],
        locations=VM_LOCATIONS,
        location_labels=dict(VM_LOCATIONS),
        allowed_locations=allowed_locs,
        quick_locations=quick_locations,
        is_full_region=is_full_region,
        sizes=VM_SIZES,
        images=function.IMAGES,
        disk_sizes=DISK_SIZES,
        disk_types=DISK_TYPES,
        sku_catalog=planner.SKU_CATALOG,
        plan=plan,
        plan_currency=plan.get("currency", "USD"),
        currency_symbol=plan.get("currency_symbol", "$"),
        existing_vms=existing_vms,
        planner_analysis=linked_analysis,
        recent_receipts=recent_receipts,
        open_receipt_id=open_receipt_id,
        custom_coin_url=resolve_custom_coin_sound_url(),
    )


def page_number(value):
    try:
        return min(2**31 - 1, max(1, int(value or 1)))
    except (TypeError, ValueError):
        return 1


def parse_page_size(value, default):
    try:
        page_size = int(value or default)
    except (TypeError, ValueError):
        return default
    return page_size if page_size in PAGE_SIZE_OPTIONS else default


def user_vm_cache_days():
    cache_days = getattr(current_user, "vm_cache_days", DEFAULT_VM_CACHE_DAYS)
    if MIN_VM_CACHE_DAYS <= cache_days <= MAX_VM_CACHE_DAYS:
        return cache_days
    return DEFAULT_VM_CACHE_DAYS


def account_values(credential_record=None):
    if credential_record is None:
        return {}
    return {
        "account": credential_record.account,
        "client_id": credential_record.client_id,
        "tenant_id": credential_record.tenant_id,
        "subscription_id": credential_record.subscription_id,
    }


def account_modal_state(mode, page, page_size, credential_record=None, values=None, errors=None):
    return {
        "mode": mode,
        "page": page,
        "page_size": page_size,
        "credential_id": credential_record.id if credential_record else None,
        "expected_subscription": credential_record.subscription_id if credential_record else "",
        "is_device": bool(credential_record and credential_record.auth_type == "device_token"),
        "action": url_for(
            "account_edit" if credential_record else "account_add",
            **({"credential_id": credential_record.id} if credential_record else {}),
        ),
        "values": values if values is not None else account_values(credential_record),
        "errors": errors or [],
    }


def render_account_index(page=1, modal_state=None, status_code=200, page_size=ACCOUNT_PAGE_SIZE):
    pagination = Credential.query.order_by(Credential.id).paginate(
        page=page,
        per_page=page_size,
        error_out=False,
    )
    if pagination.pages and page > pagination.pages:
        pagination = Credential.query.order_by(Credential.id).paginate(
            page=pagination.pages,
            per_page=page_size,
            error_out=False,
        )
    return render_template(
        "index.html",
        pagination=pagination,
        account_modal=modal_state,
        page_size_options=PAGE_SIZE_OPTIONS,
        selected_page_size=page_size,
    ), status_code


def login_client_ip():
    try:
        addr = ipaddress.ip_address(request.remote_addr or "")
        return str(getattr(addr, "ipv4_mapped", None) or addr)
    except ValueError:
        return "unknown"


def _limits(ip_address, account_key):
    yield "ip:" + ip_address, LOGIN_IP_WINDOW_SECONDS, LOGIN_IP_FAILURE_LIMIT, LOGIN_LOCK_SECONDS
    if account_key:
        yield "user:" + account_key, LOGIN_ACCOUNT_WINDOW_SECONDS, LOGIN_ACCOUNT_FAILURE_LIMIT, LOGIN_ACCOUNT_LOCK_SECONDS


def login_retry_after(ip_address, account_key, now=None):
    now = time.time() if now is None else now
    keys = [item[0] for item in _limits(ip_address, account_key)]
    until = db.session.query(db.func.max(LoginLimit.locked_until)).filter(LoginLimit.key.in_(keys)).scalar()
    return max(0, ceil((until or 0) - now))


def register_login_failure(ip_address, account_key, now=None):
    now = time.time() if now is None else now
    with login_attempts_lock:
        # A write first serializes SQLite updates even across worker processes.
        LoginLimit.query.filter(LoginLimit.expires <= now).delete(synchronize_session=False)
        blocked = login_retry_after(ip_address, account_key, now)
        if blocked:
            db.session.commit()
            return blocked
        retry = 0
        for key, window, limit, duration in _limits(ip_address, account_key):
            row = LoginLimit.query.populate_existing().get(key)
            if row is None:
                row = LoginLimit(key=key, failures="[]", locked_until=0)
                db.session.add(row)
            recent = [t for t in json.loads(row.failures) if now - t < window]
            recent.append(now)
            row.failures = json.dumps(recent)
            if len(recent) >= limit:
                row.locked_until = now + duration
                retry = max(duration, retry)
            row.expires = max(now + window, row.locked_until)
        db.session.commit()
        if retry:
            notify("login", f"多次验证失败，登录限制已生效。来源 IP {ip_address}")
        return retry


def clear_login_failures(ip_address, account_key):
    keys = [item[0] for item in _limits(ip_address, account_key)]
    with login_attempts_lock:
        LoginLimit.query.filter(LoginLimit.key.in_(keys)).delete(synchronize_session=False)
        db.session.commit()


@app.cli.command("access-report")
@click.argument("action", type=click.Choice(["1", "2", "4"]))
def access_report(action):
    if action == "1":
        rows = LoginAudit.query.order_by(LoginAudit.id.desc()).limit(20).all()
        click.echo("最近 20 条登录与安全记录 · UTC" if rows else "暂无记录")
        for row in rows:
            click.echo(f"{row.created_at:%Y-%m-%d %H:%M:%S}  {row.ip_address}  {row.status}  {row.detail!r}")
        return
    now = time.time()
    locked = LoginLimit.query.filter(LoginLimit.key.startswith("ip:"), LoginLimit.locked_until > now)
    if action == "4":
        count = locked.delete(synchronize_session=False)
        db.session.commit()
        click.echo(f"已解除 {count} 个 IP 的封禁。账号限制单独计算。")
        return
    rows = locked.all()
    click.echo("封禁来源和剩余时间" if rows else "当前没有被封禁的 IP")
    for row in rows:
        click.echo(f"{row.key[3:]}  {ceil((row.locked_until - now) / 60)} 分钟")


@app.cli.command("unlock-ip")
@click.argument("address")
def unlock_ip(address):
    addr = ipaddress.ip_address(address)
    clear_login_failures(str(getattr(addr, "ipv4_mapped", None) or addr), None)
    click.echo("已解除指定 IP 的登录限制")


def record_login_audit(username, ip_address, status, detail):
    try:
        db.session.add(LoginAudit(
            username=(username or "未填写")[:120],
            ip_address=ip_address[:45],
            status=status[:20],
            detail=detail[:120],
            user_agent=request.headers.get("User-Agent", "未知")[:255],
        ))
        db.session.flush()
        cutoff = db.session.query(LoginAudit.id).order_by(LoginAudit.id.desc()).offset(
            LOGIN_AUDIT_MAX_RECORDS).limit(1).scalar()
        if cutoff is not None:
            LoginAudit.query.filter(LoginAudit.id <= cutoff).delete(synchronize_session=False)
        db.session.commit()
        if detail in ("登录成功", "Passkey 登录") or status == "失败":
            notify("login", ("验证失败" if status == "失败" else "管理员登录成功") + f" · IP {ip_address}")
        elif detail == "已更改验证方式":
            notify("security", "登录验证方式已更改。")
    except Exception:
        db.session.rollback()
        app.logger.exception("写入登录审计失败")


def locked_login_response(retry_after):
    minutes = max(1, ceil(retry_after / 60))
    flash("登录尝试过多，请在 {} 分钟后重试".format(minutes))
    response = app.make_response((render_template("login.html"), 429))
    response.headers["Retry-After"] = str(retry_after)
    return response


@app.cli.command()
@click.option("--drop", is_flag=True, help="Create after drop.")
def initdb(drop):
    """Initialize the database."""
    if drop:
        db.drop_all()
    db.create_all()
    click.echo("Initialized database.")


@app.cli.command()
@click.argument("username")
@click.argument("password", required=False)
def admin(username, password):
    """Create or update the administrator."""
    if password is None:
        password = click.prompt("Password", hide_input=True, confirmation_prompt=True)
    if not admin_security.strong_password(password):
        raise click.ClickException(admin_security.PASSWORD_RULE)
    user = User.query.first()
    if user is None:
        user = User(username=username)
        db.session.add(user)
    else:
        user.username = username
    user.set_password(password)
    AdminSession.query.delete()
    db.session.commit()
    click.echo("Done.")


@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("index"))
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = User.query.first()
        if user and passkey_required(user):
            return render_template("login.html"), 403
        ip_address = login_client_ip()
        account_key = user.username if user is not None and username == user.username else None
        retry_after = login_retry_after(ip_address, account_key)
        if retry_after:
            record_login_audit(username, ip_address, "已拦截", "登录尝试过多")
            return locked_login_response(retry_after)
        if account_key and user.validate_password(password) and verify_totp(user, request.form.get("otp", "").strip()):
            if app.config["ENTRY_REQUIRED"] and not admin_security.strong_password(password):
                profile = SecurityProfile.query.get(user.id) or SecurityProfile(user_id=user.id)
                profile.must_change = True
                db.session.add(profile)
            clear_login_failures(ip_address, account_key)
            record_login_audit(username, ip_address, "成功", "登录成功")
            issue_admin_session(user)
            security = SecurityProfile.query.get(user.id)
            if security and security.must_change:
                return redirect(url_for("first_password"))
            if security and security.setup_pending:
                return redirect(url_for("first_security"))
            flash("登录成功")
            return redirect(url_for("index"))
        retry_after = register_login_failure(ip_address, account_key)
        record_login_audit(username, ip_address, "失败", "用户名或密码错误")
        if retry_after:
            return locked_login_response(retry_after)
        flash("用户名或密码错误")
    return render_template("login.html")


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    AdminSession.query.filter_by(digest=session_digest()).delete()
    db.session.commit()
    logout_user()
    entry_digest = session.get("entry_digest")
    session.clear()
    if entry_digest:
        session["entry_digest"] = entry_digest
    flash("已退出登录")
    return redirect(url_for("login"))


def sqlite_path():
    url = db.engine.url
    if url.get_backend_name() == "sqlite" and url.database and url.database != ":memory:":
        return Path(url.database).resolve()


def storage_summary():
    path = sqlite_path()
    backups = []
    if path:
        for item in panel_backup.files(path.parent / "panel-backups"):
            try:
                backups.append({"name": item.name, "size": f"{item.stat().st_size / 1048576:.2f} MB"})
            except FileNotFoundError:
                continue
    cache_bytes = db.session.query(db.func.sum(db.func.length(db.cast(ApiCache.payload_json, db.LargeBinary)))).scalar() or 0
    revision = Path(__file__).resolve().parents[1] / "REVISION"
    version = revision.read_text().strip()[:10] if revision.is_file() else os.getenv("AZ100_REVISION", "dev")[:10]
    accounts_count = Credential.query.count()
    has_data = bool(accounts_count or SubscriptionPlan.query.first() or OperationLog.query.first())
    return dict(engine=db.engine.dialect.name, enabled=bool(path), backups=backups,
                uptime=int((time.monotonic() - PROCESS_STARTED) / 60), version=version,
                interrupted=OperationLog.query.filter_by(status="中断").count(),
                recent_failures=LoginAudit.query.filter(LoginAudit.status == "失败",
                    LoginAudit.created_at >= datetime.utcnow() - timedelta(hours=24)).count(),
                isolated=executor_client is not None,
                cache_size=f"{cache_bytes / 1048576:.2f} MB",
                size=f"{path.stat().st_size / 1048576:.2f} MB" if path else "—",
                rows=ApiCache.query.count(), accounts=accounts_count, has_data=has_data)


@app.route("/settings", methods=["GET", "POST"])
@login_required
def system_settings():
    values = {
        "username": current_user.username or "",
        "timezone": user_timezone_name(current_user),
        "vm_cache_days": user_vm_cache_days(),
        **{k: cache_ttl(k) // 60 for k in CACHE_FIELDS},
        "default_vm_script": current_user.get_default_vm_script(),
    }
    errors = {"general": [], "account": []}
    valid_sections = {"general", "account", "audit", "storage", "security"}
    active_section = (
        request.form.get("section", "")
        if request.method == "POST"
        else request.args.get("tab", "general")
    )
    if active_section not in valid_sections:
        active_section = "general"
    if request.method == "POST":
        if active_section == "general":
            values["timezone"] = request.form.get("timezone", "").strip()
            values["vm_cache_days"] = request.form.get(
                "vm_cache_days", str(values["vm_cache_days"])
            ).strip()
            values["default_vm_script"] = request.form.get(
                "default_vm_script", values["default_vm_script"]
            ).strip()
            if values["timezone"] not in dict(TIMEZONE_OPTIONS):
                errors["general"].append("时区选项无效")
            for kind, (_, low, high, _) in CACHE_FIELDS.items():
                try:
                    values[kind] = int(request.form.get("cache_" + kind, values[kind]))
                    if not low <= values[kind] <= high:
                        raise ValueError
                except ValueError:
                    errors["general"].append("缓存时长超出允许范围")
                    break
            try:
                cache_days = int(values["vm_cache_days"])
            except (TypeError, ValueError):
                cache_days = 0
            if not MIN_VM_CACHE_DAYS <= cache_days <= MAX_VM_CACHE_DAYS:
                errors["general"].append(
                    "VM 列表缓存时间必须在 {} 到 {} 天之间".format(
                        MIN_VM_CACHE_DAYS,
                        MAX_VM_CACHE_DAYS,
                    )
                )
            validate_base64_script(
                values["default_vm_script"],
                errors["general"],
                "默认 VM 脚本",
            )
            if not errors["general"]:
                current_user.timezone = values["timezone"]
                current_user.vm_cache_days = cache_days
                for kind in CACHE_FIELDS:
                    db.session.merge(CachePreference(kind=kind, minutes=values[kind]))
                g.pop("cache_preferences", None)
                current_user.set_default_vm_script(values["default_vm_script"])
                db.session.commit()
                flash("常规设置已更新")
                return redirect(url_for("system_settings", tab="general"))
        elif active_section == "account":
            values["username"] = request.form.get("username", "").strip()
            current_password = request.form.get("current_password", "")
            new_password = request.form.get("new_password", "")
            password_confirmation = request.form.get("password_confirmation", "")
            username_changed = values["username"] != current_user.username
            password_changed = bool(new_password or password_confirmation)

            if not values["username"]:
                errors["account"].append("登录账号名不能为空")
            elif not values["username"].isprintable():
                errors["account"].append("用户名须为 1–20 个可显示字符。")
            elif len(values["username"]) > 20:
                errors["account"].append("登录账号名不能超过 20 个字符")
            elif User.query.filter(
                User.username == values["username"],
                User.id != current_user.id,
            ).first() is not None:
                errors["account"].append("登录账号名已存在")
            if username_changed or password_changed:
                if not reauthenticate(
                    current_password, request.form.get("otp", "").strip(),
                    action="change_security", resource="account",
                    params={"username": values["username"], "password_changed": password_changed},
                    grant_token=request.form.get("grant_token", "").strip(),
                ):
                    errors["account"].append("当前密码不正确或验证码无效" if not passkey_required(current_user) else "Passkey 验证已失效，请重新保存。")
            if password_changed:
                if not admin_security.strong_password(new_password):
                    errors["account"].append(admin_security.PASSWORD_RULE)
                elif current_user.validate_password(new_password):
                    errors["account"].append("新密码不能与当前密码相同")
                if new_password != password_confirmation:
                    errors["account"].append("两次输入的新密码不一致")

            if not errors["account"]:
                current_user.username = values["username"]
                if password_changed:
                    current_user.set_password(new_password)
                if username_changed or password_changed:
                    AdminSession.query.filter_by(user_id=current_user.id).delete()
                    issue_admin_session(current_user._get_current_object())
                else:
                    db.session.commit()
                flash("账号安全设置已更新")
                if username_changed or password_changed:
                    notify("security", "管理员用户名或密码已更改。")
                return redirect(url_for("system_settings", tab="account"))
        else:
            errors["account"].append("设置类型无效，请刷新页面后重试")

    audit_page = page_number(request.args.get("audit_page"))
    audit_pagination = LoginAudit.query.order_by(LoginAudit.id.desc()).paginate(
        page=audit_page,
        per_page=ACCOUNT_PAGE_SIZE,
        error_out=False,
    )
    return render_template(
        "settings.html",
        values=values,
        errors=errors,
        active_tab=active_section,
        timezone_options=TIMEZONE_OPTIONS,
        cache_fields=CACHE_FIELDS,
        storage=storage_summary(),
        audit_pagination=audit_pagination,
        online_sessions=active_sessions_for(current_user),
        security_events=SecurityEvent.query.order_by(SecurityEvent.id.desc()).limit(50).all(),
        audit_label=audit_labels.label,
    )


@app.route("/")
@login_required
def index():
    page = page_number(request.args.get("page"))
    page_size = parse_page_size(request.args.get("per_page"), ACCOUNT_PAGE_SIZE)
    modal_state = None
    modal_mode = request.args.get("modal", "")
    if modal_mode == "add":
        modal_state = account_modal_state("add", page, page_size)
    elif modal_mode == "edit":
        credential_id = request.args.get("credential_id", "")
        if credential_id.isdigit():
            credential_record = Credential.query.get_or_404(int(credential_id))
            modal_state = account_modal_state("edit", page, page_size, credential_record)
    return render_account_index(page, modal_state, page_size=page_size)


def safe_next_url(default_url):
    target = (request.values.get("next") or "").strip()
    if target.startswith("/") and not target.startswith("//") and "\\" not in target and not re.search(r"[\x00-\x1f]", target):
        return target
    return default_url


@app.route("/account/add", methods=["GET", "POST"])
@login_required
def account_add():
    if request.method == "GET":
        return redirect(url_for(
            "index",
            modal="add",
            page=page_number(request.args.get("page")),
            per_page=parse_page_size(request.args.get("per_page"), ACCOUNT_PAGE_SIZE),
        ))
    values = {}
    errors = []
    values, errors = credential_form_data(request.form)
    if not errors:
        try:
            credential = function.create_credential_object(
                values["tenant_id"], values["client_id"], values["client_secret"]
            )
            function.validate_credential(values["subscription_id"], credential)
        except Exception as error:
            errors.append(friendly_error_message(error, context="验证 Azure 管理账户失败"))
    page = page_number(request.form.get("page"))
    page_size = parse_page_size(request.form.get("per_page"), ACCOUNT_PAGE_SIZE)
    if errors:
        modal_state = account_modal_state(
            "add", page, page_size, values=values, errors=errors
        )
        return render_account_index(page, modal_state, page_size=page_size)
    credential_record = Credential(
        account=values["account"],
        auth_type="service_principal",
        client_id=values["client_id"],
        tenant_id=values["tenant_id"],
        subscription_id=values["subscription_id"],
    )
    credential_record.set_client_secret(values["client_secret"])
    db.session.add(credential_record)
    db.session.commit()
    get_or_create_plan(credential_record.id)
    last_page = max(1, (Credential.query.count() + page_size - 1) // page_size)
    flash("管理账户已添加")
    return redirect(url_for("index", page=last_page, per_page=page_size))


@app.route("/account/<int:credential_id>/edit", methods=["GET", "POST"])
@login_required
def account_edit(credential_id):
    credential_record = Credential.query.get_or_404(credential_id)
    original_binding = vm_cache_signature(credential_record)
    page = page_number(request.values.get("page"))
    page_size = parse_page_size(request.values.get("per_page"), ACCOUNT_PAGE_SIZE)
    if request.method == "GET":
        return redirect(url_for(
            "index",
            modal="edit",
            credential_id=credential_id,
            page=page,
            per_page=page_size,
        ))
    if credential_record.auth_type == "device_token":
        # A Microsoft token cache must never be submitted as a service principal secret.
        name = request.form.get("account", "").strip()
        if not 1 <= len(name) <= 120 or request.form.get("client_secret"):
            abort(400)
        if any(request.form.get(k, getattr(credential_record, k)) != getattr(credential_record, k)
               for k in ("client_id", "tenant_id", "subscription_id")):
            abort(409)
        with operation_lock:
            ensure_account_idle(credential_id)
            updated = Credential.query.filter_by(
                id=credential_id, auth_type="device_token", client_id=original_binding[0],
                tenant_id=original_binding[1], subscription_id=original_binding[2]
            ).update({"account": name}, synchronize_session=False)
            if updated != 1:
                db.session.rollback()
                abort(409)
            db.session.commit()
        flash("账号名称已更新")
        return redirect(url_for("index", page=page, per_page=page_size))
    values, errors = credential_form_data(request.form, require_secret=False)
    client_secret = values["client_secret"] or credential_record.get_client_secret()
    if not errors:
        try:
            credential = function.create_credential_object(
                values["tenant_id"], values["client_id"], client_secret
            )
            function.validate_credential(values["subscription_id"], credential)
        except Exception as error:
            errors.append(friendly_error_message(error, context="验证 Azure 管理账户失败"))
    if errors:
        modal_state = account_modal_state(
            "edit", page, page_size, credential_record, values=values, errors=errors
        )
        return render_account_index(page, modal_state, page_size=page_size)
    with operation_lock:
        ensure_account_idle(credential_id)
        latest = Credential.query.populate_existing().filter_by(id=credential_id).first()
        if not latest or latest.auth_type != "service_principal" or vm_cache_signature(latest) != original_binding:
            return render_template("500.html", message="订阅绑定已改变，请刷新页面后重试。"), 409
        subscription_changed = values["subscription_id"].lower() != credential_record.subscription_id.lower()
        credential_record.account = values["account"]
        credential_record.client_id = values["client_id"]
        credential_record.tenant_id = values["tenant_id"]
        credential_record.subscription_id = values["subscription_id"]
        if subscription_changed:
            invalidate_binding(credential_id)
            SubscriptionPlan.query.filter_by(credential_id=credential_id).delete()
            credential_record.cost_api_status = None
        if values["client_secret"]:
            credential_record.set_client_secret(client_secret)
        db.session.commit()
    clear_inventory_cache(credential_id)
    clear_cost_cache(credential_record.id)
    clear_vm_cache(credential_record.id)
    flash("管理账户已更新并通过 Azure 身份验证")
    return redirect(url_for("index", page=page, per_page=page_size))


def ensure_account_idle(credential_id):
    if OperationLog.query.filter_by(credential_id=credential_id).filter(
            OperationLog.status.in_(ACTIVE_TASK_STATUSES)).first():
        raise pacing.CloudBusy("账户有排队或执行中的任务，请等待完成后再更改绑定。")


@app.route("/account/<int:credential_id>/delete", methods=["POST"])
@login_required
def account_delete(credential_id):
    with operation_lock:
        ensure_account_idle(credential_id)
        credential_record = Credential.query.populate_existing().filter_by(id=credential_id).first_or_404()
        expected = request.form.get("expected_subscription")
        if expected and expected.lower() != credential_record.subscription_id.lower():
            abort(409)
        SubscriptionPlan.query.filter_by(credential_id=credential_id).delete()
        invalidate_binding(credential_id)
        db.session.delete(credential_record)
        db.session.commit()
    clear_cost_cache(credential_id)
    clear_vm_cache(credential_id)
    clear_inventory_cache(credential_id)
    flash("本地管理账户已删除，Azure 资源不受影响")
    return redirect(url_for(
        "index",
        page=page_number(request.form.get("page")),
        per_page=parse_page_size(request.form.get("per_page"), ACCOUNT_PAGE_SIZE),
    ))


@app.route("/vm/create", methods=["GET", "POST"])
@login_required
def deploy_vm_panel():
    credentials = Credential.query.order_by(Credential.account).all()
    if not credentials:
        return render_template("createvm.html", credential=None, all_credentials=[], values={}, errors=[], locations=VM_LOCATIONS, location_labels={}, allowed_locations=[], quick_locations=list(HOT_FULL_REGION_LOCATIONS), is_full_region=True, sizes=VM_SIZES, images=function.IMAGES, disk_sizes=DISK_SIZES, disk_types=DISK_TYPES, sku_catalog=planner.SKU_CATALOG, plan={}, plan_currency="USD", currency_symbol="$")
    ids = {value.strip() for value in request.values.getlist("credential_id")}
    if len(ids) > 1:
        abort(400)
    raw_cid = next(iter(ids), "")
    target = Credential.query.get(int(raw_cid)) if re.fullmatch(r"[0-9]{1,18}", raw_cid) else None
    if target is None and (request.method == "POST" or raw_cid):
        abort(400)
    if target is None:
        last_cid = session.get("last_deploy_credential_id")
        if isinstance(last_cid, int) or (isinstance(last_cid, str) and last_cid.isdigit()):
            target = Credential.query.get(int(last_cid))
    if request.method == "POST":
        expected = request.form.get("expected_subscription") or request.headers.get("X-Expected-Subscription")
        if expected and expected.lower() != target.subscription_id.lower():
            return jsonify(ok=False, error="订阅绑定已改变，请刷新页面后重试。"), 409
    return create_vm((target or credentials[0]).id)


@app.route("/account/<int:credential_id>/vm/create", methods=["GET", "POST"])
@login_required
def create_vm(credential_id):
    credential_record = Credential.query.get_or_404(credential_id)
    session["last_deploy_credential_id"] = credential_record.id
    if request.method == "POST":
        wants_json = (
            request.headers.get("X-Requested-With") == "fetch"
            or "application/json" in (request.headers.get("Accept") or "")
        )
        plan = plan_to_dict(get_or_create_plan(credential_record.id))
        values, errors = vm_form_data(request.form, allowed_locations=plan.get("allowed_locations"))
        if errors:
            if wants_json:
                return jsonify(ok=False, error="；".join(errors), errors=errors), 400
            return create_vm_template(credential_record, values, errors), 400
        require_vm_subscription(credential_record)
        create_params = {
            "custom_sha256": hashlib.sha256(values["custom"].encode()).hexdigest(),
            "names": list(values["names"]),
            "location": values["location"],
            "size": values["size"],
            "os": values["os"],
            "disk": int(values["disk"]),
            "disk_type": values["disk_type"],
            "use_spot": bool(values["use_spot"]),
            "with_public_ip": bool(values["with_public_ip"]),
            "with_ipv6": bool(values["with_ipv6"]),
            "nsg_ports": values["resolved_nsg_ports"],
        }
        quota_ok, quota_err = check_create_quotas(credential_record.id, len(values["names"]))
        if not quota_ok:
            record_security_event("anomaly", "create_vm", quota_err, severity="warning",
                                  subscription_id=credential_record.subscription_id)
            if wants_json:
                return jsonify(ok=False, error=quota_err), 429
            return create_vm_template(credential_record, values, [quota_err]), 429
        token = (request.form.get("grant_token") or request.headers.get("X-Action-Grant") or "").strip()
        allowed, reason, status = check_policy_allows_action("create_vm", credential_record.subscription_id, "vm_create")
        if not allowed:
            _abort_auth_error(reason, status)
        if wants_json and not token and not (request.form.get("admin_password") or request.form.get("otp")):
            return jsonify(ok=False, auth_required=True, auth_mode=auth_mode_for(current_user),
                           grant_params=create_params, error="请验证后提交开机任务。"), 403
        if executor_client is None:
            auth_ok, auth_err, auth_status = enforce_action_auth(
                "create_vm",
                credential_record=credential_record,
                resource="vm_create",
                params=create_params,
                require_subscription=False,
            )
            if not auth_ok:
                if wants_json:
                    return jsonify(
                        ok=False,
                        error=auth_err,
                        auth_required=False,
                    ), auth_status
                return create_vm_template(credential_record, values, [auth_err]), auth_status
        else:
            try:
                exec_reply = executor_client.dispatch(
                    "vm_create",
                    current_user.id,
                    credential_record.id,
                    credential_record.subscription_id,
                    "vm_create",
                    dict(create_params, custom=values["custom"]),
                    grant_token=token, session_digest=session_digest(),
                )
            except executor_service.ExecutorError as exc:
                return (jsonify(ok=False, error=str(exc), auth_required=False), exc.status_code) if wants_json else (create_vm_template(credential_record, values, [str(exc)]), exc.status_code)
            if wants_json:
                ids = exec_reply["result"]["operation_ids"]
                receipts = [item for item in _load_deploy_receipts(credential_id)
                            if item["log_id"] in ids and item["subscription_id"] == credential_record.subscription_id]
                for item in receipts:
                    item["status_url"] = url_for("vm_create_status", credential_id=credential_id, operation_id=item["log_id"])
                    item["receipt_url"] = url_for("create_vm", credential_id=credential_id, receipt=item["log_id"])
                    item["logs_url"] = url_for("operation_logs", credential_id=credential_id)
                    item["vms_url"] = url_for("vm_list", credential_id=credential_id)
                return jsonify(ok=True, receipts=receipts, operation_ids=ids,
                               logs_url=url_for("operation_logs", credential_id=credential_id),
                               vms_url=url_for("vm_list", credential_id=credential_id)), 202
            flash("已通过隔离执行服务提交 {} 个 VM 创建任务".format(len(values["names"])))
            return redirect(url_for("operation_logs", credential_id=credential_id))
        extra_kwargs = {key: values[key] for key in ("with_public_ip", "disk_type", "use_spot", "with_ipv6")}
        extra_kwargs["nsg_ports"] = values["resolved_nsg_ports"]
        submitted = []
        receipts = []
        os_family = function.IMAGES.get(values["os"], {}).get("os_family", "linux")
        os_label = function.IMAGES.get(values["os"], {}).get("label", values["os"])
        quote_monthly = request.form.get("quote_monthly", "").strip()[:60]
        balance_after = request.form.get("balance_after", "").strip()[:60]
        created_now = datetime.now(timezone.utc)
        created_epoch = created_now.timestamp()
        created_str = format_local_datetime(created_now)
        expires_str = format_local_datetime(
            datetime.fromtimestamp(created_epoch + DEPLOY_RECEIPT_RETENTION_SECONDS, timezone.utc),
            date_format="%m-%d %H:%M",
        )
        for name in values["names"]:
            username, password = generate_vm_credentials()
            op_args = (
                name,
                values["location"],
                username,
                password,
                values["size"],
                values["os"],
                values["custom"],
                values["disk"],
            )
            try:
                log_id = queue_operation(credential_record, "创建 VM", name, create_vm_operation, op_args, extra_kwargs)
            except (pacing.CloudBusy, ErrorReferenceException) as error:
                if wants_json:
                    status_code = 429 if isinstance(error, pacing.CloudBusy) else 500
                    prefix_msg = f"仅提交 {', '.join(submitted)}。" if submitted else ""
                    return jsonify(ok=False, error=f"{prefix_msg}{error}", partial_receipts=receipts), status_code
                if not submitted:
                    raise
                flash(f"仅提交 {', '.join(submitted)}。从 {name} 开始的任务未提交。{error}")
                return redirect(url_for("operation_logs", credential_id=credential_id))
            submitted.append(name)
            receipt_item = {
                "log_id": log_id,
                "status_url": url_for("vm_create_status", credential_id=credential_id, operation_id=log_id),
                "receipt_url": url_for("create_vm", credential_id=credential_id, receipt=log_id),
                "logs_url": url_for("operation_logs", credential_id=credential_id),
                "vms_url": url_for("vm_list", credential_id=credential_id),
                "subscription_account": credential_record.account,
                "subscription_id": credential_record.subscription_id,
                "resource_group": name,
                "name": name,
                "location": values["location"],
                "size": values["size"],
                "os": values["os"],
                "os_label": os_label,
                "os_family": os_family,
                "disk_gb": values["disk"],
                "disk_type": values["disk_type"],
                "use_spot": values["use_spot"],
                "with_public_ip": values["with_public_ip"],
                "with_ipv6": values["with_ipv6"],
                "nsg_ports": values["resolved_nsg_ports"],
                "username": username,
                "password": password,
                "quote_monthly": quote_monthly,
                "balance_after": balance_after,
                "created_at": created_str,
                "created_epoch": created_epoch,
                "retention_days": DEPLOY_RECEIPT_RETENTION_DAYS,
                "expires_at": expires_str,
                "remaining_days": DEPLOY_RECEIPT_RETENTION_DAYS,
                "status": "排队中",
                "billing_bound": False,
            }
            _save_deploy_receipt(credential_record.id, receipt_item)
            receipts.append(receipt_item)
        if wants_json:
            return jsonify(
                ok=True,
                receipts=receipts,
                logs_url=url_for("operation_logs", credential_id=credential_id),
                vms_url=url_for("vm_list", credential_id=credential_id),
            ), 202
        flash("已提交 {} 个 VM 创建任务".format(len(values["names"])))
        return redirect(url_for("operation_logs", credential_id=credential_id))
    return create_vm_template(credential_record)


@app.route("/account/<int:credential_id>/vms")
@login_required
def vm_list(credential_id):
    credential_record = Credential.query.get_or_404(credential_id)
    operation_status_url = None
    operation_id = request.args.get("operation_id", "").strip()
    if re.fullmatch(r"[0-9]{1,18}", operation_id):
        operation_log = OperationLog.query.filter_by(
            id=int(operation_id),
            credential_id=credential_id,
        ).first()
        if operation_log and operation_log.action in ("更换 IP", "启动 VM", "停止 VM"):
            operation_status_url = url_for(
                "vm_operation_status" if operation_log.action == "更换 IP" else "task_status",
                credential_id=credential_id,
                operation_id=operation_log.id,
            )
    return render_template(
        "list.html",
        credential=credential_record,
        operation_status_url=operation_status_url,
    )


@app.route("/account/<int:credential_id>/vms/data")
@login_required
def vm_list_data(credential_id):
    credential_record = Credential.query.get(credential_id)
    if credential_record is None:
        return jsonify(error="账号不存在或已删除"), 404
    try:
        if request.args.get("cached") == "1":
            vms = cached_vm_list(credential_record, time.monotonic(), user_vm_cache_days() * SECONDS_PER_DAY)
            if vms is None:
                return jsonify(cached=False)
        else:
            vms = get_cached_vm_list(
                credential_record,
                user_vm_cache_days(),
                force_refresh=request.args.get("refresh") == "1",
            )
    except Exception as error:
        return jsonify(error=friendly_error_message(
            error,
            context="读取账号 {} 的 VM 列表失败".format(credential_record.id),
        )), 502
    payload = dict(html=render_template("_vm_rows.html", vms=vms, credential=credential_record), count=len(vms))
    if request.args.get("fleet") == "1":
        if request.args.get("cached") == "1":
            response = app.make_response(fleet_inventory(credential_id))
            payload["snapshot"] = response.get_json(silent=True) if response.is_json else {"cached": False}
        now = time.monotonic()
        with vm_cache_lock:
            stamp = (vm_cache.get(credential_id) or {}).get("created_at")
        with refresh_lock:
            wait = max(refresh_times.get((ep, credential_id), 0) for ep in ("vm_list_data", "fleet_inventory"))
        payload["cache"] = dict(synced_at=int(time.time() - now + stamp) if stamp else None,
                                ttl_days=user_vm_cache_days(), retry_after=max(0, ceil(wait - now), _arm_cooldown_remaining(credential_id)))
    return jsonify(payload)


@app.route("/account/<int:credential_id>/operations/<int:operation_id>/status")
@login_required
def task_status(credential_id, operation_id):
    job = OperationLog.query.filter_by(id=operation_id, credential_id=credential_id).first_or_404()
    result = dict(status=job.status, finished=job.status not in ACTIVE_TASK_STATUSES)
    if job.action == "更换 IP" and job.status == "成功":
        result["ip_detail"] = job.detail
    return jsonify(result)


@app.route("/account/<int:credential_id>/vm/change-ip/<int:operation_id>/status")
@login_required
def vm_operation_status(credential_id, operation_id):
    operation_log = OperationLog.query.filter_by(
        id=operation_id,
        credential_id=credential_id,
        action="更换 IP",
    ).first_or_404()
    return jsonify(
        status=operation_log.status,
        finished=operation_log.status not in ACTIVE_TASK_STATUSES,
        target=operation_log.target,
    )


@app.route("/account/<int:credential_id>/vm/create/<int:operation_id>/status")
@login_required
def vm_create_status(credential_id, operation_id):
    record = Credential.query.get_or_404(credential_id)
    operation_log = OperationLog.query.filter_by(
        id=operation_id,
        credential_id=credential_id,
        action="创建 VM",
    ).first_or_404()
    detail = operation_log.detail or ""
    audit = _load_op_audit(operation_id) or {}
    detail_v4, detail_v6 = _extract_ips_from_detail(detail)
    ipv4 = detail_v4 or str(audit.get("ipv4") or "")
    ipv6 = detail_v6 or str(audit.get("ipv6") or "")
    steps = audit.get("steps") if isinstance(audit.get("steps"), list) else []
    return jsonify(
        status=operation_log.status,
        finished=operation_log.status not in ACTIVE_TASK_STATUSES,
        target=operation_log.target,
        resource_group=operation_log.target,
        subscription_account=record.account,
        subscription_id=record.subscription_id,
        receipt_url=url_for("create_vm", credential_id=credential_id, receipt=operation_id),
        logs_url=url_for("operation_logs", credential_id=credential_id),
        vms_url=url_for("vm_list", credential_id=credential_id),
        expected_subscription=record.subscription_id,
        auto_cleaned=("已自动清理本次新建的资源组" in detail),
        billing_bound=(operation_log.status == "成功"),
        live_stage=audit.get("live_stage") or "",
        live_note=audit.get("live_note") or (detail if operation_log.status not in ACTIVE_TASK_STATUSES else ""),
        steps=steps,
        ipv4=ipv4,
        ipv6=ipv6,
        error=detail if operation_log.status == "失败" else "",
    )


def resource_snapshot(record):
    """Use the original per-subscription SQLite capture times, including after restart."""
    signature = vm_cache_signature(record)
    vm_meta, inv_meta = {}, {}
    vms, _ = _l2_cache_get(f"vms_v2:{record.id}", signature, user_vm_cache_days() * SECONDS_PER_DAY,
                            allow_expired=True, metadata=vm_meta)
    inv, _ = _l2_cache_get(f"inv:{record.id}", signature, cache_ttl("inventory"),
                            allow_expired=True, metadata=inv_meta)
    if _is_incomplete_vm_cache(vms):
        vms, vm_meta = None, {}
    def captured(meta):
        return format_local_datetime(datetime.fromtimestamp(meta["epoch"], timezone.utc)) if meta else None
    return vms, inv, {
        "vm_at": captured(vm_meta), "inventory_at": captured(inv_meta),
        "expired": bool(vm_meta.get("expired") or inv_meta.get("expired")),
        "missing": vms is None or inv is None,
    }


def _apply_grant_history_metadata(plan, grant_info):
    if not isinstance(grant_info, dict):
        return
    eff = str(grant_info.get("effective_date") or "").strip()[:10]
    if eff:
        plan.credit_effective_date = eff
    g_count = grant_info.get("grant_count")
    if grant_info.get("has_inactive_history") or (isinstance(g_count, int) and g_count > 1):
        plan.grant_history_note = "renewed_grant"
    elif g_count == 1:
        plan.grant_history_note = "first_grant"


def cached_planner_summary(credential_record):
    """Build live SubscriptionPlan + cost planner projection strictly from local DB/cache without extra API calls."""
    plan = plan_to_dict(get_or_create_plan(credential_record.id))
    vms = cached_vm_list(credential_record, time.monotonic(), user_vm_cache_days() * SECONDS_PER_DAY)
    inv = cached_inventory_only(credential_record)
    analysis = planner.analyze_subscription_cost(
        vms or [], inv, plan,
        regional=planner.regional_prices(vms or [], cache_only=True, currency_code=plan["currency"]),
        bill_snapshot=cached_actual_cost_snapshot(credential_record),
    )
    if vms is None or inv is None:
        planner.mark_incomplete(analysis, "资源清单尚未同步，请在预算规划中同步资源。")
    return plan, analysis


def cached_actual_cost_snapshot(credential_record):
    """Read cached Cost Management / Consumption overview without calling Azure."""
    overview = cached_cost_overview(credential_record, time.monotonic(), allow_expired=True)
    if not isinstance(overview, dict) or overview.get("month_to_date") is None or overview.get("is_empty"):
        return None
    fetched = overview.get("fetched_at")
    period = fetched.strftime("%Y-%m") if isinstance(fetched, datetime) else str(overview.get("data_through") or "")[:7]
    return {
        "period": period,
        "fetched_at": format_local_datetime(fetched) if isinstance(fetched, datetime) else None,
        "current_month": period == datetime.now(timezone.utc).strftime("%Y-%m"),
        "month_to_date": round(float(overview.get("month_to_date") or 0.0), 2),
        "latest_daily_cost": round(float(overview.get("latest_daily_cost") or 0.0), 2),
        "data_through": overview.get("data_through") or "",
        "currency": overview.get("currency") or "USD",
        "source": overview.get("_source") or "cost_management",
        "evidence": cost_management.overview_evidence(overview),
    }


@app.route("/costs")
@login_required
def cost_overview():
    credentials = Credential.query.order_by(Credential.id.asc()).all()
    selected_credential = None
    credential_id = request.args.get("credential_id", "").strip()
    if credential_id.isdigit():
        selected_credential = Credential.query.get_or_404(int(credential_id))
    elif credentials:
        selected_credential = credentials[0]
    return render_template(
        "costs.html",
        credentials=credentials,
        selected_credential=selected_credential,
    )


@app.route("/account/<int:credential_id>/costs/data")
@login_required
def cost_overview_data(credential_id):
    credential_record = Credential.query.get(credential_id)
    if credential_record is None:
        return jsonify(error="账号不存在或已删除"), 404
    force_refresh = request.args.get("refresh") == "1"
    is_device_token = getattr(credential_record, "auth_type", "service_principal") == "device_token"
    linked_plan, linked_analysis = cached_planner_summary(credential_record)
    if credential_record.cost_api_status == COST_API_UNSUPPORTED and not force_refresh and not is_device_token:
        return jsonify(html=render_template(
            "_cost_unavailable.html",
            credential=credential_record,
            plan=linked_plan,
            planner_analysis=linked_analysis,
        ))
    cache_only = request.args.get("cached") == "1" and not force_refresh
    try:
        if cache_only:
            overview = cached_cost_overview(credential_record, time.monotonic(), allow_expired=True)
            if overview is None:
                return jsonify(html='<div class="planner-panel">尚无本地账单，请点击「刷新账单」从 Azure 读取。</div>')
        else:
            overview = get_cached_cost_overview(credential_record, force_refresh=force_refresh)
    except cost_management.CostManagementUnsupportedError as error:
        app.logger.info(
            "账号 %s 的订阅报价不支持 Cost Management API，code=%s",
            credential_record.id,
            error.error_code,
        )
        if credential_record.cost_api_status != COST_API_UNSUPPORTED:
            credential_record.cost_api_status = COST_API_UNSUPPORTED
            db.session.commit()
        return jsonify(html=render_template(
            "_cost_unavailable.html",
            credential=credential_record,
            plan=linked_plan,
            planner_analysis=linked_analysis,
        ))
    except cost_management.CostManagementError as error:
        app.logger.warning(
            "读取账号 %s 的费用失败，HTTP=%s，code=%s",
            credential_record.id,
            error.status_code,
            error.error_code,
        )
        response_status = 429 if error.status_code == 429 else 502
        return jsonify(error=str(error), retry_after=error.retry_after), response_status
    except Exception as error:
        return jsonify(error=friendly_error_message(
            error,
            context="读取账号 {} 的费用失败".format(credential_record.id),
        )), 502
    fetched = overview.get("fetched_at")
    if isinstance(fetched, datetime) and fetched.strftime("%Y-%m") != datetime.now(timezone.utc).strftime("%Y-%m"):
        overview = dict(overview, previous_period=fetched.strftime("%Y-%m"))
    overview = dict(overview, evidence=cost_management.overview_evidence(overview))
    bill_currency = str((overview or {}).get("currency") or "").strip().upper()
    if len(bill_currency) == 3 and bill_currency.isalpha() and bill_currency != "USD":
        plan_row = get_or_create_plan(credential_record.id)
        if plan_row.currency == "USD" and not getattr(plan_row, "grant_history_note", ""):
            apply_plan_currency(plan_row, bill_currency)
            db.session.commit()
            linked_plan, linked_analysis = cached_planner_summary(credential_record)
    target_status = "consumption" if overview.get("_source") == "consumption" else COST_API_SUPPORTED
    if not cache_only and credential_record.cost_api_status != target_status:
        credential_record.cost_api_status = target_status
    if db.session.is_modified(credential_record):
        db.session.commit()
    return jsonify(
        html=render_template(
            "_cost_overview.html",
            overview=overview,
            credential=credential_record,
            plan=linked_plan,
            planner_analysis=linked_analysis,
            cleanup_impact=_load_cleanup_impact(credential_record.id),
        )
    )


def after_vm_action(credential_id, operation_id):
    if request.headers.get("X-Fleet-Batch") == "1":
        return jsonify(ok=True, operation_id=operation_id)
    target = safe_next_url(url_for("vm_list", credential_id=credential_id, operation_id=operation_id))
    if target == "/fleet":
        session["fleet_operation"] = operation_id
        target += f"#fleet-sub-{credential_id}"
    return redirect(target)


def _abort_auth_error(message, status_code):
    if security_policy.safe_error_json_wanted():
        abort(app.make_response((jsonify(ok=False, error=message, auth_required=(status_code == 403)), status_code)))
    abort(app.make_response((render_template("500.html", message=message), status_code)))


def require_vm_subscription(record):
    values = request.form.getlist("expected_subscription")
    if not values and request.headers.get("X-Expected-Subscription"):
        values = [request.headers["X-Expected-Subscription"]]
    if len(values) != 1 or values[0].lower() != record.subscription_id.lower():
        _abort_auth_error("订阅已变更或当前页面已过期，请刷新后重试。", 409)


def _dispatch_vm_op(op_name, action_key, action_label, credential_record, resource, params, local_fn, local_args):
    require_vm_subscription(credential_record)
    params = dict(params, operation=op_name)
    grant_token = (request.form.get("grant_token") or request.headers.get("X-Action-Grant") or "").strip()
    if executor_client is not None:
        effective_action = "open_ports" if op_name == "vm_nsg" and str(params.get("nsg_mode") or "").strip().lower() == "all" else action_key
        allowed_pol, pol_err, pol_status = check_policy_allows_action(effective_action, credential_record.subscription_id, resource)
        if not allowed_pol:
            _abort_auth_error(pol_err, pol_status)
        if action_requires_reauth(effective_action) and not grant_token:
            if auth_mode_for(current_user) == "passkey":
                _abort_auth_error("已绑定 Passkey，请完成 Passkey 验证后再执行此操作。", 403)
            ok, msg = verify_inline_factors(
                current_user, effective_action,
                password=request.form.get("admin_password", ""),
                code=request.form.get("otp", "").strip(),
            )
            if not ok:
                _abort_auth_error(msg, 403)
            grant_token = issue_operation_grant(
                current_user, session_digest(), credential_record.id,
                credential_record.subscription_id, effective_action, resource, params,
            )
        try:
            reply = executor_client.dispatch(
                op_name, current_user.id, credential_record.id, credential_record.subscription_id,
                resource, params, grant_token=grant_token, session_digest=session_digest(),
            )
            return reply.get("result", {}).get("operation_id")
        except executor_service.ExecutorError as exc:
            _abort_auth_error(str(exc), exc.status_code)
    auth_ok, auth_err, auth_status = enforce_action_auth(
        action_key, credential_record=credential_record, resource=resource, params=params,
        require_subscription=False, grant_token=grant_token,
    )
    if not auth_ok:
        _abort_auth_error(auth_err, auth_status)
    return queue_operation(credential_record, action_label, resource, local_fn, local_args)


@app.route("/account/<int:credential_id>/vm/start", methods=["POST"])
@login_required
def start_vm(credential_id):
    credential_record = Credential.query.get_or_404(credential_id)
    resource_group, vm_name = validate_vm_target(request.form)
    operation_id = _dispatch_vm_op(
        "vm_start", "vm_power", "启动 VM", credential_record,
        f"{resource_group}/{vm_name}", {"resource_group": resource_group, "vm_name": vm_name},
        function.start_vm, (resource_group, vm_name),
    )
    flash("启动任务已提交")
    return after_vm_action(credential_id, operation_id)


@app.route("/account/<int:credential_id>/vm/stop", methods=["POST"])
@login_required
def stop_vm(credential_id):
    credential_record = Credential.query.get_or_404(credential_id)
    resource_group, vm_name = validate_vm_target(request.form)
    operation_id = _dispatch_vm_op(
        "vm_stop", "vm_power", "停止 VM", credential_record,
        f"{resource_group}/{vm_name}", {"resource_group": resource_group, "vm_name": vm_name},
        function.stop_vm, (resource_group, vm_name),
    )
    flash("停止任务已提交")
    return after_vm_action(credential_id, operation_id)


@app.route("/account/<int:credential_id>/vm/change-ip", methods=["POST"])
@login_required
def changeip_vm(credential_id):
    credential_record = Credential.query.get_or_404(credential_id)
    resource_group, vm_name = validate_vm_target(request.form)
    operation_id = _dispatch_vm_op(
        "vm_change_ip", "vm_network", "更换 IP", credential_record,
        f"{resource_group}/{vm_name}", {"resource_group": resource_group, "vm_name": vm_name},
        function.change_ip, (resource_group, vm_name),
    )
    flash("更换 IP 任务已提交")
    return after_vm_action(credential_id, operation_id)


@app.route("/account/<int:credential_id>/vm/nsg", methods=["POST"])
@login_required
def update_vm_nsg(credential_id):
    credential_record = Credential.query.get_or_404(credential_id)
    resource_group, vm_name = validate_vm_target(request.form)
    nsg_mode = (request.form.get("nsg_mode") or "").strip().lower()
    raw_ports = request.form.get("nsg_ports")
    try:
        ports_arg = function.resolve_nsg_ports(nsg_mode, raw_ports)
    except ValueError as err:
        flash(str(err))
        return redirect(safe_next_url(url_for("vm_list", credential_id=credential_id)))
    _dispatch_vm_op(
        "vm_nsg", "open_ports" if nsg_mode == "all" else "vm_network", "放行安全组", credential_record,
        f"{resource_group}/{vm_name}",
        {"resource_group": resource_group, "vm_name": vm_name, "nsg_mode": nsg_mode, "nsg_ports": raw_ports or ""},
        function.update_vm_nsg_ports, (resource_group, vm_name, ports_arg),
    )
    flash("安全组放行任务已提交")
    return redirect(safe_next_url(url_for("vm_list", credential_id=credential_id)))


@app.route("/account/<int:credential_id>/vm/ipv6", methods=["POST"])
@login_required
def manage_vm_ipv6(credential_id):
    credential_record = Credential.query.get_or_404(credential_id)
    resource_group, vm_name = validate_vm_target(request.form)
    mode = (request.form.get("ipv6_mode") or "enable_ipv6").strip().lower()
    if mode not in ("enable_ipv6", "drop_ipv4", "upgrade_v4_standard"):
        abort(400)
    action_label = {
        "enable_ipv6": "配置双栈 IPv6",
        "drop_ipv4": "卸载公网 IPv4",
        "upgrade_v4_standard": "升级 Standard IPv4",
    }[mode]
    _dispatch_vm_op(
        "vm_ipv6", "vm_network", action_label, credential_record,
        f"{resource_group}/{vm_name}",
        {"resource_group": resource_group, "vm_name": vm_name, "mode": mode},
        function.manage_vm_dual_stack_ipv6, (resource_group, vm_name, mode),
    )
    flash(f"{action_label}任务已提交")
    return redirect(safe_next_url(url_for("vm_list", credential_id=credential_id)))


def authorize_removal(record, resource="", params=None, op_name=None):
    grant_token = (request.form.get("grant_token") or request.headers.get("X-Action-Grant") or "").strip()
    if executor_client is not None and op_name:
        if request.form.getlist("expected_subscription") != [record.subscription_id]:
            _abort_auth_error("订阅绑定已改变或缺失，请刷新页面后重试。", 409)
        if not request.is_secure and login_client_ip() not in ("127.0.0.1", "::1"):
            _abort_auth_error("远程删除需要 HTTPS 连接。", 403)
        if not grant_token:
            ok, msg = verify_removal_factors(current_user, "delete_resource",
                                             password=request.form.get("admin_password", ""),
                                             code=request.form.get("otp", "").strip())
            if not ok:
                _abort_auth_error(msg, 403)
            grant_token = issue_operation_grant(current_user, session_digest(), record.id, record.subscription_id,
                                                "delete_resource", resource, params or {})
        try:
            reply = executor_client.dispatch(
                op_name, current_user.id, record.id, record.subscription_id,
                resource, params or {}, grant_token=grant_token, session_digest=session_digest(),
            )
            return reply.get("result", {}).get("operation_id")
        except executor_service.ExecutorError as exc:
            _abort_auth_error(str(exc), exc.status_code)
    ok, err, status_code = enforce_action_auth(
        "delete_resource",
        credential_record=record,
        resource=resource,
        params=params or {},
        require_subscription=True,
        require_secure_transport=True,
        grant_token=grant_token,
    )
    if not ok:
        _abort_auth_error(err, status_code)
    return None


@app.route("/account/<int:credential_id>/vm/delete", methods=["POST"])
@login_required
def delete_vm(credential_id):
    credential_record = Credential.query.get_or_404(credential_id)
    wants_json = (
        request.headers.get("X-Requested-With") == "fetch"
        or "application/json" in (request.headers.get("Accept") or "")
    )
    resource_group, _vm_name = validate_vm_target(request.form)
    if function.protected_group(resource_group):
        abort(403)
    log_id = authorize_removal(
        credential_record, resource=resource_group,
        params={"resource_group": resource_group}, op_name="vm_delete_rg",
    )
    if log_id is None:
        log_id = queue_operation(
            credential_record, "删除资源组", resource_group, function.delete_vm,
            (resource_group,),
        )
    msg = f"删除整个资源组 {resource_group} 的任务已提交"
    if wants_json:
        return jsonify(ok=True, message=msg, operation_id=log_id, logs_url=url_for("operation_logs", credential_id=credential_id)), 202
    flash(msg)
    return redirect(safe_next_url(url_for("index")))


@app.route("/logs")
@login_required
def operation_logs():
    status = request.args.get("status", "").strip()
    credential_id = request.args.get("credential_id", "").strip()
    keyword = request.args.get("q", "").strip()
    if len(keyword) > 256 or (credential_id and not re.fullmatch(r"[0-9]{1,18}", credential_id)):
        abort(400)
    page = page_number(request.args.get("page"))
    selected_page_size = parse_page_size(request.args.get("per_page"), ACCOUNT_PAGE_SIZE)

    query = OperationLog.query
    if status in TASK_STATUSES:
        query = query.filter(OperationLog.status == status)
    if credential_id.isdigit():
        query = query.filter(OperationLog.credential_id == int(credential_id))
    if keyword:
        pattern = "%" + escape_like(keyword) + "%"
        query = query.filter(or_(
            OperationLog.account.ilike(pattern, escape="!"),
            OperationLog.action.ilike(pattern, escape="!"),
            OperationLog.target.ilike(pattern, escape="!"),
        ))
    pagination = query.order_by(OperationLog.created_at.desc()).paginate(
        page=page,
        per_page=selected_page_size,
        error_out=False,
    )
    if pagination.pages and page > pagination.pages:
        pagination = query.order_by(OperationLog.created_at.desc()).paginate(
            page=pagination.pages,
            per_page=selected_page_size,
            error_out=False,
        )
    all_credentials = Credential.query.order_by(Credential.account).all()
    has_active_tasks = OperationLog.query.filter(OperationLog.status.in_(ACTIVE_TASK_STATUSES)).first() is not None
    op_audits = {log.id: _load_op_audit(log.id) for log in pagination.items}
    return render_template(
        "logs.html",
        pagination=pagination,
        credentials=all_credentials,
        op_audits=op_audits,
        statuses=TASK_STATUSES,
        selected_status=status,
        selected_credential_id=credential_id,
        keyword=keyword,
        has_active_tasks=has_active_tasks,
        page_size_options=PAGE_SIZE_OPTIONS,
        selected_page_size=selected_page_size,
    )


def fleet_cached_summaries(credentials):
    """Read both types of cached summaries in bounded batches, including cache misses."""
    bills, impacts = {}, {}
    for offset in range(0, len(credentials), 64):
        group = credentials[offset:offset + 64]
        keys = [f"cleanup_impact:{c.id}" for c in group]
        with cost_cache_lock:
            keys.extend(f"cost:{c.id}" for c in group if c.id not in cost_cache)
        rows = dict.fromkeys(keys)
        for key, signature, payload, created in db.session.query(
                ApiCache.key, ApiCache.signature, ApiCache.payload_json, ApiCache.created_epoch
        ).filter(ApiCache.key.in_(keys)).yield_per(16):
            rows[key] = (signature, payload, created)
        g.fleet_cache_rows = rows
        try:
            for credential in group:
                bills[credential.id] = cached_actual_cost_snapshot(credential)
                impacts[credential.id] = _load_cleanup_impact(credential.id)
        finally:
            g.pop("fleet_cache_rows", None)
    return bills, impacts


@app.route("/fleet")
@login_required
def fleet_overview():
    credentials = Credential.query.options(defer(Credential.client_secret)).order_by(Credential.account).all()
    plans = {p.credential_id: plan_to_dict(p) for p in SubscriptionPlan.query.all()}
    recent = OperationLog.query.order_by(OperationLog.id.desc()).limit(5).all()
    bills, impacts = fleet_cached_summaries(credentials)
    return render_template("fleet.html", credentials=credentials, plans=plans, recent=recent,
                           bills=bills, impacts=impacts, submitted=session.pop("fleet_operation", None))


@app.route("/account/<int:credential_id>/inventory")
@login_required
def fleet_inventory(credential_id):
    record = Credential.query.get_or_404(credential_id)
    force_refresh = request.args.get("refresh") == "1"
    try:
        cache_only = request.args.get("cached") == "1"
        if cache_only:
            data = cached_inventory_only(record)
            if data is None:
                return jsonify(cached=False)
        else:
            data = get_cached_inventory(record, force_refresh=force_refresh)
        plan = plan_to_dict(get_or_create_plan(record.id))
        vms = cached_vm_list(record, time.monotonic(), user_vm_cache_days() * SECONDS_PER_DAY)
        analysis = planner.analyze_subscription_cost(
            vms or [], data, plan,
            regional=planner.regional_prices(vms or [], cache_only=cache_only, currency_code=plan["currency"]),
            bill_snapshot=cached_actual_cost_snapshot(record),
        )
        if vms is None or data.get("errors"):
            planner.mark_incomplete(analysis, "资源清单不完整，费用仅包含已知项目。")

        # Correlate VMs, IPs, Disks, and Resource Groups so users can delete orphan groups or paid IPs directly in /fleet.
        csym = analysis.get("currency_symbol") or "$"
        ip_cost_by_key = {
            (str(i.get("resource_group") or "").lower(), str(i.get("name") or "").lower()): i
            for i in (analysis.get("ip_breakdown") or [])
        }
        disk_cost_by_key = {
            (str(d.get("resource_group") or "").lower(), str(d.get("name") or "").lower()): d
            for d in (analysis.get("disk_breakdown") or [])
        }
        vm_by_rg = {}
        vm_by_ip_addr = {}
        vm_by_disk = {}
        for v in (vms or []):
            rg_l = str(v.get("resource_group") or "").lower()
            if rg_l:
                vm_by_rg.setdefault(rg_l, []).append(v.get("name") or "VM")
            for addr in (v.get("public_ips") or []):
                vm_by_ip_addr[(rg_l, str(addr))] = v.get("name") or ""
            dname = str((v.get("os_disk") or {}).get("name") or "").lower()
            if dname:
                vm_by_disk[(rg_l, dname)] = v.get("name") or ""

        enriched_ips = []
        for ip in (data.get("ips") or []):
            rg_l = str(ip.get("resource_group") or "").lower()
            name_l = str(ip.get("name") or "").lower()
            cost_info = ip_cost_by_key.get((rg_l, name_l), {})
            attached_vm = vm_by_ip_addr.get((rg_l, str(ip.get("address") or "")), "")
            if not attached_vm and len(vm_by_rg.get(rg_l, [])) == 1 and ip.get("attached"):
                attached_vm = vm_by_rg[rg_l][0]
            ver = str(ip.get("version") or "")
            enriched_ips.append({
                **ip,
                "attached_vm": attached_vm,
                "monthly_cost": float(cost_info.get("monthly_cost") or 0.0),
                "billing_note": cost_info.get("billing_note") or "",
                "can_drop_v4": bool(ip.get("attached") and attached_vm and ver.upper() != "IPV6"),
            })

        enriched_disks = []
        for d in (data.get("disks") or []):
            rg_l = str(d.get("resource_group") or "").lower()
            name_l = str(d.get("name") or "").lower()
            cost_info = disk_cost_by_key.get((rg_l, name_l), {})
            attached_vm = vm_by_disk.get((rg_l, name_l), "")
            if not attached_vm and len(vm_by_rg.get(rg_l, [])) == 1 and d.get("attached"):
                attached_vm = vm_by_rg[rg_l][0]
            enriched_disks.append({
                **d,
                "attached_vm": attached_vm,
                "monthly_cost": float(cost_info.get("monthly_cost") or 0.0),
                "free_covered": bool(cost_info.get("free_covered")),
                "billing_note": cost_info.get("billing_note") or "",
            })

        rg_map = {}
        for g in (data.get("resource_groups") or []):
            gname = str(g.get("name") or "").strip()
            if gname:
                rg_map[gname.lower()] = {
                    "name": gname,
                    "location": g.get("location") or "",
                    "vm_names": list(vm_by_rg.get(gname.lower(), [])),
                    "ip_count": 0,
                    "disk_count": 0,
                    "paid_monthly": 0.0,
                }
        for rg_l, vnames in vm_by_rg.items():
            if rg_l not in rg_map:
                orig_rg = next((v.get("resource_group") for v in (vms or []) if str(v.get("resource_group") or "").lower() == rg_l), rg_l)
                orig_loc = next((v.get("location") for v in (vms or []) if str(v.get("resource_group") or "").lower() == rg_l), "")
                rg_map[rg_l] = {"name": orig_rg, "location": orig_loc or "", "vm_names": list(vnames), "ip_count": 0, "disk_count": 0, "paid_monthly": 0.0}
        for ip in enriched_ips:
            rg_name = str(ip.get("resource_group") or "").strip()
            if not rg_name:
                continue
            row = rg_map.setdefault(rg_name.lower(), {"name": rg_name, "location": ip.get("location") or "", "vm_names": [], "ip_count": 0, "disk_count": 0, "paid_monthly": 0.0})
            row["ip_count"] += 1
            row["paid_monthly"] = round(row["paid_monthly"] + float(ip.get("monthly_cost") or 0.0), 2)
        for d in enriched_disks:
            rg_name = str(d.get("resource_group") or "").strip()
            if not rg_name:
                continue
            row = rg_map.setdefault(rg_name.lower(), {"name": rg_name, "location": d.get("location") or "", "vm_names": [], "ip_count": 0, "disk_count": 0, "paid_monthly": 0.0})
            row["disk_count"] += 1
            row["paid_monthly"] = round(row["paid_monthly"] + float(d.get("monthly_cost") or 0.0), 2)

        # VM inventory cannot establish that a resource group is empty.
        vm_known = vms is not None and not any(vm.get("details_error") for vm in vms)
        system_groups = [r for r in rg_map.values() if function.protected_group(r["name"])]
        rg_rows = sorted(
            ({**v, "vm_known": vm_known,
              "is_orphan": vm_known and not v["vm_names"] and not data.get("errors")
                           and bool(v["ip_count"] or v["disk_count"])}
             for v in rg_map.values() if not function.protected_group(v["name"])),
            key=lambda r: (not r["is_orphan"], -r["paid_monthly"], r["name"].lower()),
        )
        enriched_data = {**data, "ips": enriched_ips, "disks": enriched_disks}
        impact = _load_cleanup_impact(record.id)
        return jsonify(
            html=render_template(
                "_inventory.html",
                data=enriched_data,
                credential=record,
                rg_rows=rg_rows, system_groups=system_groups,
                currency_symbol=csym,
                cleanup_impact=impact,
            ),
            analysis=analysis,
            inventory=enriched_data,
            orphan_rgs=sum(1 for r in rg_rows if r["is_orphan"]),
            cleanup_impact=impact,
        )
    except Exception as error:
        return jsonify(error=friendly_error_message(error, context="读取订阅资源失败")), 502


@app.route("/account/azure-login/start", methods=["POST"])
@login_required
def azure_login_start():
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict) or not isinstance(payload.get("tenant_id", ""), str):
        abort(400)
    tenant_id = (payload.get("tenant_id") or request.form.get("tenant_id") or "common").strip()
    require_mfa = bool(payload.get("require_mfa"))
    try:
        flow_data = azure_auth.start_device_login(tenant_id=tenant_id, require_mfa=require_mfa)
        session["azure_flows"] = (session.get("azure_flows", []) + [flow_data["flow_id"]])[-4:]
        return jsonify(flow_data)
    except Exception as error:
        return jsonify(error=friendly_error_message(error, context="启动微软设备码登录失败")), 502


@app.route("/account/azure-login/status/<flow_id>")
@login_required
def azure_login_status(flow_id):
    if flow_id not in session.get("azure_flows", ()):
        return jsonify(error="登录会话不存在或已过期，请重新发起"), 404
    status = azure_auth.get_device_login_status(flow_id, include_secret_cache=False)
    if status is None:
        return jsonify(error="登录会话不存在或已过期，请重新发起"), 404
    return jsonify(status)


@app.route("/account/azure-login/import", methods=["POST"])
@login_required
def azure_login_import():
    return extra_routes.handle_azure_login_import(sys.modules[__name__])


@app.route("/account/<int:credential_id>/region-check")
@login_required
def region_availability_check(credential_id):
    record = Credential.query.get_or_404(credential_id)
    plan_obj = get_or_create_plan(record.id)
    force_refresh = request.args.get("refresh") == "1"
    cache_only = request.args.get("cached") == "1" and not force_refresh
    if not cache_only and (not plan_obj.allowed_locations or force_refresh):
        try:
            sync_allowed_locations_for_record(record, plan_obj, force=force_refresh)
        except Exception:
            pass
    plan = plan_to_dict(plan_obj)
    plan_curr = plan.get("currency", "USD")
    allowed_locs = plan.get("allowed_locations") or []
    location = (request.args.get("location") or (allowed_locs[0] if allowed_locs else "eastasia")).strip()
    if location not in dict(VM_LOCATIONS) and location not in allowed_locs:
        return jsonify(error="无效的区域代码"), 400
    try:
        if cache_only:
            signature = vm_cache_signature(record)
            ttl = cache_ttl("region")
            with region_availability_lock:
                memo = region_availability_cache.get((record.id, location)) or {}
                availability = (memo.get("data") if memo.get("signature") == signature
                                and time.monotonic() - memo["created_at"] < ttl else None)
            if not availability:
                availability, valid = _l2_cache_get(f"region:{record.id}:{location}", signature, ttl)
                if not valid:
                    return jsonify(cached=False)
            if not availability:
                return jsonify(cached=False)
            bundle_key = planner.price_bundle_key(location, plan_curr)
            bundle = _planner_l2_load(bundle_key, planner.PRICE_CACHE_SECONDS)
            if not bundle and request.args.get("fill_prices") == "1" and (not allowed_locs or location in allowed_locs):
                # The matrix already queried ARM. Fetch only the missing regional retail bundle.
                try:
                    cheap, spot = planner.region_price_bundle(location, plan_curr)
                    if cheap or spot:
                        bundle = {"cheap": cheap, "spot": spot}
                except Exception:
                    app.logger.warning("区域报价暂不可用，继续展示缓存配额")
            bundle = bundle or _planner_l2_load(bundle_key, 30 * 86400) or {}
            live_prices = dict(bundle.get("cheap") or {})
            spot_prices = dict(bundle.get("spot") or {})
        else:
            def with_context(fn, *args, **kwargs):
                with app.app_context():
                    return fn(*args, **kwargs)
            with ThreadPoolExecutor(max_workers=2) as lookup_pool:
                avail_future = lookup_pool.submit(with_context, get_cached_region_availability, record, location, force_refresh)
                if plan_curr == "USD":
                    price_future = lookup_pool.submit(with_context, planner.fetch_cheap_region_prices, location, None)
                else:
                    price_future = lookup_pool.submit(with_context, planner.fetch_cheap_region_prices, location, None, currency_code=plan_curr)
                availability = avail_future.result()
                live_prices = dict(price_future.result())
            missing = set(planner.SKU_CATALOG).difference(live_prices)
            if missing:
                if plan_curr == "USD":
                    live_prices.update(planner.fetch_retail_vm_prices(location, sorted(missing)))
                else:
                    live_prices.update(planner.fetch_retail_vm_prices(location, sorted(missing), currency_code=plan_curr))
            if plan_curr == "USD":
                spot_prices = planner.fetch_spot_region_prices(location, max_hourly=None)
            else:
                spot_prices = planner.fetch_spot_region_prices(location, max_hourly=None, currency_code=plan_curr)
        overrides = plan.get("sku_rate_overrides") or {}
        skus_map = availability.get("skus") or {}
        stock_misses = _load_region_stock_misses(location)
        curated_rows = []
        for sku_name, meta in planner.SKU_CATALOG.items():
            sdk_info = skus_map.get(sku_name)
            hourly_rate, rate_source = planner.resolve_sku_hourly_rate(sku_name, overrides, live_prices, currency_code=plan_curr)
            spot_rate = spot_prices.get(sku_name)
            miss_info = stock_misses.get(f"{sku_name}|ondemand")
            curated_rows.append({
                "name": sku_name,
                "label": meta["label"],
                "vcpus": sdk_info["vcpus"] if sdk_info else meta["vcpus"],
                "memory_gb": sdk_info["memory_gb"] if sdk_info else meta["memory_gb"],
                "arch": sdk_info["arch"] if sdk_info else meta["arch"],
                "family_remaining": sdk_info.get("family_remaining") if sdk_info else None,
                "available": sdk_info["available"] if sdk_info else False,
                "reason": sdk_info["reason"] if sdk_info else "该区域无此机型",
                "stock_missed": bool(miss_info),
                "stock_miss_note": f"近期实测缺货：{miss_info['reason']} ({miss_info.get('at', '')})" if miss_info else "",
                "free_eligible": meta["free_eligible"],
                "hourly_rate": round(hourly_rate, 5),
                "monthly_rate": round(hourly_rate * planner.HOURS_PER_MONTH, 2),
                "spot_hourly": round(spot_rate, 5) if spot_rate else None,
                "spot_monthly": round(spot_rate * planner.HOURS_PER_MONTH, 2) if spot_rate else None,
                "rate_source": rate_source,
                "note": meta["note"],
            })

        # Balanced multi-series Spot bargains covering B/D/E/F/A/ARM64 from $3/mo up to high-spec big Spot VMs
        spot_cap = planner.spot_hourly_ceiling(plan_curr)
        spot_candidates = []
        for sku_name, spot_rate in spot_prices.items():
            sdk_info = skus_map.get(sku_name)
            if not sdk_info or not sdk_info.get("available"):
                continue
            vcpus = sdk_info.get("vcpus", 0)
            mem = sdk_info.get("memory_gb", 0)
            if not (1 <= vcpus <= 32 and 1 <= mem <= 128) or spot_rate > spot_cap:
                continue
            payg_rate = live_prices.get(sku_name)
            discount_pct = round((1 - spot_rate / payg_rate) * 100) if (payg_rate and payg_rate > spot_rate) else None
            miss_info = stock_misses.get(f"{sku_name}|spot")
            spot_candidates.append({
                **sdk_info,
                "series": planner.classify_sku_series(sku_name),
                "spot_hourly": round(spot_rate, 5),
                "spot_monthly": round(spot_rate * planner.HOURS_PER_MONTH, 2),
                "payg_monthly": round(payg_rate * planner.HOURS_PER_MONTH, 2) if payg_rate else None,
                "discount_pct": discount_pct,
                "stock_missed": bool(miss_info),
                "stock_miss_note": f"近期实测缺货：{miss_info['reason']} ({miss_info.get('at', '')})" if miss_info else "",
            })
        spot_candidates.sort(key=lambda s: (-(1 if s["vcpus"] >= 2 and s["memory_gb"] >= 4 else 0), s["spot_hourly"], -s["memory_gb"], s["name"]))
        # Ensure every series (B, D, E, F, A, ARM64) gets clean representation up front
        spot_bargains = []
        picked_spot = set()
        for series_key in ("D", "B", "E", "F", "A", "L", "N", "Other"):
            series_rows = [s for s in spot_candidates if s["series"] == series_key]
            for s in series_rows[:12]:
                if s["name"] not in picked_spot:
                    spot_bargains.append(s)
                    picked_spot.add(s["name"])
        for s in spot_candidates:
            if len(spot_bargains) >= 60:
                break
            if s["name"] not in picked_spot:
                spot_bargains.append(s)
                picked_spot.add(s["name"])
        spot_bargains.sort(key=lambda s: (s["spot_hourly"], -s["vcpus"], -s["memory_gb"], s["name"]))

        # Full balanced catalog of other available SKUs across all series with real PAYG + Spot rates
        other_candidates = []
        for sku_name, sdk_info in skus_map.items():
            if sku_name in planner.SKU_CATALOG or not sdk_info.get("available"):
                continue
            vcpus = sdk_info.get("vcpus", 0)
            mem = sdk_info.get("memory_gb", 0)
            if not (1 <= vcpus <= 32 and 1 <= mem <= 128):
                continue
            price = live_prices.get(sku_name)
            s_rate = spot_prices.get(sku_name)
            other_candidates.append({
                **sdk_info,
                "series": planner.classify_sku_series(sku_name),
                "hourly_rate": round(price, 5) if price else None,
                "monthly_rate": round(price * planner.HOURS_PER_MONTH, 2) if price else None,
                "spot_hourly": round(s_rate, 5) if s_rate else None,
                "spot_monthly": round(s_rate * planner.HOURS_PER_MONTH, 2) if s_rate else None,
            })
        other_candidates.sort(key=lambda s: (s.get("hourly_rate") is None, s.get("hourly_rate") or 999, s["vcpus"], s["memory_gb"], s["name"]))
        other_skus = []
        picked_other = set()
        for series_key in ("B", "D", "E", "F", "A", "L", "N", "Other"):
            series_rows = [s for s in other_candidates if s["series"] == series_key]
            for s in series_rows[:18]:
                if s["name"] not in picked_other:
                    other_skus.append(s)
                    picked_other.add(s["name"])
        for s in other_candidates:
            if len(other_skus) >= 90:
                break
            if s["name"] not in picked_other:
                other_skus.append(s)
                picked_other.add(s["name"])
        other_skus.sort(key=lambda s: (s.get("hourly_rate") is None, s.get("hourly_rate") or 999, s["vcpus"], s["memory_gb"], s["name"]))

        is_full_region = not bool(allowed_locs)
        quota_summary = build_student_quota_summary(
            availability,
            curated_rows,
            spot_bargains,
            is_full_region=is_full_region,
        )
        plan_summary, budget_analysis = cached_planner_summary(record)
        for item in curated_rows:
            item["free_eligible"] = (budget_analysis["hours_per_sku"] > 0
                                     and item["name"] in budget_analysis["hours_by_sku"])
        budget_payload = {
            "currency": plan_curr,
            "currency_symbol": planner.currency_symbol(plan_curr),
            "estimated_remaining": budget_analysis["estimated_remaining"],
            "calibrated_balance": budget_analysis["calibrated_balance"],
            "balance_confirmed": budget_analysis["balance_confirmed"],
            "days_elapsed_since_calibration": budget_analysis["days_elapsed_since_calibration"],
            "safety_reserve": budget_analysis["safety_reserve"],
            "spendable_after_reserve": budget_analysis["spendable_after_reserve"],
            "baseline_monthly": budget_analysis["monthly_burn"],
            "days_until_reset": budget_analysis["days_until_reset"],
            "ip_monthly_each": round(float(plan_summary.get("public_ip_hourly_rate", 0.005)) * planner.HOURS_PER_MONTH, 2),
            "free_disks_used": int(budget_analysis["free_disks_used"]),
            "free_disks_limit": int(budget_analysis["free_disks_limit"]),
            "free_disks_left": max(0, int(budget_analysis["free_disks_limit"]) - int(budget_analysis["free_disks_used"])),
            "total_ip_count": int(budget_analysis["total_ip_count"]),
            "free_until_effective": budget_analysis.get("free_until_effective") or "",
            "hours_by_sku": budget_analysis["hours_by_sku"],
            "hours_per_sku": budget_analysis["hours_per_sku"],
            "inventory_complete": not budget_analysis["incomplete"],
            "existing_vms": [
                {
                    "name": v.get("name", ""),
                    "location": v.get("location", ""),
                    "sku": v.get("sku", ""),
                    "power_state": v.get("power_state", ""),
                    "ip_count": v.get("ip_count", 0),
                    "ip_monthly_cost": v.get("ip_monthly_cost", 0),
                    "monthly_compute_cost": v.get("monthly_compute_cost", 0),
                    "free_hours_covered": v.get("free_hours_covered", 0),
                    "rate_source": v.get("rate_source", ""),
                }
                for v in (budget_analysis.get("vm_breakdown") or [])
                if not v.get("simulated")
            ],
        }
        return jsonify(
            location=location,
            currency=plan_curr,
            currency_symbol=planner.currency_symbol(plan_curr),
            allowed_locations=allowed_locs,
            is_full_region=is_full_region,
            policy_allowed=is_full_region or (location in allowed_locs),
            quotas=availability.get("quotas") or [],
            quota_summary=quota_summary,
            prices_missing=not live_prices and not spot_prices,
            budget=budget_payload,
            skus=curated_rows,
            spot_bargains=spot_bargains[:60],
            other_skus=other_skus[:90],
        )
    except Exception as error:
        return jsonify(error=friendly_error_message(error, context="检查区域可开机型与配额失败")), 502


@app.route("/account/<int:credential_id>/scan-allowed-regions")
@login_required
def scan_allowed_regions(credential_id):
    record = Credential.query.get_or_404(credential_id)
    plan_obj = get_or_create_plan(record.id)
    force_refresh = request.args.get("refresh") == "1"
    if not plan_obj.allowed_locations or force_refresh:
        try:
            sync_allowed_locations_for_record(record, plan_obj, force=force_refresh)
        except Exception:
            pass
    plan_dict = plan_to_dict(plan_obj)
    plan_curr = plan_dict.get("currency", "USD")
    allowed = plan_dict.get("allowed_locations") or []
    is_full_region = not bool(allowed)
    valid_locs = dict(VM_LOCATIONS)
    if is_full_region:
        raw_regions = (request.args.get("regions") or "").strip()
        custom_regions = [r.strip() for r in raw_regions.split(",") if r.strip() in valid_locs]
        target_regions = (custom_regions or list(HOT_FULL_REGION_LOCATIONS))[:6]
    else:
        target_regions = allowed[:5]

    labels = valid_locs
    focus_skus = tuple(planner.SKU_CATALOG.keys())

    def _scan_one(loc):
        avail = get_cached_region_availability(record, loc, force_refresh=force_refresh)
        skus_map = avail.get("skus") or {}
        cores_quota = next((q for q in avail.get("quotas") or [] if q["name"] == "cores"), None)
        max_vcpus = min(32, max(0, int(cores_quota["remaining"]))) if cores_quota else 4
        bundle = _planner_l2_load(planner.price_bundle_key(loc, plan_curr), 30 * 86400) or {}
        cheap_map = bundle.get("cheap") or {}
        spot_map = bundle.get("spot") or {}
        has_price_bundle = bool(cheap_map or spot_map)
        spot_cap = planner.spot_hourly_ceiling(plan_curr)
        other_avail_count = sum(
            1 for name, info in skus_map.items()
            if name not in planner.SKU_CATALOG
            and info.get("available")
            and 1 <= info.get("vcpus", 0) <= max_vcpus
            and (not has_price_bundle or name in cheap_map or (name in spot_map and float(spot_map[name] or 0) <= spot_cap))
        )
        misses = _load_region_stock_misses(loc)
        return {
            "location": loc,
            "label": labels.get(loc, loc),
            "cores_remaining": cores_quota["remaining"] if cores_quota else None,
            "cores_limit": cores_quota["limit"] if cores_quota else None,
            "skus": {s: bool((skus_map.get(s) or {}).get("available")) for s in focus_skus},
            "stock_missed_skus": {s: bool(f"{s}|ondemand" in misses) for s in focus_skus},
            "other_avail_count": other_avail_count,
            "has_any": any((skus_map.get(s) or {}).get("available") for s in focus_skus) or other_avail_count > 0,
        }

    def _scan_with_context(loc):
        with app.app_context():
            return _scan_one(loc)

    try:
        rows = []
        if target_regions:
            rows.append(_scan_one(target_regions[0]))
        if len(target_regions) > 1:
            with ThreadPoolExecutor(max_workers=min(3, len(target_regions) - 1)) as scan_pool:
                rows.extend(scan_pool.map(_scan_with_context, target_regions[1:]))
    except pacing.CloudBusy:
        raise
    except Exception as error:
        return jsonify(error=friendly_error_message(error, context="查询允许区域配额失败")), 502
    return jsonify(regions=rows, focus_skus=list(focus_skus), is_full_region=is_full_region)


@app.route("/api/retail-prices")
@login_required
def api_retail_prices():
    location = (request.args.get("location") or "eastasia").strip()
    if location not in dict(VM_LOCATIONS):
        return jsonify(error="无效的区域代码"), 400
    currency = planner.normalize_currency(request.args.get("currency"))
    prices = (
        planner.fetch_retail_vm_prices(location)
        if currency == "USD"
        else planner.fetch_retail_vm_prices(location, currency_code=currency)
    )
    return jsonify(location=location, currency=currency, prices=prices)


@app.route("/planner")
@login_required
def cost_planner():
    credentials = Credential.query.order_by(Credential.account).all()
    selected_id = request.args.get("credential_id", "").strip()
    if selected_id and not re.fullmatch(r"[0-9]{1,18}", selected_id):
        abort(400)
    selected_credential = (Credential.query.get_or_404(int(selected_id)) if selected_id
                           else next(iter(credentials), None))
    return render_template(
        "planner.html",
        credentials=credentials,
        selected_credential=selected_credential,
    )


@app.route("/planner/data")
@login_required
def planner_data():
    credential_id = request.args.get("credential_id", "").strip()
    force_refresh = request.args.get("refresh") == "1"
    if credential_id and not re.fullmatch(r"[0-9]{1,18}", credential_id):
        return jsonify(error="无效订阅"), 400
    if credential_id:
        records = [Credential.query.get_or_404(int(credential_id))]
    else:
        records = Credential.query.order_by(Credential.account).all()

    results = []
    for record in records:
        plan = plan_to_dict(get_or_create_plan(record.id))
        vms, inv, snapshot = resource_snapshot(record)
        fetch_error = None
        if force_refresh:
            try:
                vms = get_cached_vm_list(record, user_vm_cache_days(), force_refresh=True)
                inv = get_cached_inventory(record, force_refresh=True)
            except Exception as error:
                fetch_error = friendly_error_message(error, context=f"读取账号 {record.id} 资源失败")
            _, _, snapshot = resource_snapshot(record)
        vms = vms or []
        cost_actual = cached_actual_cost_snapshot(record)
        analysis = planner.analyze_subscription_cost(vms, inv, plan,
            regional=planner.regional_prices(vms, cache_only=not force_refresh or bool(fetch_error), currency_code=plan["currency"]),
            bill_snapshot=cost_actual)
        if fetch_error or snapshot["missing"] or snapshot["expired"] or (inv or {}).get("errors"):
            planner.mark_incomplete(analysis, "资源快照不完整或已过期，请点击「同步资源与单价」核对。")
        results.append({
            "credential_id": record.id,
            "account": record.account,
            "subscription_id": record.subscription_id,
            "auth_type": getattr(record, "auth_type", "service_principal"),
            "plan": {
                **plan,
                "balance_updated_at": format_local_datetime(plan["balance_updated_at"]),
            },
            "analysis": analysis,
            "cost_actual": cost_actual,
            "cleanup_impact": _load_cleanup_impact(record.id),
            "snapshot": snapshot,
            "vms": vms,
            "inventory": inv or {"disks": [], "ips": [], "errors": []},
            "error": fetch_error,
        })
    return jsonify(accounts=results, fx=planner.fetch_fx_rates(use_network=force_refresh))


@app.route("/account/<int:credential_id>/plan", methods=["POST"])
@login_required
def save_subscription_plan(credential_id):
    Credential.query.get_or_404(credential_id)
    plan = get_or_create_plan(credential_id)
    payload = request.get_json(silent=True) or request.form

    def _float(key, default, minimum=0.0, maximum=100000.0):
        try:
            val = float(payload.get(key, default))
            return min(maximum, max(minimum, val)) if isfinite(val) else default
        except (TypeError, ValueError, OverflowError):
            return default

    def _int(key, default, minimum=0, maximum=1000):
        try:
            val = int(payload.get(key, default))
            return min(maximum, max(minimum, val)) if isfinite(val) else default
        except (TypeError, ValueError, OverflowError):
            return default

    plan.plan_type = str(payload.get("plan_type") or plan.plan_type)[:32]
    if "currency" in payload and payload.get("currency"):
        raw_curr = str(payload.get("currency")).strip().upper()
        if not re.fullmatch(r"[A-Z]{3}", raw_curr):
            return jsonify(error="无效的币种代码"), 400
        if payload.get("convert_amounts") and "credit_balance" not in payload:
            apply_plan_currency(plan, raw_curr, convert_amounts=True)
        elif raw_curr != getattr(plan, "currency", "USD") and "public_ip_hourly_rate" not in payload and "disk_64_monthly_rate" not in payload:
            apply_plan_currency(plan, raw_curr)
        else:
            plan.currency = raw_curr
    new_balance = _float("credit_balance", plan.credit_balance)
    if "credit_balance" in payload and (abs(new_balance - plan.credit_balance) > 1e-6 or payload.get("recalibrate")):
        plan.balance_updated_at = datetime.utcnow()
        plan.balance_confirmed = True
    plan.credit_balance = new_balance
    reset_date = str(payload.get("reset_date", plan.reset_date) or "").strip()[:16]
    if reset_date:
        try:
            datetime.strptime(reset_date, "%Y-%m-%d")
            plan.reset_date = reset_date
        except ValueError:
            return jsonify(error="重置/到期日期格式需为 YYYY-MM-DD"), 400
    else:
        plan.reset_date = ""

    if "free_until" in payload:
        plan.free_until = str(payload["free_until"] or "").strip()
        if plan.free_until:
            try:
                plan.free_until = datetime.strptime(plan.free_until, "%Y-%m-%d").date().isoformat()
            except ValueError:
                return jsonify(error="免费权益截止日格式无效"), 400
    raw_enable = payload.get("enable_free_tier", plan.enable_free_tier)
    if isinstance(raw_enable, str):
        plan.enable_free_tier = raw_enable.lower() not in {"0", "false", "no", "off", ""}
    else:
        plan.enable_free_tier = bool(raw_enable)

    plan.free_compute_hours = _float("free_compute_hours", plan.free_compute_hours, 0.0, 10000.0)
    plan.free_compute_skus = str(payload.get("free_compute_skus", plan.free_compute_skus) or "")[:500]
    plan.free_disks_count = _int("free_disks_count", plan.free_disks_count, 0, 100)
    plan.free_disk_max_gb = _int("free_disk_max_gb", plan.free_disk_max_gb, 0, 4096)
    plan.public_ip_hourly_rate = _float("public_ip_hourly_rate", plan.public_ip_hourly_rate, 0.0, 10.0)
    plan.disk_64_monthly_rate = _float("disk_64_monthly_rate", plan.disk_64_monthly_rate, 0.0, 500.0)
    plan.extra_monthly_budget = _float("extra_monthly_budget", plan.extra_monthly_budget, 0.0, 10000.0)
    plan.safety_reserve = _float("safety_reserve", getattr(plan, "safety_reserve", 5.0), 0.0, 100.0)

    if "sku_rate_overrides" in payload:
        overrides = planner.parse_overrides(payload.get("sku_rate_overrides"))
        clean_overrides = {}
        for k, v in overrides.items():
            try:
                num = float(v)
                if isfinite(num) and num >= 0:
                    clean_overrides[str(k)] = num
            except (TypeError, ValueError):
                continue
        plan.sku_rate_overrides = json.dumps(clean_overrides, ensure_ascii=False)

    db.session.commit()
    return jsonify(ok=True, plan={
        **plan_to_dict(plan),
        "balance_updated_at": format_local_datetime(plan.balance_updated_at),
    })


@app.route("/account/<int:credential_id>/sync-credit", methods=["POST"])
@login_required
def sync_education_credit(credential_id):
    record = Credential.query.get_or_404(credential_id)
    credential = azure_credential(record)
    try:
        grant = azure_auth.discover_education_grant(credential, record.subscription_id)
    finally:
        if hasattr(credential, "close"):
            credential.close()

    if not grant or not grant.get("ok"):
        fallback_detail = (grant or {}).get("detail") or "未从 Microsoft.Education 接口获取到学生余额"
        if getattr(record, "auth_type", "service_principal") != "device_token":
            fallback_detail = "当前为服务主体凭据，无权读租户级学生余额；请改用微软设备码登录或按官网余额手动填入。"
        return jsonify(
            ok=False,
            message=fallback_detail,
            candidates=(grant or {}).get("candidates") or [],
        ), 200

    plan = get_or_create_plan(record.id)
    try:
        sync_allowed_locations_for_record(record, plan)
    except Exception:
        pass
    amount = grant.get("remaining_amount")
    grant_curr = planner.normalize_currency(grant.get("currency")) if grant.get("currency") else ""
    if (amount is None or not grant_curr
            or str(grant.get("subscription_id") or "").lower() != record.subscription_id.lower()):
        return jsonify(ok=False, message="未找到对应订阅的剩余赠金额度，请在微软门户核对。")
    try:
        amount = float(amount)
        if not isfinite(amount) or amount < 0:
            raise ValueError
    except (ValueError, TypeError, OverflowError):
        return jsonify(ok=False, message="赠金余额格式异常，未覆盖当前余额。")
    apply_plan_currency(plan, grant_curr)
    plan.credit_balance = amount
    plan.balance_confirmed = True
    plan.balance_updated_at = datetime.utcnow()
    if grant.get("expiration_date"):
        plan.reset_date = grant["expiration_date"]
    _apply_grant_history_metadata(plan, grant)
    db.session.commit()
    sym = planner.currency_symbol(plan.currency)
    return jsonify(
        ok=True,
        grant=grant,
        message=f"已从 Microsoft.Education 同步：剩余 {sym}{plan.credit_balance:.2f} ({plan.currency})" + (f"，到期日 {plan.reset_date}" if plan.reset_date else ""),
    )


@app.route("/planner/simulate", methods=["POST"])
@login_required
def planner_simulate():
    return extra_routes.handle_planner_simulate(sys.modules[__name__])


@app.route("/account/<int:credential_id>/disk/delete", methods=["POST"])
@login_required
def delete_orphan_disk(credential_id):
    record = Credential.query.get_or_404(credential_id)
    resource_group = (request.form.get("resource_group") or "").strip()
    disk_name = (request.form.get("disk_name") or "").strip()
    if not RESOURCE_GROUP_PATTERN.fullmatch(resource_group) or not security_policy.valid_azure_resource_name(disk_name):
        abort(400)
    log_id = authorize_removal(
        record, resource=f"{resource_group}/{disk_name}",
        params={"resource_group": resource_group, "disk_name": disk_name}, op_name="disk_delete",
    )
    if log_id is None:
        queue_operation(
            record,
            "删除孤儿磁盘",
            f"{resource_group}/{disk_name}",
            fleet.delete_unattached_disk,
            (resource_group, disk_name),
        )
    flash(f"已提交删除未挂载磁盘 {disk_name} 的任务")
    return redirect(safe_next_url(url_for("fleet_overview")))


@app.route("/account/<int:credential_id>/ip/delete", methods=["POST"])
@login_required
def delete_orphan_ip(credential_id):
    record = Credential.query.get_or_404(credential_id)
    resource_group = (request.form.get("resource_group") or "").strip()
    ip_name = (request.form.get("ip_name") or "").strip()
    if not RESOURCE_GROUP_PATTERN.fullmatch(resource_group) or not security_policy.valid_azure_resource_name(ip_name):
        abort(400)
    log_id = authorize_removal(
        record, resource=f"{resource_group}/{ip_name}",
        params={"resource_group": resource_group, "ip_name": ip_name}, op_name="ip_delete",
    )
    if log_id is None:
        queue_operation(
            record,
            "删除闲置公网 IP",
            f"{resource_group}/{ip_name}",
            fleet.delete_unattached_ip,
            (resource_group, ip_name),
        )
    flash(f"已提交删除闲置公网 IP {ip_name} 的任务")
    return redirect(safe_next_url(url_for("fleet_overview")))


import audit_labels
import telegram_alerts
import reconcile

executor_client = executor_service.ExecutorClient.from_env()
admin_security.install(sys.modules[__name__])
security_policy.install(sys.modules[__name__])
panel_migration.install(sys.modules[__name__])
telegram_alerts.install(sys.modules[__name__])
ensure_database_schema()


_recovery_pending = True


@app.before_request
def resume_read_only_checks():
    global _recovery_pending
    if _recovery_pending and current_user.is_authenticated:
        with operation_lock:
            if _recovery_pending:
                _recovery_pending = False
                if db.session.query(TaskBinding.id).join(OperationLog, TaskBinding.id == OperationLog.id).filter(
                        OperationLog.status == "中断", TaskBinding.checked_at.is_(None)).first():
                    task_executor.submit(reconcile.schedule, sys.modules[__name__])


if __name__ == "__main__":
    app.run(port=18888, host="127.0.0.1")
