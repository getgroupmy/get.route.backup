"""The traffic API, shaped like GET.route's so a caller can use either.

    GET  /routes/search?from=LAT,LNG&to=LAT,LNG   live drive time and distance
    GET  /routes/search?from=…&to=…&depart_at=2026-12-01T08:00+08:00   a planned trip
    GET  /routes/search?from=…&to=…&arrive_at=…                       arrive by
    GET  /routes/search?url=<Google Maps directions URL>
    POST /warm                                      open Chrome ahead of traffic
    GET  /health                                    always open

Every path is also served with a `/waze` prefix, as GET.route does. `from`
and `to` also take an address or place name. With ROUTE_API_KEY set, every
endpoint but /health needs it in the X-Route-Key header.

The answer has GET.route's /routes/search fields. Google Maps gives one route
(the one it recommends), its time in whole minutes, its road shape
(`polyline`: [{lat, lng}, ...] from start to end, thinned to POLYLINE_TOLERANCE
metres; null when it can't be read) and no jams or
toll prices; those fields are present but empty.

A planned trip (`depart_at` or `arrive_at`, ISO 8601, UTC when no zone, as on
GET.route; not in the past, at most 30 days ahead) is asked for at that time
of day: Google Maps answers with a range ("typically 28 min to 1 hr 10 min")
and its own estimate for that hour. `duration_seconds` is the one set by
PRICE_ON (default: Google's estimate), and `duration_range` has them all.
"""
import calendar
import datetime
import hmac
import json
import re
import threading
import time
from urllib.parse import quote, urlparse

from bottle import HTTPResponse, hook, request, response, route

import config
import getmap_capture
from browser_client import BusyError, chrome
from zoneinfo import ZoneInfo

from TrafficScraper import NoRouteError, parse_route_page, route_match, save_unreadable, simplify_line

OPEN_PATHS = {"/", "/health"}
GOOGLE_HOSTS = {"www.google.com", "google.com", "maps.google.com"}
LATLNG = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")
PLAN_WINDOW_DAYS = 30    # as on GET.route

_cache, _cache_lock = {}, threading.Lock()
_recent = {"last_ok_at": None, "last_error_at": None, "last_error": None,
           "unreadable_in_a_row": 0, "last_unreadable_at": None, "last_unreadable": None}


class UnreadableError(Exception):
    """The page loaded but its route couldn't be read: this trip, not (yet) the scraper."""


@hook("before_request")
def require_key():
    expected = config.route_api_key()
    if not expected or request.path in OPEN_PATHS:
        return
    given = request.get_header("X-Route-Key") or ""
    if not hmac.compare_digest(given.encode(), expected.encode()):
        raise HTTPResponse(json.dumps({"error": "missing or wrong X-Route-Key"}), status=401,
                           headers={"Content-Type": "application/json"})


def json_response(data, status=200):
    response.status = status
    response.content_type = "application/json"
    return json.dumps(data, ensure_ascii=False)


