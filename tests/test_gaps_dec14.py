"""ace gaps: one reason per live commercial page with no Amazon link, the first that holds."""
import csv
import json
from datetime import datetime, timezone

from ace import dashdata, gaps
from ace.config import Config, Site

D = "s.com"
COLS = ["site", "url", "status", "commercial_intent", "amazon_links", "issues", "google_verdict", "gsc_impressions", "gsc_clicks"]


def _setup(tmp_path, rows, plan=None, auto=None, no_product=None, boxes=None, lift=None, guard=None):
    report = tmp_path / "reports" / "2026-12-14"
    report.mkdir(parents=True)
    with (report / "pages.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, COLS)
        w.writeheader()
        for r in rows:
            w.writerow({"site": D, "status": "200", "commercial_intent": "1", "amazon_links": "0", "issues": "",
                        "google_verdict": "PASS", "gsc_impressions": "0", "gsc_clicks": "0", **r})
    data = tmp_path / "data"
    (data / "products").mkdir(parents=True)
    for name, doc in (("plan.json", plan), ("plan-auto.json", auto), ("no-product.json", no_product), ("boxes.json", boxes)):
        (data / "products" / name).write_text(json.dumps(doc or {}))
    (data / "lift.json").write_text(json.dumps(lift or {"edits": []}))
    (data / "guard.json").write_text(json.dumps(guard or {"sites": {}}))
    return report, data


def _cfg(**site):
    return Config("papalex", "www.amazon.com", [Site(domain=D, name=D, **site)])


def _run(tmp_path, cfg=None, **kw):
    report, data = _setup(tmp_path, **kw)
    return gaps.build(cfg or _cfg(), report, data, now=datetime(2026, 12, 14, tzinfo=timezone.utc))


def u(path):
    return f"https://{D}/{path}/"


def test_each_page_gets_the_first_reason_that_holds_ranked_by_demand(tmp_path):
    rows = [{"url": u("a"), "gsc_impressions": "300"}, {"url": u("b"), "gsc_impressions": "10"},
            {"url": u("c"), "issues": "noindex"}, {"url": u("d")}, {"url": u("e")}, {"url": u("f")},
            {"url": u("g")}, {"url": u("h"), "amazon_links": "2"}, {"url": u("i"), "commercial_intent": "0"}]
    doc = _run(tmp_path, rows=rows,
               plan={f"{D}/a": {"box": False, "why": "Compares software apps only"},
                     f"{D}/d": {"box": True, "critic": {"passed": False, "reasons": ["no product noun"]}},
                     f"{D}/e": {"box": True}},
               auto={f"{D}/a": {"box": "True"}},                       # the reviewed plan wins
               no_product={f"{D}/b": {"why": "box_no_safe_place"}},
               boxes={u("f"): {"site": D, "placed": "2026-12-01"}},
               lift={"edits": [{"url": u("g"), "removed_by": {"editor": "not_engine", "window": ["2026-12-10", "2026-12-13"], "days": []}}]})
    got = {p["url"].split("/")[-2]: (p["reason"], p["owner"]) for p in doc["pages"]}
    assert got == {"a": ("plan_no_box", "owner"), "b": ("no_product", "engine"), "c": ("noindex", "owner"),
                   "d": ("critic_failed", "engine"), "e": ("queued", "engine"), "f": ("box_not_rendered", "owner"),
                   "g": ("removed_by_other_editor", "owner")}
    assert [p["url"] for p in doc["pages"][:2]] == [u("a"), u("b")]  # most impressions first
    assert doc["total"] == 7 and doc["owner_actions"] == 4
    assert "site filter" in next(p for p in doc["pages"] if p["url"] == u("g"))["detail"]


def test_site_level_reasons_come_before_page_plans(tmp_path):
    rows = [{"url": u("a")}]
    plan = {f"{D}/a": {"box": True}}
    assert _run(tmp_path / "1", rows=rows, plan=plan, cfg=_cfg(edits_paused="pilot: aeo only"))["pages"][0]["reason"] == "edits_paused"
    assert _run(tmp_path / "2", rows=rows, plan=plan, cfg=_cfg(wordpress=False))["pages"][0]["reason"] == "not_wordpress"
    open_ = {"sites": {D: {"state": "open", "reasons": ["3 pages broke a hard rule"]}}}
    doc = _run(tmp_path / "3", rows=rows, plan=plan, guard=open_)
    assert doc["pages"][0]["reason"] == "breaker_open" and "hard rule" in doc["pages"][0]["detail"]
    capped = {"sites": {D: {"state": "closed", "expansion": {"box_added": {"allowed": False, "reason": "pending"}}}}}
    doc = _run(tmp_path / "4", rows=rows, plan=plan, guard=capped)
    assert doc["pages"][0]["reason"] == "queued" and "capped" in doc["pages"][0]["detail"]
    assert _run(tmp_path / "5", rows=rows)["pages"][0]["reason"] == "not_planned"


def test_an_editor_removed_box_is_the_owners_call_and_the_dashboard_gets_a_compact_copy(tmp_path):
    doc = _run(tmp_path, rows=[{"url": u("a"), "gsc_impressions": "5"}],
               boxes={u("a"): {"site": D, "removed_by_editor": "2026-12-03"}}, plan={f"{D}/a": {"box": True}})
    [p] = doc["pages"]
    assert p["reason"] == "removed_by_other_editor" and p["owner"] == "owner" and "2026-12-03" in p["detail"]
    path = gaps.write(doc, tmp_path / "gaps.json")
    compact = dashdata.load_gaps(path)
    assert compact["total"] == 1 and compact["by_reason"] == {"removed_by_other_editor": 1}
    assert compact["pages"][0]["impressions"] == 5 and compact["text"]["queued"]
    assert dashdata.load_gaps(tmp_path / "missing.json") is None
