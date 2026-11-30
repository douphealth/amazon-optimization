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
    assert args.split()[-2:] == ["--max-minutes", "115"] and "skip=" not in output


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
