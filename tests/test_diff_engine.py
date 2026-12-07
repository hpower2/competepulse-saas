"""Tests for HTML stripping, price-point extraction, diffing, and severity classification."""

import unittest

from competepulse.diff_engine import (
    compute_diff,
    extract_price_points,
    extract_tiers,
    html_to_clean_text,
)


class TestDiffEngine(unittest.TestCase):
    def test_html_to_clean_text_strips_boilerplate(self):
        html = """
        <html>
          <head><title>Pricing</title><style>.x{color:red}</style></head>
          <body>
            <header><nav>Home | Docs | Login</nav></header>
            <script>console.log('tracking');</script>
            <main>
              <h1>Simple Pricing</h1>
              <div class="plan"><h2>Starter</h2><p>$49/mo up to 25 monitors</p></div>
              <div class="plan"><h2>Growth</h2><p>€149/month unlimited seats</p></div>
            </main>
            <footer>Copyright 2026 Acme Corp</footer>
          </body>
        </html>
        """
        clean = html_to_clean_text(html)
        self.assertIn("Simple Pricing", clean)
        self.assertIn("$49/mo up to 25 monitors", clean)
        self.assertIn("€149/month unlimited seats", clean)
        self.assertNotIn("console.log", clean)
        self.assertNotIn("Copyright 2026", clean)
        self.assertNotIn("Home | Docs | Login", clean)

    def test_extract_price_points_and_tiers(self):
        text = "Starter\n$49/mo for 25 monitors\nPro\n€99/month for teams\nEnterprise\n$1,200/year custom SLA"
        prices = extract_price_points(text)
        tiers = extract_tiers(text)
        self.assertEqual(len(prices), 3)
        self.assertEqual(prices[0]["amount"], 49.0)
        self.assertEqual(prices[0]["tier"], "Starter")
        self.assertEqual(prices[1]["currency"], "€")
        self.assertEqual(prices[1]["amount"], 99.0)
        self.assertEqual(prices[2]["amount"], 1200.0)
        self.assertIn("Starter", tiers)
        self.assertIn("Enterprise", tiers)

    def test_high_severity_on_price_increase(self):
        old_text = "Starter Plan\n$49/mo\nUp to 25 monitors"
        new_text = "Starter Plan\n$79/mo\nUp to 25 monitors"
        res = compute_diff(
            old_text,
            new_text,
            monitor_tag="pricing",
            competitor_name="Acme",
            monitor_label="Pricing",
            enable_llm=False,
        )
        self.assertTrue(res.changed)
        self.assertEqual(res.severity, "HIGH")
        self.assertEqual(res.category, "pricing_change")
        self.assertEqual(len(res.price_changes), 1)
        self.assertEqual(res.price_changes[0]["delta"], 30.0)
        self.assertTrue(any("$49/mo -> $79/mo" in b for b in res.summary_bullets))
        self.assertIn("-$49/mo", res.unified_diff)
        self.assertIn("+$79/mo", res.unified_diff)
        self.assertTrue(len(res.side_by_side) > 0)

    def test_medium_severity_on_changelog_release(self):
        old_text = "Changelog\nv2.1 - Faster CSV export"
        new_text = "Changelog\nv2.2 - Launched SAML SSO and Webhook integrations\nv2.1 - Faster CSV export"
        res = compute_diff(
            old_text,
            new_text,
            monitor_tag="changelog",
            competitor_name="Acme",
            monitor_label="Changelog",
            enable_llm=False,
        )
        self.assertTrue(res.changed)
        self.assertEqual(res.severity, "MEDIUM")
        self.assertEqual(res.category, "feature_release")

    def test_low_severity_on_minor_copy_edit(self):
        old_text = "Welcome to our platform.\nBuilt for modern teams."
        new_text = "Welcome to our platform.\nBuilt for fast-moving teams."
        res = compute_diff(
            old_text,
            new_text,
            monitor_tag="terms",
            competitor_name="Acme",
            monitor_label="About",
            enable_llm=False,
        )
        self.assertTrue(res.changed)
        self.assertEqual(res.severity, "LOW")
        self.assertEqual(res.category, "copy_edit")

    def test_unchanged_text_returns_not_changed(self):
        res = compute_diff("Same text", "Same text", enable_llm=False)
        self.assertFalse(res.changed)
        self.assertEqual(res.unified_diff, "")


if __name__ == "__main__":
    unittest.main()
