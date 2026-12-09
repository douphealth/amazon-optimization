"""2026-12-03 review fixes: tracking loss vs attribution-only findings, widget counts for both widget
codes, noindex_ok in score.build_rows, skip_fix stays indexation work, per-site freshness, Associates
EPC from one report only, stored-row re-derivation in the dashboard build, and dashboard wording.
All offline; the real-audit checks skip when reports/2026-12-02 is absent."""
import csv
import re
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from ace import config, data, intelligence, score, site
from ace.config import Config, Site, norm_url
from ace.page import parse

ROOT = Path(__file__).resolve().parents[1]
PAGES = ROOT / "reports" / "2026-12-02" / "pages.csv"
APP = ROOT / "ace" / "dashboard" / "app.js"
CSS = ROOT / "ace" / "dashboard" / "app.css"

GA_OK = {"domain": "example.com", "has_ga": True, "expected_tags": ["ex-20"],
         "ga": {"property": "1", "sessions": 1000, "amazon_clicks": 20, "start": "2026-11-03", "end": "2026-11-30"}}
ASSOC = {"tags": {"ex-20": {"clicks": 100.0, "earnings": 50.0, "sources": {"clicks": "tracking_summary", "earnings": "tracking_summary"},
                            "period_start": "2026-11-01", "period_end": "2026-11-30"}}}


def row(url, **over):
    return {"site": "example.com", "url": url, "status": "200", "commercial_intent": "1", "amazon_links": "2", **over}


def _real_rows():
    if not PAGES.exists():
        pytest.skip("reports/2026-12-02 not present")
    with PAGES.open(newline="") as f:
        return list(csv.DictReader(f))


@pytest.fixture(scope="module")
def cfg():
    return config.load(ROOT / "sites.yaml")


# ---------- tracking: loss vs attribution only ----------

def test_attribution_only_findings_never_count_clicks_or_revenue_at_stake():
    rows = [row("https://example.com/own/", issues="native_ads_other_site_tag", native_ads="1", ga_amazon_clicks="16", gsc_clicks="5"),
            row("https://example.com/link/", issues="other_site_tag", ga_amazon_clicks="9", gsc_clicks="5"),
            row("https://example.com/lost/", issues="untagged_link other_site_tag", ga_amazon_clicks="4", gsc_clicks="5")]
    out = intelligence.build(rows, [GA_OK], associates=ASSOC, today=date(2026, 12, 3))  # ASSOC ends 2026-11-30: current
    by = {e["url"].split("/")[3]: e for e in out["leaders"]["tracking"]}
    for key in ("own", "link"):
        e = by[key]
        assert e["affiliate_clicks"] is None and e["revenue"] is None and e["attribution_only"]
        assert e["affiliate_clicks_reason"].startswith("Attribution only") and "Amazon clicks on the page" in e["affiliate_clicks_reason"]
        assert "no commission lost" in e["revenue_reason"].lower()
        assert not any("not measured" in r for r in e["confidence_reasons"])  # the page's clicks are measured
    lost = by["lost"]
    assert lost["affiliate_clicks"] == 4 and lost["affiliate_clicks_basis"] == "at stake (measured)" and not lost["attribution_only"]
    assert lost["revenue"] == 2.0  # 4 clicks x measured EPC 0.5
    assert out["leaders"]["tracking"][0]["url"].endswith("/lost/")  # loss ranks first
    lever = out["levers"]["tracking"]
    assert lever["affiliate_clicks"] == 4 and lever["affiliate_clicks_measured"] == 1 and lever["revenue"] == 2.0


def test_code_classes_are_disjoint_and_cover_tracking():
    assert not intelligence.TRACKING_LOSS & intelligence.TRACKING_ATTRIBUTION
    assert intelligence.TRACKING == intelligence.TRACKING_LOSS | intelligence.TRACKING_ATTRIBUTION
    assert "native_ads_other_site_tag" in intelligence.TRACKING_ATTRIBUTION
    assert "native_ads_foreign_tag" in intelligence.TRACKING_LOSS


def test_widget_pages_count_both_widget_codes():
    rows = [row("https://example.com/a/", issues="native_ads_foreign_tag", native_ads="1"),
            row("https://example.com/b/", issues="native_ads_other_site_tag", native_ads="1"),
            row("https://example.com/c/", issues="native_ads_other_site_tag", native_ads="1")]
    p = intelligence.build(rows, [GA_OK])["portfolio"]
    assert p["widget_pages"] == 3 and p["widget_foreign_pages"] == 1 and p["widget_other_site_pages"] == 2
    assert p["counts"]["tracking"] == 3


# ---------- noindex_ok in score.build_rows ----------

