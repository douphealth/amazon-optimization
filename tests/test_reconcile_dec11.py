"""GA4 outbound Amazon clicks against Associates clicks: per group of sites sharing tracking IDs, period by
period; missing data on either side is reported as missing, never as 0."""
import json
from datetime import date, timedelta

from ace import reconcile


def ga4(root, domain, days, clicks=None, click_events=50, column=True):
    folder = root / domain
    folder.mkdir(parents=True)
    (folder / "meta.json").write_text(json.dumps({"click_events": click_events}))
    head = "date,sessions,engaged_sessions,organic_sessions" + (",amazon_clicks" if column else "")
    rows = [f"{d.isoformat()},10,5,3" + (f",{(clicks or {}).get(d, 3)}" if column else "") for d in days]
    (folder / "daily.csv").write_text("\n".join([head, *rows]) + "\n")


def rec(tag, clicks, earnings=None, kind="tracking_summary", start="2026-11-01", end="2026-11-10", returned=0.0):
    return {"report_type": kind, "tag": tag, "period_start": start, "period_end": end, "clicks": clicks,
            "items_ordered": 0.0, "items_shipped": 0.0, "items_returned": returned, "revenue": 0.0,
            "earnings": earnings if earnings is not None else 0.0}


NOV = [date(2026, 11, 1) + timedelta(days=i) for i in range(10)]   # 10 days x 3 clicks = 30 GA4 clicks


def test_units_join_sites_that_share_any_tracking_id():
    u = reconcile.units({"a.com": {"t-a-20"}, "b.com": {"t-b-20", "papalex-20"}, "c.com": {"papalex-20"}, "d.com": set()})
    assert u == [(["a.com"], ["t-a-20"]), (["b.com", "c.com"], ["papalex-20", "t-b-20"]), (["d.com"], [])]


def test_consistent_period_with_epc_and_returns(tmp_path):
    ga4(tmp_path, "a.com", NOV)
    out = reconcile.reconcile({"records": [rec("t-a-20", 45, 9.0, returned=1)]}, {"a.com": {"t-a-20"}}, tmp_path)
    [u] = out["units"]
    [p] = u["periods"]
    assert u["status"] == p["status"] == "consistent" and p["ga4_clicks"] == 30 and p["ratio"] == 1.5
    assert p["earnings"] == 9.0 and p["items_returned"] == 1 and p["epc_associates"] == 0.2 and p["earnings_per_ga4_click"] == 0.3


def test_associates_far_below_ga4_is_flagged(tmp_path):
    ga4(tmp_path, "a.com", NOV, clicks={d: 10 for d in NOV})          # 100 GA4 clicks
    [u] = reconcile.reconcile({"records": [rec("t-a-20", 12)]}, {"a.com": {"t-a-20"}}, tmp_path)["units"]
    assert u["status"] == "associates_low" and u["periods"][0]["ratio"] == 0.12


def test_missing_never_becomes_zero(tmp_path):
    # no Associates data at all
    [u] = reconcile.reconcile(None, {"a.com": {"t-a-20"}}, tmp_path)["units"]
    assert u["status"] == "missing" and u["periods"] == []
    # one of the unit's two IDs has no report for the period: incomplete, no ratio
    ga4(tmp_path, "b.com", NOV)
    [u] = reconcile.reconcile({"records": [rec("t-b-20", 40)]}, {"b.com": {"t-b-20", "papalex-20"}}, tmp_path)["units"]
    p = u["periods"][0]
    assert p["status"] == "incomplete" and "papalex-20" in p["reason"] and "ga4_clicks" not in p and "ratio" not in p


def test_ga4_gaps_are_unavailable_not_zero(tmp_path):
    ga4(tmp_path, "old.com", NOV, column=False)                       # written before daily clicks were pulled
    ga4(tmp_path, "blind.com", NOV, click_events=0)                   # records no outbound clicks
    ga4(tmp_path, "gap.com", NOV[:-1])                                # one day of the period missing
    for domain, why in (("old.com", "predates"), ("blind.com", "no outbound clicks"), ("gap.com", "1 site-day")):
        [u] = reconcile.reconcile({"records": [rec(f"{domain[0]}-20", 40)]}, {domain: {f"{domain[0]}-20"}}, tmp_path)["units"]
        assert u["periods"][0]["status"] == "ga4_unavailable" and why in u["periods"][0]["reason"], domain
        assert "ga4_clicks" not in u["periods"][0]


def test_few_clicks_decide_nothing(tmp_path):
    ga4(tmp_path, "a.com", NOV, clicks={d: 1 for d in NOV})
    [u] = reconcile.reconcile({"records": [rec("t-a-20", 2)]}, {"a.com": {"t-a-20"}}, tmp_path)["units"]
    assert u["periods"][0]["status"] == "too_few_clicks"


def test_live_tags_come_from_the_newest_weekly_report(tmp_path):
    for day, tags in (("2026-12-03", "old-20"), ("2026-12-10", "papalex-20 papalex-gutf-20")):
        (tmp_path / day).mkdir()
        (tmp_path / day / "pages.csv").write_text(f"site,url,tags\na.com,https://a.com/x,{tags}\n")
    (tmp_path / "refresh-2026-12-11").mkdir()
    assert reconcile.live_tags(tmp_path) == {"a.com": {"papalex-20", "papalex-gutf-20"}}


def test_run_writes_nothing_without_imports(tmp_path):
    class Cfg:
        default_tag, sites = "papalex-20", []
    out = tmp_path / "r.json"
    reconcile.run(Cfg(), summary={}, reports=tmp_path, ga4_root=tmp_path, out=out)
    assert not out.exists()


# ---------- EPC: a tracking ID shared by several sites is attributed to none of them ----------

def test_shared_tag_gives_no_site_its_epc():
    from types import SimpleNamespace as NS

    from ace import value
    stats = {"papalex-20": NS(clicks=400.0, earnings=40.0, current=True), "t-a-20": NS(clicks=100.0, earnings=2.0, current=True)}
    epc = value.smoothed_epc(stats, {"a.com": ["t-a-20", "papalex-20"], "om.com": ["papalex-20"], "egp.com": ["papalex-20"]})
    portfolio = 42.0 / 500
    assert epc["om.com"] is None and epc["egp.com"] is None                      # nothing of their own
    assert abs(epc["a.com"] - (2.0 + 100 * portfolio) / 200) < 1e-9              # its own ID only, shrunk to the portfolio


def test_score_weights_skip_a_shared_default_tag():
    from ace import score
    from ace.config import Config, Site
    from ace.data import TagStats
    cfg = Config("papalex", "www.amazon.com", [Site(domain="om.com", name="O"), Site(domain="egp.com", name="E"),
                                               Site(domain="a.com", name="A", tags=["t-a-20"])], default_tag="papalex-20")
    stats = {"papalex-20": TagStats(clicks=400, earnings=40.0, state="measured"), "t-a-20": TagStats(clicks=100, earnings=2.0, state="measured")}
    w = score.value_weights(cfg, stats)
    assert w["om.com"] == w["egp.com"] == 1.0 and w["a.com"] < 1.0
