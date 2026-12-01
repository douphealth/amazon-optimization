"""Regression tests for the second sweep's module findings: lift hard rules after deliberate box
removals, URL inspection errors in index.csv, ledger backfill dedupe and unplaceable product boxes."""
from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path

from ace import fixer, gsc, ledger, lift, products, transform
from ace.amazon import Item
from ace.config import Config, Site
from ace.page import Page
from ace.score import Row

DOMAIN = "example.com"
INTRO = "<p>" + "word " * 40 + "</p>"


def _csv(path: Path) -> list[dict]:
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


# ---------- lift: deliberate removals are not regressions ----------

def _report(root: Path, day: str, links: int) -> None:
    folder = root / day
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "pages.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["site", "url", "status", "amazon_links", "issues"])
        w.writeheader()
        w.writerow({"site": DOMAIN, "url": f"https://{DOMAIN}/p/", "status": 200, "amazon_links": links, "issues": ""})


def test_lift_box_removal_is_not_an_amazon_links_gone_regression(tmp_path):
    reports = tmp_path / "reports"
    _report(reports, "2026-11-25", 0)
    _report(reports, "2026-12-01", 2)  # the engine's box is the page's only Amazon links
    _report(reports, "2026-12-08", 0)  # gone: the box was removed on purpose on 12-03
    url = f"https://{DOMAIN}/p/"
    row = lambda day, change: {"date": day, "site": DOMAIN, "url": url, "post_id": "1", "change": change}
    cfg = Config("ex", "www.amazon.com", [Site(domain=DOMAIN, name=DOMAIN)])
    edits = [row("2026-11-25", "box_added"), row("2026-12-01", "box_updated"), row("2026-12-03", "box_removed")]
    result = lift.build(cfg, edits, today=date(2026, 12, 9), data_root=tmp_path / "data", reports_root=reports)
    by = {e["change"]: e for e in result["edits"]}
    assert all("hard_rules" not in e and e["status"] != "regression" for e in by.values())
    for change in ("rollback", "restored", "box_removed"):
        assert lift.hard_rules(url, "2026-12-03", lift.load_reports(reports), {}, change=change) == []
    # without a later deliberate removal, a lost box is still a hard-rule regression
    alone = lift.build(cfg, edits[1:2], today=date(2026, 12, 9), data_root=tmp_path / "data", reports_root=reports)
    assert alone["edits"][0]["hard_rules"] == ["amazon_links_gone"] and alone["edits"][0]["status"] == "regression"


# ---------- gsc: a failed inspection keeps the last real verdict ----------

class _Resp:
    def __init__(self, body, status=200):
        self.body, self.status_code, self.ok = body, status, status < 400

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError(self.status_code)

    def json(self):
        return self.body


