"""SQLite WAL persistence layer for CompetePulse."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
import sqlite3
from typing import Any, Iterator

from .logging_util import info

VALID_TAGS = {"pricing", "changelog", "features", "terms"}
VALID_INTERVALS = {"hourly": 3600, "daily": 86400}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Database:
    """Thread-safe SQLite WAL database manager."""

    def __init__(self, db_path: str = "competepulse.db") -> None:
        self.db_path = db_path
        parent = os.path.dirname(os.path.abspath(db_path))
        if parent and not os.path.exists(parent):
            os.makedirs(parent, exist_ok=True)
        self._init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS monitors (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    competitor_name TEXT NOT NULL,
                    label TEXT NOT NULL,
                    url TEXT NOT NULL,
                    tag TEXT NOT NULL DEFAULT 'pricing',
                    interval_name TEXT NOT NULL DEFAULT 'daily',
                    interval_seconds INTEGER NOT NULL DEFAULT 86400,
                    paused INTEGER NOT NULL DEFAULT 0,
                    etag TEXT,
                    last_modified TEXT,
                    last_status_code INTEGER,
                    last_error TEXT,
                    last_checked_at TEXT,
                    next_check_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    monitor_id INTEGER NOT NULL REFERENCES monitors(id) ON DELETE CASCADE,
                    content_hash TEXT NOT NULL,
                    clean_text TEXT NOT NULL,
                    prices_json TEXT NOT NULL DEFAULT '[]',
                    tiers_json TEXT NOT NULL DEFAULT '[]',
                    http_status INTEGER NOT NULL DEFAULT 200,
                    etag TEXT,
                    last_modified TEXT,
                    byte_length INTEGER NOT NULL DEFAULT 0,
                    fetched_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_snapshots_monitor_time
                    ON snapshots(monitor_id, fetched_at DESC);

                CREATE TABLE IF NOT EXISTS diffs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    monitor_id INTEGER NOT NULL REFERENCES monitors(id) ON DELETE CASCADE,
                    old_snapshot_id INTEGER REFERENCES snapshots(id) ON DELETE SET NULL,
                    new_snapshot_id INTEGER NOT NULL REFERENCES snapshots(id) ON DELETE CASCADE,
                    severity TEXT NOT NULL,
                    category TEXT NOT NULL,
                    summary_bullets_json TEXT NOT NULL DEFAULT '[]',
                    ai_summary TEXT,
                    unified_diff TEXT NOT NULL,
                    side_by_side_json TEXT NOT NULL DEFAULT '[]',
                    added_lines INTEGER NOT NULL DEFAULT 0,
                    removed_lines INTEGER NOT NULL DEFAULT 0,
                    price_changes_json TEXT NOT NULL DEFAULT '[]',
                    alerted INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_diffs_created
                    ON diffs(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_diffs_severity
                    ON diffs(severity, created_at DESC);

                CREATE TABLE IF NOT EXISTS webhooks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    url TEXT NOT NULL,
                    min_severity TEXT NOT NULL DEFAULT 'MEDIUM',
                    telegram_chat_id TEXT,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS delivery_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    webhook_id INTEGER REFERENCES webhooks(id) ON DELETE SET NULL,
                    diff_id INTEGER REFERENCES diffs(id) ON DELETE CASCADE,
                    channel TEXT NOT NULL,
                    status TEXT NOT NULL,
                    http_status INTEGER,
                    error_message TEXT,
                    sent_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
        info("db", f"Initialized SQLite WAL database at {self.db_path}")

    # --- Settings / License ---

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, value, now),
            )

    # --- Monitors ---

    def create_monitor(
        self,
        competitor_name: str,
        label: str,
        url: str,
        tag: str = "pricing",
        interval_name: str = "daily",
    ) -> dict[str, Any]:
        tag = tag.lower().strip() if tag else "pricing"
        if tag not in VALID_TAGS:
            raise ValueError(f"Invalid tag '{tag}'. Must be one of: {', '.join(sorted(VALID_TAGS))}")
        interval_name = interval_name.lower().strip() if interval_name else "daily"
        if interval_name not in VALID_INTERVALS:
            raise ValueError(f"Invalid interval '{interval_name}'. Must be 'hourly' or 'daily'")

        now = utc_now_iso()
        interval_seconds = VALID_INTERVALS[interval_name]
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO monitors (
                    competitor_name, label, url, tag, interval_name, interval_seconds,
                    paused, next_check_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
                """,
                (competitor_name.strip(), label.strip(), url.strip(), tag, interval_name, interval_seconds, now, now, now),
            )
            monitor_id = cur.lastrowid
        return self.get_monitor(monitor_id)  # type: ignore[return-value]

    def list_monitors(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT m.*,
                       (SELECT COUNT(*) FROM snapshots s WHERE s.monitor_id = m.id) AS snapshot_count,
                       (SELECT COUNT(*) FROM diffs d WHERE d.monitor_id = m.id) AS diff_count,
                       (SELECT d.severity FROM diffs d WHERE d.monitor_id = m.id ORDER BY d.created_at DESC LIMIT 1) AS latest_severity,
                       (SELECT s.prices_json FROM snapshots s WHERE s.monitor_id = m.id ORDER BY s.fetched_at DESC LIMIT 1) AS latest_prices_json
                FROM monitors m
                ORDER BY m.created_at DESC, m.id DESC
                """
            ).fetchall()
        results = []
        for r in rows:
            item = dict(r)
            item["paused"] = bool(item["paused"])
            item["latest_prices"] = json.loads(item.pop("latest_prices_json") or "[]")
            results.append(item)
        return results

    def get_monitor(self, monitor_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM monitors WHERE id = ?", (monitor_id,)).fetchone()
            if not row:
                return None
            item = dict(row)
            item["paused"] = bool(item["paused"])
            return item

    def update_monitor(self, monitor_id: int, updates: dict[str, Any]) -> dict[str, Any] | None:
        existing = self.get_monitor(monitor_id)
        if not existing:
            return None

        allowed = {"competitor_name", "label", "url", "tag", "interval_name", "paused"}
        fields: list[str] = []
        params: list[Any] = []

        for key, val in updates.items():
            if key not in allowed:
                continue
            if key == "tag":
                val = str(val).lower().strip()
                if val not in VALID_TAGS:
                    raise ValueError(f"Invalid tag '{val}'")
            elif key == "interval_name":
                val = str(val).lower().strip()
                if val not in VALID_INTERVALS:
                    raise ValueError(f"Invalid interval '{val}'")
                fields.append("interval_seconds = ?")
                params.append(VALID_INTERVALS[val])
            elif key == "paused":
                val = 1 if bool(val) else 0
            else:
                val = str(val).strip()
            fields.append(f"{key} = ?")
            params.append(val)

        if not fields:
            return existing

        fields.append("updated_at = ?")
        params.append(utc_now_iso())
        params.append(monitor_id)

        with self.connect() as conn:
            conn.execute(f"UPDATE monitors SET {', '.join(fields)} WHERE id = ?", params)
        return self.get_monitor(monitor_id)

    def delete_monitor(self, monitor_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM monitors WHERE id = ?", (monitor_id,))
            return cur.rowcount > 0

    def get_due_monitors(self, now_iso: str | None = None) -> list[dict[str, Any]]:
        now = now_iso or utc_now_iso()
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM monitors
                WHERE paused = 0 AND (next_check_at IS NULL OR next_check_at <= ?)
                ORDER BY next_check_at ASC
                """,
                (now,),
            ).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            item["paused"] = bool(item["paused"])
            out.append(item)
        return out

    def record_monitor_check(
        self,
        monitor_id: int,
        *,
        status_code: int | None,
        etag: str | None = None,
        last_modified: str | None = None,
        error_msg: str | None = None,
        interval_seconds: int = 86400,
    ) -> None:
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        next_dt = datetime.fromtimestamp(now_dt.timestamp() + interval_seconds, tz=timezone.utc)
        next_iso = next_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE monitors
                SET last_status_code = ?,
                    etag = COALESCE(?, etag),
                    last_modified = COALESCE(?, last_modified),
                    last_error = ?,
                    last_checked_at = ?,
                    next_check_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (status_code, etag, last_modified, error_msg, now_iso, next_iso, now_iso, monitor_id),
            )

    # --- Snapshots ---

    def add_snapshot(
        self,
        monitor_id: int,
        *,
        content_hash: str,
        clean_text: str,
        prices: list[dict[str, Any]],
        tiers: list[str],
        http_status: int = 200,
        etag: str | None = None,
        last_modified: str | None = None,
        byte_length: int = 0,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO snapshots (
                    monitor_id, content_hash, clean_text, prices_json, tiers_json,
                    http_status, etag, last_modified, byte_length, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    monitor_id,
                    content_hash,
                    clean_text,
                    json.dumps(prices),
                    json.dumps(tiers),
                    http_status,
                    etag,
                    last_modified,
                    byte_length,
                    now,
                ),
            )
            snap_id = cur.lastrowid
        return self.get_snapshot(snap_id)  # type: ignore[return-value]

    def get_snapshot(self, snapshot_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM snapshots WHERE id = ?", (snapshot_id,)).fetchone()
            if not row:
                return None
            return self._hydrate_snapshot(dict(row))

    def get_latest_snapshot(self, monitor_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM snapshots WHERE monitor_id = ? ORDER BY id DESC LIMIT 1",
                (monitor_id,),
            ).fetchone()
            return self._hydrate_snapshot(dict(row)) if row else None

    def list_snapshots(self, monitor_id: int, limit: int = 50) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM snapshots WHERE monitor_id = ? ORDER BY id DESC LIMIT ?",
                (monitor_id, limit),
            ).fetchall()
        return [self._hydrate_snapshot(dict(r)) for r in rows]

    @staticmethod
    def _hydrate_snapshot(row: dict[str, Any]) -> dict[str, Any]:
        row["prices"] = json.loads(row.pop("prices_json") or "[]")
        row["tiers"] = json.loads(row.pop("tiers_json") or "[]")
        return row

    # --- Diffs ---

    def add_diff(
        self,
        monitor_id: int,
        *,
        old_snapshot_id: int | None,
        new_snapshot_id: int,
        severity: str,
        category: str,
        summary_bullets: list[str],
        ai_summary: str | None,
        unified_diff: str,
        side_by_side: list[dict[str, Any]],
        added_lines: int,
        removed_lines: int,
        price_changes: list[dict[str, Any]],
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO diffs (
                    monitor_id, old_snapshot_id, new_snapshot_id, severity, category,
                    summary_bullets_json, ai_summary, unified_diff, side_by_side_json,
                    added_lines, removed_lines, price_changes_json, alerted, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    monitor_id,
                    old_snapshot_id,
                    new_snapshot_id,
                    severity,
                    category,
                    json.dumps(summary_bullets),
                    ai_summary,
                    unified_diff,
                    json.dumps(side_by_side),
                    added_lines,
                    removed_lines,
                    json.dumps(price_changes),
                    now,
                ),
            )
            diff_id = cur.lastrowid
        return self.get_diff(diff_id)  # type: ignore[return-value]

    def get_diff(self, diff_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT d.*, m.competitor_name, m.label AS monitor_label, m.url AS monitor_url, m.tag AS monitor_tag
                FROM diffs d
                JOIN monitors m ON m.id = d.monitor_id
                WHERE d.id = ?
                """,
                (diff_id,),
            ).fetchone()
            return self._hydrate_diff(dict(row)) if row else None

    def list_diffs(
        self,
        *,
        severity: str | None = None,
        monitor_id: int | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if severity and severity.upper() in ("HIGH", "MEDIUM", "LOW"):
            clauses.append("d.severity = ?")
            params.append(severity.upper())
        if monitor_id is not None:
            clauses.append("d.monitor_id = ?")
            params.append(monitor_id)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT d.*, m.competitor_name, m.label AS monitor_label, m.url AS monitor_url, m.tag AS monitor_tag
                FROM diffs d
                JOIN monitors m ON m.id = d.monitor_id
                {where}
                ORDER BY d.id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [self._hydrate_diff(dict(r)) for r in rows]

    def mark_diff_alerted(self, diff_id: int) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE diffs SET alerted = 1 WHERE id = ?", (diff_id,))

    @staticmethod
    def _hydrate_diff(row: dict[str, Any]) -> dict[str, Any]:
        row["summary_bullets"] = json.loads(row.pop("summary_bullets_json") or "[]")
        row["side_by_side"] = json.loads(row.pop("side_by_side_json") or "[]")
        row["price_changes"] = json.loads(row.pop("price_changes_json") or "[]")
        row["alerted"] = bool(row["alerted"])
        return row

    # --- Price History ---

    def get_price_history(self, monitor_id: int | None = None, limit: int = 100) -> list[dict[str, Any]]:
        params: list[Any] = []
        where = ""
        if monitor_id is not None:
            where = "WHERE s.monitor_id = ?"
            params.append(monitor_id)
        params.append(limit)
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT s.id AS snapshot_id, s.monitor_id, m.competitor_name, m.label AS monitor_label,
                       m.url AS monitor_url, s.prices_json, s.tiers_json, s.fetched_at
                FROM snapshots s
                JOIN monitors m ON m.id = s.monitor_id
                {where}
                ORDER BY s.id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            item["prices"] = json.loads(item.pop("prices_json") or "[]")
            item["tiers"] = json.loads(item.pop("tiers_json") or "[]")
            out.append(item)
        return out

    # --- Webhooks & Delivery Logs ---

    def create_webhook(
        self,
        *,
        name: str,
        channel: str,
        url: str,
        min_severity: str = "MEDIUM",
        telegram_chat_id: str | None = None,
    ) -> dict[str, Any]:
        channel = channel.lower().strip()
        if channel not in ("slack", "discord", "telegram", "json"):
            raise ValueError("channel must be one of: slack, discord, telegram, json")
        min_severity = min_severity.upper().strip()
        if min_severity not in ("HIGH", "MEDIUM", "LOW"):
            raise ValueError("min_severity must be HIGH, MEDIUM, or LOW")

        now = utc_now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO webhooks (name, channel, url, min_severity, telegram_chat_id, enabled, created_at)
                VALUES (?, ?, ?, ?, ?, 1, ?)
                """,
                (name.strip(), channel, url.strip(), min_severity, telegram_chat_id, now),
            )
            wh_id = cur.lastrowid
        return self.get_webhook(wh_id)  # type: ignore[return-value]

    def get_webhook(self, webhook_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM webhooks WHERE id = ?", (webhook_id,)).fetchone()
            if not row:
                return None
            item = dict(row)
            item["enabled"] = bool(item["enabled"])
            return item

    def list_webhooks(self, enabled_only: bool = False) -> list[dict[str, Any]]:
        where = "WHERE enabled = 1" if enabled_only else ""
        with self.connect() as conn:
            rows = conn.execute(f"SELECT * FROM webhooks {where} ORDER BY id DESC").fetchall()
        out = []
        for r in rows:
            item = dict(r)
            item["enabled"] = bool(item["enabled"])
            out.append(item)
        return out

    def delete_webhook(self, webhook_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM webhooks WHERE id = ?", (webhook_id,))
            return cur.rowcount > 0

    def log_delivery(
        self,
        *,
        webhook_id: int | None,
        diff_id: int | None,
        channel: str,
        status: str,
        http_status: int | None = None,
        error_message: str | None = None,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO delivery_logs (webhook_id, diff_id, channel, status, http_status, error_message, sent_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (webhook_id, diff_id, channel, status, http_status, error_message, utc_now_iso()),
            )

    def list_delivery_logs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM delivery_logs ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    # --- Dashboard Stats ---

    def get_stats(self) -> dict[str, Any]:
        with self.connect() as conn:
            total_monitors = conn.execute("SELECT COUNT(*) FROM monitors").fetchone()[0]
            active_monitors = conn.execute("SELECT COUNT(*) FROM monitors WHERE paused = 0").fetchone()[0]
            total_snapshots = conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0]
            total_diffs = conn.execute("SELECT COUNT(*) FROM diffs").fetchone()[0]
            high_diffs = conn.execute("SELECT COUNT(*) FROM diffs WHERE severity = 'HIGH'").fetchone()[0]
            medium_diffs = conn.execute("SELECT COUNT(*) FROM diffs WHERE severity = 'MEDIUM'").fetchone()[0]
            low_diffs = conn.execute("SELECT COUNT(*) FROM diffs WHERE severity = 'LOW'").fetchone()[0]
            total_webhooks = conn.execute("SELECT COUNT(*) FROM webhooks WHERE enabled = 1").fetchone()[0]
        return {
            "total_monitors": total_monitors,
            "active_monitors": active_monitors,
            "total_snapshots": total_snapshots,
            "total_diffs": total_diffs,
            "high_diffs": high_diffs,
            "medium_diffs": medium_diffs,
            "low_diffs": low_diffs,
            "active_webhooks": total_webhooks,
        }
