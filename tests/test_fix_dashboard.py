"""Regression tests for the dashboard / OneLink / Action Pack / README fixes. All offline."""
from ace import onelink, shortlinks, site
from ace.config import Config, Site
from ace.page import Link, Page

AD_A = "aaaaaaaa-0000-1111-2222-333333333333"
AD_B = "bbbbbbbb-0000-1111-2222-333333333333"
SITE = Site(domain="example.com", name="Example", tags=["papalex-ex-20"], onelink={"ad_instance_id": AD_A})
CFG = Config(account_tag_prefix="papalex", marketplace="www.amazon.com", sites=[SITE], default_tag="papalex-20")


# ---------- every page-level code has a severity on the dashboard ----------

def _emitted_codes() -> set[str]:
    page = Page(url="https://example.com/a/", status=200, native_ads=True, native_ads_tags=["someoneelse-20"],
                onelink=True, onelink_id=AD_B, script_problems=["placeholder:amzn_assoc_linkid"])
    codes = set(onelink.page_issues(page, SITE, CFG))
    cache = {"https://amzn.to/u": {"status": "resolved", "tag": ""},
             "https://amzn.to/f": {"status": "resolved", "tag": "someoneelse-20"}}
    links = [Link(href="https://amzn.to/u", kind="short"), Link(href="https://amzn.to/f", kind="short")]
    codes |= set(shortlinks.tag_issues(links, SITE.tags, CFG.account_tag_prefix, cache))
    return codes


def test_every_onelink_and_shortlink_code_has_a_severity():
    codes = _emitted_codes()
    assert codes == {"native_ads_foreign_tag", "onelink_config_mismatch", "short_link_untagged", "short_link_foreign_tag",
                     "amazon_widget_legacy", "amazon_script_unfilled"}
    for code in codes:
        assert code in site.SEVERITY and code in site.MONEY and code in site.ACTION and code in site.SHORT, code


def test_native_ads_foreign_tag_is_critical_and_counts_as_to_fix():
    assert site.SEVERITY["native_ads_foreign_tag"] == site.SEVERITY["foreign_tag"] == "critical"
    assert site.SEVERITY["onelink_config_mismatch"] == "warning"
    assert {"native_ads_foreign_tag", "onelink_config_mismatch"} <= site.TO_FIX
    assert site.site_stats([{"issues": "native_ads_foreign_tag"}])["to_fix"] == 1


# ---------- OneLink vs Native Shopping Ads: all ad instances, real <script> elements only ----------

FILLER = "<p>" + "word " * 120 + "</p>"
ARTICLE = (f'<article><h1>Best misters</h1>{FILLER}<a href="https://www.amazon.com/dp/B000000001?tag=papalex-ex-20" '
           f'rel="sponsored">a mister</a>{FILLER}</article>')


def _onejs(ad: str) -> str:
    return (f'<div id="amzn-assoc-ad-{ad}"></div><script async src="//z-na.amazon-adsystem.com/widgets/onejs'
            f'?MarketPlace=US&amp;adInstanceId={ad}"></script>')


def _parsed(body: str):
    from ace.page import parse
    page = parse("https://example.com/best-misters/", f"<html><head><title>Best misters</title></head><body>{body}</body></html>")
    page.status = 200
    return page


def test_ad_unit_before_onelink_is_not_a_config_mismatch():
    page = _parsed(ARTICLE + _onejs(AD_B) + _onejs(AD_A))  # a Native Shopping Ads unit, then OneLink
    assert page.onelink_ids == [AD_B, AD_A]
    assert "onelink_config_mismatch" not in onelink.page_issues(page, SITE, CFG)
    assert onelink.site_findings(CFG, {"example.com": [page]}) == []


def test_ad_unit_only_is_not_reported_as_onelink():
    page = _parsed(ARTICLE + _onejs(AD_B))
    open_site = Site(domain="example.com", name="Example", tags=["papalex-ex-20"])
    found = onelink.site_findings(Config("papalex", "www.amazon.com", [open_site]), {"example.com": [page]})
    assert [f["code"] for f in found] == ["onelink_not_recorded"]
    assert "onejs ad instance" in found[0]["short"] and "Native Shopping Ads" in found[0]["body"]
    assert "OneLink loads" not in found[0]["short"]
    # with sites.yaml naming the OneLink instance, a page carrying only another instance is flagged
    assert "onelink_config_mismatch" in onelink.page_issues(page, SITE, CFG)


