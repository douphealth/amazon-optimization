"""A page whose Amazon links went in a window where the other editor (aeo) saved it is that editor's
change, not an engine regression: recorded under `external`/`removed_by`, no breaker, no heal, its own
alert (the mysticaldigits case of 2026-12-11)."""
import csv

from ace import alerts, guard, lift
from test_guard_controls_dec9 import SITE, _cfg

URL = f"https://{SITE}/crystals/"
EDIT = "2026-12-01"


def _reports(root, rows: dict[str, int]):
    for day, links in rows.items():
        folder = root / day
        folder.mkdir(parents=True)
        with (folder / "pages.csv").open("w", newline="") as f:
            w = csv.DictWriter(f, ["url", "status", "amazon_links", "words", "issues"])
            w.writeheader()
            w.writerow({"url": URL, "status": "200", "amazon_links": links, "words": 2400, "issues": ""})


def _build(tmp_path, sibling_days):
    from datetime import date
    reports = tmp_path / "reports"
    _reports(reports, {"2026-11-30": 4, "2026-12-02": 6, "2026-12-10": 6, "2026-12-13": 0})
    edits = [{"date": EDIT, "site": SITE, "url": URL, "post_id": "272", "change": "box_added"}]
    sibling = {"edits": {SITE: {lift.norm_url(URL): sibling_days}}, "unknown": {}}
    return lift.build(_cfg(), edits, today=date(2026, 12, 14), data_root=tmp_path / "data",
                      reports_root=reports, sibling=sibling)


def test_links_lost_in_the_other_editors_save_are_its_change_not_a_regression(tmp_path):
    [e] = _build(tmp_path, ["2026-12-11"])["edits"]
    assert "hard_rules" not in e
    assert e["status"] != "regression"
    assert "amazon_links_removed_later" in e["external"]
    assert e["removed_by"] == {"editor": "aeo", "window": ["2026-12-10", "2026-12-13"], "days": ["2026-12-11"]}
    [a] = alerts.sibling_removed_alerts({"edits": [e]})
    assert a.key == f"sibling-removed:{SITE}" and a.urls == [URL] and a.severity == "warning"
    assert alerts.regression_alerts({"edits": [e]}) == []


def test_a_render_time_strip_with_no_save_at_all_is_not_the_engines_either(tmp_path):
    [e] = _build(tmp_path, ["2026-12-05"])["edits"]                  # aeo saved while the links were still there
    assert "hard_rules" not in e
    assert e["removed_by"] == {"editor": "not_engine", "window": ["2026-12-10", "2026-12-13"], "days": []}
    [a] = alerts.sibling_removed_alerts({"edits": [e]})
    assert "0 in a window where the other editor" in a.body


def test_links_gone_at_the_first_report_after_the_edit_stay_the_engines_regression(tmp_path):
    from datetime import date
    reports = tmp_path / "reports"
    _reports(reports, {"2026-11-30": 4, "2026-12-02": 0, "2026-12-10": 0})
    edits = [{"date": EDIT, "site": SITE, "url": URL, "post_id": "272", "change": "box_updated"}]
    [e] = lift.build(_cfg(), edits, today=date(2026, 12, 14), data_root=tmp_path / "data", reports_root=reports,
                     sibling={"edits": {}, "unknown": {}})["edits"]
    assert e["hard_rules"] == ["amazon_links_gone"] and e["status"] == "regression" and "removed_by" not in e


def test_an_engine_save_inside_the_loss_window_keeps_the_blame_on_the_engine(tmp_path):
    from datetime import date
    reports = tmp_path / "reports"
    _reports(reports, {"2026-11-30": 4, "2026-12-02": 6, "2026-12-10": 6, "2026-12-13": 0})
    edits = [{"date": EDIT, "site": SITE, "url": URL, "post_id": "272", "change": "box_added"},
             {"date": "2026-12-11", "site": SITE, "url": URL, "post_id": "272", "change": "box_updated", "note": "refresh"}]
    result = lift.build(_cfg(), edits, today=date(2026, 12, 14), data_root=tmp_path / "data", reports_root=reports,
                        sibling={"edits": {}, "unknown": {}})
    first = next(e for e in result["edits"] if e["date"] == EDIT)
    assert first["hard_rules"] == ["amazon_links_gone"] and "removed_by" not in first


def test_loss_window_skips_empty_reads_and_needs_a_page_that_had_links():
    ok = {"status": "200", "words": "900"}
    seen = [("2026-12-02", {**ok, "amazon_links": "3"}), ("2026-12-05", {"status": "200", "words": "0", "amazon_links": "0"}),
            ("2026-12-08", {**ok, "amazon_links": "3"}), ("2026-12-12", {**ok, "amazon_links": "0"})]
    assert lift.loss_window(seen, EDIT) == ("2026-12-08", "2026-12-12")
    assert lift.loss_window([("2026-12-02", {**ok, "amazon_links": "0"})], EDIT) is None
    assert lift.later_removal(seen, EDIT, [], ["2026-12-06", "2026-12-10"])["days"] == ["2026-12-10"]
    assert lift.later_removal(seen, EDIT, ["2026-12-09"], []) is None


def test_guard_never_trips_on_the_other_editors_removal(tmp_path):
    result = _build(tmp_path, ["2026-12-11"])
    tripping = [e for e in result["edits"] if e.get("status") == "regression" and e.get("hard_rules")]
    assert tripping == []
    assert hasattr(guard, "UNDOING")
