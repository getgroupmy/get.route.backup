"""/health names the service, with or without the key.

    python -m unittest test_health.py
"""
import json
import unittest
from unittest import mock

import routes


class HealthTest(unittest.TestCase):
    def health(self, key_set, sent=""):
        fake = mock.MagicMock()
        fake.get_header.side_effect = lambda name: sent
        with mock.patch.object(routes, "request", fake), \
                mock.patch.object(routes.config, "route_api_key", lambda: "secret" if key_set else None):
            return json.loads(routes.health())

    def test_named_without_the_key(self):
        h = self.health(key_set=True)
        self.assertEqual((h["status"], h["service"], h["component"]), ("ok", "get.route.backup", "scraper"))
        self.assertNotIn("chrome", h)

    def test_named_with_the_key_too(self):
        h = self.health(key_set=True, sent="secret")
        self.assertEqual((h["service"], h["component"]), ("get.route.backup", "scraper"))
        self.assertIn("chrome", h)
        self.assertIn("waze", h, "GET.ride's health check reads waze")


if __name__ == "__main__":
    unittest.main()
