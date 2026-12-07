#!/usr/bin/env python3
"""CompetePulse B2B SaaS Entrypoint."""

from __future__ import annotations

import argparse
import os
import signal
import sys

from competepulse import __version__
from competepulse.logging_util import info
from competepulse.server import create_server


def main() -> None:
    parser = argparse.ArgumentParser(description="CompetePulse — Competitor Pricing & Changelog Monitor SaaS")
    parser.add_argument("--host", default=os.environ.get("COMPETEPULSE_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("COMPETEPULSE_PORT", "8090")))
    parser.add_argument("--db", default=os.environ.get("COMPETEPULSE_DB", "data/competepulse.db"))
    parser.add_argument("--poll-seconds", type=float, default=float(os.environ.get("COMPETEPULSE_POLL_SECONDS", "30")))
    parser.add_argument("--no-scheduler", action="store_true", help="Disable background worker thread")
    args = parser.parse_args()

    info("boot", f"Starting CompetePulse v{__version__} on http://{args.host}:{args.port} (db={args.db})")
    srv = create_server(
        host=args.host,
        port=args.port,
        db_path=args.db,
        poll_interval=args.poll_seconds,
        start_scheduler=not args.no_scheduler,
        base_url=os.environ.get("COMPETEPULSE_BASE_URL", f"http://localhost:{args.port}"),
    )

    def _shutdown(signum, _frame):
        info("boot", f"Received signal {signum}; shutting down gracefully...")
        srv.scheduler.stop()
        srv.shutdown()
        sys.exit(0)

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    info("boot", f"CompetePulse dashboard ready at http://{args.host}:{args.port}/")
    try:
        srv.serve_forever()
    finally:
        srv.scheduler.stop()
        srv.server_close()


if __name__ == "__main__":
    main()
