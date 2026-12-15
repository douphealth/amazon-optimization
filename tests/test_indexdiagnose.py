from types import SimpleNamespace
import json

import pytest

from ace import indexdiagnose as d
from ace.config import Site


def test_property_scope_preserves_host_protocol():
    assert d.in_property("https://example.com/a/", "https://example.com/")
    assert not d.in_property("http://example.com/a/", "https://example.com/")
    assert not d.in_property("https://www.example.com/a/", "https://example.com/")
    assert d.in_property("https://www.example.com/a/", "sc-domain:example.com")
    assert not d.scoped_url("https://example.com.evil.test/", "example.com")
    assert not d.scoped_url("https://evil@example.com/", "example.com")
    assert not d.scoped_url("https://example.com:8080/", "example.com")


def test_robots_googlebot_precedence_and_longest_rule():
    text = "User-agent: *\nDisallow: /\nUser-agent: Googlebot\nDisallow: /private/*\nAllow: /private/public$\n"
    assert d.robots_allowed(text, "https://example.com/")
    assert not d.robots_allowed(text, "https://example.com/private/x")
    assert d.robots_allowed(text, "https://example.com/private/public")
    assert not d.robots_allowed(text, "https://example.com/private/public/")

    
def test_snapshot_errors_not_counted_and_exact_urls_preserved():
    rows = [{"url": "https://example.com/a/", "verdict": "PASS", "inspected": "2026-12-01"},
            {"url": "https://example.com/a/", "verdict": "NEUTRAL", "inspected": "2026-12-02"},
            {"url": "https://www.example.com/a/", "verdict": "PASS"},
            {"url": "https://example.com/b/", "verdict": "ERROR"}]
    s = d.inspection_summary(rows, "https://example.com/")
    assert (s["records"], s["unique_urls"], s["verdict_records"], s["indexed"], s["unusable"]) == (4, 3, 2, 1, 1)
    assert s["out_of_property"] == 1
    assert d.inspection_summary(None, "")["state"] == "unavailable"


def test_header_scoping():
    assert not d.noindex(d.header_directives("otherbot: noindex"))
    assert d.noindex(d.header_directives("googlebot: noindex, nofollow"))
    assert d.noindex(d.header_directives("noindex, max-snippet: 20"))
    assert not d.noindex("index, follow")


def test_sitemap_inventory_partial_and_exact(monkeypatch):
    docs = {
        "https://example.com/index.xml": b"<sitemapindex><sitemap><loc>https://example.com/posts.xml</loc></sitemap></sitemapindex>",
        "https://example.com/posts.xml": b"<urlset><url><loc>https://example.com/a/</loc></url><url><loc>https://www.example.com/a/</loc></url><url><loc>https://evil.test/x</loc></url></urlset>",
    }
    monkeypatch.setattr(d, "get_public", lambda s, u, domain: ({"state": "ok", "status": 200}, docs[u]))
    inv, urls = d.sitemap_inventory(None, "example.com", ["https://example.com/index.xml"])
    assert inv["state"] == "partial"
    assert len(urls) == 2 and inv["outside_scope_locs"] == 1


def test_offline_never_calls_network(tmp_path, monkeypatch):
    def fail(*a, **k):
        raise AssertionError("offline attempted network")
    monkeypatch.setattr(d.requests, "Session", fail)
    monkeypatch.setattr(d.gsc, "authed_session", fail)
    site = Site("example.com", "Example", gsc_property="https://example.com/")
    folder = tmp_path / site.domain
    folder.mkdir()
    (folder / "meta.json").write_text(json.dumps({"property": site.gsc_property, "pulled": "2026-12-14"}))
    (folder / "index.csv").write_text("url,verdict,coverage\nhttps://example.com/,PASS,Submitted and indexed\n")
    result = d.diagnose(site, root=tmp_path, offline=True)
    assert result["inspection_snapshot"]["indexed"] == 1
    assert result["cloudflare"]["state"] == "not_checked"
    assert result["traffic_snapshot"]["clicks"] is None
    assert any(x["code"] == "waf_unchecked" for x in result["findings"])


def test_cli_rejects_apply_and_unknown_site(tmp_path):
    cfg = SimpleNamespace(sites=[Site("example.com", "Example")])
    args = SimpleNamespace(apply=True, sample=8, gsc_sample=3, cf_hours=24, site=[], offline=True, out=tmp_path)
    with pytest.raises(SystemExit, match="read-only"):
        d.run(cfg, args)
    args.apply = False
    args.site = ["not.example"]
    with pytest.raises(SystemExit, match="Unknown"):
        d.run(cfg, args)
    assert not list(tmp_path.iterdir())


def test_cloudflare_unavailable_without_token():
    assert d.cloudflare_check(Site("example.com", "Example"), "")["state"] == "unavailable"


def test_sample_includes_multiple_cohorts():
    home = "https://example.com/"
    urls = {home, home + "a", home + "b", home + "c"}
    rows = [{"url": home + "a", "coverage": "unknown"}, {"url": home + "b", "coverage": "crawled"}]
    assert set(d.choose_sample(urls, rows, home, 4)) == urls


def test_page_head_and_noindex(monkeypatch):
    html = b'<html><head><link rel="canonical" href="/other/"><meta name="googlebot" content="noindex"></head><body></body></html>'
    monkeypatch.setattr(d, "get_public", lambda s, u, domain: ({"state": "ok", "status": 200, "final_url": u,
        "content_type": "text/html", "x_robots_tag": "otherbot: noindex"}, html))
    p = d.page_probe(None, "https://example.com/a/", Site("example.com", "Example"), "https://example.com/", "")
    assert p["meta_noindex"] and not p["header_noindex"]
    assert p["canonicals"] == ["https://example.com/other/"]
    assert p["canonical_matches_final"] is False
