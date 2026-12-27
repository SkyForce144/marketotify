from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .models import IncomingMessage
from .security import secure_chmod


def _now() -> float:
    return time.time()


class Database:
    """SQLite-хранилище: дедупликация, outbox-очередь, курсоры, здоровье, ошибки."""

    def __init__(self, path: str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # RLock: публичные методы могут вызывать друг друга (stats -> paused -> get_meta).
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=15000")
        self._init_schema()
        secure_chmod(str(self.path))

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY, value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS seen_events (
                    event_key TEXT PRIMARY KEY,
                    marketplace TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    chat_id TEXT NOT NULL,
                    message_id TEXT NOT NULL,
                    sender_name TEXT,
                    first_seen_at REAL NOT NULL,
                    notified_at REAL
                );
                CREATE TABLE IF NOT EXISTS outbox (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_key TEXT UNIQUE,
                    kind TEXT NOT NULL,
                    marketplace TEXT,
                    payload TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    next_attempt_at REAL NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    telegram_message_id INTEGER,
                    last_error TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_outbox_due
                    ON outbox(status, next_attempt_at, created_at);
                CREATE TABLE IF NOT EXISTS slack_outbox (
                    event_key TEXT PRIMARY KEY,
                    marketplace TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    next_attempt_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    last_error TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_slack_outbox_due
                    ON slack_outbox(status, next_attempt_at);
                CREATE TABLE IF NOT EXISTS chat_cursors (
                    marketplace TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    chat_id TEXT NOT NULL,
                    last_message_id TEXT,
                    last_message_at REAL,
                    shortcut_text TEXT,
                    shortcut_time TEXT,
                    baseline_done INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (marketplace, account_id, chat_id)
                );
                CREATE TABLE IF NOT EXISTS health (
                    marketplace TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    last_ok_at REAL,
                    last_error_at REAL,
                    last_error TEXT,
                    consecutive_errors INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS errors (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    marketplace TEXT,
                    stage TEXT NOT NULL,
                    message TEXT NOT NULL,
                    at REAL NOT NULL
                );
                """
            )
            self._conn.commit()

    # --- meta ---
    def get_meta(self, key: str, default: str | None = None) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return row["value"] if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
            self._conn.commit()

    @property
    def paused(self) -> bool:
        return self.get_meta("paused", "0") == "1"

    def set_paused(self, value: bool) -> None:
        self.set_meta("paused", "1" if value else "0")

    # --- seen / outbox ---
    def accept_event(self, event: IncomingMessage, payload: dict[str, Any], *, slack_payload: dict[str, Any] | None = None) -> bool:
        """Атомарно: пометить seen + поставить в outbox. False, если уже был."""
        key = event.event_key
        with self._lock, self._conn:
            cur = self._conn.execute("SELECT 1 FROM seen_events WHERE event_key=?", (key,))
            if cur.fetchone():
                return False
            ts = _now()
            self._conn.execute(
                "INSERT INTO seen_events(event_key,marketplace,account_id,chat_id,message_id,sender_name,first_seen_at) VALUES(?,?,?,?,?,?,?)",
                (key, event.marketplace, event.account_id, event.chat_id, event.message_id, event.sender_name, ts),
            )
            self._conn.execute(
                "INSERT INTO outbox(event_key,kind,marketplace,payload,status,next_attempt_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                (key, "message", event.marketplace, json.dumps(payload, ensure_ascii=False), "queued", ts, ts, ts),
            )
            if slack_payload is not None:
                self._conn.execute(
                    "INSERT INTO slack_outbox(event_key,marketplace,payload,status,next_attempt_at,updated_at) VALUES(?,?,?,?,?,?)",
                    (key, event.marketplace, json.dumps(slack_payload, ensure_ascii=False), "queued", ts, ts),
                )
            self._conn.commit()
            return True

    def mark_seen(self, event: IncomingMessage) -> bool:
        """Отметить событие обработанным без уведомления (baseline/own/system)."""
        with self._lock:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO seen_events(event_key,marketplace,account_id,chat_id,message_id,sender_name,first_seen_at) VALUES(?,?,?,?,?,?,?)",
                (
                    event.event_key,
                    event.marketplace,
                    event.account_id,
                    event.chat_id,
                    event.message_id,
                    event.sender_name,
                    _now(),
                ),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def enqueue_alert(self, text: str, marketplace: str | None = None, url: str | None = None) -> int:
        """Служебное уведомление (ошибки авторизации, восстановление и т.п.)."""
        payload = {"text": text, "url": url, "kind": "alert"}
        ts = _now()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO outbox(event_key,kind,marketplace,payload,status,next_attempt_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                (None, "alert", marketplace, json.dumps(payload, ensure_ascii=False), "queued", ts, ts, ts),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def enqueue_test(self, text: str) -> int:
        payload = {"text": text, "kind": "test"}
        ts = _now()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO outbox(event_key,kind,marketplace,payload,status,next_attempt_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                (None, "test", None, json.dumps(payload, ensure_ascii=False), "queued", ts, ts, ts),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    # --- outbox lifecycle ---
    def claim_due(self, limit: int = 10, include_alerts: bool = True) -> list[dict[str, Any]]:
        """Забрать due-записи. Сообщения пропускаются при паузе; алерты — нет."""
        ts = _now()
        paused = self.paused
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM outbox WHERE status='queued' AND next_attempt_at<=? ORDER BY created_at, id LIMIT ?",
                (ts, limit * 3),
            ).fetchall()
            claimed: list[dict[str, Any]] = []
            for row in rows:
                kind = row["kind"]
                if paused and kind == "message":
                    continue
                if not include_alerts and kind != "message":
                    continue
                cur = self._conn.execute(
                    "UPDATE outbox SET status='sending', attempts=attempts+1, updated_at=? WHERE id=? AND status='queued'",
                    (ts, row["id"]),
                )
                if cur.rowcount:
                    item = dict(row)
                    item["attempts"] = row["attempts"] + 1
                    item["payload"] = json.loads(row["payload"])
                    claimed.append(item)
                if len(claimed) >= limit:
                    break
            self._conn.commit()
            return claimed

    def mark_sent(self, outbox_id: int, telegram_message_id: int | None, event_key: str | None) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE outbox SET status='sent', telegram_message_id=?, last_error=NULL, updated_at=? WHERE id=?",
                (telegram_message_id, _now(), outbox_id),
            )
            if event_key:
                self._conn.execute(
                    "UPDATE seen_events SET notified_at=? WHERE event_key=?", (_now(), event_key)
                )
            self._conn.commit()

    def reschedule(self, outbox_id: int, delay: float, error: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE outbox SET status='queued', next_attempt_at=?, last_error=?, updated_at=? WHERE id=?",
                (_now() + max(0.0, delay), error[:500], _now(), outbox_id),
            )
            self._conn.commit()

    def mark_unknown(self, outbox_id: int, error: str) -> None:
        """Неопределённый результат отправки: НЕ повторяем автоматически."""
        with self._lock:
            self._conn.execute(
                "UPDATE outbox SET status='unknown', last_error=?, updated_at=? WHERE id=?",
                (error[:500], _now(), outbox_id),
            )
            self._conn.commit()

    def mark_failed(self, outbox_id: int, error: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE outbox SET status='failed', last_error=?, updated_at=? WHERE id=?",
                (error[:500], _now(), outbox_id),
            )
            self._conn.commit()

    # --- Slack: отдельная очередь, никогда не повторяет Telegram ---
    def claim_slack_due(self) -> dict[str, Any] | None:
        if self.paused:
            return None
        now = _now()
        with self._lock:
            if float(self.get_meta("slack_not_before", "0") or "0") > now:
                return None
            row = self._conn.execute(
                "SELECT * FROM slack_outbox WHERE status='queued' AND next_attempt_at<=? ORDER BY next_attempt_at,event_key LIMIT 1",
                (now,),
            ).fetchone()
            if row is None:
                return None
            cur = self._conn.execute(
                "UPDATE slack_outbox SET status='sending',attempts=attempts+1,updated_at=? WHERE event_key=? AND status='queued'",
                (now, row["event_key"]),
            )
            self._conn.commit()
            if not cur.rowcount:
                return None
            item = dict(row)
            item["attempts"] += 1
            item["payload"] = json.loads(row["payload"])
            return item

    def finish_slack(self, key: str, status: str, error: str | None = None, delay: float = 0) -> None:
        if status not in {"queued", "sent", "unknown", "failed"}:
            raise ValueError("Invalid Slack outbox status")
        now = _now()
        with self._lock:
            self._conn.execute(
                "UPDATE slack_outbox SET status=?,last_error=?,next_attempt_at=?,updated_at=? WHERE event_key=? AND status='sending'",
                (status, (error or "")[:500], now + max(0, delay), now, key),
            )
            self._conn.commit()

    def slack_rate_limit(self, delay: float) -> None:
        self.set_meta("slack_not_before", str(_now() + max(1, delay)))

    def recover_slack_inflight(self) -> None:
        # Crash после отправки: нельзя знать доставилось ли, не дублируем.
        with self._lock:
            self._conn.execute(
                "UPDATE slack_outbox SET status='unknown',last_error='Прерванная отправка',updated_at=? WHERE status='sending'",
                (_now(),),
            )
            self._conn.commit()

    # --- cursors ---
    def get_cursor(self, marketplace: str, account_id: str, chat_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM chat_cursors WHERE marketplace=? AND account_id=? AND chat_id=?",
                (marketplace, account_id, chat_id),
            ).fetchone()
            return dict(row) if row else None

    def set_cursor(
        self,
        marketplace: str,
        account_id: str,
        chat_id: str,
        last_message_id: str | None = None,
        last_message_at: float | None = None,
        shortcut_text: str | None = None,
        shortcut_time: str | None = None,
        baseline_done: bool | None = None,
    ) -> None:
        with self._lock:
            existing = self._conn.execute(
                "SELECT * FROM chat_cursors WHERE marketplace=? AND account_id=? AND chat_id=?",
                (marketplace, account_id, chat_id),
            ).fetchone()
            if existing:
                self._conn.execute(
                    """UPDATE chat_cursors SET last_message_id=COALESCE(?,last_message_id),
                       last_message_at=COALESCE(?,last_message_at),
                       shortcut_text=COALESCE(?,shortcut_text),
                       shortcut_time=COALESCE(?,shortcut_time),
                       baseline_done=COALESCE(?,baseline_done), updated_at=?
                       WHERE marketplace=? AND account_id=? AND chat_id=?""",
                    (
                        last_message_id,
                        last_message_at,
                        shortcut_text,
                        shortcut_time,
                        (1 if baseline_done else 0) if baseline_done is not None else None,
                        _now(),
                        marketplace,
                        account_id,
                        chat_id,
                    ),
                )
            else:
                self._conn.execute(
                    """INSERT INTO chat_cursors(marketplace,account_id,chat_id,last_message_id,last_message_at,
                       shortcut_text,shortcut_time,baseline_done,updated_at) VALUES(?,?,?,?,?,?,?,?,?)""",
                    (
                        marketplace,
                        account_id,
                        chat_id,
                        last_message_id,
                        last_message_at,
                        shortcut_text,
                        shortcut_time,
                        1 if baseline_done else 0,
                        _now(),
                    ),
                )
            self._conn.commit()

    # --- health / errors / stats ---
    def set_health(
        self,
        marketplace: str,
        status: str,
        error: str | None = None,
        ok: bool = False,
    ) -> dict[str, Any] | None:
        prev = self.get_health(marketplace)
        ts = _now()
        with self._lock:
            if ok:
                self._conn.execute(
                    """INSERT INTO health(marketplace,status,last_ok_at,last_error_at,last_error,consecutive_errors,updated_at)
                       VALUES(?,?,?,NULL,NULL,0,?)
                       ON CONFLICT(marketplace) DO UPDATE SET status='ok', last_ok_at=excluded.last_ok_at,
                       last_error=NULL, consecutive_errors=0, updated_at=excluded.updated_at""",
                    (marketplace, "ok", ts, ts),
                )
            else:
                self._conn.execute(
                    """INSERT INTO health(marketplace,status,last_ok_at,last_error_at,last_error,consecutive_errors,updated_at)
                       VALUES(?,?,NULL,?,?,1,?)
                       ON CONFLICT(marketplace) DO UPDATE SET status=excluded.status,
                       last_error_at=excluded.last_error_at, last_error=excluded.last_error,
                       consecutive_errors=health.consecutive_errors+1, updated_at=excluded.updated_at""",
                    (marketplace, status, ts, (error or "")[:500], ts),
                )
            self._conn.commit()
        return prev

    def get_health(self, marketplace: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM health WHERE marketplace=?", (marketplace,)).fetchone()
            return dict(row) if row else None

    def all_health(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM health ORDER BY marketplace").fetchall()
            return [dict(r) for r in rows]

    def record_error(self, marketplace: str | None, stage: str, message: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO errors(marketplace,stage,message,at) VALUES(?,?,?,?)",
                (marketplace, stage, message[:1000], _now()),
            )
            self._conn.commit()

    def recent_errors(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM errors ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    def stats(self) -> dict[str, Any]:
        with self._lock:
            def count(sql: str, params: tuple = ()) -> int:
                row = self._conn.execute(sql, params).fetchone()
                return int(row[0]) if row else 0

            return {
                "seen_total": count("SELECT COUNT(*) FROM seen_events"),
                "seen_funpay": count("SELECT COUNT(*) FROM seen_events WHERE marketplace='funpay'"),
                "seen_playerok": count("SELECT COUNT(*) FROM seen_events WHERE marketplace='playerok'"),
                "outbox_queued": count("SELECT COUNT(*) FROM outbox WHERE status='queued'"),
                "outbox_sending": count("SELECT COUNT(*) FROM outbox WHERE status='sending'"),
                "outbox_sent": count("SELECT COUNT(*) FROM outbox WHERE status='sent'"),
                "outbox_unknown": count("SELECT COUNT(*) FROM outbox WHERE status='unknown'"),
                "outbox_failed": count("SELECT COUNT(*) FROM outbox WHERE status='failed'"),
                **{f"slack_{status}": count("SELECT COUNT(*) FROM slack_outbox WHERE status=?", (status,))
                   for status in ("queued", "sending", "sent", "unknown", "failed")},
                "paused": self.paused,
            }
