#!/usr/bin/env python3
"""Should this scheduled run skip its work? Prints "true" or "false" (standard library only).

GitHub starts scheduled workflows late, sometimes by many hours. The gateway Worker
(infra/gateway/worker.js, runStarter) starts a catch-up run when a schedule slot passes without a run,
and GitHub's own run of that slot may still arrive afterwards. That late run skips its work when
another run of the same workflow was created between the slot and this run and did not fail or get
cancelled: the work of that slot is done (or being done) already. Only a scheduled run or a catch-up run
(its run-name ends in "(catch-up)") counts: a manual run may leave fixes and submissions off
(weekly-audit's apply_fixes and submit inputs), so it never stands in for the slot.

    python3 tools/schedule_guard.py --workflow .github/workflows/daily-boxes.yml \
        --runs runs.json --run-id "$GITHUB_RUN_ID"

Anything unexpected (unreadable files, this run not in the list, no schedule) prints "false": when in
doubt the run does its work.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

DONE = (None, "success")   # still running, or finished well: the slot's work is covered


def covers_slot(run: dict) -> bool:
    """A scheduled run or a gateway catch-up run does a slot's full work; a manual run may not."""
    return run.get("event") == "schedule" or "(catch-up)" in str(run.get("display_title") or "")


def cron_of(workflow_text: str) -> str:
    m = re.search(r'^\s*-\s*cron:\s*["\']([^"\']+)["\']', workflow_text, re.M)
    return m.group(1).strip() if m else ""


def last_slot(cron: str, before: datetime) -> datetime | None:
    """The latest time at or before `before` that "M H * * D" or "M H * * *" fires (as ace.alerts.last_slot)."""
    parts = cron.split()
    if len(parts) != 5 or not parts[0].isdigit() or not parts[1].isdigit():
        return None
    minute, hour, dow = int(parts[0]), int(parts[1]), parts[4]
    for back in range(0, 8):
        day = (before - timedelta(days=back)).date()
        slot = datetime(day.year, day.month, day.day, hour, minute, tzinfo=timezone.utc)
        if slot <= before and (dow == "*" or (dow.isdigit() and (day.isoweekday() % 7) == int(dow) % 7)):
            return slot
    return None


def _time(value) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def should_skip(cron: str, runs: list[dict], run_id) -> bool:
    me = next((r for r in runs if str(r.get("id")) == str(run_id)), None)
    mine = _time((me or {}).get("created_at"))
    slot = last_slot(cron, mine) if mine else None
    if slot is None:
        return False
    for r in runs:
        when = _time(r.get("created_at"))
        if str(r.get("id")) != str(run_id) and when and slot <= when < mine and r.get("conclusion") in DONE \
                and covers_slot(r):
            return True
    return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workflow", type=Path, required=True)
    ap.add_argument("--runs", type=Path, required=True, help="GitHub's list of this workflow's runs (JSON)")
    ap.add_argument("--run-id", required=True)
    a = ap.parse_args(argv)
    try:
        body = json.loads(a.runs.read_text())
        runs = body.get("workflow_runs", []) if isinstance(body, dict) else []
        skip = should_skip(cron_of(a.workflow.read_text()), [r for r in runs if isinstance(r, dict)], a.run_id)
    except (OSError, ValueError):
        skip = False
    print("true" if skip else "false")
    return 0


if __name__ == "__main__":
    sys.exit(main())
