"""Every answer is sent to get.map (getmap_capture.py) without changing it.

    python -m unittest test_getmap_capture.py
"""
import io
import json
import unittest
import wsgiref.util
from unittest import mock

import bottle

import getmap_capture
import routes


def call(app, path, headers=None):
    path, _, qs = path.partition("?")
    env = {"PATH_INFO": path, "QUERY_STRING": qs, "REQUEST_METHOD": "GET", "wsgi.input": io.BytesIO()}
    wsgiref.util.setup_testing_defaults(env)
    for k, v in (headers or {}).items():
        env["HTTP_" + k.upper().replace("-", "_")] = v
    out = {}
    body = b"".join(app(env, lambda status, h, *a: out.update(status=status)))
    return out["status"], body.decode()


class CaptureTest(unittest.TestCase):
    def test_answers_are_captured_unchanged(self):
        app = bottle.Bottle()
        answer = {"routes": [{"duration_seconds": 900, "distance_meters": 12000, "polyline": [
            {"lat": 3.1579, "lng": 101.7116}, {"lat": 3.134, "lng": 101.6862}]}], "source": "google"}

        @app.get("/routes/search")
        def rs():
            return routes.json_response(answer)

        @app.get("/health")
        def health():
            return routes.json_response({"status": "ok"})

        sent = []
        with mock.patch.object(getmap_capture, "submit", sent.append):
            getmap_capture.install_bottle(source="get_route_backup", app=app)
            status, body = call(app, "/routes/search?from=3.1579,101.7116&to=3.1340,101.6862",
                                {"X-Client-Ref": "rider-hash"})
            call(app, "/health")
        self.assertTrue(status.startswith("200"))
        self.assertEqual(json.loads(body), answer)
        self.assertEqual(len(sent), 1)
        ev = sent[0]
        self.assertEqual((ev["source"], ev["endpoint"], ev["client_ref"]), ("get_route_backup", "routes_search", "rider-hash"))
        self.assertEqual(ev["request"], {"from": "3.1579,101.7116", "to": "3.1340,101.6862"})
        self.assertEqual(ev["response"], answer)

    def test_health_reports_capture_with_the_key(self):
        fake = mock.MagicMock()
        fake.get_header.side_effect = lambda name: "secret"
        with mock.patch.object(routes, "request", fake), \
                mock.patch.object(routes.config, "route_api_key", lambda: "secret"):
            h = json.loads(routes.health())
        self.assertIn("getmap", h)
        self.assertIn("spooled", h["getmap"])


if __name__ == "__main__":
    unittest.main()
