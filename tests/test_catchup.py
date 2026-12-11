"""Late GitHub schedules: the gateway's catch-up run, the guard that skips GitHub's own late run of the
same slot, and how the run records and alerts count a catch-up run."""
import importlib.util
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import yaml

from ace import alerts, health

ROOT = Path(__file__).resolve().parents[1]
WF = ROOT / ".github" / "workflows"
spec = importlib.util.spec_from_file_location("schedule_guard", ROOT / "tools" / "schedule_guard.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

DAILY = "41 3 * * *"


def run(id_, created, conclusion="success", event="schedule", title="Daily product box refresh"):
    return {"id": id_, "created_at": created, "conclusion": conclusion, "event": event, "display_title": title}


def test_the_workflows_and_the_gateway_agree_on_the_schedules():
    worker = (ROOT / "infra" / "gateway" / "worker.js").read_text()
    pairs = dict(re.findall(r'\{ file: "([\w.-]+)", cron: "([^"]+)" \}', worker))
    assert pairs == {"daily-boxes.yml": guard.cron_of((WF / "daily-boxes.yml").read_text()),
                     "weekly-audit.yml": guard.cron_of((WF / "weekly-audit.yml").read_text())}
    assert pairs["daily-boxes.yml"] == DAILY


def test_a_late_scheduled_run_skips_when_the_catch_up_already_did_the_slot():
    runs = [run(2, "2026-12-01T14:29:00Z", conclusion=None),                      # GitHub's late run (me)
            run(1, "2026-12-01T04:45:00Z", event="workflow_dispatch", title="Daily product box refresh (catch-up)")]
    assert guard.should_skip(DAILY, runs, 2) is True


def test_a_scheduled_run_does_its_work_otherwise():
    me = run(5, "2026-12-01T14:29:00Z", conclusion=None)
    assert guard.should_skip(DAILY, [me], 5) is False                                         # alone
    assert guard.should_skip(DAILY, [me, run(4, "2026-11-30T14:00:00Z")], 5) is False        # previous slot
    assert guard.should_skip(DAILY, [me, run(4, "2026-12-01T05:00:00Z", "failure")], 5) is False   # catch-up failed
    assert guard.should_skip(DAILY, [me, run(4, "2026-12-01T05:00:00Z", "cancelled")], 5) is False
    assert guard.should_skip(DAILY, [run(4, "2026-12-01T05:00:00Z")], 5) is False            # not in the list
    assert guard.should_skip("", [me, run(4, "2026-12-01T05:00:00Z")], 5) is False           # no schedule


def test_the_guard_prints_false_when_anything_is_unreadable(tmp_path, capsys):
    bad = tmp_path / "runs.json"
    bad.write_text("not json")
    guard.main(["--workflow", str(WF / "daily-boxes.yml"), "--runs", str(bad), "--run-id", "1"])
    assert capsys.readouterr().out.strip() == "false"
    good = tmp_path / "ok.json"
    good.write_text(json.dumps({"workflow_runs": [run(2, "2026-12-01T14:29:00Z", None), run(1, "2026-12-01T04:45:00Z")]}))
    guard.main(["--workflow", str(WF / "daily-boxes.yml"), "--runs", str(good), "--run-id", "2"])
    assert capsys.readouterr().out.strip() == "true"


def test_both_workflows_guard_their_work_and_name_catch_up_runs():
    for name, job in (("daily-boxes.yml", "refresh"), ("weekly-audit.yml", "audit")):
        wf = yaml.safe_load((WF / name).read_text())
        on = wf[True] if True in wf else wf["on"]
        assert on["workflow_dispatch"]["inputs"]["catch_up"] == {
            "description": on["workflow_dispatch"]["inputs"]["catch_up"]["description"], "type": "boolean", "default": False}
        assert "(catch-up)" in wf["run-name"]
        main = wf["jobs"][job]
        assert main["needs"] == "guard" and main["if"] == "${{ !cancelled() && needs.guard.outputs.skip != 'true' }}", name
        steps = wf["jobs"]["guard"]["steps"]
        assert all(s.get("if") == "github.event_name == 'schedule'" for s in steps), name
        check = next(s for s in steps if s.get("id") == "check")
        assert check["continue-on-error"] is True and f"tools/schedule_guard.py --workflow .github/workflows/{name}" in check["run"]
        rec = next(s for s in main["steps"] if s.get("id") == "health")["run"]
        assert "--event \"${{ inputs.catch_up && 'catch_up' || github.event_name }}\"" in rec, name
    daily = (WF / "daily-boxes.yml").read_text()
    assert 'weekly-audit.yml/dispatches" -f ref=main -f "inputs[catch_up]=true"' in daily


def test_a_catch_up_run_records_the_scheduled_time():
    h = {"generated": "2026-12-01T05:00:00Z", "did_work": True, "run": {"workflow": "w", "event": "catch_up", "steps": {}}}
    assert health.run_record(h, {"last_scheduled": "2026-11-30T00:00:00Z"})["last_scheduled"] == "2026-12-01T05:00:00Z"
    h["run"]["event"] = "workflow_dispatch"
    assert health.run_record(h, {"last_scheduled": "2026-11-30T00:00:00Z"})["last_scheduled"] == "2026-11-30T00:00:00Z"


def test_an_on_time_catch_up_keeps_the_weekly_schedule_alerts_quiet():
    now = datetime(2026, 12, 7, 20, 0, tzinfo=timezone.utc)
    runs = {"workflow_runs": [
        run(9, "2026-12-07T15:00:00Z", title="Weekly commission audit"),                      # GitHub's, skipped its work
        run(8, "2026-12-07T06:20:00Z", event="workflow_dispatch", title="Weekly commission audit (catch-up)"),
    ]}
    out, checked = alerts.schedule_alerts({}, None, now, runs=runs, weekly_cron="17 5 * * 1")
    assert "schedule:weekly" in checked and out == []
    late = {"workflow_runs": [run(9, "2026-12-07T15:00:00Z", title="Weekly commission audit")]}
    out, _ = alerts.schedule_alerts({}, None, now, runs=late, weekly_cron="17 5 * * 1")
    assert [a.key for a in out] == ["schedule:weekly"] and "9.7 hours" in out[0].body
    manual = {"workflow_runs": [run(7, "2026-12-07T06:20:00Z", event="workflow_dispatch", title="Weekly commission audit")]}
    out, _ = alerts.schedule_alerts({}, None, now, runs=manual, weekly_cron="17 5 * * 1")
    assert out == []                                     # a full manual run does the slot's work
    preview = {"workflow_runs": [run(7, "2026-12-07T06:20:00Z", event="workflow_dispatch", title="Weekly commission audit (preview)")]}
    out, _ = alerts.schedule_alerts({}, None, now, runs=preview, weekly_cron="17 5 * * 1")
    assert [a.title for a in out] == ["The weekly audit did not run on its schedule"]   # a preview is not


def test_a_catch_up_with_fixes_off_is_titled_a_preview():
    """weekly-audit's run-name: the preview test comes before the catch-up one, so a manual catch-up with
    fixes or submissions off never stands in for the scheduled run (schedule_guard, worker coversSlot)."""
    import re
    from pathlib import Path
    text = Path(".github/workflows/weekly-audit.yml").read_text()
    name = re.search(r"run-name: >-\n((?:  .*\n)+)", text).group(1)
    assert name.index("(preview)") < name.index("(catch-up)")
    # The gateway's own catch-up sends catch_up only: apply_fixes and submit keep their true defaults.
    worker = Path("infra/gateway/worker.js").read_text()
    assert 'inputs: { catch_up: "true" }' in worker
    for field in ("apply_fixes", "submit"):
        assert re.search(rf"{field}:\n(?:        .*\n)*?        default: true", text), field
