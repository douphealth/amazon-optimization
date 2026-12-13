"""A page the crawl did not reach is "not crawled", never "dropped" (P1: never classify skipped URLs as
deleted). Two ways a page goes unreached: the sitemap lists more URLs than the site's max_urls, or a
child sitemap fails to load."""
import json

from ace import alerts, crawl, report
from ace.config import Site


def _page(site, links=3):
    return {"site": site, "status": "200", "amazon_links": str(links), "issues": ""}


def _history(urls, site="ex.com"):
    return [("2026-12-07", {u: _page(site) for u in urls})]


def test_a_url_past_the_crawl_limit_is_not_dropped():
    cur = {"https://ex.com/a/": _page("ex.com")}
    hist = _history(["https://ex.com/a/", "https://ex.com/b/", "https://ex.com/c/"])
    cov = {"ex.com": {"sitemap_urls": 3, "crawled": 2, "skipped": ["https://ex.com/c/"], "failed_sitemaps": []}}
    [a] = alerts.dropped_alerts(hist, cur, "2026-12-14", {}, cov)
    assert a.urls == ["https://ex.com/b/"]  # b is really gone; c was only not crawled
    [c] = alerts.coverage_alerts(cov, "2026-12-14")
    assert c.key == "crawl-coverage:ex.com" and c.urls == ["https://ex.com/c/"] and "not counted as dropped" in c.body


def test_a_site_whose_child_sitemap_failed_is_not_judged_and_its_alert_is_kept():
    cur = {"https://ex.com/a/": _page("ex.com")}
    hist = _history(["https://ex.com/a/", "https://ex.com/b/"])
    cov = {"ex.com": {"sitemap_urls": 1, "crawled": 1, "skipped": [], "failed_sitemaps": ["https://ex.com/post-sitemap2.xml"]}}
    unjudged = set()
    assert alerts.dropped_alerts(hist, cur, "2026-12-14", {}, cov, unjudged) == []
    assert unjudged == {"ex.com"}
    [c] = alerts.coverage_alerts(cov, "2026-12-14")
    assert "post-sitemap2.xml" in c.body


def test_without_coverage_the_old_behaviour_stands():
    cur = {"https://ex.com/a/": _page("ex.com")}
    [a] = alerts.dropped_alerts(_history(["https://ex.com/a/", "https://ex.com/b/"]), cur, "2026-12-14", {})
    assert a.urls == ["https://ex.com/b/"] and alerts.coverage_alerts(None, "x") == []


def test_crawl_records_what_it_skipped(monkeypatch):
    site = Site(domain="ex.com", name="Ex", max_urls=2)
    sm = {f"https://ex.com/{c}/": ["https://ex.com/sitemap.xml"] for c in "abc"}

    def discover(s, lastmods, failed=None):
        failed.append("https://ex.com/broken-sitemap.xml")
        return dict(sm)
    monkeypatch.setattr(crawl, "discover", discover)
    monkeypatch.setattr(crawl, "fetch_adaptive", lambda urls, site, budget, log: {u: crawl.Page(url=u) for u in urls})
    pages, _ = crawl.crawl(site, log=lambda *a: None)
    assert len(pages) == 2
    assert crawl.COVERAGE["ex.com"] == {"sitemap_urls": 3, "crawled": 2, "skipped": ["https://ex.com/c/"],
                                        "failed_sitemaps": ["https://ex.com/broken-sitemap.xml"]}


def test_coverage_round_trips_through_the_report(tmp_path):
    cov = {"ex.com": {"sitemap_urls": 3, "crawled": 2, "skipped": ["https://ex.com/c/"], "failed_sitemaps": []}}
    report.save_coverage(tmp_path, cov)
    assert report.load_coverage(tmp_path) == cov
    (tmp_path / report.COVERAGE_FILE).write_text("{not json")
    assert report.load_coverage(tmp_path) is None
    assert report.load_coverage(tmp_path / "missing") is None
    assert json.loads(json.dumps(cov))  # plain JSON, committed with the report
