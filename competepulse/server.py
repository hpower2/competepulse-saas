"""Production ThreadingHTTPServer REST API & Dark-Mode Dashboard server for CompetePulse."""

from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import __version__
from .alerts import build_executive_digest
from .billing import check_monitor_quota, get_active_license, validate_and_activate_license
from .db import Database
from .logging_util import error, info
from .scheduler import MonitorScheduler
from .security import SSRFError, validate_url

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
MAX_REQUEST_BODY = 1024 * 512  # 512 KB


class CompetePulseServer(ThreadingHTTPServer):
    """HTTP server carrying shared Database and MonitorScheduler references."""

    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        db: Database,
        scheduler: MonitorScheduler,
        *,
        allow_private: bool | None = None,
    ) -> None:
        self.db = db
        self.scheduler = scheduler
        self.allow_private = allow_private
        super().__init__(server_address, CompetePulseRequestHandler)


class CompetePulseRequestHandler(BaseHTTPRequestHandler):
    server: CompetePulseServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Route HTTP access logs through our timestamped unbuffered logger
        info("http", f"{self.address_string()} {format % args}")

    # --- Helpers ---

    def _send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_text(self, text: str, content_type: str = "text/plain; charset=utf-8", status: int = 200) -> None:
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        if length > MAX_REQUEST_BODY:
            raise ValueError("Request body too large")
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object")
        return data

    # --- HTTP Verbs ---

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)

        try:
            if path in ("/", "/index.html"):
                index_path = os.path.join(STATIC_DIR, "index.html")
                with open(index_path, "r", encoding="utf-8") as fh:
                    self._send_text(fh.read(), "text/html; charset=utf-8")
                return

            if path == "/api/health":
                self._send_json({
                    "status": "ok",
                    "app": "CompetePulse",
                    "version": __version__,
                    "scheduler_alive": self.server.scheduler.is_alive,
                })
                return

            if path == "/api/stats":
                self._send_json({
                    "stats": self.server.db.get_stats(),
                    "license": get_active_license(self.server.db),
                })
                return

            if path == "/api/monitors":
                self._send_json({"monitors": self.server.db.list_monitors()})
                return

            m = re.match(r"^/api/monitors/(\d+)/snapshots$", path)
            if m:
                mon_id = int(m.group(1))
                self._send_json({"snapshots": self.server.db.list_snapshots(mon_id)})
                return

            m = re.match(r"^/api/monitors/(\d+)$", path)
            if m:
                mon = self.server.db.get_monitor(int(m.group(1)))
                if not mon:
                    self._send_json({"error": "Monitor not found"}, HTTPStatus.NOT_FOUND)
                    return
                self._send_json({"monitor": mon})
                return

            if path == "/api/diffs":
                sev = qs.get("severity", [None])[0]
                mon_id_raw = qs.get("monitor_id", [None])[0]
                mon_id = int(mon_id_raw) if mon_id_raw and mon_id_raw.isdigit() else None
                limit = min(int(qs.get("limit", ["50"])[0]), 200)
                self._send_json({"diffs": self.server.db.list_diffs(severity=sev, monitor_id=mon_id, limit=limit)})
                return

            m = re.match(r"^/api/diffs/(\d+)$", path)
            if m:
                diff = self.server.db.get_diff(int(m.group(1)))
                if not diff:
                    self._send_json({"error": "Diff not found"}, HTTPStatus.NOT_FOUND)
                    return
                self._send_json({"diff": diff})
                return

            if path == "/api/prices":
                mon_id_raw = qs.get("monitor_id", [None])[0]
                mon_id = int(mon_id_raw) if mon_id_raw and mon_id_raw.isdigit() else None
                self._send_json({"prices": self.server.db.get_price_history(monitor_id=mon_id)})
                return

            if path == "/api/digest":
                fmt = (qs.get("format", ["json"])[0] or "json").lower()
                digest = build_executive_digest(self.server.db)
                if fmt in ("md", "markdown"):
                    self._send_text(digest["markdown"], "text/markdown; charset=utf-8")
                    return
                self._send_json(digest)
                return

            if path == "/api/webhooks":
                self._send_json({"webhooks": self.server.db.list_webhooks()})
                return

            if path == "/api/deliveries":
                self._send_json({"deliveries": self.server.db.list_delivery_logs()})
                return

            if path == "/api/license":
                self._send_json(get_active_license(self.server.db))
                return

            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
        except Exception as exc:
            error("http", f"GET {path} error: {exc}")
            self._send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"

        try:
            if path == "/api/monitors":
                body = self._read_json_body()
                competitor_name = str(body.get("competitor_name", "")).strip()
                label = str(body.get("label", "")).strip()
                url = str(body.get("url", "")).strip()
                tag = str(body.get("tag", "pricing")).strip().lower()
                interval_name = str(body.get("interval_name", "daily")).strip().lower()

                if not competitor_name or not label or not url:
                    self._send_json({"error": "competitor_name, label, and url are required"}, HTTPStatus.BAD_REQUEST)
                    return

                check_monitor_quota(self.server.db, interval_name=interval_name)
                safe_url = validate_url(url, allow_private=self.server.allow_private)
                mon = self.server.db.create_monitor(
                    competitor_name=competitor_name,
                    label=label,
                    url=safe_url,
                    tag=tag,
                    interval_name=interval_name,
                )
                self._send_json({"monitor": mon}, HTTPStatus.CREATED)
                return

            m = re.match(r"^/api/monitors/(\d+)/check$", path)
            if m:
                mon_id = int(m.group(1))
                result = self.server.scheduler.check_monitor(mon_id)
                self._send_json(result)
                return

            if path == "/api/webhooks":
                body = self._read_json_body()
                name = str(body.get("name", "")).strip()
                channel = str(body.get("channel", "slack")).strip().lower()
                url = str(body.get("url", "")).strip()
                min_severity = str(body.get("min_severity", "MEDIUM")).strip().upper()
                chat_id = body.get("telegram_chat_id")
                if not name or not url:
                    self._send_json({"error": "name and url are required"}, HTTPStatus.BAD_REQUEST)
                    return
                safe_url = validate_url(url, allow_private=self.server.allow_private)
                wh = self.server.db.create_webhook(
                    name=name,
                    channel=channel,
                    url=safe_url,
                    min_severity=min_severity,
                    telegram_chat_id=str(chat_id).strip() if chat_id else None,
                )
                self._send_json({"webhook": wh}, HTTPStatus.CREATED)
                return

            if path == "/api/license/activate":
                body = self._read_json_body()
                key = str(body.get("license_key", "")).strip()
                lic = validate_and_activate_license(self.server.db, key)
                self._send_json(lic)
                return

            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
        except SSRFError as exc:
            self._send_json({"error": f"SSRF protection blocked URL: {exc}"}, HTTPStatus.BAD_REQUEST)
        except PermissionError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.PAYMENT_REQUIRED)
        except LookupError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.NOT_FOUND)
        except ValueError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            error("http", f"POST {path} error: {exc}")
            self._send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_PATCH(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"

        try:
            m = re.match(r"^/api/monitors/(\d+)$", path)
            if m:
                mon_id = int(m.group(1))
                body = self._read_json_body()
                if "url" in body:
                    body["url"] = validate_url(str(body["url"]), allow_private=self.server.allow_private)
                if body.get("interval_name") == "hourly":
                    lic = get_active_license(self.server.db)
                    if not lic["plan_details"]["allow_hourly"]:
                        raise PermissionError("Hourly checks require Starter ($49/mo) or Growth ($149/mo).")
                updated = self.server.db.update_monitor(mon_id, body)
                if not updated:
                    self._send_json({"error": "Monitor not found"}, HTTPStatus.NOT_FOUND)
                    return
                self._send_json({"monitor": updated})
                return

            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
        except SSRFError as exc:
            self._send_json({"error": f"SSRF protection blocked URL: {exc}"}, HTTPStatus.BAD_REQUEST)
        except PermissionError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.PAYMENT_REQUIRED)
        except ValueError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            error("http", f"PATCH {path} error: {exc}")
            self._send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"

        try:
            m = re.match(r"^/api/monitors/(\d+)$", path)
            if m:
                ok = self.server.db.delete_monitor(int(m.group(1)))
                if not ok:
                    self._send_json({"error": "Monitor not found"}, HTTPStatus.NOT_FOUND)
                    return
                self._send_json({"deleted": True})
                return

            m = re.match(r"^/api/webhooks/(\d+)$", path)
            if m:
                ok = self.server.db.delete_webhook(int(m.group(1)))
                if not ok:
                    self._send_json({"error": "Webhook not found"}, HTTPStatus.NOT_FOUND)
                    return
                self._send_json({"deleted": True})
                return

            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
        except Exception as exc:
            error("http", f"DELETE {path} error: {exc}")
            self._send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)


def create_server(
    host: str = "0.0.0.0",
    port: int = 8090,
    db_path: str = "competepulse.db",
    *,
    poll_interval: float = 30.0,
    start_scheduler: bool = True,
    allow_private: bool | None = None,
    base_url: str | None = None,
) -> CompetePulseServer:
    db = Database(db_path=db_path)
    scheduler = MonitorScheduler(
        db,
        poll_interval=poll_interval,
        allow_private=allow_private,
        base_url=base_url or f"http://{host}:{port}",
    )
    if start_scheduler:
        scheduler.start()
    return CompetePulseServer((host, port), db, scheduler, allow_private=allow_private)
