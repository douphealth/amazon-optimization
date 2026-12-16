"""Regression tests for the CI and alert fixes: offline, no real HTTP, no credentials."""
import json
from datetime import datetime, timezone
from pathlib import Path

from ace import alerts, health
from ace.config import Config, Site

ROOT = Path(__file__).resolve().parent.parent


def _cfg():
    return Config(account_tag_prefix="papalex", marketplace="www.amazon.com",
                  sites=[Site(domain="example.com", name="Example")])


def _health(workflow, steps, did_work):
    return {"run": {"workflow": workflow, "event": "schedule", "steps": steps}, "did_work": did_work,
            "breaker_tripped": False, "creators_calls": 0}


# ---------- one alerts file, two workflows ----------

def _alerts_run(tmp_path, h, now):
    path = tmp_path / "alerts.json"
    previous = json.loads(path.read_text()) if path.exists() else None
    found, checked = alerts.compute(_cfg(), h=h, reports_root=tmp_path / "reports", data_root=tmp_path / "data",
                                    previous=previous, now=now, workflows=tmp_path)
    alerts.write(found, checked, path, now=now)
    return {a["key"]: a for a in json.loads(path.read_text())["alerts"]}


def test_alerts_of_the_other_workflow_survive_and_keep_since_and_body(tmp_path):
    weekly = _health("Weekly commission audit", {"audit": "ran", "rank": "failed: the step failed", "fix": "skipped: x"}, False)
    daily = _health("Daily product box refresh", {"refresh": "skipped: no Creators API secrets"}, False)
    first = _alerts_run(tmp_path, weekly, datetime(2026, 11, 30, 6, tzinfo=timezone.utc))
    assert {"run-failed:weekly-commission-audit", "run-idle:weekly-commission-audit"} <= set(first)
    after_daily = _alerts_run(tmp_path, daily, datetime(2026, 12, 1, 4, tzinfo=timezone.utc))
    # the daily run cannot check the weekly run: its critical alert stays on the record, unchanged
    assert after_daily["run-failed:weekly-commission-audit"] == first["run-failed:weekly-commission-audit"]
    assert after_daily["run-idle:weekly-commission-audit"] == first["run-idle:weekly-commission-audit"]
    assert after_daily["run-idle:daily-product-box-refresh"]["since"] == "2026-12-01"
    again = _alerts_run(tmp_path, weekly, datetime(2026, 12, 7, 6, tzinfo=timezone.utc))
    for key in ("run-failed:weekly-commission-audit", "run-idle:weekly-commission-audit"):
        assert again[key]["since"] == "2026-11-30" and again[key]["body"] == first[key]["body"], key
        assert alerts.render(alerts.Alert(**again[key])) == alerts.render(alerts.Alert(**first[key]))
    assert again["run-idle:daily-product-box-refresh"]["since"] == "2026-12-01"  # the daily's is kept too
    cleared = _alerts_run(tmp_path, _health("Weekly commission audit", {"audit": "ran", "pull": "ran"}, True),
                          datetime(2026, 12, 14, 6, tzinfo=timezone.utc))
    assert "run-failed:weekly-commission-audit" not in cleared  # its own workflow clears it
    assert "run-idle:daily-product-box-refresh" in cleared


# ---------- steps after a failure ----------

