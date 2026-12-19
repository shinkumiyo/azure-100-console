"""Isolated outbound rate gates per Azure API domain with optional SQLite VPS persistence."""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from math import ceil
import sqlite3
from threading import Lock
import time

import requests
from azure.core.pipeline.transport import RequestsTransport


class CloudBusy(RuntimeError):
    pass


_sqlite_path = None
_sqlite_lock = Lock()


def configure_sqlite(db_path):
    """Enable SQLite-backed rate-gate sharing across Gunicorn workers and VPS restarts."""
    global _sqlite_path
    with _sqlite_lock:
        _sqlite_path = db_path or None
        if _sqlite_path:
            conn = sqlite3.connect(_sqlite_path, timeout=5.0, isolation_level=None)
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("PRAGMA busy_timeout=5000")
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS rate_gate_state ("
                    "name TEXT PRIMARY KEY, "
                    "next_call REAL NOT NULL DEFAULT 0, "
                    "resume_at REAL NOT NULL DEFAULT 0)"
                )
            finally:
                conn.close()


class RequestGate:
    def __init__(self, spacing=0.8, name="default", sqlite_path=None):
        self.spacing = spacing
        self.name = name
        self._local_sqlite_path = sqlite_path
        self.lock = Lock()
        self.next_call = 0.0
        self.resume_at = 0.0

    def _db_path(self):
        return self._local_sqlite_path if self._local_sqlite_path is not None else _sqlite_path

    def status(self):
        db_path = self._db_path()
        if db_path:
            now = time.time()
            conn = sqlite3.connect(db_path, timeout=5.0)
            try:
                row = conn.execute("SELECT resume_at FROM rate_gate_state WHERE name = ?", (self.name,)).fetchone()
                if row and row[0] > now:
                    return max(0, ceil(row[0] - now))
                return 0
            finally:
                conn.close()
        now = time.monotonic()
        with self.lock:
            return max(0, ceil(self.resume_at - now)) if self.resume_at > now else 0

    def _acquire_slot_sqlite(self, db_path):
        now = time.time()
        conn = sqlite3.connect(db_path, timeout=5.0, isolation_level=None)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT OR IGNORE INTO rate_gate_state (name, next_call, resume_at) VALUES (?, 0, 0)",
                (self.name,),
            )
            next_call, resume_at = conn.execute(
                "SELECT next_call, resume_at FROM rate_gate_state WHERE name = ?",
                (self.name,),
            ).fetchone()
            if resume_at > now:
                conn.execute("ROLLBACK")
                raise CloudBusy(f"微软接口冷却中，{ceil(resume_at - now)} 秒后再试")
            scheduled = max(now, float(next_call or 0.0))
            wait_seconds = max(0.0, scheduled - now)
            conn.execute(
                "UPDATE rate_gate_state SET next_call = ? WHERE name = ?",
                (scheduled + self.spacing, self.name),
            )
            conn.execute("COMMIT")
            return wait_seconds
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()

    def _record_cooldown_sqlite(self, db_path, cooldown):
        resume_at = time.time() + cooldown
        conn = sqlite3.connect(db_path, timeout=5.0, isolation_level=None)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO rate_gate_state (name, next_call, resume_at) VALUES (?, 0, ?) "
                "ON CONFLICT(name) DO UPDATE SET resume_at = MAX(resume_at, excluded.resume_at)",
                (self.name, resume_at),
            )
            conn.execute("COMMIT")
        finally:
            conn.close()

    def send(self, send, *args, **kwargs):
        db_path = self._db_path()
        if db_path:
            wait_seconds = self._acquire_slot_sqlite(db_path)
        else:
            with self.lock:
                now = time.monotonic()
                if self.resume_at > now:
                    raise CloudBusy(f"微软接口冷却中，{ceil(self.resume_at - now)} 秒后再试")
                scheduled = max(now, self.next_call)
                wait_seconds = max(0.0, scheduled - now)
                self.next_call = scheduled + self.spacing

        # Sleep and perform network I/O outside locks/transactions.
        if wait_seconds > 0:
            time.sleep(wait_seconds)
            # Another request may have received a throttle response while we waited.
            remaining = self.status()
            if remaining:
                raise CloudBusy(f"微软接口冷却中，{remaining} 秒后再试")

        response = send(*args, **kwargs)
        if response.status_code in (429, 503):
            value = response.headers.get("Retry-After", "")
            try:
                delay = float(value)
            except (ValueError, TypeError):
                try:
                    delay = (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds()
                except (ValueError, TypeError, OverflowError):
                    delay = 0
            try:
                milliseconds = float(response.headers.get("x-ms-retry-after-ms", 0))
            except (ValueError, TypeError):
                milliseconds = 0
            cooldown = max(30, delay, milliseconds / 1000)
            if db_path:
                self._record_cooldown_sqlite(db_path, cooldown)
            else:
                with self.lock:
                    self.resume_at = max(self.resume_at, time.monotonic() + cooldown)
        return response


management = RequestGate(spacing=0.8, name="management")
billing = RequestGate(spacing=2.0, name="billing")
retail = RequestGate(spacing=0.45, name="retail")


class ManagementTransport(RequestsTransport):
    def send(self, request, **kwargs):
        return management.send(super().send, request, **kwargs)


def sdk_options():
    return dict(transport=ManagementTransport(), retry_total=0, polling_interval=30)


class ManagementSession(requests.Session):
    def request(self, method, url, **kwargs):
        return management.send(super().request, method, url, **kwargs)


class BillingSession(requests.Session):
    def request(self, method, url, **kwargs):
        return billing.send(super().request, method, url, **kwargs)
