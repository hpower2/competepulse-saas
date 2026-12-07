"""Tests for multi-channel alert payloads, webhook dispatch, and Executive Digest."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import tempfile
import threading
import unittest

from competepulse.alerts import build_executive_digest, dispatch_alerts, format_alert_payload
from competepulse.db import Database


class TestAlertsAndDigest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(os.path.join(self.tmp.name, "alerts.db"))
        self.received: list[dict] = []

        received_ref = self.received

        class _Receiver(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                received_ref.append({"path": self.path, "body": body})
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")

        self.mock_server = HTTPServer(("127.0.0.1", 0), _Receiver)
        self.mock_port = self.mock_server.server_address[1]
        self.mock_thread = threading.Thread(target=self.mock_server.serve_forever, daemon=True)
        self.mock_thread.start()

    def tearDown(self):
        self.mock_server.shutdown()
        self.mock_server.server_close()
        self.tmp.cleanup()

    def _sample_diff(self, severity: str = "HIGH") -> dict:
        mon = self.db.create_monitor("Linear", "Pricing", "https://linear.app/pricing", tag="pricing")
        s1 = self.db.add_snapshot(mon["id"], content_hash="h1", clean_text="Pro $8/user", prices=[], tiers=[])
        s2 = self.db.add_snapshot(mon["id"], content_hash="h2", clean_text="Pro $12/user", prices=[], tiers=[])
        return self.db.add_diff(
            mon["id"],
            old_snapshot_id=s1["id"],
            new_snapshot_id=s2["id"],
            severity=severity,
            category="pricing_change",
            summary_bullets=["Price updated on Pro tier: $8/user -> $12/user (+50.0%)."],
            ai_summary=None,
            unified_diff="--- before\n+++ after\n-Pro $8/user\n+Pro $12/user",
            side_by_side=[],
            added_lines=1,
            removed_lines=1,
            price_changes=[],
        )

    def test_format_payloads_all_channels(self):
        diff = self._sample_diff("HIGH")
        slack = format_alert_payload("slack", diff)
        self.assertIn("blocks", slack)
        discord = format_alert_payload("discord", diff)
        self.assertIn("embeds", discord)
        tg = format_alert_payload("telegram", diff, telegram_chat_id="-100999")
        self.assertEqual(tg["chat_id"], "-100999")
        self.assertEqual(tg["parse_mode"], "HTML")
        js = format_alert_payload("json", diff)
        self.assertEqual(js["event"], "competitor.change_detected")
        self.assertEqual(js["severity"], "HIGH")

    def test_dispatch_respects_severity_and_logs_delivery(self):
        self.db.create_webhook(
            name="Slack Intel",
            channel="slack",
            url=f"http://127.0.0.1:{self.mock_port}/slack",
            min_severity="MEDIUM",
        )
        low_diff = self._sample_diff("LOW")
        res_low = dispatch_alerts(self.db, low_diff, allow_private=True)
        self.assertEqual(len(res_low), 0)
        self.assertEqual(len(self.received), 0)

        high_diff = self._sample_diff("HIGH")
        res_high = dispatch_alerts(self.db, high_diff, allow_private=True)
        self.assertEqual(len(res_high), 1)
        self.assertEqual(res_high[0]["status"], "delivered")
        self.assertEqual(len(self.received), 1)
        self.assertIn("blocks", self.received[0]["body"])
        self.assertTrue(self.db.get_diff(high_diff["id"])["alerted"])
        self.assertEqual(len(self.db.list_delivery_logs()), 1)

    def test_executive_digest_markdown_and_json(self):
        self._sample_diff("HIGH")
        digest = build_executive_digest(self.db)
        self.assertEqual(digest["counts"]["high"], 1)
        self.assertIn("# CompetePulse Executive Digest", digest["markdown"])
        self.assertIn("Linear", digest["markdown"])


if __name__ == "__main__":
    unittest.main()
