"""Sweep 6, CI fixes.

- The data/alerts.json merge (tools/push.sh, `python -m ace.alerts merge`) no longer brings back an
  alert the branch cleared because this run carried it over from its checkout: outside this run's
  checked scopes the branch wins, and this run's own out-of-scope alert is kept only when it is new
  (not in the file the run started from, not in a scope the branch's run checked).
"""
from __future__ import annotations

import json

from ace import alerts

from test_sweep3_workflows import _from_remote, _git, _push, clones  # noqa: F401  (fixture)

WEEKLY_FAILED = {"key": "run-failed:weekly-commission-audit", "severity": "critical", "title": "weekly failed",
                 "body": "", "urls": [], "since": "2026-11-24"}
DAILY_SCOPES = ["breaker:daily-product-box-refresh", "run-failed:daily-product-box-refresh",
                "run-idle:daily-product-box-refresh", "stale-data"]
WEEKLY_SCOPES = ["breaker:weekly-commission-audit", "run-failed:weekly-commission-audit",
                 "run-idle:weekly-commission-audit", "stale-data"]


def _keys(doc):
    return [a["key"] for a in doc["alerts"]]


def test_merge_drops_a_carried_alert_the_branch_cleared():
    base = {"generated": "b", "checked": WEEKLY_SCOPES, "alerts": [WEEKLY_FAILED]}
    upstream = {"generated": "w", "checked": WEEKLY_SCOPES, "alerts": []}  # the weekly run cleared it
    mine = {"generated": "d", "checked": DAILY_SCOPES, "alerts": [WEEKLY_FAILED]}  # carried, out of scope
    assert _keys(alerts.merge_alert_files(upstream, mine)) == []
    assert _keys(alerts.merge_alert_files(upstream, mine, base)) == []


def test_merge_drops_a_carried_alert_a_person_cleared():
    """A person's push leaves `checked` as it was; the base still tells the alert was only carried."""
    base = {"generated": "b", "checked": DAILY_SCOPES, "alerts": [WEEKLY_FAILED]}
    upstream = {"generated": "b", "checked": DAILY_SCOPES, "alerts": []}
    mine = {"generated": "d", "checked": DAILY_SCOPES, "alerts": [WEEKLY_FAILED]}
    assert _keys(alerts.merge_alert_files(upstream, mine, base)) == []


def test_merge_keeps_this_runs_new_alerts_and_the_branchs_out_of_scope_ones():
    daily_failed = {**WEEKLY_FAILED, "key": "run-failed:daily-product-box-refresh"}
    pushed = {**WEEKLY_FAILED, "key": "push-failed:control:7"}  # raised by this run, no scope of its own
    base = {"alerts": []}
    upstream = {"checked": WEEKLY_SCOPES, "alerts": [WEEKLY_FAILED, {**WEEKLY_FAILED, "key": "stale-data"}]}
    mine = {"generated": "d", "checked": DAILY_SCOPES, "alerts": [daily_failed, pushed]}
    merged = alerts.merge_alert_files(upstream, mine, base)
    assert _keys(merged) == ["push-failed:control:7", "run-failed:daily-product-box-refresh",
                             "run-failed:weekly-commission-audit"]  # stale-data: this run found it clear
    assert merged["checked"] == DAILY_SCOPES and merged["generated"] == "d"
    # no branch copy at all: this run's file stands
    assert _keys(alerts.merge_alert_files({}, mine, base)) == sorted(_keys(mine))


def test_merge_cli_reads_the_base(tmp_path):
    base, ours, theirs = tmp_path / "base", tmp_path / "ours", tmp_path / "theirs"
    base.write_text(json.dumps({"checked": [], "alerts": [WEEKLY_FAILED]}))
    ours.write_text(json.dumps({"checked": [], "alerts": []}))  # a person's push removed it
    theirs.write_text(json.dumps({"generated": "d", "checked": DAILY_SCOPES, "alerts": [WEEKLY_FAILED]}))
    assert alerts.main(["merge", str(base), str(ours), str(theirs)]) == 0
    assert _keys(json.loads(ours.read_text())) == []


def test_push_does_not_revive_an_alert_the_branch_cleared(clones):  # noqa: F811
    remote, (one, two) = clones
    for clone in (one, two):  # both start from a file with the weekly run's failure
        _git(clone, "pull", "-q", "origin", "main")
    seed = one.parent / "seed"
    (seed / "data" / "alerts.json").write_text(json.dumps({"generated": "s", "checked": WEEKLY_SCOPES,
                                                           "alerts": [WEEKLY_FAILED]}, indent=1) + "\n")
    _git(seed, "commit", "-qam", "weekly failed")
    _git(seed, "push", "-q", "origin", "main")
    for clone in (one, two):
        _git(clone, "pull", "-q", "origin", "main")
    weekly = {"generated": "w", "checked": WEEKLY_SCOPES, "alerts": []}
    daily = {"generated": "d", "checked": DAILY_SCOPES,
             "alerts": [{**WEEKLY_FAILED, "key": "stale-data", "severity": "warning"}, WEEKLY_FAILED]}
    (one / "data" / "alerts.json").write_text(json.dumps(weekly, indent=1) + "\n")
    (two / "data" / "alerts.json").write_text(json.dumps(daily, indent=1) + "\n")
    assert _push(one, "data").returncode == 0
    second = _push(two, "data")
    assert second.returncode == 0, second.stderr
    merged = json.loads(_from_remote(remote, "data/alerts.json"))
    assert _keys(merged) == ["stale-data"] and merged["generated"] == "d"


def test_merge_cli_treats_an_unreadable_base_as_unknown(tmp_path):
    ours, theirs = tmp_path / "ours", tmp_path / "theirs"
    for base in (tmp_path / "missing", tmp_path / "junk", tmp_path / "list"):
        if base.name == "junk":
            base.write_text("<<<<<<<")
        elif base.name == "list":
            base.write_text("[]")
        ours.write_text(json.dumps({"checked": [], "alerts": [WEEKLY_FAILED]}))
        theirs.write_text(json.dumps({"generated": "d", "checked": DAILY_SCOPES, "alerts": []}))
        assert alerts.main(["merge", str(base), str(ours), str(theirs)]) == 0
        assert _keys(json.loads(ours.read_text())) == ["run-failed:weekly-commission-audit"]
