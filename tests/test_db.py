"""Tests for SQLite WAL persistence, snapshot history, and diff queries."""

import os
import tempfile
import unittest

from competepulse.db import Database


class TestDatabase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "test_competepulse.db")
        self.db = Database(self.db_path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_wal_mode_enabled(self):
        with self.db.connect() as conn:
            mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        self.assertEqual(mode.lower(), "wal")

    def test_monitor_snapshot_diff_lifecycle(self):
        mon = self.db.create_monitor("Stripe", "Pricing", "https://stripe.com/pricing", tag="pricing", interval_name="daily")
        self.assertEqual(mon["competitor_name"], "Stripe")
        self.assertFalse(mon["paused"])

        s1 = self.db.add_snapshot(
            mon["id"],
            content_hash="hash1",
            clean_text="Starter $49/mo",
            prices=[{"raw": "$49/mo", "amount": 49.0, "tier": "Starter", "currency": "$", "period": "mo"}],
            tiers=["Starter"],
        )
        s2 = self.db.add_snapshot(
            mon["id"],
            content_hash="hash2",
            clean_text="Starter $69/mo",
            prices=[{"raw": "$69/mo", "amount": 69.0, "tier": "Starter", "currency": "$", "period": "mo"}],
            tiers=["Starter"],
        )

        snaps = self.db.list_snapshots(mon["id"])
        self.assertEqual(len(snaps), 2)
        self.assertEqual(snaps[0]["id"], s2["id"])

        diff = self.db.add_diff(
            mon["id"],
            old_snapshot_id=s1["id"],
            new_snapshot_id=s2["id"],
            severity="HIGH",
            category="pricing_change",
            summary_bullets=["Price updated on Starter tier: $49/mo -> $69/mo (+40.8%)."],
            ai_summary=None,
            unified_diff="-Starter $49/mo\n+Starter $69/mo",
            side_by_side=[{"type": "replace", "old_num": 1, "old": "Starter $49/mo", "new_num": 1, "new": "Starter $69/mo"}],
            added_lines=1,
            removed_lines=1,
            price_changes=[{"type": "modified", "tier": "Starter", "before": "$49/mo", "after": "$69/mo", "delta": 20.0}],
        )

        self.assertEqual(len(self.db.list_diffs(severity="HIGH")), 1)
        self.assertEqual(len(self.db.list_diffs(severity="LOW")), 0)
        self.assertEqual(len(self.db.get_price_history(monitor_id=mon["id"])), 2)

        updated = self.db.update_monitor(mon["id"], {"paused": True})
        self.assertTrue(updated["paused"])
        self.assertEqual(len(self.db.get_due_monitors()), 0)

        self.assertTrue(self.db.delete_monitor(mon["id"]))
        self.assertIsNone(self.db.get_diff(diff["id"]))


if __name__ == "__main__":
    unittest.main()
