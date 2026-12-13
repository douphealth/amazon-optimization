"""Workflow contracts from the third sweep.

- The dashboard's requester (the signed-in email) is never printed in a step's log nor committed.
- The writing jobs check out the branch tip (a queued run or a re-run must not build on the commit
  from before the earlier run's push), the wordpress-writes group stays at workflow level (a late
  scheduled run's guard must see how the run it waited behind ended), and a re-run's saves get a
  run id of their own in the purge queue.
- A push-failed alert has one key per run and reaches data/alerts.json from the open issues.
- data/alerts.json and a report's fix-log.csv are merged, not overwritten, when two pushes meet.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from ace import alerts, cli

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
WORK_JOBS = {"daily-boxes.yml": "refresh", "weekly-audit.yml": "audit", "control.yml": "control"}
GROUP = {"group": "wordpress-writes", "cancel-in-progress": False}


def _wf(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text())


# ---------- 3: the requester's email address ----------

def test_no_control_step_reads_the_raw_requester():
    """A step's env and script are printed in its (public) log, so the raw input never reaches one."""
    wf = _wf("control.yml")
    for job in wf["jobs"].values():
        for step in job["steps"]:
            text = json.dumps({k: step.get(k) for k in ("env", "run", "with")})
            assert "inputs.requested_by }}" not in text, step.get("name")
            for value in (step.get("env") or {}).values():
                assert "inputs.requested_by" not in str(value) or "&&" in str(value), step.get("name")
    check = next(s for s in wf["jobs"]["control"]["steps"] if s.get("id") == "check")
    assert check["env"]["REQUESTED_FROM"] == "${{ inputs.requested_by != '' && 'the dashboard' || 'the Actions tab' }}"
    assert 'echo "Requested from: $REQUESTED_FROM"' in check["run"]


def test_requester_label_never_keeps_an_email():
    assert cli.requester_label("owner@example.com") == "the owner"
    assert cli.requester_label("  ") == "the owner" and cli.requester_label(None) == "the owner"
    assert cli.requester_label("the night editor") == "the night editor"


def test_withdraw_in_plan_never_writes_the_email(tmp_path):
    plan = tmp_path / "plan.json"
    entry = cli.withdraw_in_plan("https://example.com/a/", "owner@example.com", plan)
    assert entry["why"] == "removed from the dashboard by the owner"
    assert "@" not in plan.read_text()


# ---------- 4: stale checkouts, the concurrency slot and re-runs ----------

def test_writing_jobs_check_out_the_branch_tip_and_the_whole_run_waits_in_the_group():
    for name, work in WORK_JOBS.items():
        wf = _wf(name)
        # Workflow level: the guard runs only once the run ahead has finished, so it skips only when
        # that run did the slot's work (schedule_guard counts a still-running run as done).
        # Contract changed (P9): control.yml has a group per request instead (tests/test_gateway_p9_dec11.py).
        if name == "control.yml":
            assert wf["concurrency"] == {"group": "control-${{ inputs.action }}-${{ inputs.url }}", "cancel-in-progress": False}
        else:
            assert wf["concurrency"] == GROUP, name
        job = wf["jobs"][work]
        assert all("concurrency" not in j for j in wf["jobs"].values()), name
        checkout = job["steps"][0]
        assert checkout["uses"].startswith("actions/checkout@") and checkout["with"]["ref"] == "${{ github.ref_name }}", name
        if name != "control.yml":
            assert job["needs"] == "guard", name
            assert wf[True]["workflow_dispatch"]["inputs"]["catch_up"]["type"] == "boolean", name
            assert "(catch-up)" in wf["run-name"], name


def test_a_rerun_queues_its_saves_under_its_own_run_id(monkeypatch):
    monkeypatch.delenv("GITHUB_RUN_ATTEMPT", raising=False)
    assert cli._with_attempt("refresh-2026-12-01-99") == "refresh-2026-12-01-99"
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    assert cli._with_attempt("refresh-2026-12-01-99") == "refresh-2026-12-01-99"  # attempt 1 as before
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    assert cli._with_attempt("refresh-2026-12-01-99") == "refresh-2026-12-01-99-attempt2"
    assert cli._with_attempt("") == ""


def test_purge_queue_from_log_uses_the_attempt(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "sites.yaml").write_text("sites:\n  - domain: example.com\n")
    log = tmp_path / "reports" / "refresh-2026-12-01" / "fix-log.csv"
    log.parent.mkdir(parents=True)
    log.write_text("site,url,post_id,fixes,status,detail,remaining\n"
                   "example.com,https://example.com/a/,1,box,live_stale_cache,,\n")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "3")
    cli.main(["purge-queue", "--from-log", str(log), "--run", "refresh-2026-12-01-7"])
    queue = json.loads((tmp_path / "data" / "purge-queue.json").read_text())
    entries = queue["entries"] if isinstance(queue, dict) else queue
    assert [e["run"] for e in entries] == ["refresh-2026-12-01-7-attempt3"]