def test_steps_skipped_after_a_failure_are_not_reached_not_unrequested(tmp_path):
    now = datetime(2026, 11, 30, 6, tzinfo=timezone.utc)
    h = health.build({"audit": "success:", "pull": "success:", "rank": "failure:", "fix": "skipped:", "submit": "skipped:"},
                     "Weekly commission audit", "schedule", now=now, data_root=tmp_path)
    assert h["run"]["steps"]["fix"] == health.NOT_REACHED and h["run"]["steps"]["submit"] == health.NOT_REACHED
    assert health.run_record(h, None)["fix"] == health.NOT_REACHED
    # a step skipped on purpose keeps its reason, after a failure too
    asked = health.build({"rank": "failure:", "fix": "skipped:not requested (apply_fixes was off for this manual run)"},
                         "Weekly", "workflow_dispatch", now=now, data_root=tmp_path)
    assert asked["run"]["steps"]["fix"] == "skipped: not requested (apply_fixes was off for this manual run)"
    # without an earlier failure an unexplained skip is still "condition not met"
    assert health.build({"fix": "skipped:"}, "W", "schedule", now=now, data_root=tmp_path)["run"]["steps"]["fix"].startswith("skipped: condition")
    found = {a.key: a for a in alerts.run_alerts({**h, "did_work": False})[0]}
    idle = found["run-idle:weekly-commission-audit"]
    assert "WP_AUTH" not in idle.body and "INDEXNOW_KEY" not in idle.body  # not pointed at secrets
    assert "failed first" in idle.body and "run-failed:weekly-commission-audit" in found


def test_weekly_health_step_gives_requested_skips_a_reason():
    import yaml
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "weekly-audit.yml").read_text())
    env = next(s for s in wf["jobs"]["audit"]["steps"] if s.get("id") == "health")["env"]
    assert "inputs.apply_fixes" in env["S_FIX"] and "not requested" in env["S_FIX"]
    assert "inputs.submit" in env["S_SUBMIT"] and "not requested" in env["S_SUBMIT"]


# ---------- the missed-schedule check ----------

def test_schedule_check_ignores_cancelled_runs_and_uses_created_at():
    now = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
    runs = {"workflow_runs": [
        {"event": "schedule", "status": "completed", "conclusion": "cancelled", "created_at": "2026-11-30T05:20:00Z",
         "run_started_at": "2026-11-30T05:20:00Z"},
        {"event": "schedule", "status": "completed", "conclusion": "skipped", "created_at": "2026-12-01T05:20:00Z"},
        {"event": "schedule", "status": "completed", "conclusion": "success", "created_at": "2026-11-16T05:20:00Z",
         "run_started_at": "2026-11-16T05:21:00Z"}]}
    found, _ = alerts.schedule_alerts(None, None, now, runs=runs, weekly_cron="17 5 * * 1")
    assert [(a.key, a.severity) for a in found] == [("schedule:weekly", "warning")]
    assert "2026-11-16" in found[0].body  # the last run that really ran
    rerun = {"workflow_runs": [{"event": "schedule", "status": "completed", "conclusion": "success", "run_attempt": 2,
                                "created_at": "2026-11-23T05:25:00Z", "run_started_at": "2026-11-26T09:00:00Z"}]}
    found, _ = alerts.schedule_alerts(None, None, datetime(2026, 11, 27, 12, tzinfo=timezone.utc), runs=rerun,
                                      weekly_cron="17 5 * * 1")
    assert found == []  # a re-run on Thursday is not a Monday run that started 75 hours late


# ---------- registry merge ----------

def test_registry_merge_removal_wins_over_a_bookkeeping_only_change():
    from ace import registry_merge
    base = {"u": {"asins": ["A"], "checked": "2026-11-28", "run": "2026-11-23"}}
    checked = {"u": {"asins": ["A"], "checked": "2026-11-30", "run": "2026-11-23"}}  # ledger.mark_checked
    assert registry_merge.merge(base, {}, checked) == {}  # a session removed the box; the refresh only confirmed it
    assert registry_merge.merge(base, checked, {}) == {}
    rebuilt = {"u": {"asins": ["B"], "checked": "2026-11-30", "run": "refresh-2026-11-30"}}
    assert registry_merge.merge(base, {}, rebuilt) == rebuilt  # a real change on the other side is kept
    flagged = {"u": {**base["u"], "removed_by_editor": "2026-11-29"}}
    assert registry_merge.merge(base, {}, flagged) == flagged


# ---------- plan-new --verify and the Creators breaker ----------

class _Client:
    def __init__(self, calls, failures=0, broken=False):
        self.calls, self.failures, self.broken = calls, failures, broken


