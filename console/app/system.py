"""Update the Google Maps console (and the scraper next to it) from the
console, and keep a change log: as on get.ocr and get.ekyc.

The console runs from the repository's `console/` folder. On the Mac mini
that checkout (~/traffic-scraper) is also the Mac's Traffic Scraper, so one
update brings both up to date:

Check: fetch the branch's upstream and list the commits waiting.
Update: fast-forward only (never over local changes); reinstall the console's
requirements and the scraper's when they changed; load the new console and the
new scraper code in separate processes to prove they start, and roll back to
the previous commit if either does not; restart the scraper when its code
changed (GM_SCRAPER_RESTART, or launchd's job on the Mac); then restart this
server in place (the same command line, a few seconds of downtime).

A console in Docker (the NAS) has no git checkout: it says so, and is updated
with `docker compose build` instead.
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

CONSOLE = Path(__file__).resolve().parent.parent   # console/
REPO = CONSOLE.parent                               # the repository: the scraper lives here
SCRAPER_LABEL = "my.getride.traffic-scraper"        # deploy/mac/install.sh's launchd job
_lock = threading.Lock()


class UpdateError(RuntimeError):
    pass


def _git(*args: str, timeout: int = 120) -> str:
    r = subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise UpdateError(f"git {' '.join(args)}: {(r.stderr or r.stdout).strip()[:500]}")
    return r.stdout.strip()


def version() -> dict:
    try:
        return {"commit": _git("rev-parse", "--short", "HEAD"), "branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
                "date": _git("log", "-1", "--format=%cI"), "subject": _git("log", "-1", "--format=%s")}
    except Exception as exc:  # noqa: BLE001 - not a git checkout (e.g. the Docker image on the NAS)
        return {"commit": None, "error": str(exc)[:200]}


def check() -> dict:
    """What an update would bring in."""
    v = version()
    if not v.get("commit"):
        return {**v, "updatable": False, "waiting": [],
                "reason": "not running from a git checkout: on the NAS, update with "
                          "`sudo docker compose build --no-cache && sudo docker compose up -d` (console/README.md)"}
    try:
        upstream = _git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    except UpdateError:
        return {**v, "updatable": False, "waiting": [], "reason": "this branch has no upstream to update from"}
    _git("fetch", "--quiet", timeout=180)
    behind = commits("HEAD", upstream)
    dirty = bool(_git("status", "--porcelain", "--untracked-files=no"))
    return {**v, "upstream": upstream, "updatable": bool(behind) and not dirty,
            "reason": "local changes in the checkout: update from the terminal" if dirty and behind else None,
            "waiting": behind}


def commits(old: str | None, new: str = "HEAD", limit: int = 200) -> list[dict]:
    """The commits in `new` that `old` lacks, newest first (just `new` when old is None)."""
    span = [f"{old}..{new}"] if old else ["-1", new]
    out = _git("log", f"--max-count={limit}", "--format=%h%x02%s%x02%cI%x02%b%x03", *span)
    rows = []
    for rec in out.split("\x03"):
        parts = rec.strip("\n").split("\x02")
        if len(parts) == 4:
            body = "\n".join(l for l in parts[3].strip().splitlines()
                             if not l.startswith(("Co-Authored-By:", "Claude-Session:"))).strip()
            rows.append({"commit": parts[0], "subject": parts[1], "date": parts[2], "details": body[:2000]})
    return rows


# --- change log: one entry per version this server has run --------------------------------
def _log_path() -> Path:
    from .config import get_settings
    return get_settings().data_dir / "changelog.jsonl"


def changelog(limit: int = 100) -> list[dict]:
    p = _log_path()
    if not p.exists():
        return []
    rows = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows[::-1][:limit]


def record(entry: dict) -> dict:
    entry = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **entry}
    p = _log_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def _last_version() -> str | None:
    for e in changelog(limit=1000):
        if e.get("status", "updated") == "updated" and e.get("to"):
            return e["to"]
    return None


def note_startup() -> dict | None:
    """Record the running version if it differs from the last one logged, so an
    update made from the terminal (git pull + restart) is captured too."""
    v = version()
    if not v.get("commit"):
        return None
    head = _git("rev-parse", "HEAD")
    last = _last_version()
    if last and head.startswith(last):
        return None
    try:
        changes = commits(last) if last else commits(None)
        if last:
            _git("merge-base", "--is-ancestor", last, "HEAD")
    except UpdateError:  # the old commit is gone (history rewritten): log just the current one
        changes = commits(None)
    how = "first recorded version" if not last else "updated outside the console"
    return record({"status": "updated", "how": how, "by": None, "from": last[:7] if last else None,
                   "to": head[:7], "changes": changes})


# --- update ---------------------------------------------------------------------------------
def _run(cmd: list[str], cwd: Path, timeout: int = 900) -> str:
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise UpdateError(f"{' '.join(cmd[:3])}…: {(r.stderr or r.stdout).strip()[-800:]}")
    return r.stdout


def _scraper_python() -> Path | None:
    """The scraper's own Python (deploy/mac/install.sh makes REPO/.venv), or None
    when the scraper doesn't run from this checkout (the NAS's is in Docker)."""
    py = REPO / ".venv" / "bin" / "python"
    return py if py.exists() else None


def _scraper_restart_cmd() -> list[str] | None:
    """How to restart the scraper next to this console: GM_SCRAPER_RESTART, or on
    a Mac the launchd job deploy/mac/install.sh made. None: not restarted here."""
    custom = os.environ.get("GM_SCRAPER_RESTART", "").strip()
    if custom:
        return shlex.split(custom)
    if sys.platform == "darwin" and (Path.home() / "Library" / "LaunchAgents" / f"{SCRAPER_LABEL}.plist").exists():
        return ["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{SCRAPER_LABEL}"]
    return None


def _changed(before: str, after: str) -> list[str]:
    out = _git("diff", "--name-only", before, after)
    return [p for p in out.splitlines() if p]


def update() -> dict:
    """Pull, install, verify; raises UpdateError (after rolling back) on failure."""
    if not _lock.acquire(blocking=False):
        raise UpdateError("an update is already running")
    try:
        info = check()
        if not info.get("updatable"):
            raise UpdateError(info.get("reason") or "already up to date")
        before = _git("rev-parse", "HEAD")
        steps = []
        _git("merge", "--ff-only", info["upstream"])
        after = _git("rev-parse", "HEAD")
        steps.append(f"code {before[:7]} → {after[:7]}")
        changed = _changed(before, after)
        console_changed = [p for p in changed if p.startswith("console/")]
        scraper_changed = [p for p in changed if not p.startswith(("console/", "deploy/", "images/"))
                           and p.endswith((".py", ".txt"))]
        scraper_py = _scraper_python()
        try:
            if "console/requirements.txt" in changed:
                _run([sys.executable, "-m", "pip", "install", "-q", "-r", "requirements.txt"], CONSOLE)
                steps.append("console requirements installed")
            if scraper_py and {"requirements.txt", "requirements-server.txt"} & set(changed):
                _run([str(scraper_py), "-m", "pip", "install", "-q", "-r", "requirements-server.txt"], REPO)
                steps.append("scraper requirements installed")
            # Prove the new code starts before anything is restarted.
            _run([sys.executable, "-c", "import app.main"], CONSOLE, timeout=120)
            steps.append("new console loads")
            if scraper_py and scraper_changed:
                _run([str(scraper_py), "-c", "import TrafficScraper, routes"], REPO, timeout=120)
                steps.append("new scraper loads")
        except Exception as exc:
            _git("reset", "--hard", before)
            raise UpdateError(f"rolled back to {before[:7]}: {exc}") from exc
        scraper_restarted = False
        if scraper_changed:
            cmd = _scraper_restart_cmd()
            if cmd:
                try:
                    _run(cmd, REPO, timeout=60)
                    scraper_restarted = True
                    steps.append("scraper restarted")
                except Exception as exc:  # noqa: BLE001 - the console update still stands
                    steps.append(f"the scraper could not be restarted ({str(exc)[:160]}): restart it by hand")
            else:
                steps.append("the scraper's code changed: restart it where it runs")
        return {"steps": steps, "from": before[:7], "to": after[:7], "applied": info["waiting"],
                "console_changed": bool(console_changed), "scraper_changed": bool(scraper_changed),
                "scraper_restarted": scraper_restarted}
    finally:
        _lock.release()


def restart_soon(delay: float = 1.0) -> None:
    """Replace this process with a fresh one, same command line, after the
    response has gone out. Under launchd (KeepAlive) the job would also be
    started again if it simply exited."""
    def go():
        time.sleep(delay)
        os.execv(sys.executable, [sys.executable, *sys.argv])
    threading.Thread(target=go, daemon=True).start()
