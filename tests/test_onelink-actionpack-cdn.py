"""OneLink vs Native Shopping Ads detection, Cloudflare purge with verification, and the Action Pack.
All offline: HTML fixtures, fake HTTP sessions, temporary folders."""
import json
from datetime import date
from pathlib import Path

import pytest

from ace import cdn, onelink, report, score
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
    other_issues = score.page_issues(other_site, SITE, CFG)[0]  # the owner's ID, not this site's: attribution only
    assert "native_ads_other_site_tag" in other_issues and "native_ads_foreign_tag" not in other_issues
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
    assert [(f["code"], f["severity"]) for f in found] == [("amazon_widget_legacy", "warning"), ("onelink_not_set_up", "info")]
    assert "Native Shopping Ads" in found[1]["body"] and found[1]["key"] == "onelink_not_set_up:example.com"
    assert "deprecation notice" in found[0]["body"] and found[0]["urls"] == ["https://example.com/best-misters/"]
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
    assert "OneLink not confirmed" in text and "1 pages load the Native Shopping Ads widget" in text
    rows = score.build_rows(CFG, {"example.com": [_page(ONELINK_HTML)]}, {}, {})
    report.write_summary(tmp_path, CFG, rows, {}, {}, {})
    assert "OneLink not confirmed" not in (tmp_path / "summary.md").read_text()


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


# ---------------------------------------------------------------- Cloudflare purge (ace/cdn.py)

URL = "https://example.com/best-misters/"
MARKER = 'data-asins="B000000001,B000000002"'
TOKEN = "cf-test-token-not-real"


class FakeResp:
    def __init__(self, status=200, body=None, text="", headers=None):
        self.status_code, self._body, self.text, self.headers = status, body, text, headers or {}

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class FakeWeb:
    """Cloudflare's API and the live site. `pages` maps a URL to responses served in turn (the last
    one repeats); purges and API calls are recorded."""

    def __init__(self, pages, api_status=None):
        self.pages = {u: list(v) for u, v in pages.items()}
        self.api_status = list(api_status or [])
        self.purges, self.gets, self.api_calls = [], [], []

    def request(self, method, url, headers=None, timeout=None, json=None, params=None):
        assert headers["Authorization"] == f"Bearer {TOKEN}"
        self.api_calls.append((method, url, json, params))
        if self.api_status:
            status = self.api_status.pop(0)
            if status != 200:
                return FakeResp(status, {"success": False, "errors": [{"message": "busy"}]})
        if method == "GET" and url.endswith("/zones"):
            return FakeResp(200, {"success": True, "result": [{"id": "zone-from-lookup"}]})
        self.purges.append(json)
        return FakeResp(200, {"success": True, "result": {"id": "x"}})

    def get(self, url, headers=None, timeout=None):
        assert "?" not in url  # the URL visitors get, no cache-buster
        self.gets.append(url)
        queue = self.pages[url]
        return queue.pop(0) if len(queue) > 1 else queue[0]


FRESH = FakeResp(200, text=f"<div {MARKER}></div>", headers={"cf-cache-status": "MISS"})
EDGE_OLD = FakeResp(200, text="<div>old</div>", headers={"CF-Cache-Status": "HIT", "x-litespeed-cache": "hit"})
ORIGIN_OLD = FakeResp(200, text="<div>old</div>", headers={"cf-cache-status": "MISS", "x-litespeed-cache": "hit"})
NOCACHE_OLD = FakeResp(200, text="<div>old</div>", headers={"cf-cache-status": "DYNAMIC"})


def _purge(web, **kw):
    sleeps = []
    results = cdn.purge_and_verify([URL], MARKER, "zone1", kw.pop("token", TOKEN), session=web,
                                   sleep=sleeps.append, **kw)
    return results, sleeps


