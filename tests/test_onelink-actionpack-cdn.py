"""OneLink vs Native Shopping Ads detection, Cloudflare purge with verification, and the Action Pack.
All offline: HTML fixtures, fake HTTP sessions, temporary folders."""
import json
from pathlib import Path

import pytest

from ace import onelink, report, score
from ace.config import Config, Site
from ace.page import parse

SITE = Site(domain="example.com", name="Example", tags=["papalex-ex-20"])
CFG = Config(account_tag_prefix="papalex", marketplace="www.amazon.com", sites=[SITE], default_tag="papalex-20")
FILLER = "<p>" + "word " * 120 + "</p>"
ARTICLE = f'<article><h1>Best misters</h1>{FILLER}<a href="https://www.amazon.com/dp/B000000001?tag=papalex-ex-20" rel="sponsored">a mister</a>{FILLER}<p>As an Amazon Associate we earn from qualifying purchases.</p></article>'
AD_ID = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
ONELINK_HTML = f'<html><head><title>Best misters</title></head><body>{ARTICLE}<script src="//z-na.amazon-adsystem.com/widgets/onejs?MarketPlace=US&amp;adInstanceId={AD_ID}"></script></body></html>'
NATIVE_HTML = f"""<html><head><title>Best misters</title></head><body>{ARTICLE}
<script type="text/javascript">
amzn_assoc_placement = "adunit0";
amzn_assoc_search_bar = "true";
amzn_assoc_tracking_id = "someoneelse-20";
amzn_assoc_ad_mode = "search";
amzn_assoc_ad_type = "smart";
amzn_assoc_marketplace = "amazon";
amzn_assoc_region = "US";
</script>
<script src="//z-na.amazon-adsystem.com/widgets/onejs?MarketPlace=US"></script></body></html>"""


def _page(html, url="https://example.com/best-misters/"):
    page = parse(url, html)
    page.status = 200
    return page


# ---------------------------------------------------------------- OneLink and Native Shopping Ads

def test_onelink_real_script_with_ad_instance_is_onelink():
    page = _page(ONELINK_HTML)
    assert page.onelink and page.onelink_id == AD_ID
    assert not page.native_ads and page.native_ads_tags == []


def test_onelink_native_shopping_ads_loader_is_not_onelink():
    page = _page(NATIVE_HTML)
    assert not page.onelink and page.onelink_id == ""
    assert page.native_ads and page.native_ads_tags == ["someoneelse-20"]


def test_onelink_native_ads_vars_without_loader_and_both_together():
    vars_only = _page(ARTICLE + '<script>amzn_assoc_tracking_id = "papalex-ex-20"; amzn_assoc_ad_type = "smart";</script>')
    assert vars_only.native_ads and vars_only.native_ads_tags == ["papalex-ex-20"] and not vars_only.onelink
    both = _page(NATIVE_HTML.replace("</body>", ONELINK_HTML.split(ARTICLE)[1].split("</body>")[0] + "</body>"))
    assert both.onelink and both.native_ads
    assert not _page(ARTICLE + "<p>We do not use onelink here.</p>").onelink  # the bare word is not the script


def test_onelink_native_ads_tag_audited_like_link_tags():
    assert "native_ads_foreign_tag" in score.page_issues(_page(NATIVE_HTML), SITE, CFG)[0]
    own = _page(NATIVE_HTML.replace("someoneelse-20", "papalex-ex-20"))
    assert "native_ads_foreign_tag" not in score.page_issues(own, SITE, CFG)[0]
    other_site = _page(NATIVE_HTML.replace("someoneelse-20", "papalex-xy-20"))
    assert "native_ads_foreign_tag" in score.page_issues(other_site, SITE, CFG)[0]  # not in sites.yaml tags
    open_site = Site(domain="example.com", name="Example", tags=[])
    assert "native_ads_foreign_tag" not in score.page_issues(other_site, open_site, CFG)[0]  # prefix is enough
    empty = _page(NATIVE_HTML.replace("someoneelse-20", ""))
    assert "native_ads_foreign_tag" in score.page_issues(empty, open_site, CFG)[0]


def test_onelink_config_mismatch():
    page = _page(ONELINK_HTML)
    same = Site(domain="example.com", name="Example", tags=["papalex-ex-20"], onelink={"ad_instance_id": AD_ID})
    other = Site(domain="example.com", name="Example", tags=["papalex-ex-20"], onelink={"ad_instance_id": "ffffffff-0000-1111-2222-333333333333"})
    assert "onelink_config_mismatch" not in score.page_issues(page, same, CFG)[0]
    assert "onelink_config_mismatch" in score.page_issues(page, other, CFG)[0]
    found = onelink.site_findings(Config("papalex", "www.amazon.com", [other]), {"example.com": [page]})
    assert [f["code"] for f in found] == ["onelink_config_mismatch"]
    assert found[0]["severity"] == "warning" and found[0]["urls"] == [page.url]


