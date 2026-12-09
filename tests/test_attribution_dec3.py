"""2026-12-03: a Native Shopping Ads widget carrying another of the owner's tracking IDs is an
attribution finding (native_ads_other_site_tag, warning), not lost commission; an empty or
foreign-account ID stays native_ads_foreign_tag (critical). And GearUpToFit's app sub-pages that send
noindex on purpose are listed in sites.yaml's noindex_ok. All offline."""
import csv
import re
from pathlib import Path

import pytest

from ace import actionpack, alerts, config, onelink, report, score, site
from ace.config import Config, Site
from ace.page import parse

ROOT = Path(__file__).resolve().parents[1]
FILLER = "<p>" + "word " * 120 + "</p>"


def _widget(tag: str, url: str = "https://gearuptofit.com/review/best-running-shoes/"):
    html = (f'<html><head><title>Shoes</title></head><body><article><h1>Shoes</h1>{FILLER}'
            '<a href="https://www.amazon.com/dp/B000000001?tag=papalex-gutf-20" rel="sponsored">a shoe</a>'
            f'<p>As an Amazon Associate we earn from qualifying purchases.</p></article>'
            f'<script>amzn_assoc_tracking_id = "{tag}"; amzn_assoc_ad_type = "smart";</script>'
            '<script src="//z-na.amazon-adsystem.com/widgets/onejs?MarketPlace=US"></script></body></html>')
    page = parse(url, html)
    page.status = 200
    return page


@pytest.fixture(scope="module")
def real():
    cfg = config.load(ROOT / "sites.yaml")
    return cfg, next(s for s in cfg.sites if s.domain == "gearuptofit.com")


def _codes(page, s, cfg):
    return {c for c in score.page_issues(page, s, cfg)[0] if c.startswith("native_ads")}


def test_gearuptofit_account_default_tag_is_attribution_not_lost_commission(real):
    cfg, gutf = real
    assert cfg.default_tag == "papalex-20" and gutf.tags == ["papalex-gutf-20"]
    assert _codes(_widget("papalex-20"), gutf, cfg) == {"native_ads_other_site_tag"}


def test_another_sites_tag_is_other_site_and_own_tag_is_clean(real):
    cfg, gutf = real
    assert _codes(_widget("papalex-ph-20"), gutf, cfg) == {"native_ads_other_site_tag"}
    assert _codes(_widget("papalex-gutf-20"), gutf, cfg) == set()


@pytest.mark.parametrize("tag", ["someoneelse-20", ""])
def test_foreign_or_empty_tag_stays_critical(real, tag):
    cfg, gutf = real
    assert onelink.native_tag_issue(tag, gutf, cfg) == "native_ads_foreign_tag"


def test_mixed_widgets_report_both_codes(real):
    cfg, gutf = real
    page = _widget("papalex-20")
    page.native_ads_tags = ["papalex-20", "someoneelse-20"]
    assert onelink.page_issues(page, gutf, cfg) == ["native_ads_foreign_tag", "native_ads_other_site_tag", "amazon_widget_legacy"]


def test_without_account_prefix_only_configured_tags_count_as_owned():
    a = Site(domain="a.com", name="A", tags=["aaa-20"])
    b = Site(domain="b.com", name="B", tags=["bbb-20"])
    cfg = Config(account_tag_prefix="", marketplace="www.amazon.com", sites=[a, b], default_tag="dflt-20")
    assert onelink.native_tag_issue("aaa-20", a, cfg) == ""
    assert onelink.native_tag_issue("bbb-20", a, cfg) == "native_ads_other_site_tag"
    assert onelink.native_tag_issue("dflt-20", a, cfg) == "native_ads_other_site_tag"
    assert onelink.native_tag_issue("stranger-20", a, cfg) == "native_ads_foreign_tag"


def test_every_mapping_handles_both_codes():
    for code in ("native_ads_foreign_tag", "native_ads_other_site_tag"):
        assert site.ACTION[code] and site.SHORT[code] and report.ISSUE_TEXT[code], code
        assert code in site.MONEY and code in site.TO_FIX, code
    assert site.SEVERITY["native_ads_other_site_tag"] == site.SEVERITY["other_site_tag"] == "warning"
    assert site.SEVERITY["native_ads_foreign_tag"] == site.SEVERITY["foreign_tag"] == "critical"
    assert "No commission is lost" in site.ACTION["native_ads_other_site_tag"]
    assert "no commission lost" in report.ISSUE_TEXT["native_ads_other_site_tag"]
    assert "commission" in site.ACTION["native_ads_foreign_tag"] and "No commission is lost" not in site.ACTION["native_ads_foreign_tag"]
    for code in ("native_ads_foreign_tag", "native_ads_other_site_tag"):
        assert "shared widget snippet" in site.ACTION[code] and "never edits" in site.ACTION[code]