def test_purge_success_verifies_marker_on_visitor_url():
    web = FakeWeb({URL: [FRESH]})
    (r,), sleeps = _purge(web)
    assert r.fresh and r.layer == "fresh" and r.verified and r.purged and r.attempts == 1 and not r.zone_purged
    assert web.purges == [{"files": [URL]}] and web.gets == [URL] and sleeps == [2.0]
    assert cdn.stale_alerts([r]) == []


def test_purge_retries_with_backoff_until_fresh():
    web = FakeWeb({URL: [EDGE_OLD, EDGE_OLD, FRESH]})
    (r,), sleeps = _purge(web, retries=4)
    assert r.fresh and r.attempts == 3
    assert sleeps == [2.0, 4.0, 8.0] and len(web.purges) == 3  # first purge + one per stale edge check


def test_purge_stale_at_edge_alerts_without_zone_purge():
    web = FakeWeb({URL: [EDGE_OLD]})
    (r,), _ = _purge(web, retries=3)
    assert not r.fresh and r.layer == "edge" and r.attempts == 3 and not r.zone_purged
    assert {"purge_everything": True} not in web.purges  # off by default
    (alert,) = cdn.stale_alerts([r], today=date(2026, 11, 30))
    assert alert["key"] == "cdn_stale_edge" and alert["severity"] == "warning" and alert["urls"] == [URL]
    assert alert["since"] == "2026-11-30" and TOKEN not in json.dumps(alert)


def test_purge_zone_fallback_once_when_allowed():
    web = FakeWeb({URL: [EDGE_OLD, EDGE_OLD, FRESH]})
    (r,), _ = _purge(web, retries=2, allow_zone_purge=True)
    assert r.fresh and r.zone_purged and r.attempts == 3
    assert web.purges.count({"purge_everything": True}) == 1
    web = FakeWeb({URL: [EDGE_OLD]})
    (r,), _ = _purge(web, retries=2, allow_zone_purge=True)
    assert not r.fresh and r.zone_purged and web.purges.count({"purge_everything": True}) == 1
    assert "whole zone" in cdn.stale_alerts([r])[0]["body"]


def test_purge_origin_cache_is_told_apart_from_edge_and_skips_zone_purge():
    web = FakeWeb({URL: [ORIGIN_OLD]})
    (r,), _ = _purge(web, retries=2, allow_zone_purge=True)
    assert not r.fresh and r.layer == "origin_cache" and "x-litespeed-cache" in r.origin_cache
    assert {"purge_everything": True} not in web.purges  # a zone purge cannot fix the origin's cache
    assert len(web.purges) == 1  # nor can repeating the URL purge
    assert cdn.stale_alerts([r])[0]["key"] == "cdn_stale_origin_cache"
    web = FakeWeb({URL: [NOCACHE_OLD]})
    (r,), _ = _purge(web, retries=2)
    assert r.layer == "origin" and cdn.stale_alerts([r])[0]["key"] == "cdn_stale_origin"


def test_purge_no_token_checks_once_and_never_calls_cloudflare():
    web = FakeWeb({URL: [EDGE_OLD]})
    (r,), sleeps = _purge(web, token="")
    assert not r.purged and not r.fresh and r.layer == "edge" and sleeps == [] and web.api_calls == []
    assert "CF_PURGE_TOKEN not set" in r.detail
    alert = cdn.stale_alerts([r])[0]
    assert "CF_PURGE_TOKEN" in alert["body"] and "not purged" in alert["body"]
    (r,), _ = _purge(FakeWeb({URL: [FRESH]}), token="")
    assert r.fresh and not r.purged  # already live: nothing to alert
    assert cdn.after_save(SITE, [URL], MARKER, env={}) is None  # site has not opted in (purge: false)


def test_purge_api_retries_then_reports_failure_without_token():
    web = FakeWeb({URL: [EDGE_OLD]}, api_status=[503, 429, 503])
    (r,), _ = _purge(web, retries=3)
    assert not r.purged and "after 3 tries" in r.detail and TOKEN not in r.detail
    web = FakeWeb({URL: [FRESH]}, api_status=[503])
    (r,), _ = _purge(web, retries=3)
    assert r.purged and r.fresh


