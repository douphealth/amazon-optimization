"""The dashboard's first screen and its plain-language layer: weekly totals never hide a missing day, the alerts
split out of data.json come back whole, one row per kind of alert, and the engine's stored codes are shown as words.
JS tests lift the shipped code out of app.js and run it in Node with small stubs."""
from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

from ace import alerts, site
from tests.test_sweep5_dashboard import grab, run

ROOT = Path(__file__).resolve().parents[1]


def _trend(days: int, **series) -> dict:
    start = date(2026, 9, 1)
    return {"dates": [(start + timedelta(days=i)).isoformat() for i in range(days)], **series}


def test_weeks_end_on_the_last_day_every_source_reported():
    got = site._weeks(_trend(15, google=[1] * 14 + [None], bing=[2] * 15))
    assert got == {"end": "2026-09-14", "v": [21, 21]}


def test_a_week_with_a_missing_day_is_unknown_not_a_smaller_number():
    got = site._weeks(_trend(14, google=[1] * 3 + [None] + [1] * 10, bing=[1] * 14))
    assert got["v"] == [None, 14]


def test_a_source_that_stopped_long_ago_does_not_freeze_the_weeks():
    got = site._weeks(_trend(28, google=[5] * 7 + [None] * 21, bing=[1] * 28))
    assert got == {"end": "2026-09-28", "v": [7, 7, 7, 7]}


def test_no_trend_gives_no_weeks():
    assert site._weeks(None) is None
    assert site._weeks(_trend(3, google=[None] * 3, bing=[None] * 3)) is None
    assert site._weeks(_trend(3, google=[1] * 3)) is None


def test_alert_bodies_leave_the_first_load_and_come_back_whole():
    body = "What happened.\n\nPages that lost the most:\n\n- https://a.com/x/: 2 -> 0"
    data = {"alerts": {"generated": "", "alerts": [{"key": "link-loss:a.com", "title": "t", "body": body}]}}
    first, parts = site.split_data(json.loads(json.dumps(data)))
    assert json.loads(parts[first["parts"]["alert_detail"]]) == [body]
    assert first["alerts"]["alerts"][0]["body"] == "What happened."


def test_a_page_that_now_redirects_is_not_counted_as_falling():
    def row(slug, issues=""):
        return {"url": f"https://a.com/{slug}/", "site": "a.com", "score": "2", "issues": issues, "bing_clicks": "3", "bing_impressions": "40"}

    rows = [row("fell"), row("moved", "redirects"), row("grow", "no_amazon_links")]
    lift = {"edits": [{"url": f"https://a.com/{s}/", "date": "2026-12-01", "change": "box_added", "status": "regression"} for s in ("fell", "moved")]}
    s = site._today_summary(rows, [{"domain": "a.com", "name": "A"}], "2026-12-21", {}, {}, {}, [], [], lift)
    assert (s["falling"], [r["path"] for r in s["regressions"]]) == (1, ["/fell/"])
    assert "/fell/" not in [o["path"] for o in s["opportunities"]]
    grow = next(o for o in s["opportunities"] if o["path"] == "/grow/")
    assert (grow["search"], grow["impressions"]) == (3, 40)


ALERTS = "\n".join([
    grab(r"^const SEVS = .*?$"), grab(r"^const RANK = .*?$"),
    "const num = n => String(n), plural = (n, one, many) => `${n} ${n === 1 ? one : many || one + 's'}`;",
    "let D; const NAMES = { 'a.com': 'Alpha', 'b.com': 'Beta', 'c.com': 'Gamma' }, siteName = d => NAMES[d] || d;",
    "const prepare = { siteNames: new Map(Object.entries(NAMES)) };",
    grab(r"^const openAlerts = .*?$"), grab(r"^const andList = .*?$"), grab(r"^const siteList = .*?$"),
    grab(r"^const KINDS = \{.*?^\};$"), grab(r"^const tidyTitle = .*?$"), grab(r"^const alertCount = .*?$"),
    grab(r"^function alertGroups\(\) \{.*?^\}$"), grab(r"^const URGENCY = .*?$"), grab(r"^function openItems\(\) \{.*?^\}$"),
])


def _alert(key, title, severity="warning", body=""):
    return {"key": key, "title": title, "severity": severity, "body": body}


def _items(tmp_path, alerts, attention=(), summary=None):
    data = {"alerts": {"alerts": alerts}, "attention": list(attention), "health": None, "today_summary": summary,
            "sites": [{"domain": d} for d in ("a.com", "b.com", "c.com")]}
    return run(tmp_path, ALERTS + f"\nD = {json.dumps(data)};\nconsole.log(JSON.stringify(openItems()));")


def test_the_same_alert_on_several_sites_is_one_item_with_the_total(tmp_path):
    got = _items(tmp_path, [_alert(f"noindex:{d}", f"{d}: {n} page(s) with Amazon links turned noindex", "critical") for d, n in (("a.com", 10), ("b.com", 3))])
    assert [(i["title"], i["sites"]) for i in got] == [("13 pages with Amazon links went noindex", ["a.com", "b.com"])]


