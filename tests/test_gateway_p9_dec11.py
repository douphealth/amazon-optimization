"""P9 dispatch audit (2026-12-11): the gateway's dispatches and the workflows' concurrency groups.

- control.yml had the scheduled writers' `wordpress-writes` group. GitHub keeps one pending run per
  group and cancels it when a third arrives, so a control run the gateway had answered 202 for could
  be dropped. It now has a group per request; the scheduled writers keep theirs.
- ace.purgequeue.merge (the git merge driver) cut the queue to MAX_ENTRIES silently; it now says how
  many of the oldest it dropped, as add() does.

The Worker's side (idempotent dispatch, catch-up retries, purge verification, KV read failures) is
tested in infra/gateway/worker.test.mjs ("P9 regressions")."""
from pathlib import Path

import yaml

from ace import purgequeue

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


def _wf(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text())


def test_control_runs_never_share_the_scheduled_writers_group():
    control = _wf("control.yml")["concurrency"]
    assert control["group"] != "wordpress-writes" and control["cancel-in-progress"] is False
    # keyed by the request: distinct requests never cancel each other, identical ones collapse
    inputs = _wf("control.yml")[True]["workflow_dispatch"]["inputs"]
    assert "${{ inputs.action }}" in control["group"] and "${{ inputs.url }}" in control["group"]
    assert {"action", "url"} <= set(inputs)
    for name in ("daily-boxes.yml", "weekly-audit.yml"):
        assert _wf(name)["concurrency"] == {"group": "wordpress-writes", "cancel-in-progress": False}, name
    # what makes running beside them safe is said where the group is set
    text = (WORKFLOWS / "control.yml").read_text()
    assert "ace/locks.py" in text and "fail closed" in text


def test_control_workflow_writes_take_the_shared_lock():
    """The reason a control run may overlap a scheduled one: its writers take ACE's page locks."""
    act = next(s for s in _wf("control.yml")["jobs"]["control"]["steps"] if s.get("id") == "act")
    assert "ACE_LOCKS_URL" in act["env"] and "ACE_LOCKS_TOKEN" in act["env"]


def _entries(n, start=0):
    return [{"url": f"https://example.com/p{i}/", "expect": "", "saved": f"2026-12-11T10:{i:02d}:00Z", "run": "r"}
            for i in range(start, start + n)]


def test_merge_over_the_cap_drops_the_oldest_and_says_how_many(monkeypatch, capsys):
    monkeypatch.setattr(purgequeue, "MAX_ENTRIES", 4)
    merged = purgequeue.merge(_entries(3), _entries(3, start=3))
    assert [e["url"] for e in merged] == [f"https://example.com/p{i}/" for i in (2, 3, 4, 5)]   # oldest two gone
    err = capsys.readouterr().err
    assert "2 oldest entries dropped" in err and "will not be purged" in err


def test_merge_under_the_cap_says_nothing(monkeypatch, capsys):
    monkeypatch.setattr(purgequeue, "MAX_ENTRIES", 10)
    assert len(purgequeue.merge(_entries(3), _entries(3, start=3))) == 6
    assert capsys.readouterr().err == ""