def test_action_pack_wording_per_code(real):
    cfg, gutf = real
    page = _widget("papalex-20")
    page.native_ads_tags = ["papalex-20", "someoneelse-20"]
    row = score.Row(site=gutf, page=page, gsc=None, issues=["native_ads_other_site_tag", "native_ads_foreign_tag"])
    text = "\n".join(actionpack.page_fixes(row, cfg, {}))
    other, foreign = text.split("(`native_ads_foreign_tag`)")
    assert "`papalex-20`" in other and "someoneelse-20" not in other and "no commission is lost" in other
    assert "`someoneelse-20`" in foreign and "papalex-20`" not in foreign.split("Set its")[0]
    assert "verify it in Associates Central" in foreign
    assert text.count('amzn_assoc_tracking_id = "papalex-gutf-20";') == 2


# ---------------------------------------------------------------- GearUpToFit noindex_ok

APP_PAGES = [  # the 7 noindexed GearUpToFit pages with Amazon clicks in reports/2026-12-02
    "/shoe-finder/shoes/topo-ultrafly-6/", "/shoe-finder/shoes/brooks-cascadia-20/",
    "/watch-match/compare/apple-watch-ultra-4-vs-garmin-fenix-9-pro/",
    "/watch-match/compare/garmin-forerunner-165-vs-garmin-forerunner-70/",
    "/watch-match/compare/garmin-forerunner-970-vs-garmin-instinct-3/",
    "/watch-match/compare/garmin-forerunner-970-vs-garmin-instinct-3-amoled/",
    "/watch-match/watch/amazfit-bip-6/",
]
NOT_COVERED = ["/", "/watch-match/", "/watch-match/compare/", "/watch-match/watch/", "/shoe-finder/",
               "/shoe-finder/shoes/", "/compare/adidas-adios-pro-4-vs-asics-superblast-3/",
               "/review/best-gps-running-watches-for-marathon-beginners/", "/fitness/crossfit-workouts/",
               "/running/watch-match/compare/a-vs-b/"]


def test_noindex_ok_covers_exactly_the_app_sub_pages(real):
    _, gutf = real
    assert all(re.search(gutf.noindex_ok, p) for p in APP_PAGES)
    assert not [p for p in NOT_COVERED if re.search(gutf.noindex_ok, p)]
    others = [s for s in config.load(ROOT / "sites.yaml").sites if s.domain != "gearuptofit.com"]
    assert all(not s.noindex_ok for s in others)


def test_app_pages_turning_noindex_raise_no_alert_but_posts_still_do(real):
    cfg, _ = real
    allow = {s.domain: s.noindex_ok for s in cfg.sites}
    urls = ["https://gearuptofit.com" + p for p in APP_PAGES] + ["https://gearuptofit.com/fitness/crossfit-workouts/"]
    row = lambda u, issues: {"url": u, "site": "gearuptofit.com", "status": "200", "amazon_links": "2",
                             "ga_amazon_clicks": "1", "issues": issues}
    prev = {u: row(u, "") for u in urls}
    cur = {u: row(u, "noindex earning_page_noindexed") for u in urls}
    found = alerts.noindex_alerts(prev, cur, allow, "2026-11-25", "2026-12-02")
    assert [a.urls for a in found] == [["https://gearuptofit.com/fitness/crossfit-workouts/"]]


def test_real_dec2_audit_reclassifies_the_gutf_widget(real):
    pages = ROOT / "reports" / "2026-12-02" / "pages.csv"
    if not pages.exists():
        pytest.skip("reports/2026-12-02 not present")
    cfg, gutf = real
    with pages.open(newline="") as f:
        gutf_rows = [r for r in csv.DictReader(f) if r["site"] == "gearuptofit.com"]
    rows = [r for r in gutf_rows if "native_ads_foreign_tag" in r["issues"].split()]
    assert rows  # the audit as recorded before the split
    codes = {onelink.native_tag_issue(t, gutf, cfg) for r in rows for t in r["native_ads_tags"].split()}
    assert codes == {"native_ads_other_site_tag"}
    noindex = [r["url"] for r in gutf_rows if "earning_page_noindexed" in r["issues"].split()]
    assert sorted(re.sub(r"^https://gearuptofit\.com", "", u) for u in noindex) == sorted(APP_PAGES)