def test_inspection_error_keeps_the_last_known_verdict(tmp_path, monkeypatch):
    monkeypatch.setattr(gsc.time, "sleep", lambda s: None)
    folder = tmp_path / DOMAIN
    folder.mkdir()
    with (folder / "index.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=gsc.INDEX_FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerow({"url": f"https://{DOMAIN}/a/", "inspected": "2026-11-01", "verdict": "PASS", "coverage": "Submitted and indexed"})
    calls = []

    class Session:
        def get(self, url, timeout):
            return _Resp({"siteEntry": [{"siteUrl": f"sc-domain:{DOMAIN}", "permissionLevel": "siteFullUser"}]})

        def post(self, url, json, timeout):
            calls.append(json["inspectionUrl"])
            return _Resp({}, 503)

    site = Site(domain=DOMAIN, name="Example", gsc_property=f"sc-domain:{DOMAIN}")
    urls = [f"https://{DOMAIN}/a/", f"https://{DOMAIN}/new/"]
    logs = []
    gsc.inspect([(site, urls)], root=tmp_path, session_factory=Session, today=date(2026, 12, 1), refresh_days=7,
                workers=1, log=logs.append)
    rows = {r["url"]: r for r in _csv(folder / "index.csv")}
    assert rows[f"https://{DOMAIN}/a/"]["verdict"] == "PASS" and rows[f"https://{DOMAIN}/a/"]["inspected"] == "2026-11-01"
    assert rows[f"https://{DOMAIN}/new/"]["verdict"] == "ERROR"  # no earlier verdict: the error is all there is
    assert len(calls) == 6 and any("last known verdicts kept" in line for line in logs)


# ---------- ledger: backfill matches the run, not the folder's date ----------

def test_backfill_does_not_duplicate_rows_saved_after_the_run_day(tmp_path):
    edits = tmp_path / "edits.csv"
    url = f"https://{DOMAIN}/p/"
    ledger.record(edits, [{"date": "2026-11-30", "site": DOMAIN, "url": url, "post_id": "7", "change": "box_added",
                           "run": "2026-11-28", "detail": "fixed; box_added=1"},
                          {"date": "2026-11-30", "site": DOMAIN, "url": url, "post_id": "7", "change": "box_updated",
                           "run": "2026-11-30", "detail": "fixed; box_updated=1"},
                          {"date": "2026-11-30", "site": DOMAIN, "url": url, "post_id": "7", "change": "box_updated",
                           "run": "2026-11-30", "detail": "fixed; box_updated=1"}])
    for run, changes in (("2026-11-28", "box_added=1"), ("2026-11-30", "box_withdrawn_by_plan=1")):
        (tmp_path / "reports" / run).mkdir(parents=True)
        with (tmp_path / "reports" / run / "fix-log.csv").open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fixer.LOG_FIELDS)
            w.writeheader()
            w.writerow({"site": DOMAIN, "url": url, "post_id": "7", "fixes": "box", "status": "fixed", "changes": changes})
    backups = tmp_path / "backups" / DOMAIN
    backups.mkdir(parents=True)
    for name in ("7-2026-11-28.html", "7-2026-11-30.html", "7-2026-11-30-2.html"):
        (backups / name).write_text("<p>x</p>")
    added = ledger.backfill(edits, tmp_path / "reports", tmp_path / "backups")
    # only the missing removal: no phantom box_added dated the folder's day, no "edited" row for logged saves
    assert [(r["date"], r["change"], r["run"]) for r in added] == [("2026-11-30", "box_removed", "2026-11-30")]
    (backups / "7-2026-11-30-3.html").write_text("<p>y</p>")  # a third save on 11-30 that nothing logged
    assert [r["detail"] for r in ledger.backfill(edits, tmp_path / "reports", tmp_path / "backups")] == ["backup 7-2026-11-30-3.html"]


# ---------- fixer: a planned box that cannot be placed says why ----------

class _API:
    def __init__(self):
        self.searches = 0

    def get_items(self, asins, tag):
        return {}

    def search(self, keywords, tag, index="All", count=10):
        self.searches += 1
        return [Item(asin="B0TREAD001", title="Home Treadmill Folding", url="https://www.amazon.com/dp/B0TREAD001?tag=t-20",
                     image="https://m.media-amazon.com/t.jpg", available=True)]


def _setup(post: str):
    site = Site(domain=DOMAIN, name="Example", tags=["ex-20"])
    cfg = Config("ex", "www.amazon.com", [site], auto_fix=["box"], default_tag="ex-20")
    url = f"https://{DOMAIN}/best-treadmills/"
    plan = {f"{DOMAIN}/best-treadmills": products.PlanEntry(url=url, box=True, topic="treadmills",
                                                             picks=(products.Pick(keywords="treadmill", must=("treadmill",)),))}
    api = _API()
    picker = products.Picker(api, plan, image_check=lambda u: True, log=lambda *a: None, auto_plan={})
    row = Row(site=site, page=Page(url=url, status=200, title="Best Treadmills"), gsc=None)
    return cfg, row, picker, api


def test_planned_box_with_no_safe_place_is_recorded_and_not_searched():
    post = "<h2>Start</h2>" + INTRO  # no intro paragraph before the first H2
    cfg, row, picker, api = _setup(post)
    assert picker.wants_box(row.page.url)
    new, counts = fixer.transform_post(cfg, fixer.Action(row=row, fixes=["box"]), post, picker)
    assert new == post and counts == {"box_no_safe_place": 1} and api.searches == 0


