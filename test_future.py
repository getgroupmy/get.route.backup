"""Planned trips (depart_at / arrive_at): the Maps link, the "typically" range
from the page and from Google's directions data, and the number to price on.

    python -m unittest test_future.py
"""
import datetime
import json
import unittest
from unittest import mock

import config
import routes
import TrafficScraper as TS

UTC = datetime.timezone.utc


def head(estimate=2700, low=1680, high=4200, no_traffic=1474, label="28 min to 1 hr 10 min",
         name="E10", meters=24198):
    block = [[estimate, "45 min"], None, None, [no_traffic, "25 min"], [low, high, label], [estimate]]
    return [0, name, [meters, "24.2 km", 0], [1602, "27 min"], None, None, None, None, None, None, block]


def download(heads):
    shapes = [[[31579046, -100], [1017116029, -100], None, None, [1, 1]] for _ in heads]
    first = [None] * 8
    first[1] = [[h, []] for h in heads]
    first[7] = shapes
    return ")]}'\n" + json.dumps([first])


class RangeTest(unittest.TestCase):
    def test_both_spellings_of_the_range(self):
        self.assertEqual(TS.parse_range("typically 12–24 min Arrive around 8:24 AM 7.4 km"), (12, 24))
        self.assertEqual(TS.parse_range("typically 28 min to 1 hr 10 min Arrive around 7:10 PM 24.2 km"), (28, 70))
        self.assertEqual(TS.parse_range("typically 28 min to 1 hr Leave around 5:00 PM 24.2 km"), (28, 60))
        self.assertEqual(TS.parse_range("typically 1–2 hr Arrive around 9:00 AM 120 km"), (60, 120))
        self.assertIsNone(TS.parse_range("14 min 7.8 km via Route 2"))

    def test_a_planned_trip_on_the_page(self):
        page = ('<div data-trip-index="0"><div>typically 28 min to 1 hr 10 min</div><div>Arrive around 7:10 PM</div>'
                '<div>24.2 km</div><div>via E10</div><div>This route has tolls.</div></div>')
        found = TS.parse_route_page(page)
        self.assertEqual((found["time"], found["range"], found["distance"], found["via"]), (49, (28, 70), 24.2, "E10"))
        self.assertTrue(found["has_tolls"])
        self.assertEqual(found["traffic"], "Arrive around 7:10 PM")

    def test_a_now_trip_reads_as_before(self):
        page = '<div data-trip-index="0"><div>14 min</div><div>7.8 km</div><div>via Route 2</div></div>'
        found = TS.parse_route_page(page)
        self.assertEqual((found["time"], found["distance"]), (14, 7.8))
        self.assertNotIn("range", found)


class GoogleNumbersTest(unittest.TestCase):
    def test_the_times_from_the_download(self):
        r = TS.route_lines(download([head()]))[0]
        self.assertEqual(r["typical"], {"typical_seconds": 2700, "low_seconds": 1680, "high_seconds": 4200,
                                        "no_traffic_seconds": 1474, "label": "28 min to 1 hr 10 min"})

    def test_missing_or_odd_times_are_none(self):
        bare = head()[:4]
        self.assertIsNone(TS.typical_times(bare))
        self.assertIsNone(TS.typical_times(head(low=5000, high=1000)))
        self.assertIsNone(TS.typical_times(head(estimate="x")))

    def test_the_matched_route_carries_its_times(self):
        body = download([head(name="E10", meters=24198, estimate=2700), head(name="Route 2", meters=19855, estimate=3300)])
        m = TS.route_match(body, {"distance": 19.9, "via": "Route 2"})
        self.assertEqual((m["name"], m["typical"]["typical_seconds"]), ("Route 2", 3300))


class PickTest(unittest.TestCase):
    T = {"typical_seconds": 2700, "low_seconds": 1680, "high_seconds": 4200}

    def test_each_basis(self):
        self.assertEqual(routes.pick_duration(self.T, "estimate"), 2700)
        self.assertEqual(routes.pick_duration(self.T, "low"), 1680)
        self.assertEqual(routes.pick_duration(self.T, "high"), 4200)
        self.assertEqual(routes.pick_duration(self.T, "middle"), 2940)

    def test_default_is_googles_estimate(self):
        self.assertEqual(config.PRICE_ON, "estimate")
        self.assertEqual(routes.pick_duration(self.T), 2700)


class LinkTest(unittest.TestCase):
    def test_the_local_clock_time_as_if_utc(self):
        # 2026-12-01 00:00 UTC is 08:00 in Kuala Lumpur
        dt = datetime.datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
        eight = int(datetime.datetime(2026, 12, 1, 8, 0, tzinfo=UTC).timestamp())
        self.assertEqual(routes.plan_param(dt, tz="Asia/Kuala_Lumpur"), f"!4m6!4m5!2m3!6e0!7e2!8j{eight}")
        self.assertIn("!6e1!", routes.plan_param(dt, arrive=True, tz="Asia/Kuala_Lumpur"))
        adelaide = int(datetime.datetime(2026, 12, 1, 10, 30, tzinfo=UTC).timestamp())  # UTC+10:30 in December
        self.assertTrue(routes.plan_param(dt, tz="Australia/Adelaide").endswith(f"8j{adelaide}"))


class ParamsTest(unittest.TestCase):
    def params(self, **q):
        fake = mock.MagicMock()
        fake.query.keys.return_value = list(q)
        fake.query.getunicode.side_effect = lambda k: q.get(k)
        with mock.patch.object(routes, "request", fake):
            return routes._params()

    def soon(self, **delta):
        return (datetime.datetime.now(UTC) + datetime.timedelta(**delta)).isoformat(timespec="minutes")

    def test_depart_at_goes_into_the_link(self):
        trip, err = self.params(**{"from": "3.1579,101.7116", "to": "3.134,101.6862", "depart_at": self.soon(days=1)})
        self.assertIsNone(err)
        self.assertIn("!2m3!6e0!7e2!8j", trip["url"])
        self.assertEqual(trip["plan"][0], "depart_at")

    def test_now_link_is_unchanged(self):
        trip, err = self.params(**{"from": "3.1579,101.7116", "to": "3.134,101.6862"})
        self.assertTrue(trip["url"].endswith("/data=!4m2!4m1!3e0?hl=en"))
        self.assertIsNone(trip["plan"])

    def test_refused(self):
        base = {"from": "3.1,101.7", "to": "3.2,101.6"}
        for extra, field in (({"depart_at": "not a time"}, "depart_at"),
                             ({"depart_at": self.soon(days=-2)}, "depart_at"),
                             ({"depart_at": self.soon(days=40)}, "depart_at"),
                             ({"depart_at": self.soon(days=1), "arrive_at": self.soon(days=1)}, "arrive_at")):
            _, err = self.params(**base, **extra)
            self.assertIn(field, err["errors"], extra)
        _, err = self.params(url="https://www.google.com/maps/dir/a/b", depart_at=self.soon(days=1))
        self.assertIn("depart_at", err["errors"])


if __name__ == "__main__":
    unittest.main()