def test_earning_page_noindexed_respects_noindex_ok():
    s = Site(domain="example.com", name="Ex", tags=["ex-20"], noindex_ok=r"^/app/compare/[^/]+")
    cfg = Config(account_tag_prefix="ex", marketplace="www.amazon.com", sites=[s])
    html = ('<html><head><title>{t}</title><meta name="robots" content="noindex"></head><body><article><h1>x</h1>'
            + "<p>" + "word " * 200 + "</p>" + '<a href="https://www.amazon.com/dp/B000000001?tag=ex-20" rel="sponsored">a</a>'
            + "<p>As an Amazon Associate we earn from qualifying purchases.</p></article></body></html>")
    pages = []
    for i, url in enumerate(("https://example.com/app/compare/a-vs-b/", "https://example.com/best-mats/")):
        page = parse(url, html.format(t=f"T{i}"))
        page.status = 200
        assert page.noindex
        pages.append(page)
    ga = {norm_url(p.url): {"amazon_clicks": 3, "sessions": 40} for p in pages}
    rows = {r.page.url: r.issues for r in score.build_rows(cfg, {"example.com": pages}, {}, {}, {"example.com": ga})}
    app, post = rows["https://example.com/app/compare/a-vs-b/"], rows["https://example.com/best-mats/"]
    assert "earning_page_noindexed" not in app and "noindex" in app  # the data stays visible
    assert "earning_page_noindexed" in post and "noindex" in post
    assert score.noindex_intended(Site(domain="x", name="x", noindex_ok="(["), "https://x/a/") is False  # broken regex


# ---------- per-site freshness ----------

def test_one_stale_site_is_stale_while_another_is_current():
    current = {**GA_OK, "gsc_window": {"start": "2026-11-01", "end": "2026-12-01"}}
    stale = {**GA_OK, "domain": "old.com", "gsc_window": {"start": "2026-09-01", "end": "2026-10-01"}}
    rows = [row(f"https://{d}/{k}/", site=d, gsc_impressions="2000", gsc_clicks="0", gsc_position="4")
            for d in ("example.com", "old.com") for k in range(3)]
    out = intelligence.build(rows, [current, stale], today=date(2026, 12, 3))
    fresh = out["freshness"]
    assert fresh["sources"]["gsc"]["stale"] is False  # portfolio headline: newest date
    assert fresh["sites"]["old.com"]["gsc"]["stale"] is True and fresh["sites"]["example.com"]["gsc"]["stale"] is False
    assert intelligence.stale_for(fresh, "gsc", "old.com") and not intelligence.stale_for(fresh, "gsc", "example.com")
    conf = {e["site"]: e for e in out["leaders"]["ctr"]}
    assert any("stale" in r for r in conf["old.com"]["confidence_reasons"])
    assert not any("stale" in r for r in conf["example.com"]["confidence_reasons"])


# ---------- Associates EPC ----------

def test_epc_needs_clicks_and_earnings_from_the_same_report():
    mixed = {"tags": {"ex-20": {**ASSOC["tags"]["ex-20"], "sources": {"clicks": "daily_trends", "earnings": "earnings"}}}}
    assert intelligence.associates_epc(mixed, ["ex-20"]) == (None, "Associates clicks and earnings come from different reports/periods")
    assert intelligence.associates_epc(ASSOC, ["ex-20"]) == (0.5, "Measured Associates earnings per click")


def test_negative_or_unreadable_earnings_are_not_zero():
    refunds = {"tags": {"ex-20": {**ASSOC["tags"]["ex-20"], "earnings": -12.5}}}
    epc, reason = intelligence.associates_epc(refunds, ["ex-20"])
    assert epc is None and "negative" in reason
    bad = {"tags": {"ex-20": {**ASSOC["tags"]["ex-20"], "earnings": "n/a"}}}
    epc, reason = intelligence.associates_epc(bad, ["ex-20"])
    assert epc is None and "not readable" in reason
    other = {"tags": {"ex-20": {**ASSOC["tags"]["ex-20"], "earnings": -5.0},
                      "ex2-20": {**ASSOC["tags"]["ex-20"], "earnings": 25.0}}}
    assert intelligence.associates_epc(other, ["ex-20", "ex2-20"]) == (0.1, "Measured Associates earnings per click")


# ---------- stored rows re-derived for the dashboard ----------