def _iso(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ts else None


def _point(value):
    """'lat,lng' -> {"lat", "lng", "place": None}; other text -> a place name."""
    m = LATLNG.match(value)
    if m:
        lat, lng = float(m.group(1)), float(m.group(2))
        if not (-90 <= lat <= 90 and -180 <= lng <= 180):
            raise ValueError("Latitude must be -90..90 and longitude -180..180.")
        return f"{lat},{lng}", {"lat": lat, "lng": lng, "place": None}
    if len(value) > 200:
        raise ValueError("Must be lat,lng or a place name of at most 200 characters.")
    return value, {"lat": None, "lng": None, "place": {"name": value}}


def _when(text):
    """ISO 8601 -> an aware datetime (UTC when no zone), as GET.route reads it."""
    t = text.replace(" ", "T")
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    try:
        dt = datetime.datetime.fromisoformat(t)
    except ValueError:
        raise ValueError("Must be an ISO 8601 date-time (2026-11-08T17:30 or 2026-11-08T17:30:00Z).")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    now = datetime.datetime.now(datetime.timezone.utc)
    if dt < now - datetime.timedelta(hours=1):
        raise ValueError("Must not be in the past.")
    if dt > now + datetime.timedelta(days=PLAN_WINDOW_DAYS):
        raise ValueError(f"Must be within the next {PLAN_WINDOW_DAYS} days.")
    return dt


def plan_param(dt, arrive=False, tz=None):
    """A planned time as Google Maps' directions link takes it: the trip's
    local clock time (TIME_ZONE) written as if it were UTC, in seconds.
    Google reads it as the local time where the trip is, whatever the
    browser's own time zone."""
    local = dt.astimezone(ZoneInfo(tz or config.TIME_ZONE)).replace(tzinfo=None)
    return f"!4m6!4m5!2m3!6e{1 if arrive else 0}!7e2!8j{calendar.timegm(local.timetuple())}"


def pick_duration(times, basis=None):
    """The seconds to price on from a planned trip's times: Google's estimate
    for that hour (default), the low or high end of its "typically" range, or
    the middle of it."""
    basis = basis or config.PRICE_ON
    if basis == "low":
        return times["low_seconds"]
    if basis == "high":
        return times["high_seconds"]
    if basis == "middle":
        return round((times["low_seconds"] + times["high_seconds"]) / 2)
    return times["typical_seconds"]


def _params():
    """Validate the query like GET.route does: (params, None) or (None, 400 body)."""
    q = {k: " ".join((request.query.getunicode(k) or "").split()) for k in request.query.keys()}
    errors = {}
    plan = None
    if q.get("depart_at") and q.get("arrive_at"):
        errors["arrive_at"] = ["Give depart_at or arrive_at, not both."]
    for name in ("depart_at", "arrive_at"):
        if q.get(name) and "arrive_at" not in errors:
            try:
                plan = (name, _when(q[name]))
            except ValueError as e:
                errors[name] = [str(e)]
            if q.get("url"):
                errors[name] = ["Give from and to with a planned time, not url."]
    if q.get("url"):
        parsed = urlparse(q["url"])
        if parsed.scheme != "https" or parsed.hostname not in GOOGLE_HOSTS or not parsed.path.startswith("/maps/dir"):
            errors["url"] = ["Must be an https Google Maps directions link (google.com/maps/dir/...)."]
        trip = {"url": q["url"], "from": {"lat": None, "lng": None, "place": None},
                "to": {"lat": None, "lng": None, "place": None}}
    else:
        trip = {}
        for name in ("from", "to"):
            if not q.get(name):
                errors[name] = ["Missing data for required field."]
                continue
            try:
                text, trip[name] = _point(q[name])
                trip[name + "_text"] = text
            except ValueError as e:
                errors[name] = [str(e)]
    if errors:
        flat = "; ".join(f"{k}: {' '.join(v)}" for k, v in errors.items())
        return None, {"error": f"Invalid parameters: {flat}", "errors": errors}
    if "url" not in trip:
        data = (plan_param(plan[1], arrive=plan[0] == "arrive_at") if plan else "!4m2!4m1") + "!3e0"
        trip["url"] = ("https://www.google.com/maps/dir/" + quote(trip["from_text"], safe=",")
                       + "/" + quote(trip["to_text"], safe=",") + "/data=" + data + "?hl=en")
    trip["plan"] = plan
    return trip, None


def _search(trip):
    key = trip["url"]
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
    if hit and config.CACHE_SECONDS > 0 and now - hit[0] < config.CACHE_SECONDS:
        return json.loads(hit[1])
    page, rpc = chrome.fetch(trip["url"], label="the trip", wait_for_turn=config.WAIT_FOR_CHROME, with_rpc=True)
    try:
        found = parse_route_page(page, "the trip")
    except NoRouteError:
        raise
    except ValueError as e:
        saved = save_unreadable(page, trip["url"], str(e))
        raise UnreadableError(str(e) + (f" (page saved in {saved})" if saved else "")) from e
    match = route_match(rpc, found)
    line = simplify_line(match["polyline"] if match else None, config.POLYLINE_TOLERANCE)
    plan = trip.get("plan")
    duration, times = found["time"] * 60, None
    if plan:
        times = match["typical"] if match and match.get("typical") else None
        if times is None and found.get("range"):  # the page's range when Google's numbers can't be read
            low, high = found["range"][0] * 60, found["range"][1] * 60
            times = {"typical_seconds": round((low + high) / 2), "low_seconds": low, "high_seconds": high,
                     "no_traffic_seconds": None, "label": None, "from_page": True}
        if times:
            duration = pick_duration(times)
            times = {**times, "basis": config.PRICE_ON}
    result = {
        "from": trip["from"],
        "to": trip["to"],
        "region": None,
        "depart_at": _iso(plan[1].timestamp()) if plan and plan[0] == "depart_at" else None,
        "arrive_at": _iso(plan[1].timestamp()) if plan and plan[0] == "arrive_at" else None,
        "count": 1,
        "routes": [{
            "name": found["via"],
            "duration_seconds": duration,
            "duration_range": times,
            "distance_meters": round(found["distance"] * 1000),
            "is_fastest": True,
            "is_toll": found["has_tolls"],
            "is_hov": False,
            "passes_through_danger_area": False,
            "route_type": None,
            "traffic_status": found["traffic"],
            "toll": None,
            "restricted_areas": [],
            "required_permits": [],
            "attributes": [],
            "jams": [],
            "alerts": [],
            "polyline": line,
            "link": trip["url"],
        }],
        "source": "google_maps",
        "fetched_at": _iso(now),
    }
    with _cache_lock:
        _cache[key] = (now, json.dumps(result))
        if len(_cache) > 1000:
            for old in [k for k, (t, _) in _cache.items() if now - t >= config.CACHE_SECONDS] or list(_cache)[:100]:
                _cache.pop(old, None)
    return result


def routes_search():
    trip, error = _params()
    if error:
        return json_response(error, 400)
    try:
        result = _search(trip)
    except NoRouteError as e:  # the trip, not the scraper: not a health error
        return json_response({"error": f"google maps rejected the request: {e}"}, 400)
    except BusyError as e:
        return json_response({"error": str(e)}, 503)
    except UnreadableError as e:  # one odd trip: an error for /health only when it keeps happening
        _recent["unreadable_in_a_row"] += 1
        _recent["last_unreadable_at"] = time.time()
        _recent["last_unreadable"] = str(e)[:300]
        if _recent["unreadable_in_a_row"] >= config.UNREADABLE_LIMIT:
            _note_error(f"{_recent['unreadable_in_a_row']} trips in a row couldn't be read: {e}")
        return json_response({"error": f"google maps routes/search couldn't read this trip's route: {e}"}, 422)
    except Exception as e:
        _note_error(e)
        return json_response({"error": f"google maps routes/search failed: {e}"}, 500)
    _recent["last_ok_at"] = time.time()
    _recent["unreadable_in_a_row"] = 0
    return json_response(result)


def _note_error(e):
    _recent["last_error_at"] = time.time()
    _recent["last_error"] = str(e)


def warm():
    """Open Chrome ahead of traffic. Needs X-Route-Key like every endpoint but /health."""
    started = chrome.warm()
    return json_response({"warming": started, "chrome": chrome.status()})


def health():
    """Always open, and names the service ("get.route.backup", the scraper)
    so an installer can tell it apart. With the right X-Route-Key (or no key
    configured) it also says how the latest scrapes went and whether Chrome
    is open."""
    out = {"status": "ok", "service": config.SERVICE, "component": "scraper", "endpoints": ["/routes/search"]}
    expected = config.route_api_key()
    given = request.get_header("X-Route-Key") or ""
    if not expected or hmac.compare_digest(given.encode(), expected.encode()):
        recent = {"last_ok_at": _iso(_recent["last_ok_at"]), "last_error_at": _iso(_recent["last_error_at"]),
                  "last_error": _recent["last_error"],
                  # Trips whose page loaded but couldn't be read (answered 422, saved in DEBUG_DIR):
                  # an error above only after UNREADABLE_LIMIT in a row.
                  "unreadable_in_a_row": _recent["unreadable_in_a_row"],
                  "last_unreadable_at": _iso(_recent["last_unreadable_at"]),
                  "last_unreadable": _recent["last_unreadable"]}
        out["google"] = recent
        out["waze"] = recent  # same block under GET.route's name, for callers that read it
        out["chrome"] = chrome.status()
        out["getmap"] = getmap_capture.status()
    return json_response(out)


for _prefix in ("", "/waze"):
    route(_prefix + "/routes/search", method="GET")(routes_search)
    route(_prefix + "/warm", method="POST")(warm)
route("/", method="GET")(health)
route("/health", method="GET")(health)