def test_purge_batches_30_urls_per_call_and_hook_looks_up_zone():
    urls = [f"https://example.com/p{i}/" for i in range(31)]
    web = FakeWeb({u: [FRESH] for u in urls})
    site = Site(domain="example.com", name="Example", purge=True)
    results = cdn.after_save(site, urls, MARKER, env={"CF_PURGE_TOKEN": TOKEN}, session=web, sleep=lambda s: None)
    assert all(r.fresh for r in results) and [len(p["files"]) for p in web.purges] == [30, 1]
    assert web.api_calls[0][:2] == ("GET", f"{cdn.API}/zones") and web.api_calls[0][3] == {"name": "example.com"}
    assert web.api_calls[1][1] == f"{cdn.API}/zones/zone-from-lookup/purge_cache"


def test_purge_without_marker_is_unverified():
    web = FakeWeb({URL: [EDGE_OLD]})
    (r,) = cdn.purge_and_verify([URL], None, "zone1", TOKEN, session=web, sleep=lambda s: None)
    assert r.fresh and not r.verified


def test_purge_cli_dry_run_never_calls_cloudflare(monkeypatch, capsys):
    from ace import cli
    web = FakeWeb({"https://plantastichaven.com/x/": [EDGE_OLD]})
    monkeypatch.setattr(cdn, "_session", lambda: web)
    monkeypatch.setenv("CF_PURGE_TOKEN", TOKEN)
    cli.main(["purge", "--url", "https://plantastichaven.com/x/", "--expect", MARKER])
    assert web.api_calls == [] and "dry run" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main(["purge", "--url", "https://not-in-sites-yaml.example/x/"])


# ---------------------------------------------------------------- Action Pack (ace/actionpack.py)

from ace import actionpack  # noqa: E402
from datetime import datetime, timezone  # noqa: E402

MIST = "https://outdoormisting.com/comparing-outdoor-cooling-technologies/"
WP = "https://plantastichaven.com/string-of-pearls-plant-care/"
PRODUCT_TEXT = "Super Mister 3000 Deluxe"  # stands in for an Amazon product title: must never be copied
MIST_HTML = f"""<html><head><title>Comparing Outdoor Cooling Technologies</title>
<meta name="description" content="Misting, fans and evaporative coolers compared."></head><body><article>
<h1>Comparing outdoor cooling</h1>{FILLER}{FILLER}{FILLER}
<a href="https://www.amazon.com/Super-Mister-3000-Deluxe/dp/B0BFGL8FBZ/ref=sr_1_1?crid=XYZ">{PRODUCT_TEXT}</a>
<a href="https://www.amazon.com/Super-Mister-3000-Deluxe/dp/B0BFGL8FBZ/"><img src="https://m.media-amazon.com/images/I/abc.jpg" alt="{PRODUCT_TEXT} Outdoor"></a>
<a href="https://amzn.to/3xYzAbc">see it</a>
<a href="https://www.amazon.com/s?k=patio+mister&amp;tag=stranger-20" rel="nofollow">patio misters</a>
{FILLER}</article>
<script>amzn_assoc_tracking_id = "stranger-20"; amzn_assoc_ad_type = "smart";</script>
<script src="//z-na.amazon-adsystem.com/widgets/onejs?MarketPlace=US"></script></body></html>"""
WP_HTML = (f"<html><head><title>String of Pearls Plant Care</title><!-- This site is optimized with the Yoast SEO Premium plugin v26.0 -->"
           f"</head><body>{ARTICLE.replace('example.com', 'plantastichaven.com')}</body></html>")