def _plan_new_env(tmp_path, monkeypatch, client, verify):
    from ace import amazon, cli, planner
    monkeypatch.chdir(tmp_path)
    # the engine's own relative path, now inside tmp_path (conftest points it at a scratch file by default)
    monkeypatch.setattr(health, "BREAKER", Path("data/amazon-breaker.json"))
    (tmp_path / "sites.yaml").write_text("sites:\n  - domain: example.com\n")
    monkeypatch.setenv("GITHUB_RUN_ID", "555")
    monkeypatch.setattr(amazon.Creators, "from_env", classmethod(lambda cls, **kw: client))
    monkeypatch.setattr(planner, "latest_report", lambda out=None, **kw: tmp_path)
    monkeypatch.setattr(planner, "load_pages", lambda folder: {})
    monkeypatch.setattr(planner, "plan_new", lambda *a, **kw: {})
    monkeypatch.setattr(planner, "verify", verify)
    return cli


def test_plan_new_verify_records_its_creators_calls_and_breaker(tmp_path, monkeypatch):
    client = _Client(calls=9, failures=3, broken=True)
    cli = _plan_new_env(tmp_path, monkeypatch, client, lambda plan, c, tag_for, **kw: {"checked": 0})
    cli.main(["plan-new", "--verify"])
    h = health.build({"plan": "success:"}, "Weekly commission audit", "schedule",
                     breaker=health._read_json(tmp_path / "data" / "amazon-breaker.json"), run_id="555", data_root=tmp_path)
    assert h["breaker_tripped"] is True and h["creators_calls"] == 9
    assert "breaker:weekly-commission-audit" in [a.key for a in alerts.run_alerts(h)[0]]
    # the fix step of the same run has its own client: the run's totals cover both, the trip is kept
    health.record_creators(_Client(calls=2), "fix", Path("reports/2026-11-30"), path=tmp_path / "data" / "amazon-breaker.json")
    after = health._read_json(tmp_path / "data" / "amazon-breaker.json")
    h = health.build({"fix": "success:"}, "Weekly", "schedule", breaker=after, run_id="555", data_root=tmp_path)
    assert h["creators_calls"] == 11 and h["breaker_tripped"] is True
    assert set(after["commands"]) == {"plan-new", "fix"}


def test_plan_new_verify_records_even_when_verify_raises(tmp_path, monkeypatch):
    import pytest

    def boom(plan, client, tag_for, **kw):
        client.calls, client.broken = 4, True
        raise RuntimeError("critic crashed")
    cli = _plan_new_env(tmp_path, monkeypatch, _Client(calls=0), boom)
    with pytest.raises(RuntimeError):
        cli.main(["plan-new", "--verify"])
    breaker = health._read_json(tmp_path / "data" / "amazon-breaker.json")
    assert breaker["breaker_tripped"] is True and breaker["creators_calls"] == 4 and breaker["run_id"] == "555"


def test_weekly_health_records_the_plan_and_shortlinks_steps(tmp_path):
    import yaml
    steps = yaml.safe_load((ROOT / ".github" / "workflows" / "weekly-audit.yml").read_text())["jobs"]["audit"]["steps"]
    ids = [s.get("id") for s in steps]
    rec = steps[ids.index("health")]
    for name in ("plan", "shortlinks"):
        assert ids.index(name) < ids.index("health")
        var = f"S_{name.upper()}"
        assert rec["env"][var] == f"${{{{ steps.{name}.outcome }}}}:${{{{ steps.{name}.outputs.skip }}}}"
        assert f'--step "{name}=${var}"' in rec["run"]
    passed = [part.split("=")[0].strip('"') for part in rec["run"].split("--step ")[1:]]
    assert passed == [i for i in ids if i in passed]  # in workflow order, so "not reached" is judged right
    # a failed plan step is a failed step of the run, although continue-on-error keeps the job green
    h = health.build({"audit": "success:", "plan": "failure:", "fix": "success:"}, "Weekly commission audit", "schedule",
                     data_root=tmp_path)
    assert "run-failed:weekly-commission-audit" in [a.key for a in alerts.run_alerts(h)[0]]


