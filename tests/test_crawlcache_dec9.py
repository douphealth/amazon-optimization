"""Incremental crawl (ace/crawl.py + ace/crawlcache.py): which pages are fetched and why, template
drift forces a full fetch, noise does not, failed fetches are never cached, bounded retries and
adaptive concurrency. Offline: the network is a stub."""
from datetime import date

import pytest

from ace import crawl, crawlcache
from ace.config import Site
from ace.page import Link, Page

TODAY = date(2026, 12, 9)


def _page(url, words=100, tag="papalex-20", status=200):
    return Page(url=url, status=status, title="T", words=words,
                links=[Link(href=f"https://www.amazon.com/dp/B000000001?tag={tag}", kind="product", tag=tag, asin="B000000001", rel_ok=True)])


def _cache(urls, lastmod="2026-12-01", fetched="2026-12-08"):
    cache = crawlcache.load("none", root=__import__("pathlib").Path("/nonexistent"))
    crawlcache.update(cache, {u: _page(u) for u in urls}, {u: lastmod for u in urls}, today=date.fromisoformat(fetched))
    return cache


def test_plan_fetches_only_what_may_have_changed():
    urls = [f"https://a.com/p{i}/" for i in range(40)]
    cache = _cache(urls[:38])
    lastmods = {u: "2026-12-01" for u in urls}
    lastmods[urls[0]] = "2026-12-09"   # edited
    lastmods.pop(urls[1])              # no lastmod: never trusted
    plan = crawlcache.plan(cache, urls, lastmods, run=0, today=TODAY)
    assert plan.why["new"] == 2 and plan.why["lastmod"] == 2
    rotation = [u for u in urls[2:38] if crawlcache._slot(u) == 0]
    assert plan.why["rotation"] == len(rotation) and set(rotation) <= set(plan.fetch)
    # over ROTATION runs every cached, unchanged page is fetched at least once
    seen = set()
    for run in range(crawlcache.ROTATION):
        seen |= set(crawlcache.plan(cache, urls, lastmods, run=run, today=TODAY).fetch)
    assert seen == set(urls)
    old = crawlcache.plan(_cache(urls, fetched="2026-11-01"), urls, {u: "2026-12-01" for u in urls}, run=1, today=TODAY)
    assert len(old.fetch) == len(urls) and old.why["old"] == len(urls)
    assert crawlcache.plan(cache, urls, lastmods, full=True, today=TODAY).why["full"] == len(urls)


def test_template_drift_needs_a_real_share_of_pages_and_ignores_word_noise():
    urls = [f"https://a.com/p{i}/" for i in range(8)]
    cache, lastmods = _cache(urls), {u: "2026-12-01" for u in urls}
    noisy = {u: _page(u, words=137) for u in urls}           # a related-posts block moved the word count
    assert crawlcache.drifted(cache, noisy, lastmods) == []
    one = {u: _page(u) for u in urls} | {urls[0]: _page(urls[0], tag="other-20")}
    assert crawlcache.drifted(cache, one, lastmods) == []    # one page is not a template change
    widget = {u: _page(u, tag="other-20") for u in urls[:4]} | {u: _page(u) for u in urls[4:]}
    assert len(crawlcache.drifted(cache, widget, lastmods)) == 4
    edited = {u: _page(u, tag="other-20") for u in urls}
    assert crawlcache.drifted(cache, edited, {u: "2026-12-09" for u in urls}) == []  # lastmod moved: an edit, not drift


def test_failed_fetch_is_never_cached_and_is_fetched_again():
    url = "https://a.com/p/"
    cache = _cache([url])
    crawlcache.update(cache, {url: Page(url=url, error="fetch failed")}, {url: "2026-12-01"}, today=TODAY)
    assert cache["pages"][url]["page"]["status"] == 200 and cache["pages"][url]["lastmod"] == ""
    assert crawlcache.plan(cache, [url], {url: "2026-12-01"}, run=1, today=TODAY).fetch == [url]


def test_cache_round_trips_and_forgets_dropped_urls(tmp_path):
    urls = ["https://a.com/1/", "https://a.com/2/"]
    cache = _cache(urls)
    crawlcache.forget(cache, urls[:1])
    crawlcache.save("a.com", cache, tmp_path)
    back = crawlcache.load("a.com", tmp_path)
    assert list(back["pages"]) == urls[:1] and back["runs"] == 1
    assert crawlcache.page(back, urls[0]) == _page(urls[0])
    assert (tmp_path / "a.com.json").read_text().count("\n") == 3   # header, one URL per line, close: small git/cache deltas


def test_incremental_crawl_reuses_unchanged_pages_and_refetches_on_drift(monkeypatch):
    site = Site(domain="a.com", name="a", concurrency=2)
    urls = [f"https://a.com/p{i}/" for i in range(12)]
    lastmods = {u: "2026-12-01" for u in urls}
    monkeypatch.setattr(crawl, "discover", lambda s, lm=None: (lm.update(lastmods) if lm is not None else None) or {u: ["sm"] for u in urls})
    calls = []
    live = {"tag": "papalex-20"}
    monkeypatch.setattr(crawl, "audit_url", lambda u, s, b=None: calls.append(u) or _page(u, tag=live["tag"]))
    cache = crawlcache.load("a.com", root=__import__("pathlib").Path("/nonexistent"))
    pages, _ = crawl.crawl(site, cache=cache, run=0, log=lambda m: None)
    assert len(calls) == 12 and len(pages) == 12
    calls.clear()
    pages, _ = crawl.crawl(site, cache=cache, run=1, log=lambda m: None)
    assert 0 < len(calls) < 12 and [p.url for p in pages] == urls and len(crawl.FETCHED["a.com"]) == len(calls)
    calls.clear()
    live["tag"] = "widget-20"                                   # a snippet rewrites every page's links
    pages, _ = crawl.crawl(site, cache=cache, run=2, log=lambda m: None)
    assert len(calls) == 12 and all(p.links[0].href.endswith("widget-20") for p in pages)


def test_retries_are_bounded_per_site(monkeypatch):
    class R:
        status_code, headers, url, ok, text = 503, {}, "", False, ""
    gets = []
    monkeypatch.setattr(crawl, "_session", lambda ua: type("S", (), {"get": lambda self, u, timeout: gets.append(u) or R()})())
    monkeypatch.setattr(crawl.time, "sleep", lambda s: None)
    budget = crawl.Budget(n=3)
    for i in range(5):
        crawl.fetch(f"https://a.com/{i}", "ua", budget=budget)
    assert len(gets) == 3 + 5 and budget.left == 0 and budget.throttled == len(gets)


def test_concurrency_halves_under_pushback_and_recovers(monkeypatch):
    site = Site(domain="a.com", name="a", concurrency=8)
    used, throttle = [], {"on": True}

    class Pool:
        def __init__(self, max_workers): used.append(max_workers)
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def map(self, fn, items): return [fn(i) for i in items]
    monkeypatch.setattr(crawl, "ThreadPoolExecutor", Pool)
    monkeypatch.setattr(crawl.time, "sleep", lambda s: None)
    budget = crawl.Budget()

    def audit(u, s, b):
        if throttle["on"]:
            b.saw_throttle()
        return _page(u)
    monkeypatch.setattr(crawl, "audit_url", audit)
    crawl.fetch_adaptive([f"u{i}" for i in range(crawl.BATCH * 3)], site, budget, log=lambda m: None)
    assert used == [8, 4, 2]
    throttle["on"] = False
    used.clear()
    crawl.fetch_adaptive([f"u{i}" for i in range(crawl.BATCH * 2)], site, budget, log=lambda m: None)
    assert used == [8, 8]