SECRETS = {"WP_AUTH_OUTDOORMISTING_COM": "user:abcd efgh ijkl mnop", "CF_PURGE_TOKEN": "cf-secret-value-123",
           "AMAZON_CREATORS_CREDENTIAL_SECRET": "creators-secret-456", "GSC_SERVICE_ACCOUNT_JSON": '{"private_key": "pk-789"}'}


def _pack(tmp_path, monkeypatch, default_tag_ok=False, copy=None, shortlinks=None, only=None):
    for k, v in SECRETS.items():
        monkeypatch.setenv(k, v)
    mist = Site(domain="outdoormisting.com", name="Outdoor Misting", tags=[], wordpress=False, default_tag_ok=default_tag_ok)
    wp = Site(domain="plantastichaven.com", name="Plantastic Haven", tags=["papalex-ph-20"])
    cfg = Config(account_tag_prefix="papalex", marketplace="www.amazon.com", sites=[mist, wp], default_tag="papalex-20",
                 blocked_asins={})
    pages = {"outdoormisting.com": [_page(MIST_HTML, MIST)], "plantastichaven.com": [_page(WP_HTML, WP)]}
    rows = score.build_rows(cfg, pages, {}, {})
    gsc = tmp_path / "gsc"
    (gsc / "plantastichaven.com").mkdir(parents=True, exist_ok=True)
    (gsc / "plantastichaven.com" / "queries.csv").write_text(
        f"page,query,clicks,impressions,position\n{WP},string of pearls care,12,300,4.1\n{WP},string of pearls plant,3,900,8.2\n")
    copy_csv = tmp_path / "copy.csv"
    if copy is not None:
        copy_csv.write_text(copy)
    links = tmp_path / "shortlinks.json"
    links.write_text(json.dumps(shortlinks or {}))
    out = tmp_path / "actionpacks"
    index = actionpack.build(cfg, rows, out=out, copy_csv=copy_csv, gsc=gsc, shortlinks_path=links, audit=None,
                             now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc), only=only)
    return out, index


def test_action_pack_lists_every_finding_with_exact_fix(tmp_path, monkeypatch):
    out, index = _pack(tmp_path, monkeypatch, default_tag_ok=True)
    text = (out / "outdoormisting.com.md").read_text()
    assert f"### {MIST}" in text
    assert "https://www.amazon.com/dp/B0BFGL8FBZ?tag=papalex-20" in text  # clean tagged replacement
    assert 'rel="sponsored nofollow noopener"' in text
    assert "<p><em>As an Amazon Associate, Outdoor Misting earns from qualifying purchases.</em></p>" in text
    assert "before the first H2 heading" in text
    assert "`stranger-20`" in text and 'amzn_assoc_tracking_id = "papalex-20";' in text  # Native Shopping Ads tag
    assert "the short link amzn.to/3xYzAbc" in text
    entry = index["sites"][0]
    assert entry["domain"] == "outdoormisting.com" and not entry["wordpress"] and entry["pages_with_findings"] == 1
    assert entry["findings"] == len([l for l in text.splitlines() if l.startswith("- **")])
    assert json.loads((out / "index.json").read_text()) == index


def test_action_pack_uses_default_tag_only_when_allowed(tmp_path, monkeypatch):
    out, _ = _pack(tmp_path, monkeypatch, default_tag_ok=False)
    text = (out / "outdoormisting.com.md").read_text()
    assert "tag=papalex-20" not in text and "papalex-20\";" not in text
    assert "No tracking ID is approved for this site yet" in text and "default_tag_ok: true" in text


def test_action_pack_resolves_short_link_from_cache(tmp_path, monkeypatch):
    cache = {"https://amzn.to/3xYzAbc": {"status": "resolved", "asin": "B0SHORT001", "tag": "", "final_host": "www.amazon.com",
                                         "checked": "2026-11-30"}}
    out, _ = _pack(tmp_path, monkeypatch, default_tag_ok=True, shortlinks=cache)
    assert "https://www.amazon.com/dp/B0SHORT001?tag=papalex-20" in (out / "outdoormisting.com.md").read_text()