def test_plan_new_verify_without_credentials_says_so_in_the_step_output(tmp_path, monkeypatch):
    cli = _plan_new_env(tmp_path, monkeypatch, None, lambda *a, **kw: {})
    out = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    cli.main(["plan-new", "--verify"])
    skip = dict(line.split("=", 1) for line in out.read_text().splitlines())["skip"]
    assert health.step_state(f"success:{skip}").startswith("skipped: plan written unverified")


def _run_fix_step(tmp_path, elapsed_seconds):
    import os
    import shutil
    import subprocess
    import time
    import yaml
    if not shutil.which("bash"):
        import pytest
        pytest.skip("bash is not installed")
    steps = yaml.safe_load((ROOT / ".github" / "workflows" / "weekly-audit.yml").read_text())["jobs"]["audit"]["steps"]
    script = next(s for s in steps if s.get("id") == "fix")["run"]
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "python").write_text(f'#!/bin/sh\necho "$@" > "{tmp_path}/python-args"\n')
    (bin_dir / "python").chmod(0o755)
    output = tmp_path / "github-output"
    output.write_text("")
    env = {"PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}", "GITHUB_OUTPUT": str(output),
           "JOB_START": str(int(time.time()) - elapsed_seconds), "WP_AUTH_EXAMPLE_COM": "user:app-password"}
    result = subprocess.run(["bash", "-e", "-c", script], env=env, capture_output=True, text=True, timeout=30)
    args = (tmp_path / "python-args").read_text() if (tmp_path / "python-args").exists() else None
    return result, args, output.read_text()


def test_fix_step_skips_when_no_time_is_left_instead_of_running_unlimited(tmp_path):
    result, args, output = _run_fix_step(tmp_path, 215 * 60 + 20)  # 215 minutes gone: the budget is 0
    assert result.returncode == 0, result.stderr
    assert args is None  # `--max-minutes 0` would have meant no deadline at all
    assert health.step_state("success:" + output.partition("skip=")[2].strip()).startswith("skipped: no time left")


def test_fix_step_passes_the_remaining_budget(tmp_path):
    result, args, output = _run_fix_step(tmp_path, 100 * 60 + 20)
    assert result.returncode == 0, result.stderr
    assert args.split()[-2:] == ["--max-minutes", "115"] and "skip=review only" in output


# ---------- push.sh: edits.csv and saved-fingerprints.json ----------

FAKE_SAVES = '''"""Stand-in for ace.saves with the merge interface `python -m ace.saves merge BASE OURS THEIRS`."""
import json, sys
from pathlib import Path


def _load(p):
    text = Path(p).read_text() if Path(p).exists() else ""
    return json.loads(text) if text.strip() else {}


def merge_files(base, ours, theirs):
    a, b = _load(ours), _load(theirs)
    out = {**a, **b}
    for url in set(a) & set(b):
        out[url] = {**a[url], "saves": a[url]["saves"] + [s for s in b[url]["saves"] if s not in a[url]["saves"]]}
    Path(ours).write_text(json.dumps(dict(sorted(out.items())), indent=1) + "\\n")
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] != ["merge"] or len(sys.argv) != 5:
        sys.exit(2)
    sys.exit(merge_files(*sys.argv[2:5]))
'''


def _fake_ace(tmp_path, saves_source):
    """An `ace` package whose `saves` is the stand-in and whose other modules are the real ones."""
    pkg = tmp_path / "fake" / "ace"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text(f"__path__.append({str(ROOT / 'ace')!r})\n")
    (pkg / "saves.py").write_text(saves_source)
    return tmp_path / "fake"


def _git(cwd, *args):
    import os
    import subprocess
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["git", "-c", "user.name=ace-test", "-c", "user.email=ace-test@example.invalid", *args], cwd=cwd, capture_output=True, text=True, check=True, env=env)


