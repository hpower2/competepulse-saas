"""Tests for Polar.sh license-key activation and B2B plan quotas."""

import os
import tempfile
import unittest

from competepulse.billing import check_monitor_quota, get_active_license, validate_and_activate_license
from competepulse.db import Database


class TestBillingAndQuotas(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(os.path.join(self.tmp.name, "billing.db"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_free_plan_quota_and_hourly_gating(self):
        lic = get_active_license(self.db)
        self.assertEqual(lic["plan"], "free")

        # Hourly blocked on Free
        with self.assertRaises(PermissionError):
            check_monitor_quota(self.db, interval_name="hourly")

        # Up to 3 monitors allowed on Free
        for i in range(3):
            check_monitor_quota(self.db, interval_name="daily")
            self.db.create_monitor(f"Comp{i}", "Pricing", f"https://comp{i}.example.com/pricing")

        # 4th monitor blocked on Free
        with self.assertRaises(PermissionError):
            check_monitor_quota(self.db, interval_name="daily")

    def test_activate_starter_and_growth_keys(self):
        with self.assertRaises(ValueError):
            validate_and_activate_license(self.db, "INVALID-KEY")

        lic = validate_and_activate_license(self.db, "CP-STARTER-9988AA")
        self.assertEqual(lic["plan"], "starter")
        self.assertEqual(lic["plan_details"]["price_monthly"], 19)
        self.assertEqual(
            lic["plans"]["starter"]["polar_checkout_url"],
            "https://buy.polar.sh/polar_cl_KPnlkf29LNkjdwiPMBpOlVFalPXIdjrtHc71Q0Tsl1q",
        )
        check_monitor_quota(self.db, interval_name="hourly")

        lic_g = validate_and_activate_license(self.db, "CP-GROWTH-XYZ123")
        self.assertEqual(lic_g["plan"], "growth")
        self.assertEqual(lic_g["plan_details"]["price_monthly"], 49)
        self.assertEqual(
            lic_g["plans"]["growth"]["polar_checkout_url"],
            "https://buy.polar.sh/polar_cl_NfXFxOncYm1FKonUopUzVF7SqQxkJIsSMFOYV2pJINn",
        )
        self.assertTrue(lic_g["plan_details"]["allow_ai_summary"])


if __name__ == "__main__":
    unittest.main()
