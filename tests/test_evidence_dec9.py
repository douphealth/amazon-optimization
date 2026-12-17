"""Shared URL evidence: index priority, leases between engines, site-level suppression."""
import json
from datetime import date
from types import SimpleNamespace as NS

from ace import evidence, fixer
from ace.config import norm_url
from ace.data import GscRow

TODAY = date(2026, 12, 9)


def row(url, verdict="", amazon=0.0, sessions=0.0, status=200, noindex=False, canonical="", gsc=None, site="a.com"):
    page = NS(url=url, final_url=url, status=status, noindex=noindex, canonical=canonical, has_box=False)
    r = NS(site=NS(domain=site, noindex_ok=""), page=page, index={"verdict": verdict, "inspected": "2026-12-01"} if verdict else {},
           gsc=gsc, bing=None, amazon_clicks=amazon, sessions=sessions)
    r.visits = max(sessions, amazon, gsc.clicks if gsc else 0)
    return r


def cfg(*domains):
    return NS(sites=[NS(domain=d, noindex_ok="") for d in domains or ("a.com",)])


def test_unindexed_pages_with_amazon_clicks_rank_first():
    rows = [row("https://a.com/indexed/", "PASS", amazon=50), row("https://a.com/demand/", "NEUTRAL", gsc=GscRow(0, 40, 9)),
            row("https://a.com/money/", "NEUTRAL", amazon=7), row("https://a.com/noindexed/", amazon=9, noindex=True),
            row("https://a.com/other/", amazon=3, canonical="https://a.com/money/"), row("https://a.com/quiet/")]
    records, sites, _ = evidence.build(cfg(), rows, [], TODAY, leases={})
    rank = {r["url"].split("/")[3]: (r["index_tier"], r["index_priority"]) for r in records}
    assert rank["money"] == ("commercial", 1) and rank["demand"] == ("demand", 2)
    assert rank["indexed"] == rank["noindexed"] == rank["other"] == rank["quiet"] == ("", "")
    assert sites["a.com"]["index_priority"][0]["url"] == "https://a.com/money/"


def test_site_level_suppression_needs_enough_inspected_pages():
    few = [row(f"https://a.com/{n}/", "NEUTRAL") for n in range(20)]
    many = [row(f"https://b.com/{n}/", "PASS" if n == 0 else "NEUTRAL", site="b.com") for n in range(150)]
    _, sites, _ = evidence.build(cfg("a.com", "b.com"), few + many, [], TODAY, leases={})
    assert not sites["a.com"]["index_suppressed"] and sites["b.com"]["index_suppressed"]


def test_ace_leases_cover_the_lift_window_but_not_daily_refreshes():
    edits = [{"date": "2026-12-01", "url": "https://a.com/x/", "change": "box_added", "run": "2026-12-01"},
             {"date": "2026-12-08", "url": "https://a.com/y/", "change": "box_updated", "run": "refresh-2026-12-08"},
             {"date": "2026-10-01", "url": "https://a.com/z/", "change": "box_added", "run": "2026-10-01"},
             {"date": "2026-12-05", "url": "https://a.com/t/", "change": "seo_copy", "run": "2026-12-05"}]
    mine = evidence.ace_leases(edits, TODAY)
    k = lambda p: norm_url(f"https://a.com/{p}/")
    assert set(mine) == {k("x"), k("t")}
    assert mine[k("x")]["until"] == "2026-12-29" and mine[k("t")]["scope"] == ["meta"]


def test_other_engines_leases_are_read_and_expired_or_own_ones_ignored(tmp_path):
    (tmp_path / "aeo.json").write_text(json.dumps({"leases": [
        {"url": "https://a.com/x/", "until": "2026-12-20", "scope": ["content"]},
        {"url": "https://a.com/old/", "until": "2026-12-01"}]}))
    (tmp_path / "ace.json").write_text(json.dumps({"leases": [{"url": "https://a.com/mine/", "until": "2027-01-01"}]}))
    (tmp_path / "broken.json").write_text("{not json")
    leases = evidence.load_leases(tmp_path, TODAY)
    x = norm_url("https://a.com/x/")
    assert set(leases) == {x} and leases[x]["engine"] == "aeo" and leases[x]["url"] == "https://a.com/x/"
    assert evidence.blocks(leases[x], "content") and not evidence.blocks(leases[x], "meta")


