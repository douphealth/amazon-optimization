"""dropped:<site> (Dec 12 audit): an earning page that leaves the crawl (noindex by X-Robots-Tag or a
meta tag drops it from the sitemap) is reported, not silently forgotten. Live on 2026-12-11, 22 of
23 sampled dropped pages answered 200 with noindex and one a 301."""
from ace import alerts

A, B = "https://s.com/a/", "https://s.com/b/"


def page(url, links=2, status="200"):
    return {"url": url, "site": "s.com", "status": status, "amazon_links": str(links), "issues": ""}


def test_an_earning_page_missing_from_the_latest_crawl_is_reported():
    history = [("2026-12-07", {A: page(A), B: page(B)})]
    [a] = alerts.dropped_alerts(history, {B: page(B)}, "2026-12-10", {})
    assert a.key == "dropped:s.com" and a.urls == [A] and a.severity == "warning"
    assert "X-Robots-Tag" in a.body and "noindex_ok" in a.body


def test_a_site_the_crawl_missed_entirely_is_not_judged():
    assert alerts.dropped_alerts([("2026-12-07", {A: page(A)})], {}, "2026-12-10", {}) == []


def test_pages_listed_in_noindex_ok_or_without_links_are_not_reported():
    history = [("2026-12-07", {A: page(A), B: page(B, links=0)})]
    cur = {"https://s.com/c/": page("https://s.com/c/")}
    assert alerts.dropped_alerts(history, cur, "2026-12-10", {"s.com": r"^/a/"}) == []


def test_a_page_crawled_again_closes_it():
    history = [("2026-12-07", {A: page(A)}), ("2026-12-08", {B: page(B)})]
    assert alerts.dropped_alerts(history, {A: page(A), B: page(B)}, "2026-12-10", {}) == []
