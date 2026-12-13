"""Sweep 7, CI fixes.

- A failed push keeps the run's commit as `unpushed.bundle` in the artifact, and the push-failed
  alert tells the owner to replay that commit onto main with tools/push.sh (whose merge drivers keep
  what later runs pushed), never to copy the artifact's whole-file snapshots over a checkout.
- `publish` opens an issue only for an alert this run checked or raised: one carried over from
  data/alerts.json whose issue was closed is not reopened by a run that never checked it.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import yaml

from ace import alerts

from ace import cli
from test_sweep3_workflows import _FakeGitHub, _from_remote, _git, _push, clones, project  # noqa: F401  (fixtures)

ROOT = Path(__file__).resolve().parents[1]
WRITERS = ("control.yml", "daily-boxes.yml", "weekly-audit.yml")


# ---------- 1: restore the unpushed commit, not file snapshots ----------

def test_push_failed_alert_says_to_replay_the_bundle_not_copy_files():
    body = alerts.push_failed_alert("Daily product box refresh", "unpushed-work-9", run_id="9").body
    assert "Copy them into a checkout" not in body
    assert "git fetch unpushed.bundle HEAD:restore" in body
    assert 'PUSH_REPLAY=1 PUSH_BRANCH=main tools/push.sh "restore" data reports backups' in body
    safe = alerts.safe_alert(alerts.push_failed_alert("Daily", "unpushed-work-9", run_id="9"), {"example.com"})
    assert "git fetch unpushed.bundle HEAD:restore" in safe.body  # public_safe keeps the commands


def test_every_writer_uploads_the_unpushed_commit_as_a_bundle():
    for name in WRITERS:
        steps = yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text())["jobs"]
        steps = next(j["steps"] for j in steps.values() if any(s.get("id") == "push" for s in j["steps"]))
        names = [s.get("name", "") for s in steps]
        keep = names.index("Keep the work that could not be pushed (push failed)")
        bundle = next(i for i, s in enumerate(steps) if "git bundle create unpushed.bundle" in s.get("run", ""))
        assert names.index("Commit and push what changed" if name != "weekly-audit.yml"
                           else "Commit and push the report") < bundle < keep, name
        assert steps[bundle]["if"] == steps[keep]["if"] and steps[bundle].get("continue-on-error") is True
        assert "unpushed.bundle" in steps[keep]["with"]["path"].split(), name


def _bundle_run(cwd: Path) -> None:
    """The workflow's bundle step, as written in daily-boxes.yml."""
    steps = yaml.safe_load((ROOT / ".github" / "workflows" / "daily-boxes.yml").read_text())["jobs"]
    run = next(s["run"] for j in steps.values() for s in j["steps"] if "git bundle create" in s.get("run", ""))
    subprocess.run(["bash", "-euc", run], cwd=cwd, check=True, capture_output=True, text=True)