def test_fixer_holds_every_fix_on_a_leased_page_compliance_included(tmp_path):
    """2026-12-17: compliance fixes take the shared lease like every other write (they used to bypass it)."""
    from test_engine import _fixer_setup
    f, c, rows, url, raw, verify = _fixer_setup(tmp_path)
    lease = {norm_url(url): {"engine": "aeo", "until": "2026-12-20", "scope": ["content"]}}
    c.auto_fix = ["tags"]
    assert rows[0].site.tags == ["papalex-ex-20"]  # confirmed in the fixture (tracking_ids_verified)
    rows[0].issues = list(rows[0].issues) + sorted(fixer.CLEARS["tags"])[:1]
    assert f.plan(c, rows, leases={})
    [held] = f.plan(c, rows, leases=lease)                                     # tags wait for the lease
    assert held.fixes == [] and held.status == fixer.HELD_LEASED and "aeo until 2026-12-20" in held.detail
    c.auto_fix = ["rel", "tags"]
    [held] = f.plan(c, rows, leases=lease)                                     # and so does compliance
    assert held.fixes == [] and sorted(held.held) == [f"rel:{fixer.HELD_LEASED}", f"tags:{fixer.HELD_LEASED}"]


# ---------- commercial index recovery: telemetry-aware tiers and what may be done per URL ----------

def _linked(r):
    r.page.links = [NS(href="https://www.amazon.com/dp/B000000001?tag=papalex-20")]
    return r


def test_amazon_links_on_an_unmeasured_site_are_commercial_not_zero():
    rows = [_linked(row("https://a.com/linked/", "NEUTRAL", sessions=40)), row("https://a.com/plain/", "NEUTRAL", sessions=90)]
    unmeasured, _, _ = evidence.build(cfg(), rows, [], TODAY, leases={}, telemetry={"a.com": "unmeasured"})
    measured, _, _ = evidence.build(cfg(), rows, [], TODAY, leases={}, telemetry={"a.com": "measured"})
    tier = lambda recs: {r["url"].split("/")[3]: r["index_tier"] for r in recs}
    assert tier(unmeasured) == {"linked": "commercial", "plain": "demand"}
    assert tier(measured) == {"linked": "demand", "plain": "demand"}   # measured zero clicks: a real zero
    assert all(r["amazon_telemetry"] == "unmeasured" for r in unmeasured)


def test_index_actions_never_resubmit_unchanged_pages_or_remove_noindex():
    def r(url, coverage, inspected="2026-12-05", **kw):
        x = row(url, "NEUTRAL", amazon=5, **kw)
        x.index = {"verdict": "NEUTRAL", "coverage": coverage, "inspected": inspected}
        return x
    rows = [r("https://a.com/new/", "URL is unknown to Google"), r("https://a.com/sent/", "URL is unknown to Google"),
            r("https://a.com/crawled/", "Crawled - currently not indexed"), r("https://a.com/stale/", "Discovered - currently not indexed", "2026-10-01"),
            row("https://a.com/hidden/", amazon=9, noindex=True)]
    records, _, _ = evidence.build(cfg(), rows, [], TODAY, leases={}, telemetry={"a.com": "measured"},
                                   submitted=lambda x: x.page.url.endswith("/sent/"))
    act = {x["url"].split("/")[3]: x["index_action"] for x in records}
    assert act == {"new": "submit", "sent": "wait_submitted_unchanged", "crawled": "improve_content",
                   "stale": "inspect", "hidden": "review_noindex"}


def test_a_suppressed_site_gets_no_per_url_requests(tmp_path):
    rows = [row(f"https://b.com/{n}/", "PASS" if n == 0 else "NEUTRAL", amazon=2, site="b.com") for n in range(60)]
    records, sites, mine = evidence.build(cfg("b.com"), rows, [], TODAY, leases={}, telemetry={"b.com": "measured"})
    assert sites["b.com"]["index_suppressed"]
    assert {x["index_action"] for x in records if x["index_tier"]} == {"hold_site_suppressed"}
    evidence.write(records, sites, mine, root=tmp_path, today=TODAY)
    import csv
    with (tmp_path / "index-opportunities.csv").open() as f:
        opp = list(csv.DictReader(f))
    assert len(opp) == 59 and opp[0]["rank"] == "1" and opp[0]["index_action"] == "hold_site_suppressed"