def test_escaped_code_sample_is_not_a_native_ads_widget():
    sample = ('<pre class="wp-block-code"><code>amzn_assoc_tracking_id = "yourtag-20";\n'
              '&lt;script src="//z-na.amazon-adsystem.com/widgets/onejs?MarketPlace=US&amp;adInstanceId=x1234567"&gt;'
              '&lt;/script&gt;</code></pre>')
    commented = f"<!-- {_onejs(AD_B)} -->"
    visible = "<p>Load //z-na.amazon-adsystem.com/widgets/onejs?MarketPlace=US then set amzn_assoc_ad_mode = manual.</p>"
    page = _parsed(ARTICLE + sample + commented + visible)
    assert not page.native_ads and page.native_ads_tags == []
    assert not page.onelink and page.onelink_ids == []
    assert "native_ads_foreign_tag" not in onelink.page_issues(page, SITE, CFG)
    real = _parsed(ARTICLE + '<script>amzn_assoc_tracking_id = "yourtag-20";</script>')
    assert real.native_ads and real.native_ads_tags == ["yourtag-20"]


# ---------- the dashboard reads OneLink / Native Ads flags from pages.csv, not audit.json ----------

def test_onelink_flags_reach_the_dashboard_through_pages_csv(tmp_path):
    import csv
    from ace import dashdata, report, score
    native = ('<script>amzn_assoc_tracking_id = "someoneelse-20";</script>'
              '<script src="//z-na.amazon-adsystem.com/widgets/onejs?MarketPlace=US"></script>')
    pages = [_parsed(ARTICLE + _onejs(AD_B) + _onejs(AD_A)), _parsed(ARTICLE + native)]
    pages[1].url = "https://example.com/other/"
    rows = score.build_rows(CFG, {"example.com": pages}, {}, {})
    report.write_csvs(tmp_path, rows)
    assert not (tmp_path / "audit.json").exists()  # as on a fresh checkout: audit.json is gitignored
    with (tmp_path / "pages.csv").open(newline="") as f:
        csv_rows = list(csv.DictReader(f))
    by_url = {r["url"]: r for r in csv_rows}
    assert by_url[pages[0].url]["onelink_ids"] == f"{AD_B} {AD_A}" and by_url[pages[0].url]["onelink"] == "1"
    assert by_url[pages[1].url]["native_ads"] == "1" and by_url[pages[1].url]["native_ads_tags"] == "someoneelse-20"
    status = dashdata.onelink_status(csv_rows, {"ad_instance_id": AD_A})
    assert (status["checked"], status["pages"], status["native_ads"], status["native_ads_tags"]) == (True, 1, 1, ["someoneelse-20"])
    assert dashdata.onelink_status(csv_rows, {"ad_instance_id": "cccccccc-1111"})["pages"] == 0  # sites.yaml decides


# ---------- links.json and queries.json pass the product-content check; link names carry no prices ----------

LINKS_HEAD = ["site", "page", "href", "kind", "tag", "asin", "rel_ok", "in_site_chrome", "name"]


def test_book_asin_beside_a_price_is_forbidden():
    from ace import dashdata
    row = ["https://www.amazon.com/dp/1607748894?tag=me-20", "product", "me-20", "1607748894", "$249"]
    assert dashdata.forbidden_content({"https://example.com/a/": [row]}) == ["a price next to ASIN 1607748894"]
    assert dashdata.forbidden_content({"note": "$5 on 1764460800"}) == []  # a bare 10-digit number is not an ASIN


def test_links_json_names_lose_prices_and_long_titles(tmp_path, monkeypatch):
    import json
    from test_dashboard import _write_csv, make_repo
    from ace import dashdata
    monkeypatch.setattr(site, "repository_public", lambda slug: None)
    monkeypatch.chdir(tmp_path)
    kw = make_repo(tmp_path, optional=False)
    long_name = "Example widget made up for this test " * 4
    _write_csv(kw["reports"] / "2026-11-26" / "links.csv", LINKS_HEAD, [
        ["example.com", "https://example.com/a/", "https://www.amazon.com/dp/B0TEST0001?tag=me-20", "product", "me-20", "B0TEST0001", 1, 0, "$249"],
        ["example.com", "https://example.com/a/", "https://www.amazon.com/dp/1607748894?tag=me-20", "product", "me-20", "1607748894", 1, 0,
         "Plant mister US$19.99 now"],
        ["example.com", "https://example.com/a/", "https://www.amazon.com/dp/B0TEST0002?tag=me-20", "product", "me-20", "B0TEST0002", 1, 0, long_name],
    ])
    out = site.build(tmp_path / "dist", **kw)
    links = json.loads((out / "links.json").read_text())
    names = [r[4] for r in links["https://example.com/a/"]]
    assert names[:2] == ["", "Plant mister now"]
    assert len(names[2]) <= site.LINK_NAME_MAX and names[2].startswith("Example widget")
    assert dashdata.forbidden_content(links) == []