def _push(cwd, pythonpath, *paths):
    import os
    import shutil
    import subprocess
    env = {**os.environ, "PUSH_ATTEMPTS": "2", "PUSH_WAIT": "0", "PYTHON": shutil.which("python") or "python",
           "PYTHONPATH": str(pythonpath), "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["bash", str(ROOT / "tools" / "push.sh"), "test run", *paths], cwd=cwd, capture_output=True,
                          text=True, env=env, timeout=120)


def _fingerprints(entries):
    return json.dumps(dict(sorted(entries.items())), indent=1) + "\n"


def _save(run):
    return {"site": "example.com", "post_id": 1, "saves": [{"run": run, "date": "2026-11-30", "sha": "0" * 8, "backup": ""}]}


def _remote_and_clones(tmp_path):
    import shutil
    import pytest
    if not shutil.which("git"):
        pytest.skip("git is not installed")
    remote = tmp_path / "remote.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    seed = tmp_path / "seed"
    _git(tmp_path, "clone", "-q", str(remote), str(seed))
    _git(seed, "checkout", "-q", "-b", "main")
    (seed / "data" / "products").mkdir(parents=True)
    shutil.copy(ROOT / ".gitattributes", seed / ".gitattributes")
    (seed / "data" / "edits.csv").write_text("date,site,url,run\n2026-11-23,example.com,https://example.com/a/,2026-11-23\n")
    (seed / "data" / "products" / "saved-fingerprints.json").write_text(_fingerprints({"https://example.com/a/": _save("2026-11-23")}))
    _git(seed, "add", "-A")
    _git(seed, "commit", "-q", "-m", "seed")
    _git(seed, "push", "-q", "origin", "main")
    clones = []
    for name in ("one", "two"):
        _git(tmp_path, "clone", "-q", str(remote), str(tmp_path / name))
        clones.append(tmp_path / name)
    return remote, clones


def test_push_helper_merges_concurrent_ledger_rows_and_fingerprints(tmp_path):
    remote, (one, two) = _remote_and_clones(tmp_path)
    fake = _fake_ace(tmp_path, FAKE_SAVES)
    for clone, url in ((one, "https://example.com/b/"), (two, "https://example.com/c/")):
        with (clone / "data" / "edits.csv").open("a") as f:  # ledger.py appends at the end
            f.write(f"2026-11-30,example.com,{url},{clone.name}\n")
        path = clone / "data" / "products" / "saved-fingerprints.json"
        path.write_text(_fingerprints({**json.loads(path.read_text()), url: _save(clone.name)}))
    assert _push(one, fake, "data").returncode == 0
    second = _push(two, fake, "data")  # a working session pushed first: adjacent appends, neighbouring keys
    assert second.returncode == 0, second.stderr
    check = tmp_path / "check"
    _git(tmp_path, "clone", "-q", str(remote), str(check))
    rows = (check / "data" / "edits.csv").read_text().splitlines()
    assert rows[0] == "date,site,url,run" and len(rows) == 4
    assert {r.split(",")[2] for r in rows[1:]} == {"https://example.com/a/", "https://example.com/b/", "https://example.com/c/"}
    saved = json.loads((check / "data" / "products" / "saved-fingerprints.json").read_text())
    assert set(saved) == {"https://example.com/a/", "https://example.com/b/", "https://example.com/c/"}


def test_push_helper_never_registers_a_fingerprints_driver_that_cannot_merge(tmp_path):
    remote, (one, two) = _remote_and_clones(tmp_path)
    fake = _fake_ace(tmp_path, '"""ace.saves without a merge: `python -m ace.saves merge ...` would exit 0 and do nothing."""\n')
    _git(two, "config", "merge.ace-fingerprints.driver", "python -m ace.saves merge %O %A %B")  # as a workflow does
    for clone, url in ((one, "https://example.com/b/"), (two, "https://example.com/c/")):
        path = clone / "data" / "products" / "saved-fingerprints.json"
        path.write_text(_fingerprints({**json.loads(path.read_text()), url: _save(clone.name)}))
    assert _push(one, fake, "data").returncode == 0
    second = _push(two, fake, "data")
    assert second.returncode != 0 and "cannot merge data/products/saved-fingerprints.json" in second.stderr


