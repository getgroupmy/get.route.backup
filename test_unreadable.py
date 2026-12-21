"""A page that loads but can't be read: answered 422, saved for checking, and
an error in /health only after UNREADABLE_LIMIT in a row (fake Chrome).

    python -m unittest test_unreadable.py
"""
import json
import os
import tempfile
import unittest
from unittest import mock

import routes
import TrafficScraper as TS

GOOD = '<div data-trip-index="0"><div>14 min</div><div>7.8 km</div><div>via Route 2</div></div>'
ODD = '<div data-trip-index="0"><div>Ferry 2 hr</div><div>via the sea</div></div>'


class UnreadableTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        patches = [mock.patch.dict(os.environ, {"DEBUG_DIR": self.dir}),
                   mock.patch.object(routes.config, "route_api_key", lambda: None),
                   mock.patch.object(routes.config, "CACHE_SECONDS", 0),
                   mock.patch.object(routes.config, "UNREADABLE_LIMIT", 3)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        routes._recent.update({"last_ok_at": None, "last_error_at": None, "last_error": None,
                               "unreadable_in_a_row": 0, "last_unreadable_at": None, "last_unreadable": None})
        self.page = GOOD

    def call(self, path="routes_search"):
        fake = mock.MagicMock()
        q = {"from": "3.1579,101.7116", "to": "3.134,101.6862"}
        fake.query.keys.return_value = list(q)
        fake.query.getunicode.side_effect = lambda k: q.get(k)
        fake.get_header.side_effect = lambda name: ""
        with mock.patch.object(routes, "request", fake), mock.patch.object(routes, "response", mock.MagicMock()) as resp, \
                mock.patch.object(routes.chrome, "fetch", lambda *a, **k: (self.page, None)):
            body = json.loads(getattr(routes, path)())
            return resp.status, body

    def health(self):
        return self.call("health")[1]["google"]

    def test_one_odd_trip_is_a_422_and_the_scraper_stays_healthy(self):
        self.page = ODD
        status, body = self.call()
        self.assertEqual(status, 422)
        self.assertIn("couldn't read this trip's route", body["error"])
        h = self.health()
        self.assertIsNone(h["last_error_at"], "one odd trip is not a scraper failure")
        self.assertEqual(h["unreadable_in_a_row"], 1)
        self.assertTrue(h["last_unreadable_at"])

    def test_the_page_is_saved_for_checking(self):
        self.page = ODD
        self.call()
        saved = [d for d in os.listdir(self.dir) if d.endswith("-unreadable")]
        self.assertEqual(len(saved), 1)
        summary = open(os.path.join(self.dir, saved[0], "summary.txt")).read()
        self.assertIn("link: https://www.google.com/maps/dir/", summary)
        self.assertIn("FIRST ROUTE: Ferry 2 hr via the sea", summary)
        self.assertEqual(open(os.path.join(self.dir, saved[0], "page.html")).read(), ODD)

    def test_several_in_a_row_are_an_error_and_a_success_resets(self):
        self.page = ODD
        for _ in range(2):
            self.call()
        self.assertIsNone(self.health()["last_error_at"])
        self.call()
        h = self.health()
        self.assertTrue(h["last_error_at"])
        self.assertIn("3 trips in a row couldn't be read", h["last_error"])
        self.page = GOOD
        status, _ = self.call()
        self.assertEqual(status, 200)
        h = self.health()
        self.assertEqual(h["unreadable_in_a_row"], 0)
        self.assertGreater(routes._recent["last_ok_at"], routes._recent["last_error_at"], "the next success clears it")

    def test_no_route_is_still_a_400_and_not_counted(self):
        with mock.patch.object(routes, "parse_route_page", side_effect=TS.NoRouteError("no driving route")):
            status, _ = self.call()
        self.assertEqual(status, 400)
        self.assertEqual(self.health()["unreadable_in_a_row"], 0)

    def test_only_the_newest_pages_are_kept(self):
        for i in range(5):
            os.makedirs(os.path.join(self.dir, f"2026010{i}-000000-unreadable"))
        TS._prune(self.dir, keep=3)
        self.assertEqual(sorted(os.listdir(self.dir)),
                         ["20260102-000000-unreadable", "20260103-000000-unreadable", "20260104-000000-unreadable"])


if __name__ == "__main__":
    unittest.main()