def test_queries_json_is_checked_before_anything_is_written(tmp_path, monkeypatch):
    import pytest
    from test_dashboard import _write_csv, make_repo
    monkeypatch.setattr(site, "repository_public", lambda slug: None)
    monkeypatch.chdir(tmp_path)
    kw = make_repo(tmp_path, optional=False)
    out = site.build(tmp_path / "dist", **kw)
    good = (out / "data.json").read_text()
    _write_csv(kw["gsc"] / "example.com" / "queries.csv", ["page", "query", "clicks", "impressions", "position"],
               [["https://example.com/a/", "B0TEST0001 for $249", 1, 10, 3.0]])
    with pytest.raises(SystemExit) as err:
        site.build(out, **kw)
    assert "queries.json: a price next to ASIN B0TEST0001" in str(err.value)
    assert (out / "data.json").read_text() == good and (out / "index.html").exists()


# ---------- Action Pack: short links use the normalised cache key, the store and the tag caveat ----------

def _short_fix(href: str, entry: dict) -> str:
    from ace import actionpack
    cache = {"https://amzn.to/3abc": entry}
    acct = Site(domain="example.com", name="Example", tags=["papalex-ex-20"])
    cfg = Config(account_tag_prefix="papalex", marketplace="www.amazon.com", sites=[acct])
    return "\n".join(actionpack._links_fix([Link(href=href, kind="short")], acct, cfg, cache))


def test_action_pack_short_link_lookup_is_key_normalised():
    entry = {"status": "resolved", "asin": "B000000001", "tag": "papalex-ex-20", "final_host": "www.amazon.com"}
    for href in ("http://amzn.to/3abc", "https://www.amzn.to/3abc", "https://amzn.to/3abc/"):
        assert "https://www.amazon.com/dp/B000000001?tag=papalex-ex-20" in _short_fix(href, entry), href


def test_action_pack_short_link_to_another_store_gets_no_us_link():
    entry = {"status": "resolved", "asin": "B000000001", "tag": "papalex-21", "final_host": "www.amazon.co.uk"}
    text = _short_fix("https://amzn.to/3abc", entry)
    assert "/dp/B000000001" not in text and "www.amazon.co.uk" in text


def test_action_pack_short_link_with_another_accounts_tag_asks_to_confirm():
    entry = {"status": "resolved", "asin": "B000000001", "tag": "other-21", "final_host": "www.amazon.com"}
    text = _short_fix("https://amzn.to/3abc", entry)
    assert "`other-21`" in text and "Confirm the tracking ID is not intentional" in text
    own = _short_fix("https://amzn.to/3abc", {**entry, "tag": "papalex-ex-20"})
    assert "Confirm the tracking ID" not in own


# ---------- README: the weekly order and every command that writes to a live site ----------

def _readme_section(title: str) -> str:
    import re
    from pathlib import Path
    text = (Path(__file__).resolve().parents[1] / "README.md").read_text()
    m = re.search(rf"^## {re.escape(title)}\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    assert m, title
    return m.group(1)


def test_readme_weekly_automation_matches_the_workflow_order():
    import re
    from pathlib import Path
    workflow = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "weekly-audit.yml").read_text()
    steps = list(dict.fromkeys(re.findall(r"python -m ace ([a-z-]+)", workflow)))
    assert steps[:2] == ["audit", "resolve-short"] and "plan-new" in steps
    section = _readme_section("Weekly automation").split("###")[0]
    positions = [section.find(f"`ace {s}") for s in steps]
    assert all(p >= 0 for p in positions), dict(zip(steps, positions))
    assert positions == sorted(positions)
    assert "plan-new --verify" in section and section.find("push") > positions[-1]


def test_readme_safety_lists_every_live_writer():
    section = _readme_section("Safety")
    for command in ("ace fix --apply", "ace refresh-boxes --apply", "ace rollback --apply", "ace purge --apply"):
        assert f"`{command}`" in section, command
    assert "Only `ace fix --apply` writes" not in section