def test_an_unknown_alert_kind_keeps_its_own_title(tmp_path):
    assert _items(tmp_path, [_alert("brand-new:a.com", "a.com: 1 page(s) did something new")])[0]["title"] == "a.com: 1 page did something new"


def test_what_the_engine_handles_itself_comes_after_what_needs_a_person(tmp_path):
    got = _items(tmp_path, [_alert("site-guard:a.com", "New boxes paused on a.com", "critical"), _alert("dropped:b.com", "b.com: 2 page(s) dropped out")])
    assert [(i["key"], i["own"]) for i in got] == [("dropped", False), ("site-guard", True)]


def test_regressions_already_undone_are_not_counted_again(tmp_path):
    alert = _alert("regression:a.com", "a.com: 5 page(s) did worse after an edit", "critical")
    item = _items(tmp_path, [alert], summary={"falling": 3})[0]
    assert item["title"] == "3 pages did worse after an edit" and "2 more" in item["how"]
    assert _items(tmp_path, [alert])[0]["title"] == "5 pages did worse after an edit"


def test_the_demand_alert_counts_sites_not_the_notes_about_them():
    doc = {"sites": {d: {"state": "never_ranked"} for d in ("a.com", "b.com")}, "shared_drop_weeks": {"2026-04-27": ["a.com", "b.com"]}}
    assert [a.title for a in alerts.search_alerts(doc)] == ["2 site(s) have no Google search demand to monetize"]


WORDS = "\n".join([
    "const esc = s => String(s);",
    "const D = { issues: { box_not_live: { short: '', label: 'Box not live' }, no_amazon_links: { short: 'No Amazon links', label: 'x' } } };",
    grab(r"^const PLAIN_EDIT = \{.*?\};$"), grab(r"^const editCount = .*?$"), grab(r"^const EDIT_LABEL = \{.*?\};$"),
    grab(r"^const HIDDEN_CAUSE = .*?$"), grab(r"^const hiddenCause = .*?$"), grab(r"^const plainCodes = .*?$"),
    grab(r"^function editDetail\(e\) \{.*?^\}$"), grab(r"^function fixText\(f\) \{.*?^\}$"),
])


def test_stored_engine_codes_are_shown_as_words(tmp_path):
    got = run(tmp_path, WORDS + """
console.log(JSON.stringify({
  cache: editDetail({ detail: "live_stale_cache; box_updated=1; still failing: box_not_live old_box_still_live" }),
  fixed: editDetail({ detail: "fixed; box_added=1" }),
  note: editDetail({ detail: "first-person testing claims removed: 2 blocks rewritten, 1 removed; backup 2026-claims.json.gz" }),
  fix: fixText({ changes: "box_updated=1 | B0AAAAAAA1 (search); B0AAAAAAA2 (page) | lock token 5" }),
  many: editCount("box_updated", 746), one: editCount("box_added", 1), codes: plainCodes("found no_amazon_links and lost_index"),
}));""")
    assert got["cache"] == "Saved. A cache still served the old copy when checked"
    assert got["fixed"] == ""
    assert got["note"] == "First-person testing claims removed: 2 blocks rewritten, 1 removed"
    assert got["fix"] == 'Product box rebuilt<span class="sub">B0AAAAAAA1 · B0AAAAAAA2</span>'
    assert (got["many"], got["one"]) == ("product boxes refreshed", "product box added")
    assert got["codes"] == "found No Amazon links and lost index"


def test_a_change_is_a_percentage_only_when_the_base_is_large_enough(tmp_path):
    got = run(tmp_path, "const num = n => String(n), plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`, esc = String;\n" + grab(r"^const delta = \(now, was\) => \{.*?^\};$") +
              "\nconsole.log(JSON.stringify([delta(863, 1364), delta(9, 11), delta(120, 60), delta(5, 5)]));")
    assert "down" in got[0] and "37%" in got[0]
    assert "2 clicks" in got[1] and "%" not in got[1]
    assert "up" in got[2] and "100%" in got[2]
    assert "flat" in got[3]


def test_every_reason_the_engine_can_hold_a_page_has_plain_words():
    """A new held_/aborted_ status must get a sentence on the dashboard, not its code."""
    import re
    codes = set()
    for path in (ROOT / "ace").glob("*.py"):
        codes |= set(re.findall(r"""["']((?:held|aborted)_[a-z_]+)["']""", path.read_text(encoding="utf-8")))
    codes.discard("held_fixes")  # the data.json section, not a status
    assert len(codes) > 10
    app = (ROOT / "ace/dashboard/app.js").read_text(encoding="utf-8")
    words = app[app.index("const HELD = {"):app.index("const heldWhy")]
    assert not [c for c in sorted(codes) if f"  {c}: " not in words]
