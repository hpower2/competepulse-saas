"""Tests for SSRF-safe URL validation."""

import unittest

from competepulse.security import SSRFError, is_ip_blocked, validate_url


class TestSSRFSecurity(unittest.TestCase):
    def test_blocks_loopback_and_localhost(self):
        for bad in [
            "http://localhost:8080/admin",
            "http://127.0.0.1/secret",
            "http://[::1]/internal",
            "http://sub.localhost/test",
        ]:
            with self.subTest(url=bad):
                with self.assertRaises(SSRFError):
                    validate_url(bad, allow_private=False, resolve_dns=False)

    def test_blocks_private_and_metadata_ips(self):
        for bad in [
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1/internal",
            "http://192.168.1.100/router",
            "http://172.16.0.5/db",
            "http://100.64.0.1/cgnat",
            "http://metadata.google.internal/computeMetadata/v1/",
            "http://service.local/api",
        ]:
            with self.subTest(url=bad):
                with self.assertRaises(SSRFError):
                    validate_url(bad, allow_private=False, resolve_dns=False)

    def test_blocks_ipv4_mapped_ipv6_loopback(self):
        self.assertTrue(is_ip_blocked("::ffff:127.0.0.1"))
        self.assertTrue(is_ip_blocked("::ffff:169.254.169.254"))
        self.assertFalse(is_ip_blocked("93.184.216.34"))

    def test_blocks_non_http_schemes_and_credentials(self):
        for bad in [
            "file:///etc/passwd",
            "ftp://example.com/file",
            "javascript:alert(1)",
            "https://user:pass@example.com/pricing",
            "",
        ]:
            with self.subTest(url=bad):
                with self.assertRaises(SSRFError):
                    validate_url(bad, allow_private=False, resolve_dns=False)

    def test_allows_public_ip_and_public_url(self):
        self.assertEqual(
            validate_url("https://93.184.216.34/pricing", allow_private=False, resolve_dns=False),
            "https://93.184.216.34/pricing",
        )
        self.assertEqual(
            validate_url("https://example.com/pricing", allow_private=False, resolve_dns=False),
            "https://example.com/pricing",
        )


if __name__ == "__main__":
    unittest.main()