def test_planned_box_next_to_a_hand_written_box_is_recorded():
    post = INTRO + '<div class="ace-quick-picks" style="padding:4px"><p>My own picks</p></div><h2>x</h2>'
    cfg, row, picker, api = _setup(post)
    assert transform.find_box(post) == "" and transform.find_box(post, any_box=True)
    new, counts = fixer.transform_post(cfg, fixer.Action(row=row, fixes=["box"]), post, picker)
    assert new == post and counts == {"hand_box_present": 1} and api.searches == 0


def test_planned_box_still_placed_where_there_is_room():
    post = INTRO + "<h2>x</h2>"
    cfg, row, picker, api = _setup(post)
    new, counts = fixer.transform_post(cfg, fixer.Action(row=row, fixes=["box"]), post, picker)
    assert counts.get("box_added") == 1 and 'data-asins="B0TREAD001"' in new and api.searches == 1


class _WP:
    store: dict = {}

    def __init__(self, domain, user_agent):
        pass

    def find(self, url, title=""):
        raw = _WP.store.get(url)
        return None if raw is None else {"kind": "posts", "id": 7, "link": url, "modified": "x", "raw": raw}

    def save(self, kind, post_id, content):
        raise AssertionError("nothing may be saved")


def test_unplaceable_box_gets_an_honest_fix_log_status(tmp_path):
    post = "<h2>Start</h2>" + INTRO
    cfg, row, picker, api = _setup(post)
    _WP.store = {row.page.url: post}
    actions = fixer.run(cfg, [row], tmp_path / "2026-12-01", apply=True, backups=tmp_path / "b", pause=0, wp_factory=_WP,
                        verify=lambda *a, **k: None, log=lambda *_: None, picker=picker)
    assert [a.status for a in actions] == ["box_not_placed_no_safe_place"]
    logged = _csv(tmp_path / "2026-12-01" / "fix-log.csv")
    assert logged[0]["status"] == "box_not_placed_no_safe_place" and logged[0]["changes"] == "box_no_safe_place=1"
    assert ledger.rows_for(DOMAIN, row.page.url, 7, logged[0]["status"], logged[0]["changes"], "2026-12-01") == []
    assert json.dumps(fixer.NOT_PLACED)  # the reasons are plain data the dashboard can read


def test_engine_box_already_in_place_is_not_reported_as_unplaced():
    engine = '<div class="ace-quick-picks" data-ace-box="2" data-asins="B0TREAD001"><p>picks</p></div>'
    assert fixer._not_placed(INTRO + engine + "<h2>x</h2>") == {}
    assert fixer._not_placed(INTRO + '<div class="ace-quick-picks" style="x"><p>mine</p></div>') == {"hand_box_present": 1}
    assert fixer._not_placed("<h2>x</h2>" + INTRO, probe=True) == {"box_no_safe_place": 1}
    assert fixer._not_placed(INTRO + "<h2>x</h2>", probe=True) == {}


def test_backup_counts_follow_the_run_date_not_the_save_day(tmp_path):
    edits = tmp_path / "edits.csv"
    url = f"https://{DOMAIN}/p/"
    # run 11-28 saved on 11-30, and run 11-30 saved the same post twice: three saves, two of them in run 11-30
    ledger.record(edits, [{"date": "2026-11-30", "site": DOMAIN, "url": url, "post_id": "7", "change": "box_added",
                           "run": "2026-11-28", "detail": "fixed; box_added=1"},
                          {"date": "2026-11-30", "site": DOMAIN, "url": url, "post_id": "7", "change": "box_added",
                           "run": "2026-11-30", "detail": "fixed; box_added=1"}])
    backups = tmp_path / "backups" / DOMAIN
    backups.mkdir(parents=True)
    for name in ("7-2026-11-28.html", "7-2026-11-30.html", "7-2026-11-30-2.html"):
        (backups / name).write_text("<p>x</p>")
    added = ledger.backfill(edits, tmp_path / "reports", tmp_path / "backups")
    assert [r["detail"] for r in added] == ["backup 7-2026-11-30-2.html"]  # only run 11-30's unlogged second save