def test_write_workflows_register_the_fingerprints_driver():
    import yaml
    for name in ("weekly-audit.yml", "daily-boxes.yml"):
        steps = yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text())["jobs"]
        runs = "\n".join(s.get("run", "") for job in steps.values() for s in job["steps"])
        assert 'merge.ace-fingerprints.driver "python -m ace.saves merge %O %A %B"' in runs, name
    attributes = (ROOT / ".gitattributes").read_text().splitlines()
    assert "data/edits.csv merge=union" in attributes
    assert "data/products/saved-fingerprints.json merge=ace-fingerprints" in attributes


# ---------- a failed push ----------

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


def test_a_failed_push_opens_a_critical_alert_naming_the_artifact(tmp_path, monkeypatch):
    from ace import cli
    monkeypatch.chdir(tmp_path)
    (tmp_path / "sites.yaml").write_text("sites:\n  - domain: example.com\n")
    for k, v in {"GITHUB_TOKEN": "x" * 8, "GITHUB_REPOSITORY": "o/r", "GITHUB_SERVER_URL": "https://github.com",
                 "GITHUB_RUN_ID": "4242", "GITHUB_WORKFLOW": "Weekly commission audit"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("ALERT_WEBHOOK_URL", raising=False)
    monkeypatch.setattr(_FakeGitHub, "issues", [])
    monkeypatch.setattr(alerts, "GitHub", _FakeGitHub)
    cli.main(["health", "--step", "audit=success:", "--step", "fix=success:", "--workflow", "Weekly commission audit",
              "--event", "schedule"])
    cli.main(["alerts", "--publish"])  # before the push: the run looks fine
    assert all("revenue-data" in i["body"] for i in _FakeGitHub.issues)  # only the standing revenue blocker
    committed = (tmp_path / "data" / "alerts.json").read_text()  # what the push would have carried
    cli.main(["alerts", "--publish", "--push-failed", "unpushed-work-4242"])
    [issue] = [i for i in _FakeGitHub.issues if "push-failed" in i["body"]]
    assert "push-failed:weekly-commission-audit" in issue["body"] and "**Critical**" in issue["body"]
    assert "`unpushed-work-4242`" in issue["body"] and f"{alerts.ARTIFACT_DAYS} days" in issue["body"]
    assert "https://github.com/o/r/actions/runs/4242" in issue["body"]
    # the next run (the failed run's alerts.json never reached the branch) must not close it
    (tmp_path / "data" / "alerts.json").write_text(committed)
    cli.main(["alerts", "--publish"])
    assert issue["state"] == "open"


def test_write_workflows_alert_and_keep_the_work_when_the_push_fails():
    import yaml
    for name in ("weekly-audit.yml", "daily-boxes.yml"):
        wf = yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text())
        steps = [s for job in wf["jobs"].values() for s in job["steps"]]
        push = next(i for i, s in enumerate(steps) if s.get("id") == "push")
        after = steps[push + 1:]
        alert = next(s for s in after if "ace alerts --publish --push-failed" in s.get("run", ""))
        assert alert["if"] == "${{ failure() && steps.push.outcome == 'failure' }}", name
        assert alert.get("continue-on-error") is True and alert["env"]["GITHUB_TOKEN"] == "${{ github.token }}"
        assert "unpushed-work-${{ github.run_id }}" in alert["env"]["ARTIFACT"] and "push.sh" not in alert["run"]
        assert "git " not in alert["run"]  # publishes without committing
        upload = next(s for s in after if str(s.get("uses", "")).startswith("actions/upload-artifact@"))
        paths = [line.strip() for line in upload["with"]["path"].splitlines()]
        assert {"data/products/", "data/edits.csv", "backups/", "${{ env.RUN_REPORT }}"} <= set(paths), name
        assert upload["with"]["retention-days"] == alerts.ARTIFACT_DAYS >= 30
        assert upload["with"]["name"] == "unpushed-work-${{ github.run_id }}"
        runs = "\n".join(s.get("run", "") for s in steps)
        assert 'RUN_REPORT=reports/' in runs, name


