"""Sweep 3: the late-schedule guard counts only runs that do a slot's whole work (not a weekly preview).

The gateway Worker's side (catch-up, off-site proxy paths) is tested in
infra/gateway/worker.test.mjs."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("schedule_guard", ROOT / "tools" / "schedule_guard.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

WEEKLY = "17 5 * * 1"
ME = {"id": 3, "created_at": "2026-12-07T14:02:00Z", "conclusion": None, "event": "schedule",
      "display_title": "Weekly commission audit"}


def _run(id_, created, event, title, conclusion="success"):
    return {"id": id_, "created_at": created, "conclusion": conclusion, "event": event, "display_title": title}


def test_a_manual_preview_run_does_not_make_the_late_scheduled_run_skip():
    # 05:40 the owner previews with apply_fixes and submit off; GitHub's run of the 05:17 slot arrives at 14:02
    preview = _run(2, "2026-12-07T05:40:00Z", "workflow_dispatch", "Weekly commission audit (preview)")
    assert guard.should_skip(WEEKLY, [ME, preview], 3) is False


def test_a_catch_up_or_scheduled_run_still_covers_the_slot():
    catch_up = _run(2, "2026-12-07T06:20:00Z", "workflow_dispatch", "Weekly commission audit (catch-up)")
    assert guard.should_skip(WEEKLY, [ME, catch_up], 3) is True
    running = _run(2, "2026-12-07T06:20:00Z", "workflow_dispatch", "Weekly commission audit (catch-up)", None)
    assert guard.should_skip(WEEKLY, [ME, running], 3) is True
    scheduled = _run(2, "2026-12-07T05:30:00Z", "schedule", "Weekly commission audit")
    assert guard.should_skip(WEEKLY, [ME, scheduled], 3) is True
    # a run without event or title (older API shapes) is not a preview: it covers the slot
    assert guard.should_skip(WEEKLY, [ME, {"id": 2, "created_at": "2026-12-07T06:00:00Z", "conclusion": "success"}], 3) is True


def test_covers_slot():
    assert guard.covers_slot({"event": "schedule"})
    assert guard.covers_slot({"event": "workflow_dispatch", "display_title": "Daily product box refresh (catch-up)"})
    assert guard.covers_slot({"event": "workflow_dispatch", "display_title": "Daily product box refresh"})
    assert guard.covers_slot({"event": "workflow_dispatch", "display_title": None})
    assert not guard.covers_slot({"event": "workflow_dispatch", "display_title": "Weekly commission audit (preview)"})
    assert not guard.covers_slot({"event": "schedule", "conclusion": "cancelled"})


def test_the_worker_and_the_guard_use_the_same_rule():
    worker = (ROOT / "infra" / "gateway" / "worker.js").read_text()
    assert 'r.conclusion !== "cancelled" && !String(r.display_title || "").includes("(preview)")' in worker
    # the proxy never resolves the request path against ORIGIN (a "//host" path would name another host)
    assert "new URL(url.pathname + url.search, origin)" not in worker
    assert 'url.pathname.startsWith("//")' in worker