# ---------- tools/push.sh ----------

def _git(cwd, *args):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["git", "-c", "user.name=ace-test", "-c", "user.email=ace-test@example.invalid", *args], cwd=cwd, capture_output=True, text=True, check=True, env=env)


def _push(cwd, *paths):
    env = {**os.environ, "PUSH_ATTEMPTS": "2", "PUSH_WAIT": "0", "PYTHON": shutil.which("python") or "python",
           "PYTHONPATH": str(ROOT), "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["bash", str(ROOT / "tools" / "push.sh"), "test run", *paths], cwd=cwd, capture_output=True,
                          text=True, env=env, timeout=120)


@pytest.fixture
def clones(tmp_path):
    if not shutil.which("git"):
        pytest.skip("git is not installed")
    remote = tmp_path / "remote.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    seed = tmp_path / "seed"
    _git(tmp_path, "clone", "-q", str(remote), str(seed))
    _git(seed, "checkout", "-q", "-b", "main")
    shutil.copy(ROOT / ".gitattributes", seed / ".gitattributes")
    (seed / "data").mkdir()
    (seed / "data" / "alerts.json").write_text(json.dumps({"generated": "s", "alerts": [], "checked": []}) + "\n")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-q", "-m", "seed")
    _git(seed, "push", "-q", "origin", "main")
    out = []
    for name in ("one", "two"):
        _git(tmp_path, "clone", "-q", str(remote), str(tmp_path / name))
        out.append(tmp_path / name)
    return remote, out


def _from_remote(remote: Path, path: str) -> str:
    check = remote.parent / "check"
    _git(remote.parent, "clone", "-q", str(remote), str(check))
    return (check / path).read_text()


def test_push_merges_a_rerun_fix_log_instead_of_failing(clones):
    """Attempt 1 pushed its fix-log; the re-run's own copy of the same report must not stop the push."""
    remote, (one, two) = clones
    header = "site,url,post_id,fixes,status,detail,remaining\n"
    for clone, rows in ((one, "example.com,https://example.com/a/,1,box,fixed,,\n"),
                        (two, "example.com,https://example.com/a/,1,,nothing_to_change,,\n"
                              "example.com,https://example.com/b/,2,box,fixed,,\n")):
        log = clone / "reports" / "refresh-2026-12-01" / "fix-log.csv"
        log.parent.mkdir(parents=True)
        log.write_text(header + rows)
    assert _push(one, "reports").returncode == 0
    second = _push(two, "reports")
    assert second.returncode == 0, second.stderr
    merged = _from_remote(remote, "reports/refresh-2026-12-01/fix-log.csv")
    assert "https://example.com/a/,1,box,fixed" in merged  # the saved status is kept
    assert "https://example.com/b/,2,box,fixed" in merged and "nothing_to_change" not in merged


def test_push_keeps_the_other_workflows_alerts(clones):
    """The daily run pushed a run-failed alert; a weekly run built on the older alerts.json keeps it."""
    remote, (one, two) = clones
    daily = {"generated": "d", "checked": ["run-failed:daily-product-box-refresh", "stale-data"],
             "alerts": [{"key": "run-failed:daily-product-box-refresh", "severity": "critical", "title": "daily failed",
                         "body": "", "urls": [], "since": "2026-12-01"}]}
    weekly = {"generated": "w", "checked": ["run-failed:weekly-commission-audit", "stale-data"],
              "alerts": [{"key": "run-idle:weekly-commission-audit", "severity": "warning", "title": "idle",
                          "body": "", "urls": [], "since": "2026-12-01"}]}
    (one / "data" / "alerts.json").write_text(json.dumps(daily, indent=1) + "\n")
    (two / "data" / "alerts.json").write_text(json.dumps(weekly, indent=1) + "\n")
    assert _push(one, "data").returncode == 0
    second = _push(two, "data")
    assert second.returncode == 0, second.stderr
    merged = json.loads(_from_remote(remote, "data/alerts.json"))
    assert {a["key"] for a in merged["alerts"]} == {"run-failed:daily-product-box-refresh", "run-idle:weekly-commission-audit"}
    assert merged["checked"] == weekly["checked"] and merged["generated"] == "w"


# ---------- 8: the alerts.json merge ----------

def test_merge_alert_files_lets_this_run_decide_only_its_checked_scopes():
    upstream = {"alerts": [{"key": "run-failed:daily", "severity": "critical"}, {"key": "stale-data", "severity": "warning"}]}
    mine = {"generated": "g", "checked": ["stale-data", "run-failed:weekly"], "alerts": [{"key": "run-idle:weekly", "severity": "warning"}]}
    merged = alerts.merge_alert_files(upstream, mine)
    # stale-data was checked by this run and found clear: gone; the daily run's alert is kept
    assert [a["key"] for a in merged["alerts"]] == ["run-failed:daily", "run-idle:weekly"]
    assert merged["checked"] == mine["checked"]


