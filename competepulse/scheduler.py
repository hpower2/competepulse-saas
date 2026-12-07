"""Background worker thread for scheduled competitor checks and immediate Check Now execution."""

from __future__ import annotations

import threading
from typing import Any

from .alerts import dispatch_alerts
from .billing import get_active_license
from .db import Database
from .diff_engine import (
    compute_content_hash,
    compute_diff,
    extract_price_points,
    extract_tiers,
    html_to_clean_text,
)
from .fetcher import fetch_page
from .logging_util import error, info, warn


class MonitorScheduler:
    """Persistent background scheduler thread + on-demand check runner."""

    def __init__(
        self,
        db: Database,
        *,
        poll_interval: float = 30.0,
        allow_private: bool | None = None,
        base_url: str | None = None,
    ) -> None:
        self.db = db
        self.poll_interval = poll_interval
        self.allow_private = allow_private
        self.base_url = base_url
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._check_lock = threading.Lock()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="competepulse-scheduler", daemon=True)
        self._thread.start()
        info("scheduler", f"Background monitor worker started (poll_interval={self.poll_interval}s)")

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5.0)
            info("scheduler", "Background monitor worker stopped cleanly")

    @property
    def is_alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                due = self.db.get_due_monitors()
                for mon in due:
                    if self._stop_event.is_set():
                        break
                    self.check_monitor(mon["id"])
            except Exception as exc:
                error("scheduler", f"Scheduler loop error: {exc}")
            self._stop_event.wait(self.poll_interval)

    def check_monitor(self, monitor_id: int) -> dict[str, Any]:
        """Fetch a single monitor URL, persist snapshot, compute diff, and dispatch alerts."""
        with self._check_lock:
            mon = self.db.get_monitor(monitor_id)
            if not mon:
                raise LookupError(f"Monitor #{monitor_id} not found")

            info("scheduler", f"Checking monitor #{monitor_id}: {mon['competitor_name']} ({mon['url']})")
            try:
                fetch_res = fetch_page(
                    mon["url"],
                    etag=mon.get("etag"),
                    last_modified=mon.get("last_modified"),
                    allow_private=self.allow_private,
                )
            except Exception as exc:
                msg = str(exc)
                warn("scheduler", f"Monitor #{monitor_id} fetch error: {msg}")
                self.db.record_monitor_check(
                    monitor_id,
                    status_code=None,
                    error_msg=msg,
                    interval_seconds=mon["interval_seconds"],
                )
                return {"monitor_id": monitor_id, "status": "error", "error": msg, "changed": False}

            if fetch_res.not_modified:
                self.db.record_monitor_check(
                    monitor_id,
                    status_code=304,
                    etag=fetch_res.etag,
                    last_modified=fetch_res.last_modified,
                    error_msg=None,
                    interval_seconds=mon["interval_seconds"],
                )
                info("scheduler", f"Monitor #{monitor_id} unchanged (HTTP 304 Not Modified)")
                return {"monitor_id": monitor_id, "status": "not_modified", "http_status": 304, "changed": False}

            clean_text = html_to_clean_text(fetch_res.body)
            content_hash = compute_content_hash(clean_text)
            prices = extract_price_points(clean_text)
            tiers = extract_tiers(clean_text)

            prev_snap = self.db.get_latest_snapshot(monitor_id)

            self.db.record_monitor_check(
                monitor_id,
                status_code=fetch_res.status_code,
                etag=fetch_res.etag,
                last_modified=fetch_res.last_modified,
                error_msg=None,
                interval_seconds=mon["interval_seconds"],
            )

            # First baseline snapshot
            if prev_snap is None:
                snap = self.db.add_snapshot(
                    monitor_id,
                    content_hash=content_hash,
                    clean_text=clean_text,
                    prices=prices,
                    tiers=tiers,
                    http_status=fetch_res.status_code,
                    etag=fetch_res.etag,
                    last_modified=fetch_res.last_modified,
                    byte_length=fetch_res.byte_length,
                )
                info("scheduler", f"Monitor #{monitor_id} baseline captured (snapshot #{snap['id']}, {len(prices)} prices)")
                return {
                    "monitor_id": monitor_id,
                    "status": "baseline_captured",
                    "http_status": fetch_res.status_code,
                    "changed": False,
                    "snapshot": snap,
                }

            # Identical normalized text
            if prev_snap["content_hash"] == content_hash:
                info("scheduler", f"Monitor #{monitor_id} content hash unchanged")
                return {
                    "monitor_id": monitor_id,
                    "status": "unchanged",
                    "http_status": fetch_res.status_code,
                    "changed": False,
                }

            # Content changed -> store new snapshot + compute diff + alert
            new_snap = self.db.add_snapshot(
                monitor_id,
                content_hash=content_hash,
                clean_text=clean_text,
                prices=prices,
                tiers=tiers,
                http_status=fetch_res.status_code,
                etag=fetch_res.etag,
                last_modified=fetch_res.last_modified,
                byte_length=fetch_res.byte_length,
            )

            lic = get_active_license(self.db)
            allow_ai = bool(lic["plan_details"].get("allow_ai_summary"))

            diff_res = compute_diff(
                prev_snap["clean_text"],
                clean_text,
                old_prices=prev_snap["prices"],
                new_prices=prices,
                old_tiers=prev_snap["tiers"],
                new_tiers=tiers,
                monitor_tag=mon["tag"],
                competitor_name=mon["competitor_name"],
                monitor_label=mon["label"],
                enable_llm=allow_ai,
            )

            diff_record = self.db.add_diff(
                monitor_id,
                old_snapshot_id=prev_snap["id"],
                new_snapshot_id=new_snap["id"],
                severity=diff_res.severity,
                category=diff_res.category,
                summary_bullets=diff_res.summary_bullets,
                ai_summary=diff_res.ai_summary,
                unified_diff=diff_res.unified_diff,
                side_by_side=diff_res.side_by_side,
                added_lines=diff_res.added_lines,
                removed_lines=diff_res.removed_lines,
                price_changes=diff_res.price_changes,
            )

            deliveries = dispatch_alerts(
                self.db,
                diff_record,
                base_url=self.base_url,
                allow_private=self.allow_private,
            )
            info(
                "scheduler",
                f"Monitor #{monitor_id} CHANGE DETECTED: severity={diff_res.severity}, "
                f"diff=#{diff_record['id']}, alerts_sent={len(deliveries)}",
            )
            return {
                "monitor_id": monitor_id,
                "status": "changed",
                "http_status": fetch_res.status_code,
                "changed": True,
                "snapshot": new_snap,
                "diff": diff_record,
                "deliveries": deliveries,
            }
