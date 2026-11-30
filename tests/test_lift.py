"""Attribution and lift: per-URL weekly series, index history, lift after each edit, cohorts,
regression alerts, Associates ingestion and EPC weighting. Offline: every API is mocked."""
import csv
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from ace import bing, ga4, gsc, weekly
from ace.config import Site

SITE = Site(domain="example.com", name="Example", gsc_property="sc-domain:example.com")


class _Resp:
    def __init__(self, body, status=200):
        self.body, self.status_code, self.ok, self.text = body, status, status < 400, json.dumps(body)

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError(self.status_code)

    def json(self):
        return self.body


def _csv(path: Path) -> list[dict]:
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


# ---------- weekly helpers ----------

def test_weekly_complete_iso_weeks_end_on_a_sunday():
    assert weekly.complete_iso_weeks(date(2026, 11, 27), 2) == (date(2026, 11, 9), date(2026, 11, 22))  # Friday -> last Sunday
    assert weekly.complete_iso_weeks(date(2026, 11, 29), 1) == (date(2026, 11, 23), date(2026, 11, 29))  # a Sunday is itself
    assert weekly.iso_week_start(date(2026, 11, 26)) == date(2026, 11, 23)


def test_weekly_merge_replaces_covered_weeks_and_keeps_older_ones(tmp_path):
    path = tmp_path / "page_weekly.csv"
    fields = ["page", "week_start", "clicks"]
    weekly.merge(path, fields, [{"page": "a", "week_start": "2026-11-02", "clicks": 1},
                                {"page": "a", "week_start": "2026-11-09", "clicks": 2}], date(2026, 11, 2), date(2026, 11, 15))
    weekly.merge(path, fields, [{"page": "a", "week_start": "2026-11-09", "clicks": 5},
                                {"page": "b", "week_start": "2026-11-16", "clicks": 1}], date(2026, 11, 9), date(2026, 11, 22))
    rows = [(r["page"], r["week_start"], r["clicks"]) for r in _csv(path)]
    assert rows == [("a", "2026-11-02", "1"), ("a", "2026-11-09", "5"), ("b", "2026-11-16", "1")]
    weekly.merge(path, fields, [], date(2026, 11, 9), date(2026, 11, 15), max_weeks=2)  # prunes beyond two weeks
    assert [r["week_start"] for r in _csv(path)] == ["2026-11-16"]


def test_weekly_coverage_extends_only_across_touching_ranges(tmp_path):
    meta = tmp_path / "meta.json"
    meta.write_text(json.dumps({"page_weekly": {"start": "2026-08-03", "end": "2026-11-15"}}))
    assert weekly.coverage(meta, date(2026, 8, 10), date(2026, 11, 22)) == {"start": "2026-08-03", "end": "2026-11-22"}
    meta.write_text(json.dumps({"page_weekly": {"start": "2026-01-05", "end": "2026-02-01"}}))  # a gap: not claimed
    assert weekly.coverage(meta, date(2026, 8, 10), date(2026, 11, 22)) == {"start": "2026-08-10", "end": "2026-11-22"}


# ---------- Search Console page x week ----------

def test_gsc_pull_saves_page_weekly_series(tmp_path):
    class Session:
        bodies = []

        def get(self, url, timeout):
            return _Resp({"siteEntry": [{"siteUrl": "sc-domain:example.com", "permissionLevel": "siteFullUser"}]})

        def post(self, url, json, timeout):
            self.bodies.append(json)
            dims = json["dimensions"]
            if dims == ["page", "date"]:
                return _Resp({"rows": [
                    {"keys": ["https://example.com/a/", "2026-11-16"], "clicks": 2, "impressions": 100, "position": 4},
                    {"keys": ["https://example.com/a/", "2026-11-22"], "clicks": 1, "impressions": 300, "position": 8},
                    {"keys": ["https://example.com/a/", "2026-11-23"], "clicks": 9, "impressions": 9, "position": 1},  # after the range
                    {"keys": ["https://example.com/a/#jump", "2026-11-16"], "clicks": 5, "impressions": 5, "position": 1},
                    {"keys": ["https://example.com/b/", "2026-08-03"], "clicks": 0, "impressions": 7, "position": 20},
                ]})
            return _Resp({"rows": []})

    session = Session()
    gsc.pull([SITE], root=tmp_path, session=session, today=date(2026, 11, 28), log=lambda *_: None)
    body = next(b for b in session.bodies if b["dimensions"] == ["page", "date"])
    # end is today - 3 (Nov 25, a Wednesday): the last complete ISO week ends Sunday Nov 22
    assert (body["startDate"], body["endDate"]) == ("2026-08-03", "2026-11-22")
    rows = _csv(tmp_path / "example.com" / "page_weekly.csv")
    assert [(r["page"], r["week_start"], r["clicks"], r["impressions"], r["position"]) for r in rows] == [
        ("https://example.com/b/", "2026-08-03", "0", "7", "20"),
        ("https://example.com/a/", "2026-11-16", "3", "400", "7"),  # impression-weighted position
    ]
    meta = json.loads((tmp_path / "example.com" / "meta.json").read_text())
    assert meta["page_weekly"] == {"start": "2026-08-03", "end": "2026-11-22"}


