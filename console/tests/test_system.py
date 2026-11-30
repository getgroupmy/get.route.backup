"""Update from the console and the change log, against a throwaway git remote
laid out like this repository (the scraper at the top, the console in console/)."""
import os
import subprocess
import sys

import pytest

from app import system
from tests.conftest import ADMIN, add_app


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    remote, work, dev = tmp_path / "remote.git", tmp_path / "work", tmp_path / "dev"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    subprocess.run(["git", "clone", "-q", str(remote), str(dev)], check=True)
    git(dev, "config", "user.email", "t@example.com"); git(dev, "config", "user.name", "t")
    (dev / "console" / "app").mkdir(parents=True)
    (dev / "console" / "app" / "__init__.py").write_text("")
    (dev / "console" / "app" / "main.py").write_text("OK = 1\n")
    (dev / "console" / "requirements.txt").write_text("")
    (dev / "TrafficScraper.py").write_text("A = 1\n")
    (dev / "routes.py").write_text("B = 1\n")
    (dev / "requirements-server.txt").write_text("")
    (dev / ".gitignore").write_text(".venv/\n")
    git(dev, "add", "."); git(dev, "commit", "-qm", "first")
    git(dev, "push", "-q", "-u", "origin", "main")
    subprocess.run(["git", "clone", "-q", str(remote), str(work)], check=True)
    # the scraper's own Python, as deploy/mac/install.sh makes it
    (work / ".venv" / "bin").mkdir(parents=True)
    os.symlink(sys.executable, work / ".venv" / "bin" / "python")
    monkeypatch.setattr(system, "REPO", work)
    monkeypatch.setattr(system, "CONSOLE", work / "console")
    monkeypatch.setattr(system, "_log_path", lambda: tmp_path / "changelog.jsonl")
    restarts = []
    monkeypatch.setattr(system, "restart_soon", lambda *a: restarts.append(1))
    marker = tmp_path / "scraper-restarted"
    monkeypatch.setenv("GM_SCRAPER_RESTART", f"touch {marker}")

    def push(subject, path="console/app/main.py", text="OK = 2\n", body=""):
        (dev / path).write_text(text)
        git(dev, "commit", "-qam", subject + ("\n\n" + body if body else ""))
        git(dev, "push", "-q")
    return work, push, restarts, marker


def test_check_lists_waiting_changes(repo):
    work, push, _, _ = repo
    assert system.check()["updatable"] is False
    push("Stress test on Try it", body="Many routes at once.\n\nCo-Authored-By: x")
    s = system.check()
    assert s["updatable"] and [c["subject"] for c in s["waiting"]] == ["Stress test on Try it"]
    assert s["waiting"][0]["details"] == "Many routes at once."


def test_console_update_fast_forwards_logs_and_leaves_the_scraper(repo, env):
    c, _ = env
    work, push, restarts, marker = repo
    system.note_startup()
    push("Console change")
    r = c.post("/admin/api/system/update", headers=ADMIN)
    assert r.status_code == 200, r.text
    assert (work / "console" / "app" / "main.py").read_text() == "OK = 2\n" and restarts
    assert r.json()["scraper_changed"] is False and not marker.exists()
    log = c.get("/admin/api/changelog", headers=ADMIN).json()["entries"]
    assert log[0]["status"] == "updated" and log[0]["how"] == "console"
    assert log[0]["changes"][0]["subject"] == "Console change"
    assert system.note_startup() is None  # the restart does not log it twice


def test_scraper_change_is_checked_and_the_scraper_restarted(repo, env):
    c, _ = env
    work, push, restarts, marker = repo
    push("Scraper change", path="TrafficScraper.py", text="A = 2\n")
    r = c.post("/admin/api/system/update", headers=ADMIN).json()
    assert r["scraper_changed"] and r["scraper_restarted"] and marker.exists()
    assert "new scraper loads" in r["steps"] and "scraper restarted" in r["steps"]


def test_broken_console_rolls_back(repo, env):
    c, _ = env
    work, push, restarts, _ = repo
    before = git(work, "rev-parse", "HEAD")
    push("Broken", text="raise SystemExit(1)\n")
    r = c.post("/admin/api/system/update", headers=ADMIN)
    assert r.status_code == 409 and "rolled back" in r.json()["detail"]
    assert git(work, "rev-parse", "HEAD") == before and not restarts
    assert system.changelog()[0]["status"] == "failed"


def test_broken_scraper_rolls_back_too(repo, env):
    c, _ = env
    work, push, restarts, marker = repo
    before = git(work, "rev-parse", "HEAD")
    push("Broken scraper", path="routes.py", text="import nothing_like_this\n")
    r = c.post("/admin/api/system/update", headers=ADMIN)
    assert r.status_code == 409 and "rolled back" in r.json()["detail"]
    assert git(work, "rev-parse", "HEAD") == before and not restarts and not marker.exists()


