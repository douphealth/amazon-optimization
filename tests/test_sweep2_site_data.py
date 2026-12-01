"""Sweep 2: dashboard data built by ace/site.py and ace/indexnow.py."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from ace import indexnow, products, site
from ace.products import PlanEntry
from tests.test_engine import CFG, _page


def _fix_log(folder: Path, url: str, status: str = "fixed") -> None:
    folder.mkdir(parents=True)
    (folder / "fix-log.csv").write_text(f"site,url,status,changes\nexample.com,{url},{status},box_added=1\n")


# ---------- bug 3: dashboard-button saves (reports/control-*) reach D.fixes ----------

def test_all_fixes_reads_dashboard_action_folders(tmp_path):
    _fix_log(tmp_path / "2026-11-23", "https://example.com/a/", "live_stale_cache")
    _fix_log(tmp_path / "refresh-2026-11-30", "https://example.com/b/")
    _fix_log(tmp_path / "control-2026-11-30-123456", "https://example.com/a/")
    (tmp_path / "control-2026-11-29-1").mkdir()  # a control run that saved nothing: no fix log, skipped
    assert site.control_dirs(tmp_path) == [tmp_path / "control-2026-11-30-123456"]
    rows = site.all_fixes(site.report_dirs(tmp_path) + [tmp_path / "2026-11-23"], site.refresh_dirs(tmp_path),
                          controls=site.control_dirs(tmp_path))
    by_url = {r["url"]: r for r in rows}
    # The later dashboard rebuild that verified the page live replaces the older stale-cache save.
    assert by_url["https://example.com/a/"]["status"] == "fixed"
    assert by_url["https://example.com/a/"]["source"] == "dashboard action"
    assert by_url["https://example.com/a/"]["date"] == "2026-11-30"
    assert by_url["https://example.com/a/"]["report"] == "control-2026-11-30-123456"
    assert by_url["https://example.com/b/"]["source"] == "daily refresh"


def test_all_fixes_same_day_dashboard_action_is_newest(tmp_path):
    _fix_log(tmp_path / "2026-11-30", "https://example.com/a/", "live_stale_cache")
    _fix_log(tmp_path / "refresh-2026-11-30", "https://example.com/a/", "saved_but_live_page_unchanged")
    _fix_log(tmp_path / "control-2026-11-30-9", "https://example.com/a/")
    rows = site.all_fixes([tmp_path / "2026-11-30"], [tmp_path / "refresh-2026-11-30"],
                          controls=[tmp_path / "control-2026-11-30-9"])
    assert [(r["status"], r["source"]) for r in rows] == [("fixed", "dashboard action")]
    assert site.control_dirs(tmp_path / "missing") == []


def test_all_fixes_same_day_dashboard_actions_newest_run_wins(tmp_path):
    _fix_log(tmp_path / "control-2026-11-30-9", "https://example.com/a/", "live_stale_cache")
    _fix_log(tmp_path / "control-2026-11-30-123456", "https://example.com/a/")
    rows = site.all_fixes([], controls=site.control_dirs(tmp_path))
    assert [(r["status"], r["report"]) for r in rows] == [("fixed", "control-2026-11-30-123456")]


# ---------- bug 4: product boxes carry `placed`; IndexNow stores an ISO date ----------

def test_product_boxes_pass_placed(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    reg = {"https://example.com/a/": {"asins": ["B0"], "sources": ["page"], "run": "refresh-2026-11-30", "placed": "2026-11-30"},
           "https://example.com/b/": {"asins": ["B1"], "run": "2026-11-23"}}
    (tmp_path / "data/products").mkdir(parents=True)
    (tmp_path / "data/products/boxes.json").write_text(json.dumps(reg))
    boxes = site._product_boxes()
    assert boxes["https://example.com/a/"]["placed"] == "2026-11-30"
    assert boxes["https://example.com/b/"]["placed"] == ""


def test_indexnow_last_submission_is_an_iso_date(tmp_path, monkeypatch):
    from ace import score

    class Resp:
        def __init__(self, code, text=""): self.status_code, self.text = code, text

    class Today(date):
        @classmethod
        def today(cls): return cls(2026, 11, 30)

    monkeypatch.setattr(indexnow, "date", Today)
    key = "b" * 32
    rows = score.build_rows(CFG, {"example.com": [_page("https://example.com/a/", "alpha " * 400, "A")]}, {}, {})
    batch = indexnow.run(rows, tmp_path / "control-2026-11-30-987654", apply=True, root=tmp_path / "state", key=key,
                         get=lambda url, **kw: Resp(200, key), post=lambda url, **kw: Resp(202), log=lambda *_: None)[0]
    assert batch.status == "submitted"
    state = json.loads((tmp_path / "state" / "example.com.json").read_text())
    assert state["last_submission"] == "2026-11-30"  # not the report folder's name


# ---------- bug 5: the box plan includes the planner's critic-passed entries ----------

def test_box_plan_adds_auto_plan_pages_the_reviewed_plan_does_not_cover(tmp_path, monkeypatch):
    plan = {
        "example.com/reviewed": {"url": "https://example.com/reviewed/", "box": True, "topic": "reviewed topic"},
        "example.com/withdrawn": {"url": "https://example.com/withdrawn/", "box": False, "withdrawn": True},
    }
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan))
    monkeypatch.setattr(products, "PLAN", path)
    auto = {
        "example.com/reviewed": PlanEntry(url="https://example.com/reviewed/", box=True, topic="auto topic"),
        "example.com/withdrawn": PlanEntry(url="https://example.com/withdrawn/", box=True, topic="auto"),
        "example.com/new": PlanEntry(url="https://example.com/new/", box=True, topic="new topic"),
        "example.com/nobox": PlanEntry(url="https://example.com/nobox/", box=False),
    }
    monkeypatch.setattr(products, "load_auto_plan", lambda *a, **k: auto)
    assert site._box_plan() == {"https://example.com/reviewed/": "reviewed topic", "https://example.com/new/": "new topic"}


def test_box_plan_without_any_plan_files(tmp_path, monkeypatch):
    monkeypatch.setattr(products, "PLAN", tmp_path / "plan.json")
    monkeypatch.setattr(products, "load_auto_plan", lambda *a, **k: {})
    assert site._box_plan() == {}