def test_gsc_weekly_failure_does_not_cost_the_pull(tmp_path):
    class Session:
        def get(self, url, timeout):
            return _Resp({"siteEntry": [{"siteUrl": "sc-domain:example.com", "permissionLevel": "siteFullUser"}]})

        def post(self, url, json, timeout):
            if json["dimensions"] == ["page", "date"]:
                return _Resp({"error": "quota"}, status=429)
            keys = ["https://example.com/a/", "q"][:len(json["dimensions"])] if json["dimensions"] != ["date"] else ["2026-11-20"]
            return _Resp({"rows": [{"keys": keys, "clicks": 1, "impressions": 2, "position": 3}]})

    logs = []
    used = gsc.pull([SITE], root=tmp_path, session=Session(), today=date(2026, 11, 28), log=logs.append)
    assert used == {"example.com": "sc-domain:example.com"} and (tmp_path / "example.com" / "pages.csv").exists()
    assert any("weekly page series failed" in l for l in logs)
    assert not (tmp_path / "example.com" / "page_weekly.csv").exists()


# ---------- Bing per-page weekly rows ----------

def _ms(d):
    return f"/Date({int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp() * 1000)})/"


def test_bing_pull_keeps_per_page_weekly_rows(tmp_path):
    weeks = [date(2026, 10, 16) + timedelta(days=7 * i) for i in range(6)]  # bucket dates (Fridays)

    def page(d, url, clicks, impr, pos):
        return {"Date": _ms(d), "Query": url, "Clicks": clicks, "Impressions": impr, "AvgImpressionPosition": pos}

    answers = {
        "GetUserSites": [{"Url": "https://example.com/", "IsVerified": True}],
        "GetRankAndTrafficStats": [], "GetQueryStats": [], "GetCrawlStats": [], "GetCrawlIssues": [],
        "GetPageStats": [page(w, "https://example.com/a/", i, 10 * (i + 1), 3) for i, w in enumerate(weeks)]
                        + [page(weeks[0], "https://example.com/b/", 1, 5, 9)],
        "GetPageQueryStats": [],
    }

    class Session:
        def get(self, url, params, timeout):
            return _Resp({"d": answers[url.rsplit("/", 1)[-1]]})

    client = bing.Client(key="k", session=Session(), pause=0, sleep=lambda s: None)
    meta = bing.pull([Site(domain="example.com", name="Example")], root=tmp_path, client=client, today=date(2026, 11, 27),
                     log=lambda *_: None)["example.com"]
    rows = _csv(tmp_path / "example.com" / "page_weekly.csv")
    assert len(rows) == 7  # all six weeks of /a/, not only the four the 28-day pages.csv sums
    first = [r for r in rows if r["week_start"] == "2026-10-09"]
    assert {(r["page"], r["clicks"], r["impressions"]) for r in first} == {("https://example.com/a/", "0", "10"), ("https://example.com/b/", "1", "5")}
    assert meta["page_weekly"] == {"start": "2026-10-09", "end": "2026-11-19"}  # Friday 10-09 .. Thursday 11-19


# ---------- GA4 page x week ----------

