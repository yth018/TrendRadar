"""Trigger the existing serialized daily workflow in Beijing time. Never post notifications."""
import io
import json
import os
from datetime import datetime
from pathlib import Path
from zipfile import ZipFile
from zoneinfo import ZoneInfo

import requests

API = "https://api.github.com/repos/yth018/TrendRadar"
WORKFLOW = "/actions/workflows/crawler.yml"
ZONE = ZoneInfo("Asia/Shanghai")


def plan(now):
    if now.weekday() >= 5:
        return None
    minute = now.hour * 60 + now.minute
    for start, end, action in [(450, 465, "prepare"), (475, 479, "increment"),
                               (480, 495, "daily"), (495, 540, "check")]:
        if start <= minute < end:
            return action
    return None


def get(session, endpoint):
    response = session.get(API + endpoint, timeout=20)
    response.raise_for_status()
    return response.json()


def delivery(session, day):
    # Restrict the state to the master crawler, as in scripts/restore_crawler_state.py.
    workflow = get(session, WORKFLOW)
    if workflow["state"] != "active":
        raise RuntimeError("crawler disabled")
    artifacts = get(session, "/actions/artifacts?name=trendradar-state&per_page=100")["artifacts"]
    for artifact in sorted(artifacts, key=lambda a: (a["created_at"], a["id"]), reverse=True):
        run = artifact["workflow_run"]
        if artifact["expired"] or run["head_branch"] != "master":
            continue
        if get(session, f"/actions/runs/{run['id']}")["workflow_id"] != workflow["id"]:
            continue
        # requests strips Authorization on cross-host redirects to signed artifact URLs.
        response = session.get(API + f"/actions/artifacts/{artifact['id']}/zip", timeout=30)
        response.raise_for_status()
        with ZipFile(io.BytesIO(response.content)) as archive:
            for prefix in ("", "output/"):
                record = f"{prefix}briefings/{day}.json"
                if record in archive.namelist():
                    return json.loads(archive.read(record)).get("status") or "unknown"
            if not any(n.startswith(("news/", "output/news/")) for n in archive.namelist()):
                raise RuntimeError("invalid crawler archive")
            return "absent"
    raise RuntimeError("missing crawler archive")


def run(session, now, state, inspect=False):
    action = plan(now)
    day = now.date().isoformat()
    if inspect:
        print(day, delivery(session, day))
        return
    if not action:
        return
    marker = state / f"{day}-{action}"
    if marker.exists():
        return
    if action in ("check", "increment"):
        runs = get(session, WORKFLOW + "/runs?branch=master&per_page=10")["workflow_runs"]
        if any(r["status"] != "completed" for r in runs):
            print("Crawler pending or active, skip", action)
            return
        if action == "check":
            status = delivery(session, day)
            print(day, status)
            if status != "absent":
                return
            # A failed or cancelled run might have notified before losing its artifact.
            if any(r["created_at"] >= day + "T00:00:00Z" and r["conclusion"] != "success" for r in runs):
                print("Uncertain morning run; no automatic resubmission")
                return
    preparing = action in ("prepare", "increment")
    body = {"ref": "master", "inputs": {"prepare": preparing, "dry_run": preparing,
                                         "as_daily": not preparing, "dispatch_day": day}}
    # A lost response must not result in repeated POSTs for the same timer slot.
    marker.touch(exist_ok=False)
    result = session.post(API + WORKFLOW + "/dispatches", json=body, timeout=30, allow_redirects=False)
    if result.status_code not in (200, 201, 204):
        raise RuntimeError(f"dispatch HTTP {result.status_code}")
    print(day, action, "dispatch accepted", result.status_code)


if __name__ == "__main__":
    import sys
    os.umask(0o077)
    root = Path("/srv/trendradar")
    session = requests.Session()
    session.headers["Authorization"] = "Bearer " + (root / "private/scheduler-token").read_text().strip()
    try:
        run(session, datetime.now(ZONE), root / "scheduler", inspect=sys.argv[1:] == ["--inspect"])
    except Exception as error:
        # Avoid logging request URLs, tokens or signed download links.
        raise SystemExit(str(error) if type(error) is RuntimeError else type(error).__name__)
