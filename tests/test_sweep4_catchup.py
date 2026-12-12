"""Sweep 4: a full manual run covers a schedule slot (only a weekly preview does not), and the gateway
starts a catch-up at most once per slot (it never re-dispatches a cancelled one).

The gateway Worker's side is tested in infra/gateway/worker.test.mjs ("Sweep 4")."""
import importlib.util
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("schedule_guard", ROOT / "tools" / "schedule_guard.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

WEEKLY, DAILY = "17 5 * * 1", "41 3 * * *"
WORKER = (ROOT / "infra" / "gateway" / "worker.js").read_text()


def _run(id_, created, event, title, conclusion="success"):
    return {"id": id_, "created_at": created, "conclusion": conclusion, "event": event, "display_title": title}


def test_a_full_manual_run_makes_the_late_scheduled_run_skip():
    # 05:30 the owner presses "Run the engine" (no inputs: a full audit); GitHub's 05:17 run arrives at 14:02
    me = _run(3, "2026-12-07T14:02:00Z", "schedule", "Weekly commission audit", None)
    for conclusion in (None, "success"):
        manual = _run(2, "2026-12-07T05:30:00Z", "workflow_dispatch", "Weekly commission audit", conclusion)
        assert guard.should_skip(WEEKLY, [me, manual], 3) is True
    # a manual daily refresh has no partial mode: it covers the slot too
    me_daily = _run(5, "2026-12-07T12:00:00Z", "schedule", "Daily product box refresh", None)
    manual_daily = _run(4, "2026-12-07T04:00:00Z", "workflow_dispatch", "Daily product box refresh")
    assert guard.should_skip(DAILY, [me_daily, manual_daily], 5) is True


def test_a_preview_or_cancelled_run_does_not_cover_the_slot():
    me = _run(3, "2026-12-07T14:02:00Z", "schedule", "Weekly commission audit", None)
    preview = _run(2, "2026-12-07T05:30:00Z", "workflow_dispatch", "Weekly commission audit (preview)")
    cancelled = _run(2, "2026-12-07T05:30:00Z", "workflow_dispatch", "Weekly commission audit (catch-up)", "cancelled")
    assert guard.should_skip(WEEKLY, [me, preview], 3) is False
    assert guard.should_skip(WEEKLY, [me, cancelled], 3) is False


def test_the_weekly_run_name_marks_previews_only_for_manual_runs_with_fixes_or_submits_off():
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "weekly-audit.yml").read_text())
    name = wf["run-name"]
    assert "inputs.catch_up && 'Weekly commission audit (catch-up)'" in name
    assert ("github.event_name == 'workflow_dispatch' && (!inputs.apply_fixes || !inputs.submit)"
            " && 'Weekly commission audit (preview)'") in name
    # A run with fixes or submissions off is a preview, catch-up or not (it does not do the slot's work);
    # the gateway's own catch-up sends catch_up only, so apply_fixes and submit keep their true defaults.
    assert name.index("(preview)") < name.index("(catch-up)")


def test_the_gateway_re_dispatches_a_dead_catch_up_a_bounded_number_of_times():
    # Contract changed (P9, defect 3): a started catch-up was never looked at again, so one that failed
    # left the slot undone with nothing said. It is now looked at again after START_RECHECK_MS and, when it
    # failed, was cancelled or never showed up, dispatched again: at most START_TRIES times per slot, then
    # dead-lettered (gave_up) and shown by /api/status. Behaviour: infra/gateway/worker.test.mjs ("P9").
    body = WORKER[WORKER.index("export async function runStarter"):WORKER.index("export function basicAuth")]
    assert 'if (prev.done === "ran" || prev.gave_up) continue;' in body
    assert "now - Date.parse(prev.at) < START_RECHECK_MS" in body
    assert "if (tries >= START_TRIES) { await giveUp(" in body
    assert body.count("/dispatches") == 1   # one place dispatches