def test_ga4_pull_saves_amazon_clicks_and_sessions_per_page_week(tmp_path):
    seen = []

    class Session:
        def get(self, url, params=None, timeout=None):
            return _Resp({"accountSummaries": []})

        def post(self, url, json, timeout):
            dims = [d["name"] for d in json.get("dimensions", [])]
            seen.append((dims, json))
            if not dims:
                rows = [["40", "20"]]
            elif dims == ["pagePath", "date"]:
                rows = [["/a/", "20261117", "3"], ["/a/", "20261123", "4"], ["/b", "20261118", "1"], ["/a/", "20261201", "9"]]
            elif dims == ["landingPage", "date"]:
                rows = [["/a/", "20261116", "10"], ["/a?utm=x", "20261122", "5"]]
            else:
                rows = []
            n = len(dims)
            return _Resp({"rows": [{"dimensionValues": [{"value": v} for v in r[:n]], "metricValues": [{"value": v} for v in r[n:]]} for r in rows],
                          "rowCount": len(rows)})

    site = Site(domain="example.com", name="Example", ga4_properties=["333"])
    meta = ga4.pull([site], root=tmp_path, session=Session(), today=date(2026, 12, 2), log=lambda *_: None,
                    get=lambda url, **kw: type("P", (), {"text": ""})())["example.com"]
    # end is today - 2 (Nov 30, a Monday): the last complete ISO week ends Sunday Nov 29
    assert meta["page_weekly"] == {"start": "2026-08-10", "end": "2026-11-29"}
    click_report = next(j for d, j in seen if d == ["pagePath", "date"])
    assert "linkDomain" in json.dumps(click_report["dimensionFilter"]) and click_report["dateRanges"][0]["endDate"] == "2026-11-29"
    rows = [(r["page"], r["week_start"], r["amazon_clicks"], r["sessions"]) for r in _csv(tmp_path / "example.com" / "page_weekly.csv")]
    assert rows == [("/a/", "2026-11-16", "3", "15"), ("/b/", "2026-11-16", "1", "0"), ("/a/", "2026-11-23", "4", "0")]


# ---------- index history ----------

def test_index_history_appends_verdict_changes_only(tmp_path):
    verdicts = {"a": "PASS", "b": "NEUTRAL"}

    class Session:
        def get(self, url, timeout):
            return _Resp({"siteEntry": [{"siteUrl": "sc-domain:example.com", "permissionLevel": "siteFullUser"}]})

        def post(self, url, json, timeout):
            v = verdicts[json["inspectionUrl"].rstrip("/").rsplit("/", 1)[-1]]
            return _Resp({"inspectionResult": {"indexStatusResult": {"verdict": v, "coverageState": f"state {v}"}}})

    urls = ["https://example.com/a/", "https://example.com/b/"]
    run = lambda day: gsc.inspect([(SITE, urls)], root=tmp_path, session_factory=Session, today=day, refresh_days=1, log=lambda *_: None)
    run(date(2026, 11, 20))
    run(date(2026, 11, 25))  # nothing changed: nothing appended
    verdicts["a"] = "NEUTRAL"
    run(date(2026, 12, 1))
    rows = [(r["url"].rsplit("/", 2)[-2], r["date"], r["verdict"]) for r in _csv(tmp_path / "example.com" / "index_history.csv")]
    assert rows == [("a", "2026-11-20", "PASS"), ("b", "2026-11-20", "NEUTRAL"), ("a", "2026-12-01", "NEUTRAL")]
    history = gsc.load_index_history("example.com", tmp_path)
    assert [h["verdict"] for h in history["example.com/a"]] == ["PASS", "NEUTRAL"]


def test_index_history_starts_from_known_verdicts_and_skips_errors(tmp_path):
    path = tmp_path / "index_history.csv"
    known = [{"url": "https://example.com/a/", "inspected": "2026-11-10", "verdict": "PASS", "coverage": "Submitted and indexed"},
             {"url": "https://example.com/c/", "inspected": "2026-11-10", "verdict": "ERROR", "coverage": "HTTP 500"}]
    assert gsc.record_index_history(path, known) == 1
    assert gsc.record_index_history(path, known) == 0  # idempotent
    older = [{"url": "https://example.com/a/", "inspected": "2026-11-01", "verdict": "NEUTRAL"}]
    assert gsc.record_index_history(path, older) == 0  # never rewrites the past


def test_inspection_targets_put_recently_edited_pages_first(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from ace import cli, crawl
    from ace.config import Config
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(crawl, "discover", lambda site: {"https://example.com/x/": None, "https://example.com/y/": None})
    cfg = Config("papalex", "www.amazon.com", [SITE])
    edits = [{"date": "2026-11-26", "site": "example.com", "url": "https://example.com/y/", "change": "box_added"},
             {"date": "2026-11-28", "site": "example.com", "url": "https://example.com/z/", "change": "rel_added"},
             {"date": "2026-09-01", "site": "example.com", "url": "https://example.com/old/", "change": "box_added"},
             {"date": "2026-11-28", "site": "other.com", "url": "https://other.com/q/", "change": "box_added"}]
    args = SimpleNamespace(out=tmp_path / "reports" / "2026-11-30", site=None)
    [(site, urls)] = cli._inspection_targets(cfg, args, edits=edits, today=date(2026, 11, 30))
    assert urls == ["https://example.com/z/", "https://example.com/y/", "https://example.com/x/"]