def test_record_creators_starts_afresh_for_another_run_and_counts_a_command_once(tmp_path, monkeypatch):
    path = tmp_path / "amazon-breaker.json"
    monkeypatch.setenv("GITHUB_RUN_ID", "1")
    health.record_creators(_Client(calls=5, broken=True), "fix", Path("reports/a"), path)
    monkeypatch.setenv("GITHUB_RUN_ID", "2")
    health.record_creators(_Client(calls=3), "refresh-boxes", Path("reports/b"), path)
    client = _Client(calls=7)
    health.record_creators(client, "refresh-boxes", Path("reports/b"), path)  # same client, later total
    data = json.loads(path.read_text())
    assert data["creators_calls"] == 7 and data["breaker_tripped"] is False and list(data["commands"]) == ["refresh-boxes"]


def test_purge_from_log_takes_only_pages_visitors_did_not_see(tmp_path, monkeypatch):
    """`ace purge --from-log` collects the run's live_stale_cache saves and nothing else."""
    from ace import cdn, cli
    log = tmp_path / "fix-log.csv"
    log.write_text("site,url,post_id,fixes,status,changes,still_failing_on_live_page\n"
                   "gearuptofit.com,https://gearuptofit.com/a/,1,box,live_stale_cache,box_added=1,\n"
                   "gearuptofit.com,https://gearuptofit.com/b/,2,box,fixed,box_added=1,\n"
                   "gearuptofit.com,https://gearuptofit.com/a/,1,box,live_stale_cache,box_added=1,\n")
    seen = []
    monkeypatch.setattr(cdn, "check", lambda url, expect=None: seen.append(url) or cdn.Check(url=url, status=200, cf_cache_status="HIT", origin_cache="", layer="fresh") if hasattr(cdn, "Check") else seen.append(url))
    cli.main(["purge", "--from-log", str(log)])
    assert seen == ["https://gearuptofit.com/a/"]
    empty = tmp_path / "none.csv"
    empty.write_text("site,url,post_id,fixes,status,changes,still_failing_on_live_page\n")
    cli.main(["purge", "--from-log", str(empty)])  # nothing stale: returns quietly


def test_weekly_watchdog_starts_an_overdue_run_only():
    from datetime import datetime, timezone
    from pathlib import Path
    import yaml
    from ace import health
    now = datetime(2026, 12, 10, 4, 0, tzinfo=timezone.utc)
    assert health.weekly_overdue({"finished": "2026-11-30T14:09:49Z"}, now)        # 9+ days ago
    assert not health.weekly_overdue({"finished": "2026-12-07T05:40:00Z"}, now)    # 3 days ago
    assert health.weekly_overdue(None, now) and health.weekly_overdue({"finished": "garbage"}, now)
    wf = yaml.safe_load((Path(__file__).resolve().parents[1] / ".github/workflows/daily-boxes.yml").read_text())
    assert wf["permissions"]["actions"] == "write"
    step = next(s for s in wf["jobs"]["refresh"]["steps"] if s.get("name", "").startswith("Start the weekly run"))
    assert step.get("continue-on-error") and "watchdog" in step["run"] and "in_progress queued" in step["run"]


def test_a_removed_box_is_verified_absent_not_present():
    from ace import cdn

    class R:
        def __init__(self, text):
            self.status_code, self.headers, self.text = 200, {"cf-cache-status": "MISS"}, text

    class Sess:
        def __init__(self, text):
            self.text = text

        def get(self, url, headers=None, timeout=None):
            return R(self.text)
    assert cdn.check("https://x/", "!data-ace-box", session=Sess("<p>no box</p>")).layer == "fresh"
    assert cdn.check("https://x/", "!data-ace-box", session=Sess('<div data-ace-box="2">')).layer == "origin"
    assert cdn.check("https://x/", "data-ace-box", session=Sess('<div data-ace-box="2">')).layer == "fresh"
