#!/usr/bin/env python3
"""Локальная диагностика JARVIS: метрики и транскрипт диалога.

Модуль намеренно не зависит от voice.py: его читают и ассистент, и пульт.
Хранилище — SQLite с правами 600; содержимое реплик перед записью
редактируется jarvis_guard, чтобы пароли/ключи не попадали в диагностику.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

HOME = Path.home()
DEFAULT_DB = Path(
    os.environ.get("JARVIS_METRICS_DB")
    or (HOME / ".jarvis_metrics.sqlite")).expanduser()
KEEP_DAYS = 30
MAX_SAMPLES = 6000
MAX_TRANSCRIPT = 600
_NAME_RE = re.compile(r"^[a-z0-9_]{1,48}$")
_ROLES = {"user", "assistant", "system"}

try:                                    # защитный слой есть в основном проекте
    import jarvis_guard
except Exception:                       # pragma: no cover - урезанная установка
    jarvis_guard = None


def _redact(text: str) -> str:
    value = " ".join(str(text or "").split())
    if not value:
        return ""
    if jarvis_guard is not None:
        try:
            value = jarvis_guard.redact(value)
        except Exception:               # noqa: BLE001
            pass
    return value[:4000]


class MetricsStore:
    """Небольшой журнал событий, не влияющий на работу ассистента."""

    def __init__(self, path: Path | str | None = None, enabled: bool = True):
        self.path = Path(path or DEFAULT_DB).expanduser()
        self.enabled = bool(enabled)
        self._lock = threading.RLock()
        self._writes = 0
        if self.enabled:
            self._init_db()

    # --- SQLite ---------------------------------------------------------
    def _secure_files(self) -> None:
        for suffix in ("", "-wal", "-shm"):
            try:
                os.chmod(Path(str(self.path) + suffix), 0o600)
            except OSError:
                pass

    @contextmanager
    def _db(self):
        with self._lock:
            conn = sqlite3.connect(str(self.path), timeout=8)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=8000")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
                self._secure_files()

    def _init_db(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as conn:
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.Error:
                pass
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS metric_samples (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    name TEXT NOT NULL,
                    value REAL NOT NULL DEFAULT 0,
                    meta TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS metric_samples_name
                    ON metric_samples(name, id DESC);
                CREATE TABLE IF NOT EXISTS counters (
                    name TEXT PRIMARY KEY,
                    value INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS transcript (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    role TEXT NOT NULL,
                    text TEXT NOT NULL,
                    session_id TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS transcript_time
                    ON transcript(id DESC);
            """)

    # --- запись ---------------------------------------------------------
    def metric(self, name: str, value: float = 0.0,
               meta: dict | str | None = None, now: float | None = None) -> None:
        if not self.enabled or not _NAME_RE.match(str(name or "")):
            return
        try:
            v = float(value)
        except (TypeError, ValueError):
            v = 0.0
        meta_text = ""
        if meta:
            try:
                meta_text = json.dumps(meta, ensure_ascii=False,
                                       default=str)[:1200]
            except Exception:               # noqa: BLE001
                meta_text = str(meta)[:1200]
            meta_text = _redact(meta_text)
        stamp = time.time() if now is None else float(now)
        with self._db() as conn:
            conn.execute(
                "INSERT INTO metric_samples(ts,name,value,meta) VALUES(?,?,?,?)",
                (stamp, str(name), v, meta_text))
        self._maybe_cleanup()

    def incr(self, name: str, by: int = 1,
             now: float | None = None) -> None:
        if not self.enabled or not _NAME_RE.match(str(name or "")):
            return
        stamp = time.time() if now is None else float(now)
        with self._db() as conn:
            conn.execute(
                "INSERT INTO counters(name,value,updated_at) VALUES(?,?,?) "
                "ON CONFLICT(name) DO UPDATE SET "
                "value=value+excluded.value, updated_at=excluded.updated_at",
                (str(name), int(by), stamp))
        self._maybe_cleanup()

    def transcript(self, role: str, text: str,
                   session_id: str = "", now: float | None = None) -> None:
        """Сохранить реплику; текст проходит через защиту от секретов."""
        if not self.enabled or role not in _ROLES:
            return
        value = _redact(text)
        if not value:
            return
        stamp = time.time() if now is None else float(now)
        with self._db() as conn:
            conn.execute(
                "INSERT INTO transcript(ts,role,text,session_id) "
                "VALUES(?,?,?,?)",
                (stamp, role, value, str(session_id or "")[:120]))
        self._maybe_cleanup()

    def _maybe_cleanup(self) -> None:
        self._writes += 1
        if self._writes % 40:
            return
        self._cleanup()

    def _cleanup(self) -> None:
        """Держим базу маленькой; диагностика не должна расти годами."""
        cutoff = time.time() - KEEP_DAYS * 86400
        try:
            with self._db() as conn:
                conn.execute("DELETE FROM metric_samples WHERE ts < ?",
                             (cutoff,))
                conn.execute("DELETE FROM transcript WHERE ts < ?", (cutoff,))
                conn.execute(
                    "DELETE FROM metric_samples WHERE id NOT IN "
                    "(SELECT id FROM metric_samples ORDER BY id DESC LIMIT ?)",
                    (MAX_SAMPLES,))
                conn.execute(
                    "DELETE FROM transcript WHERE id NOT IN "
                    "(SELECT id FROM transcript ORDER BY id DESC LIMIT ?)",
                    (MAX_TRANSCRIPT,))
        except sqlite3.Error:
            pass

    # --- чтение ---------------------------------------------------------
    @staticmethod
    def _summary(rows) -> dict:
        values = [float(r["value"]) for r in rows]
        if not values:
            return {"latest": None, "avg": None, "n": 0}
        return {
            "latest": round(values[0], 2),
            "avg": round(sum(values) / len(values), 2),
            "n": len(values),
        }

    def snapshot(self, transcript_limit: int = 40) -> dict:
        """Сводка для пульта. Никогда не отдаёт секреты из transcript."""
        if not self.enabled:
            return {"ok": True, "enabled": False, "metrics": {},
                    "counters": {}, "transcript": [], "last_errors": [],
                    "updated": time.time()}
        now = time.time()
        since = now - KEEP_DAYS * 86400
        limit = max(1, min(int(transcript_limit), 100))
        with self._db() as conn:
            rows = list(conn.execute(
                "SELECT ts,name,value,meta FROM metric_samples "
                "WHERE ts >= ? ORDER BY id DESC LIMIT 3000", (since,)))
            counter_rows = list(conn.execute(
                "SELECT name,value FROM counters ORDER BY name"))
            tr_rows = list(conn.execute(
                "SELECT ts,role,text FROM transcript ORDER BY id DESC "
                "LIMIT ?", (limit,)))
            error_rows = list(conn.execute(
                "SELECT ts,meta FROM metric_samples WHERE name='tool_error' "
                "AND ts >= ? ORDER BY id DESC LIMIT 6", (since,)))
        grouped: dict[str, list] = {}
        for row in rows:
            grouped.setdefault(row["name"], []).append(row)
        metrics = {name: self._summary(items)
                   for name, items in grouped.items()}
        errors = []
        for row in error_rows:
            try:
                meta = json.loads(row["meta"] or "{}")
            except (TypeError, ValueError):
                meta = {}
            errors.append({
                "ts": row["ts"],
                "tool": str(meta.get("tool") or "?"),
                "error": _redact(str(meta.get("error") or "")),
            })
        transcript = [
            {"ts": row["ts"], "role": row["role"], "text": row["text"]}
            for row in reversed(tr_rows)
        ]
        return {
            "ok": True,
            "enabled": True,
            "updated": now,
            "metrics": metrics,
            "counters": {row["name"]: int(row["value"])
                         for row in counter_rows},
            "transcript": transcript,
            "last_errors": errors,
        }


def snapshot(path: Path | str | None = None, transcript_limit: int = 40) -> dict:
    """Удобная обёртка для пульта."""
    return MetricsStore(path).snapshot(transcript_limit=transcript_limit)