def test_onelink_not_set_up_is_info_and_mentions_native_ads():
    found = onelink.site_findings(CFG, {"example.com": [_page(NATIVE_HTML)]})
    assert [(f["code"], f["severity"]) for f in found] == [("onelink_not_set_up", "info")]
    assert "Native Shopping Ads" in found[0]["body"] and found[0]["key"] == "onelink_not_set_up:example.com"
    assert onelink.site_findings(CFG, {"example.com": [_page(ONELINK_HTML)]})[0]["code"] == "onelink_not_recorded"
    no_links = _page("<html><body><article>" + FILLER + "</article></body></html>")
    assert onelink.site_findings(CFG, {"example.com": [no_links]}) == []  # nothing to localize


def test_onelink_regional_tags_validated():
    good = Site(domain="a.com", name="A", onelink={"ad_instance_id": AD_ID, "verified": "2026-11-30",
                                                   "regional_tags": {"GB": "papalex-21", "DE": "papalex0b-21", "JP": "pap-22", "CA": "papalex0c-20"}})
    assert onelink.validate_config(good) == []
    assert onelink.validate_config(Site(domain="b.com", name="B")) == []  # no entry, nothing to check
    bad = Site(domain="c.com", name="C", onelink={"ad_instance_id": "x y", "verified": "30/11/2026", "extra": 1,
                                                  "regional_tags": {"GB": "papalex 21", "Germany": "papalex-21", "FR": "papalex-fr"}})
    problems = " | ".join(onelink.validate_config(bad))
    for text in ("unknown key `extra`", "`ad_instance_id` is not", "GB (`papalex 21`)", "`Germany` is not a two-letter",
                 "FR (`papalex-fr`)", "`verified` must be a date"):
        assert text in problems
    found = onelink.site_findings(Config("papalex", "www.amazon.com", [bad]), {})
    assert [(f["code"], f["severity"]) for f in found] == [("onelink_config_invalid", "warning")]


def test_onelink_sites_yaml_entry_loads(tmp_path):
    from ace import config
    (tmp_path / "sites.yaml").write_text(
        "account_tag_prefix: papalex\nsites:\n  - domain: a.com\n    onelink:\n      ad_instance_id: abcdef12-3456\n"
        "      regional_tags: {GB: papalex-21}\n      verified: '2026-11-30'\n    cloudflare_zone: z1\n    purge: true\n")
    site = config.load(tmp_path / "sites.yaml").sites[0]
    assert site.onelink["regional_tags"] == {"GB": "papalex-21"} and site.cloudflare_zone == "z1" and site.purge
    assert not site.purge_everything_ok and not site.default_tag_ok


def test_onelink_summary_line_uses_corrected_flag(tmp_path):
    rows = score.build_rows(CFG, {"example.com": [_page(NATIVE_HTML)]}, {}, {})
    report.write_summary(tmp_path, CFG, rows, {}, {}, {})
    text = (tmp_path / "summary.md").read_text()
    assert "OneLink is not set up" in text and "1 pages load the Native Shopping Ads widget" in text
    rows = score.build_rows(CFG, {"example.com": [_page(ONELINK_HTML)]}, {}, {})
    report.write_summary(tmp_path, CFG, rows, {}, {}, {})
    assert "OneLink is not set up" not in (tmp_path / "summary.md").read_text()


def test_onelink_legacy_audit_flag_is_not_trusted(tmp_path):
    page = _page(NATIVE_HTML)
    report.save_audit(tmp_path, {"example.com": [page]}, {})
    payload = json.loads((tmp_path / "audit.json").read_text())
    legacy = {k: v for k, v in payload["pages"]["example.com"][0].items()
              if k not in ("onelink_id", "native_ads", "native_ads_tags", "seo_plugin")}
    legacy["onelink"] = True  # what the old detector saved for the Native Shopping Ads loader
    payload["pages"]["example.com"] = [legacy]
    (tmp_path / "audit.json").write_text(json.dumps(payload))
    assert report.load_audit(tmp_path)[0]["example.com"][0].onelink is False
    report.save_audit(tmp_path, {"example.com": [_page(ONELINK_HTML)]}, {})
    assert report.load_audit(tmp_path)[0]["example.com"][0].onelink is True  # new audits keep their flag


def test_seo_plugin_detected_from_page_comments():
    assert _page("<!-- This site is optimized with the Yoast SEO Premium plugin v26.0 -->" + ARTICLE).seo_plugin == "yoast"
    assert _page("<!-- SEO by Squirrly SEO 14.2.13 - https://plugin.squirrly.co/ -->" + ARTICLE).seo_plugin == "squirrly"
    assert _page('<script type="application/ld+json" class="rank-math-schema">{}</script>' + ARTICLE).seo_plugin == "rankmath"
    assert _page(ARTICLE).seo_plugin == ""