def test_rescore_stored_reclassifies_owned_widget_ids_and_intended_noindex(cfg):
    rows = [{"site": "gearuptofit.com", "url": "https://gearuptofit.com/nutrition/x/", "issues": "near_duplicate native_ads_foreign_tag",
             "native_ads_tags": "papalex-20"},
            {"site": "gearuptofit.com", "url": "https://gearuptofit.com/a/", "issues": "native_ads_foreign_tag", "native_ads_tags": "someone-20"},
            {"site": "gearuptofit.com", "url": "https://gearuptofit.com/b/", "issues": "native_ads_foreign_tag", "native_ads_tags": ""},
            {"site": "gearuptofit.com", "url": "https://gearuptofit.com/c/", "issues": "native_ads_foreign_tag",
             "native_ads_tags": "papalex-20 someone-20"},
            {"site": "gearuptofit.com", "url": "https://gearuptofit.com/watch-match/compare/a-vs-b/",
             "issues": "noindex earning_page_noindexed", "native_ads_tags": ""},
            {"site": "gearuptofit.com", "url": "https://gearuptofit.com/fitness/crossfit/",
             "issues": "noindex earning_page_noindexed", "native_ads_tags": ""}]
    out = [r["issues"] for r in site.rescore_stored([dict(r) for r in rows], cfg)]
    assert out == ["near_duplicate native_ads_other_site_tag", "native_ads_foreign_tag", "native_ads_foreign_tag",
                   "native_ads_foreign_tag native_ads_other_site_tag", "noindex", "noindex earning_page_noindexed"]
    assert [r["issues"] for r in site.rescore_stored([dict(r) for r in rows], None)] == [r["issues"] for r in rows]


def test_real_audit_tracking_lever_after_rescore(cfg):
    rows = site.rescore_stored(_real_rows(), cfg)
    codes = [set(r["issues"].split()) for r in rows]
    assert not any("native_ads_foreign_tag" in c for c in codes)  # papalex-20 is the owner's default_tag
    assert sum("native_ads_other_site_tag" in c for c in codes) == 533
    assert not any("earning_page_noindexed" in c for c, r in zip(codes, rows) if r["site"] == "gearuptofit.com")
    settings = intelligence.site_settings({s.domain: s for s in cfg.sites})
    out = intelligence.build(rows, [{"domain": s.domain} for s in cfg.sites], settings=settings)
    p = out["portfolio"]
    assert p["widget_pages"] == 533 and p["widget_other_site_pages"] == 533 and p["widget_foreign_pages"] == 0
    for e in out["leaders"]["tracking"]:
        loss = bool(set(e["codes"]) & intelligence.TRACKING_LOSS)
        assert e["attribution_only"] is (not loss)
        if not loss:
            assert e["affiliate_clicks"] is None and e["revenue"] is None
    # skip_fix removes no indexation candidate: the shoe-finder hub (indexable, NEUTRAL, Bing demand) stays
    plain = intelligence.build(rows, [{"domain": s.domain} for s in cfg.sites])
    assert out["portfolio"]["counts"]["indexation"] == plain["portfolio"]["counts"]["indexation"]
    _, cands = intelligence.summarize([r for r in rows if r["site"] == "gearuptofit.com"], {}, None, settings)
    hub = [c for c in cands["indexation"] if c["url"] == "https://gearuptofit.com/shoe-finder/"]
    assert len(hub) == 1 and "edit outside WordPress" in hub[0]["detail"]


def test_noindex_ok_matches_only_noindexed_app_sub_pages(cfg):
    gutf = next(s for s in cfg.sites if s.domain == "gearuptofit.com")
    rows = [r for r in _real_rows() if r["site"] == "gearuptofit.com"]
    matched = [r for r in rows if re.search(gutf.noindex_ok, urlsplit(r["url"]).path or "/")]
    assert len(matched) == 36
    assert all("noindex" in r["issues"].split() for r in matched)
    assert all(re.match(r"^/(?:watch-match|shoe-finder/shoes)/", urlsplit(r["url"]).path) for r in matched)
    assert sum("earning_page_noindexed" in r["issues"].split() for r in matched) == 7


def test_skip_fix_hub_stays_indexation_work():
    settings = intelligence.site_settings(None, {"example.com": {"skip_fix": "^/shoe-finder/"}})
    hub = row("https://example.com/shoe-finder/", issues="demand_page_not_in_google", google_verdict="NEUTRAL",
              bing_clicks="9", bing_impressions="140")
    out = intelligence.build([hub], [GA_OK], settings=settings)
    [entry] = out["leaders"]["indexation"]
    assert entry["value"] == 9 and "edit outside WordPress" in entry["detail"]


# ---------- dashboard wording ----------

def test_dashboard_wording_and_layout_fixes():
    js, css = APP.read_text(), CSS.read_text()
    assert ".money-table td.n .sub{white-space:normal}" in css
    assert '"Amazon clicks at stake"]' not in js and "Amazon clicks at stake (loss findings)" in js
    assert "<th>GA4 status</th>" in js and "<th>GA4 Amazon events</th>" not in js
    assert 'ga.status === "measured" && Number.isFinite(ga.amazon_events)' in js
    assert 'k !== "days" && v != null' in js  # lift tooltip: no raw keys or blank values
    assert "(Error|Pool|Exception|Timeout)" in js and ".slice(0, 120)" in js
    assert 'entry.attribution_only ? "No loss"' in js