def test_action_pack_never_contains_secrets_or_amazon_product_content(tmp_path, monkeypatch):
    copy = f"url,new_title,new_meta_description,reviewed_by\n{WP},String of Pearls Care Guide,How to water and light it.,Owner\n"
    out, _ = _pack(tmp_path, monkeypatch, default_tag_ok=True, copy=copy)
    for path in out.iterdir():
        text = path.read_text()
        for value in SECRETS.values():
            assert value not in text, path.name
        for amazon_content in (PRODUCT_TEXT, "Super-Mister", "media-amazon.com", "ref=sr_1_1", "crid="):
            assert amazon_content not in text, (path.name, amazon_content)


def test_action_pack_seo_copy_only_from_reviewed_csv(tmp_path, monkeypatch):
    out, index = _pack(tmp_path, monkeypatch)
    text = (out / "plantastichaven.com.md").read_text()
    assert "No entries for this site in `data/seo/copy.csv`" in text and "New title" not in text  # nothing generated
    assert "SEO plugin: Yoast SEO" in text and "## Fixes to make by hand" not in text  # the fixer handles WordPress
    copy = ("url,new_title,new_meta_description,reviewed_by\n"
            f"{WP},String of Pearls Care: Light and Water,How much light and water a string of pearls needs.,Owner\n"
            f"{MIST},Draft title nobody checked,Draft description,\n")
    out, index = _pack(tmp_path, monkeypatch, copy=copy)
    wp_text = (out / "plantastichaven.com.md").read_text()
    assert "String of Pearls Care: Light and Water" in wp_text and "Reviewed by: Owner" in wp_text
    assert "Current title: String of Pearls Plant Care" in wp_text
    assert "string of pearls care (12 clicks, 300 impressions); string of pearls plant (3 clicks" in wp_text
    assert "Yoast SEO box under the editor" in wp_text
    mist_text = (out / "outdoormisting.com.md").read_text()
    assert "Draft title nobody checked" not in mist_text and f"Waiting for review" in mist_text and MIST in mist_text
    assert "SEO plugin: unknown" in mist_text and "in the site's code" not in mist_text  # no reviewed entries to place
    by_domain = {e["domain"]: e for e in index["sites"]}
    assert by_domain["plantastichaven.com"]["seo_copy"] == 1 and by_domain["outdoormisting.com"]["seo_copy_unreviewed"] == 1
    assert by_domain["plantastichaven.com"]["seo_plugin"] == "yoast" and by_domain["outdoormisting.com"]["seo_plugin"] == "unknown"


def test_action_pack_one_site_keeps_the_others_in_the_index(tmp_path, monkeypatch):
    _pack(tmp_path, monkeypatch)
    out, index = _pack(tmp_path, monkeypatch, only=["outdoormisting.com"])
    assert [e["domain"] for e in index["sites"]] == ["outdoormisting.com", "plantastichaven.com"]


def test_a_failed_later_batch_does_not_unmark_the_purged_ones():
    """31 pages: the first batch of 30 is purged, the second fails. The 30 stay purged (and are checked
    with the usual backoff); only the 31st reports the failure."""
    urls = [f"https://example.com/p{i}/" for i in range(31)]

    class Api:
        calls: list = []

        def purge_urls(self, zone, batch):
            self.calls.append(list(batch))
            if urls[30] in batch:
                raise cdn.CloudflareError("HTTP 500")
    web = FakeWeb({u: [FRESH] for u in urls})
    api = Api()
    results = cdn.purge_and_verify(urls, MARKER, "zone1", TOKEN, session=web, api=api, sleep=lambda s: None)
    assert [len(c) for c in api.calls] == [30, 1]
    assert all(r.purged for r in results[:30]) and not results[30].purged
    assert "purge failed for 1 of 31" in results[30].detail or results[30].fresh