def test_local_changes_block_update(repo):
    work, push, _, _ = repo
    (work / "console" / "app" / "main.py").write_text("OK = 99\n")
    push("Upstream change")
    s = system.check()
    assert not s["updatable"] and "local changes" in s["reason"]


def test_terminal_update_is_recorded(repo):
    work, push, _, _ = repo
    system.note_startup()
    push("Pulled by hand")
    git(work, "pull", "-q")
    e = system.note_startup()
    assert e["how"] == "updated outside the console" and e["changes"][0]["subject"] == "Pulled by hand"


def test_a_docker_console_says_how_to_update(tmp_path, monkeypatch):
    monkeypatch.setattr(system, "REPO", tmp_path)  # not a git checkout
    s = system.check()
    assert s["updatable"] is False and "docker compose" in s["reason"]


def test_who_may_update(repo, env):
    c, _ = env
    for name, role in (("dev", "developer"), ("look", "viewer"), ("boss", "admin")):
        assert c.post("/admin/api/admins", json={"username": name, "password": "a-long-password", "role": role},
                      headers=ADMIN).status_code == 201
    for name, may in (("look", False), ("dev", False), ("boss", True)):
        c.cookies.clear()
        assert c.post("/admin/session/login", json={"username": name, "password": "a-long-password"}).status_code == 200
        assert c.get("/admin/api/changelog").status_code == 200
        assert (c.get("/admin/api/system").status_code == 200) is may
    c.cookies.clear()
    assert c.get("/admin/api/changelog").status_code == 401


# ---- stress test ---------------------------------------------------------------------------------

def test_stress_sends_calls_at_once_with_different_trips(env):
    from tests.conftest import add_server
    c, fake = env
    add_server(c, "Mac mini", "mac")
    add_server(c, "NAS", "nas")
    fake.answers["mac"] = 503  # the Mac is full: every call moves to the NAS
    r = c.post("/admin/api/stress", json={"from": "3.158,101.712", "to": "3.134,101.686", "calls": 12},
               headers=ADMIN).json()
    s = r["summary"]
    assert s["calls"] == 12 and s["answered"] == 12 and s["failed"] == 0 and s["with_shape"] == 12
    assert {d["server"]: d["ok"] for d in s["by_server"]} == {"NAS": 12}
    sent = {(x.url.params["from"], x.url.params["to"]) for x in fake.calls if x.url.path.endswith("/routes/search")}
    assert len(sent) == 12, "a different trip each call, so the scraper's cache can't answer"
    assert all(x["latency_ms"] >= 0 and x["summary"].startswith("E7") for x in r["results"])
    actions = [a["action"] for a in c.get("/admin/api/audit", headers=ADMIN).json()]
    assert "tests.stress" in actions


def test_stress_one_trip_and_limits(env):
    from tests.conftest import add_server
    c, fake = env
    add_server(c, "Mac mini", "mac")
    fake.answers["mac"] = 500
    r = c.post("/admin/api/stress", json={"from": "KLCC", "to": "KL Sentral", "calls": 3, "vary": False},
               headers=ADMIN).json()
    assert r["summary"]["failed"] == 3 and r["summary"]["answered"] == 0
    assert {(x["from"], x["to"]) for x in r["results"]} == {("KLCC", "KL Sentral")}
    assert c.post("/admin/api/stress", json={"from": "a,b", "to": "c,d", "calls": 101},
                  headers=ADMIN).status_code == 422


def test_a_developer_can_try_but_not_stress(env):
    c, _ = env
    add_app(c)
    c.post("/admin/api/admins", json={"username": "dev", "password": "a-long-password", "role": "developer"},
           headers=ADMIN)
    c.post("/admin/session/login", json={"username": "dev", "password": "a-long-password"})
    assert c.post("/admin/api/stress", json={"from": "3.1,101.7", "to": "3.2,101.6", "calls": 2}).status_code == 403


def test_try_and_stress_pass_a_departure_time_through(env):
    from tests.conftest import add_server
    c, fake = env
    add_server(c, "Mac mini", "mac")
    at = "2026-12-01T00:00:00.000Z"
    assert c.post("/admin/api/try", json={"from": "3.158,101.712", "to": "3.134,101.686", "depart_at": at},
                  headers=ADMIN).json()["status"] == 200
    assert fake.calls[-1].url.params["depart_at"] == at
    c.post("/admin/api/stress", json={"from": "3.158,101.712", "to": "3.134,101.686", "calls": 2, "depart_at": at},
           headers=ADMIN)
    assert fake.calls[-1].url.params["depart_at"] == at
    c.post("/admin/api/try", json={"from": "3.158,101.712", "to": "3.134,101.686"}, headers=ADMIN)
    assert "depart_at" not in fake.calls[-1].url.params
