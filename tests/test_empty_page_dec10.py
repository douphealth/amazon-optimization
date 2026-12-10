"""A 200 with no article and no links is a bad read: retried once, never cached, never a lost link.
(2026-12-09: one GearUpToFit review came back empty, the incremental crawl reused that copy on
2026-12-10, and lift reported its 8 Amazon links as gone - a false critical regression.)"""
from datetime import date

from ace import crawl, crawlcache, lift
from ace.config import Site

from test_lift import write_report

SITE = Site(domain="example.com", name="Example")
ARTICLE = ("<html><body><article><p>" + "word " * 60 + "</p>"
           '<a href="https://www.amazon.com/dp/B0TEST0001?tag=papalex-20">Buy</a></article></body></html>')
BLANK = "<html><body></body></html>"


class R:
    def __init__(self, text):
        self.text, self.status_code, self.ok, self.url = text, 200, True, "https://example.com/a/"
        self.headers = {"content-type": "text/html; charset=utf-8"}


def _serve(monkeypatch, *bodies):
    seen = list(bodies)
    gets = []
    monkeypatch.setattr(crawl, "fetch", lambda url, ua, budget=None, **_: gets.append(url) or R(seen.pop(0) if len(seen) > 1 else seen[0]))
    return gets


def test_an_empty_read_is_retried_once_and_the_good_copy_wins(monkeypatch):
    gets = _serve(monkeypatch, BLANK, ARTICLE)
    page = crawl.audit_url("https://example.com/a/", SITE, crawl.Budget(5))
    assert len(gets) == 2 and page.words >= 60 and page.links and not page.error and page.status == 200


def test_a_page_that_stays_empty_is_unread_and_never_cached(monkeypatch):
    gets = _serve(monkeypatch, BLANK)
    page = crawl.audit_url("https://example.com/a/", SITE, crawl.Budget(5))
    assert len(gets) == 2 and page.error == crawl.EMPTY_PAGE and page.status == 200
    cache = {"version": 1, "runs": 1, "pages": {}}
    good = crawl.parse("https://example.com/a/", ARTICLE)
    good.status = 200
    crawlcache.update(cache, {"https://example.com/a/": good}, {"https://example.com/a/": "2026-12-01"}, date(2026, 12, 8))
    crawlcache.update(cache, {"https://example.com/a/": page}, {"https://example.com/a/": "2026-12-01"}, date(2026, 12, 9))
    entry = cache["pages"]["https://example.com/a/"]
    assert entry["fetched"] == "2026-12-08" and entry["page"]["words"] >= 60  # the good copy is kept ...
    plan = crawlcache.plan(cache, ["https://example.com/a/"], {"https://example.com/a/": "2026-12-01"}, run=1, today=date(2026, 12, 10))
    assert plan.fetch == ["https://example.com/a/"]  # ... and fetched again next run, never reused unconfirmed
    # no retry budget left: one fetch, still marked unread
    gets.clear()
    assert crawl.audit_url("https://example.com/a/", SITE, crawl.Budget(0)).error == crawl.EMPTY_PAGE and len(gets) == 1


def test_a_report_row_with_no_words_is_not_a_lost_link(tmp_path):
    def row(day, links, words):
        write_report(tmp_path, day, [{"site": "example.com", "url": "https://example.com/a/", "status": 200,
                                      "amazon_links": links, "words": words, "issues": ""}])
    row("2026-11-28", 8, 251)
    row("2026-12-09", 0, 0)
    assert lift.hard_rules("https://example.com/a/", "2026-11-28", lift.load_reports(tmp_path), {}) == []
    row("2026-12-10", 0, 240)  # the article is there and its links are not: that is a real loss
    assert lift.hard_rules("https://example.com/a/", "2026-11-28", lift.load_reports(tmp_path), {}) == ["amazon_links_gone"]


def test_the_fixer_plans_nothing_from_an_unread_page():
    from ace import fixer
    from ace.config import Config
    from ace.page import Page
    from ace.score import Row
    site = Site(domain="example.com", name="Example")
    cfg = Config("papalex", "www.amazon.com", [site], auto_fix=["rel"])
    page = lambda **kw: Page(url="https://example.com/a/", status=200, **kw)
    rows = [Row(site=site, page=page(error=crawl.EMPTY_PAGE), gsc=None, issues=["missing_rel_sponsored"])]
    assert fixer.plan(cfg, rows, programs=[]) == []
    rows = [Row(site=site, page=page(), gsc=None, issues=["missing_rel_sponsored"])]
    assert [a.fixes for a in fixer.plan(cfg, rows, programs=[])] == [["rel"]]