def test_alerts_merge_cli_fails_cleanly_on_bad_input(tmp_path):
    ours, theirs = tmp_path / "ours", tmp_path / "theirs"
    ours.write_text("{}")
    theirs.write_text("<<<<<<<")
    assert alerts.main(["merge", os.devnull, str(ours), str(theirs)]) == 1
    assert alerts.main(["nope"]) == 2


# ---------- 7: push-failed alerts ----------

def test_each_failed_push_has_its_own_alert_key():
    a = alerts.push_failed_alert("Daily product box refresh", "unpushed-work-1", run_id="1")
    b = alerts.push_failed_alert("Daily product box refresh", "unpushed-work-2", run_id="2")
    assert a.key == "push-failed:daily-product-box-refresh:1" and b.key == "push-failed:daily-product-box-refresh:2"
    assert alerts.push_failed_alert("Control", "x").key == "push-failed:control"  # no run id: as before


class _FakeGitHub:
    issues: list = []

    def __init__(self, repo, token, **kw):
        pass

    def open_issues(self):
        return [i for i in self.issues if i["state"] == "open"]

    def create(self, title, body):
        self.issues.append({"number": len(self.issues) + 1, "title": title, "body": body, "state": "open"})
        return self.issues[-1]

    def update(self, number, **fields):
        self.issues[number - 1].update(fields)
        return self.issues[number - 1]

    def comment(self, number, body):
        return {}


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "sites.yaml").write_text("sites:\n  - domain: example.com\n")
    for k, v in {"GITHUB_TOKEN": "x" * 8, "GITHUB_REPOSITORY": "o/r", "GITHUB_SERVER_URL": "https://github.com",
                 "GITHUB_WORKFLOW": "Daily product box refresh"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("ALERT_WEBHOOK_URL", raising=False)
    monkeypatch.setattr(_FakeGitHub, "issues", [])
    monkeypatch.setattr(alerts, "GitHub", _FakeGitHub)
    cli.main(["health", "--step", "refresh=success:", "--workflow", "Daily product box refresh", "--event", "schedule"])
    return tmp_path


def test_a_later_run_puts_the_open_push_failed_alerts_into_alerts_json(project, monkeypatch):
    committed = (project / "data" / "alerts.json")
    cli.main(["alerts", "--publish"])
    before = committed.read_text()  # what is on the branch: the failed runs cannot push their alerts.json
    for run in ("11", "12"):
        monkeypatch.setenv("GITHUB_RUN_ID", run)
        cli.main(["alerts", "--publish", "--push-failed", f"unpushed-work-{run}"])
        committed.write_text(before)
    pushed = [i for i in _FakeGitHub.issues if "push-failed" in i["body"]]  # (the revenue-data blocker is open too)
    assert [i["state"] for i in pushed] == ["open", "open"]  # the second did not rewrite the first
    assert "unpushed-work-11" in pushed[0]["body"] and "unpushed-work-12" in pushed[1]["body"]
    bodies = [i["body"] for i in _FakeGitHub.issues]
    monkeypatch.setenv("GITHUB_RUN_ID", "13")
    cli.main(["alerts", "--publish"])  # the next run, from the branch's alerts.json
    found = {a["key"]: a for a in json.loads(committed.read_text())["alerts"]}
    assert {"push-failed:daily-product-box-refresh:11", "push-failed:daily-product-box-refresh:12"} <= set(found)
    assert found["push-failed:daily-product-box-refresh:11"]["severity"] == "critical"
    assert "unpushed-work-11" in found["push-failed:daily-product-box-refresh:11"]["body"]
    assert [i["body"] for i in _FakeGitHub.issues] == bodies  # read back exactly: the issues are not rewritten
    # a person restored the first run's work and closed its issue: it leaves alerts.json
    pushed[0]["state"] = "closed"
    cli.main(["alerts", "--publish"])
    keys = {a["key"] for a in json.loads(committed.read_text())["alerts"]}
    assert "push-failed:daily-product-box-refresh:11" not in keys and "push-failed:daily-product-box-refresh:12" in keys
    assert pushed[1]["state"] == "open"


def test_without_a_token_push_failed_alerts_are_carried_over(project, monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID", "21")
    cli.main(["alerts", "--push-failed", "unpushed-work-21"])
    monkeypatch.delenv("GITHUB_TOKEN")
    monkeypatch.delenv("GITHUB_RUN_ID")
    cli.main(["alerts"])
    keys = {a["key"] for a in json.loads((project / "data" / "alerts.json").read_text())["alerts"]}
    assert "push-failed:daily-product-box-refresh:21" in keys
