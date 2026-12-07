"""End-to-end live HTTP API & Dashboard tests for CompetePulse."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from competepulse.server import create_server


class TestLiveAPI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "e2e.db")

        # Mutable mock competitor site + webhook receiver
        self.site_state = {
            "html": "<html><body><nav>Nav</nav><main><h1>Pricing</h1><p>Starter $49/mo</p><p>Pro $99/mo</p></main></body></html>",
            "etag": '"v1"',
            "webhooks": [],
        }
        state_ref = self.site_state

        class _MockRemote(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                pass

            def do_GET(self):
                if self.headers.get("If-None-Match") == state_ref["etag"]:
                    self.send_response(304)
                    self.send_header("ETag", state_ref["etag"])
                    self.end_headers()
                    return
                body = state_ref["html"].encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("ETag", state_ref["etag"])
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                state_ref["webhooks"].append(payload)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")

        self.remote = HTTPServer(("127.0.0.1", 0), _MockRemote)
        self.remote_port = self.remote.server_address[1]
        threading.Thread(target=self.remote.serve_forever, daemon=True).start()

        # Start real CompetePulse server (allow_private=True for local mock remote in E2E)
        self.server = create_server(
            host="127.0.0.1",
            port=0,
            db_path=self.db_path,
            start_scheduler=True,
            poll_interval=60.0,
            allow_private=True,
        )
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.scheduler.stop()
        self.server.shutdown()
        self.server.server_close()
        self.remote.shutdown()
        self.remote.server_close()
        self.tmp.cleanup()

    def _req(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        req = urllib.request.Request(f"{self.base}{path}", data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8")
            ct = resp.headers.get("Content-Type", "")
            return resp.status, (json.loads(raw) if "application/json" in ct else raw)

    def test_dashboard_and_health(self):
        status, html = self._req("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("CompetePulse", html)
        self.assertIn("Check Now", html)

        status, health = self._req("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(health["status"], "ok")
        self.assertTrue(health["scheduler_alive"])

    def test_full_e2e_monitor_check_diff_webhook_digest_and_license(self):
        # 1. Register webhook
        st, wh_res = self._req("POST", "/api/webhooks", {
            "name": "Test JSON Hook",
            "channel": "json",
            "url": f"http://127.0.0.1:{self.remote_port}/hook",
            "min_severity": "MEDIUM",
        })
        self.assertEqual(st, 201)
        self.assertEqual(wh_res["webhook"]["channel"], "json")

        # 2. Add monitor
        st, mon_res = self._req("POST", "/api/monitors", {
            "competitor_name": "AcmeSaaS",
            "label": "Pricing Page",
            "url": f"http://127.0.0.1:{self.remote_port}/pricing",
            "tag": "pricing",
            "interval_name": "daily",
        })
        self.assertEqual(st, 201)
        mon_id = mon_res["monitor"]["id"]

        # 3. Baseline Check Now
        st, chk1 = self._req("POST", f"/api/monitors/{mon_id}/check")
        self.assertEqual(st, 200)
        self.assertEqual(chk1["status"], "baseline_captured")

        # 4. Conditional GET -> 304 Not Modified
        st, chk2 = self._req("POST", f"/api/monitors/{mon_id}/check")
        self.assertEqual(st, 200)
        self.assertEqual(chk2["status"], "not_modified")
        self.assertEqual(chk2["http_status"], 304)

        # 5. Competitor raises price -> Check Now detects HIGH diff & dispatches webhook
        self.site_state["html"] = (
            "<html><body><nav>Nav</nav><main><h1>Pricing</h1>"
            "<p>Starter $79/mo</p><p>Pro $99/mo</p></main></body></html>"
        )
        self.site_state["etag"] = '"v2"'
        st, chk3 = self._req("POST", f"/api/monitors/{mon_id}/check")
        self.assertEqual(st, 200)
        self.assertEqual(chk3["status"], "changed")
        self.assertEqual(chk3["diff"]["severity"], "HIGH")
        self.assertEqual(len(self.site_state["webhooks"]), 1)
        self.assertEqual(self.site_state["webhooks"][0]["severity"], "HIGH")

        # 6. Query diffs, prices, digest
        st, diffs = self._req("GET", "/api/diffs?severity=HIGH")
        self.assertEqual(len(diffs["diffs"]), 1)

        st, prices = self._req("GET", f"/api/prices?monitor_id={mon_id}")
        self.assertEqual(len(prices["prices"]), 2)

        st, md = self._req("GET", "/api/digest?format=markdown")
        self.assertEqual(st, 200)
        self.assertIn("AcmeSaaS", md)

        # 7. Activate Starter license & switch to hourly
        st, lic = self._req("POST", "/api/license/activate", {"license_key": "CP-STARTER-TEST1"})
        self.assertEqual(lic["plan"], "starter")

        st, patched = self._req("PATCH", f"/api/monitors/{mon_id}", {"interval_name": "hourly", "paused": True})
        self.assertEqual(patched["monitor"]["interval_name"], "hourly")
        self.assertTrue(patched["monitor"]["paused"])

        # 8. Delete monitor
        st, deleted = self._req("DELETE", f"/api/monitors/{mon_id}")
        self.assertTrue(deleted["deleted"])

    def test_ssrf_enforced_when_allow_private_false(self):
        strict_server = create_server(
            host="127.0.0.1",
            port=0,
            db_path=os.path.join(self.tmp.name, "strict.db"),
            start_scheduler=False,
            allow_private=False,
        )
        strict_port = strict_server.server_address[1]
        t = threading.Thread(target=strict_server.serve_forever, daemon=True)
        t.start()
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{strict_port}/api/monitors",
                data=json.dumps({
                    "competitor_name": "Internal",
                    "label": "Meta",
                    "url": "http://169.254.169.254/latest/meta-data/",
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 400)
        finally:
            strict_server.shutdown()
            strict_server.server_close()


if __name__ == "__main__":
    unittest.main()
