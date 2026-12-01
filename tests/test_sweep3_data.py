"""Regression tests for sweep 3 data-path fixes: Bing meta.json, plan-new's CSV fallback, summary link counts."""
import csv
import json
from datetime import date, datetime, timedelta, timezone

import pytest

from ace import bing, planner, report, score
from ace.config import Config, Site
from ace.page import Link, Page

SITE = Site(domain="example.com", name="Example")
CFG = Config(account_tag_prefix="ex", marketplace="www.amazon.com", sites=[SITE], default_tag="ex-20")


# ---------------------------------------------------------------- bing.pull_site writes meta.json with its data files

def _ms(d):
    return f"/Date({int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp() * 1000)})/"


class _CrawlFails:
    """Answers the traffic calls; GetCrawlStats fails as Client.get does once its retries are spent."""

    def __init__(self):
        weeks = [date(2026, 10, 16) + timedelta(days=7 * i) for i in range(6)]
        row = lambda d, q: {"Date": _ms(d), "Query": q, "Clicks": 2, "Impressions": 50, "AvgImpressionPosition": 4}
        self.answers = {
            "GetRankAndTrafficStats": [{"Date": _ms(date(2026, 10, 9) + timedelta(days=i)), "Clicks": 1, "Impressions": 9} for i in range(48)],
            "GetPageStats": [row(w, "https://example.com/a/") for w in weeks],
            "GetQueryStats": [row(w, "widget") for w in weeks],
            "GetPageQueryStats": [],
        }

    def get(self, method, patient=True, **params):
        if method in self.answers:
            return self.answers[method]
        raise RuntimeError(f"Bing {method}: HTTP 503")


def test_bing_meta_is_current_when_a_crawl_call_fails(tmp_path):
    folder = tmp_path / SITE.domain
    folder.mkdir()
    stale = {"start": "2026-09-01", "end": "2026-09-28", "pulled": "2026-09-30"}
    (folder / "meta.json").write_text(json.dumps(stale))
    with pytest.raises(RuntimeError):
        bing.pull_site(_CrawlFails(), SITE, "https://example.com/", tmp_path, today=date(2026, 11, 27), log=lambda m: None)
    meta = json.loads((folder / "meta.json").read_text())
    # pages.csv now holds the four newest weeks (buckets 10-30 .. 11-20); meta.json says so too.
    assert (meta["start"], meta["end"], meta["pulled"]) == ("2026-10-23", "2026-11-19", "2026-11-27")
    assert meta["page_weekly"]["end"] == "2026-11-19"
    assert (folder / "pages.csv").exists() and not (folder / "crawl.csv").exists()


# ---------------------------------------------------------------- planner: the pages.csv fallback

def _csv_report(folder):
    folder.mkdir(parents=True)
    with (folder / "pages.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["site", "url", "status", "issues"])
        w.writerow(["example.com", "https://example.com/review/garmin-enduro-3/", "200", ""])
        w.writerow(["example.com", "https://example.com/new-page/", "200", ""])
        w.writerow(["example.com", "https://example.com/moved/", "200", "redirects canonical_elsewhere"])
    with (folder / "links.csv").open("w", newline="") as f:
        csv.writer(f).writerow(["site", "page", "href", "kind", "tag", "asin", "rel_ok", "in_site_chrome", "name"])


def test_plan_new_from_csvs_keeps_audited_entries_and_skips_redirects(tmp_path):
    folder = tmp_path / "2026-12-01"
    _csv_report(folder)
    pages = planner.load_pages(folder)
    assert [p.url for p in pages["example.com"]] == ["https://example.com/review/garmin-enduro-3/", "https://example.com/new-page/"]
    audited = {"url": "https://example.com/review/garmin-enduro-3/", "box": True, "topic": "garmin enduro 3",
               "why": "auto: from title, headings", "picks": [], "critic": {"passed": False, "reasons": ["verify: no Amazon search result passes"]}}
    previous = {"example.com/review/garmin-enduro-3": audited,
                "example.com/moved": {"url": "https://example.com/moved/", "box": True, "picks": []}}
    lex = tmp_path / "lexicon.yaml"
    lex.write_text("")
    out = planner.plan_new(CFG, pages, {}, previous, lexicon_path=lex, query_roots=())
    assert out["example.com/review/garmin-enduro-3"] is audited  # not replanned from a title-less CSV row
    assert "example.com/new-page" in out  # pages new to plan-auto.json are still planned
    assert "example.com/moved" not in out  # a redirecting URL is not planned
    # A full audit replans as before.
    fresh = planner.plan_new(CFG, {"example.com": [Page(url="https://example.com/review/garmin-enduro-3/", status=200,
                                                         title="Garmin Enduro 3 review")]},
                             {}, previous, lexicon_path=lex, query_roots=())
    assert fresh["example.com/review/garmin-enduro-3"] is not audited


# ---------------------------------------------------------------- report: summary counts article links only

def test_summary_amazon_links_count_matches_pages_csv(tmp_path):
    page = Page(url="https://example.com/best-misters/", status=200, words=900, links=[
        Link(href="https://www.amazon.com/dp/B000000001?tag=ex-20", kind="product", tag="ex-20", asin="B000000001", rel_ok=True),
        Link(href="https://www.amazon.com/s?k=nav&tag=ex-20", kind="search", tag="ex-20", in_chrome=True),
        Link(href="https://www.amazon.com/gp/help/customer/display.html", kind="other"),
    ])
    rows = score.build_rows(CFG, {"example.com": [page]}, {}, {})
    report.write_summary(tmp_path, CFG, rows, {}, {}, {})
    row = next(l for l in (tmp_path / "summary.md").read_text().splitlines() if l.startswith("| Example |"))
    cells = [c.strip() for c in row.strip("|").split("|")]
    assert cells[3:5] == ["1", "1"]  # pages with Amazon links, Amazon links: the article's one product link