def test_following_the_alert_keeps_rows_main_got_after_the_failed_run(clones, tmp_path):
    """The failed run appended a ledger row; a later run pushed another. Restoring by the alert's
    commands keeps both (before: copying the snapshot over main dropped the later row)."""
    remote, (failed, later) = clones
    header = "date,site,url,action\n"
    (later / "data" / "edits.csv").write_text(header)
    _git(later, "add", "-A")
    _git(later, "commit", "-q", "-m", "ledger")
    _git(later, "push", "-q", "origin", "HEAD:main")
    _git(failed, "pull", "-q", "--rebase", "origin", "main")
    with (failed / "data" / "edits.csv").open("a") as fh:
        fh.write("2026-12-01,example.com,https://example.com/a/,box\n")
    (failed / "data" / "last-run.json").write_text(json.dumps({"finished": "2026-12-01T05:00:00+00:00"}, indent=1) + "\n")
    _git(failed, "add", "-A")
    _git(failed, "commit", "-q", "-m", "the failed run")
    _git(failed, "fetch", "-q", "origin")
    with (later / "data" / "edits.csv").open("a") as fh:
        fh.write("2026-12-02,example.com,https://example.com/b/,box\n")
    (later / "data" / "last-run.json").write_text(json.dumps({"finished": "2026-12-08T05:00:00+00:00"}, indent=1) + "\n")
    assert _push(later, "data").returncode == 0
    _git(failed, "fetch", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main")
    _bundle_run(failed)
    shutil.copy(failed / "unpushed.bundle", later / "unpushed.bundle")
    _git(later, "pull", "-q", "origin", "main")
    body = alerts.push_failed_alert("Daily", "unpushed-work-9", run_id="9").body
    commands = re.search(r"```\n(.*?)```", body, re.S).group(1)
    env_cmd = commands.replace("tools/push.sh", f"bash {ROOT / 'tools' / 'push.sh'}")
    gitenv = (f"export PUSH_ATTEMPTS=2 PUSH_WAIT=0 PYTHONPATH={ROOT} PYTHON={shutil.which('python') or 'python'} "
              "GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.com GIT_COMMITTER_NAME=t "
              "GIT_COMMITTER_EMAIL=t@example.com GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1\n")
    done = subprocess.run(["bash", "-euc", gitenv + env_cmd], cwd=later, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    ledger = _from_remote(remote, "data/edits.csv")
    assert "https://example.com/a/" in ledger and "https://example.com/b/" in ledger
    # main's newer run record stays (an old one would make the weekly run look overdue)
    assert "2026-12-08" in (remote.parent / "check" / "data" / "last-run.json").read_text()


# ---------- 2: carried-over alerts are not reopened ----------

WEEKLY_FAILED = alerts.Alert("run-failed:weekly-commission-audit", "critical", "weekly failed", "body",
                             since="2026-11-24")
DAILY_SCOPES = ["breaker:daily-product-box-refresh", "run-failed:daily-product-box-refresh",
                "run-idle:daily-product-box-refresh", "stale-data"]


def _fresh_gh(monkeypatch):
    monkeypatch.setattr(_FakeGitHub, "issues", [])
    return _FakeGitHub("o/r", "t")


def test_publish_does_not_reopen_a_carried_alert_whose_issue_was_closed(monkeypatch):
    gh = _fresh_gh(monkeypatch)  # the owner closed the weekly run-failed issue: no open issue for it
    result = alerts.publish([WEEKLY_FAILED], DAILY_SCOPES, gh, {"example.com"}, today="2026-12-01", log=lambda m: None)
    assert result["opened"] == [] and _FakeGitHub.issues == []
    assert result["unchanged"] == ["run-failed:weekly-commission-audit"]
    # the weekly run, which checks it, still opens it
    weekly = ["run-failed:weekly-commission-audit"]
    assert alerts.publish([WEEKLY_FAILED], weekly, gh, {"example.com"}, today="2026-12-07",
                          log=lambda m: None)["opened"] == ["run-failed:weekly-commission-audit"]


def test_publish_opens_this_runs_push_failed_alert_and_leaves_open_carried_ones(monkeypatch):
    gh = _fresh_gh(monkeypatch)
    pf = alerts.push_failed_alert("Daily", "unpushed-work-9", run_id="9")
    result = alerts.publish([pf], [], gh, {"example.com"}, today="2026-12-01", raised={pf.key}, log=lambda m: None)
    assert result["opened"] == [pf.key]
    # out of scope but its issue is open: left as it is, no second issue
    again = alerts.publish([pf], [], gh, {"example.com"}, today="2026-12-02", log=lambda m: None)
    assert again["unchanged"] == [pf.key] and len(_FakeGitHub.issues) == 1


def test_cli_runs_open_their_own_alerts_but_not_carried_ones(project, monkeypatch):
    (project / "data" / "alerts.json").write_text(json.dumps(
        {"generated": "x", "checked": ["run-failed:weekly-commission-audit"],
         "alerts": [{"key": WEEKLY_FAILED.key, "severity": "critical", "title": WEEKLY_FAILED.title,
                     "body": WEEKLY_FAILED.body, "urls": [], "since": WEEKLY_FAILED.since}]}))
    monkeypatch.setenv("GITHUB_RUN_ID", "9")
    cli.main(["alerts", "--publish", "--push-failed", "unpushed-work-9"])
    cli.main(["alerts", "--publish"])  # the daily run's own alerts step
    keys = [m.group(1) for i in _FakeGitHub.issues if (m := alerts.MARKER.search(i["body"]))]
    assert [k for k in keys if k != "revenue-data"] == ["push-failed:daily-product-box-refresh:9"]
    found = {a["key"] for a in json.loads((project / "data" / "alerts.json").read_text())["alerts"]}
    assert WEEKLY_FAILED.key in found  # still carried in the file, unchanged
