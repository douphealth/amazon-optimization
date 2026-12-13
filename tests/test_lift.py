"""Attribution and lift: per-URL weekly series, index history, lift after each edit, cohorts,
regression alerts, Associates ingestion and EPC weighting. Offline: every API is mocked."""
import csv
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from ace import bing, ga4, gsc, lift, weekly
from ace.config import Config, Site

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


# ---------- lift: the exact test ----------

def test_lift_exact_test_matches_known_binomial_values():
    assert lift.binom_cdf(8, 28) == pytest.approx(0.017849, abs=1e-6)
    assert lift.binom_cdf(3, 10) == pytest.approx(176 / 1024)
    assert lift.binom_sf(7, 10) == pytest.approx(176 / 1024)
    assert lift.binom_cdf(10, 10) == 1.0 and lift.binom_sf(0, 10) == 1.0 and lift.binom_cdf(-1, 5) == 0.0
    fell, rose = lift.rate_test(20, 8)
    assert fell == pytest.approx(0.017849, abs=1e-6) and rose > 0.99
    assert lift.rate_test(0, 0) == (1.0, 1.0)
    fell, rose = lift.rate_test(100000, 99000)  # large counts stay fast and finite
    assert 0.005 < fell < 0.02 and rose > 0.98
    # unequal exposure: 20 events in 1 week vs 20 in 2 weeks is a fall in rate
    assert lift.rate_test(20, 20, exposure_before=1, exposure_after=2)[0] < 0.05


# ---------- lift: fixtures ----------

DOMAIN = "example.com"
EDIT = "2026-11-04"   # a Wednesday; its ISO week is Nov 2-8, Bing's week Oct 30 - Nov 5
ISO_BEFORE = ["2026-10-05", "2026-10-12", "2026-10-19", "2026-10-26"]
ISO_AFTER = ["2026-11-09", "2026-11-16", "2026-11-23", "2026-11-30"]


def write_series(root: Path, source: str, domain: str, rows: list[dict], start: str, end: str) -> None:
    folder = root / source / domain
    folder.mkdir(parents=True, exist_ok=True)
    fields = {"ga4": ["page", "week_start", "amazon_clicks", "sessions"]}.get(source, ["page", "week_start", "clicks", "impressions", "position"])
    with (folder / "page_weekly.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    (folder / "meta.json").write_text(json.dumps({"page_weekly": {"start": start, "end": end}}))


def weeks(page: str, values: dict[str, int], column: str, **extra) -> list[dict]:
    return [{"page": page, "week_start": w, column: n, **extra} for w, n in values.items()]


def cfg(*domains, **site_options) -> Config:
    return Config("papalex", "www.amazon.com", [Site(domain=d, name=d, **site_options) for d in (domains or (DOMAIN,))])


def edit(url_path: str, day: str = EDIT, change: str = "box_added", domain: str = DOMAIN) -> dict:
    return {"date": day, "site": domain, "url": f"https://{domain}{url_path}", "post_id": "1", "change": change}


@pytest.fixture
def data_root(tmp_path):
    root = tmp_path / "data"
    ga = {**{w: 10 for w in ISO_BEFORE}, "2026-11-02": 100, **{w: 2 for w in ISO_AFTER}}  # the edit's week is left out
    write_series(root, "ga4", DOMAIN, weeks("/a/", ga, "amazon_clicks", sessions=50)
                 + weeks("/b/", {w: 3 for w in ISO_BEFORE + ISO_AFTER}, "amazon_clicks"), "2026-09-07", "2026-12-27")
    gsc_rows = (weeks("https://example.com/b/", {**{w: 6 for w in ISO_BEFORE}, **{w: 7 for w in ISO_AFTER}}, "clicks", impressions=100)
                + weeks("https://example.com/c/", {**{w: 0 for w in ISO_BEFORE}, **{w: 0 for w in ISO_AFTER}}, "clicks", impressions=40)
                + weeks("https://example.com/d/", {ISO_BEFORE[-1]: 1}, "clicks", impressions=5))
    write_series(root, "gsc", DOMAIN, gsc_rows, "2026-09-07", "2026-12-27")
    bing_weeks = {"2026-10-23": 4, "2026-11-06": 9}  # Fridays: the week before the edit's Bing week, and the week after
    write_series(root, "bing", DOMAIN, weeks("https://www.example.com/b", bing_weeks, "clicks", impressions=10), "2026-09-04", "2026-12-24")
    return root


# ---------- lift: windows, samples and verdicts ----------

def test_lift_windows_are_whole_weeks_around_the_edit_week():
    iso = lift.Series("gsc", date(2026, 9, 7), date(2026, 12, 27), date(2026, 9, 7))
    for day in ("2026-11-02", "2026-11-04", "2026-11-08"):  # Monday, Wednesday, Sunday of the same ISO week
        assert iso.windows(date.fromisoformat(day), 7) == ((date(2026, 10, 26), date(2026, 11, 1)), (date(2026, 11, 9), date(2026, 11, 15)))
    assert iso.windows(date(2026, 11, 4), 28) == ((date(2026, 10, 5), date(2026, 11, 1)), (date(2026, 11, 9), date(2026, 12, 6)))
    bing_series = lift.Series("bing", date(2026, 9, 4), date(2026, 12, 24), date(2026, 9, 4))  # Friday-to-Thursday weeks
    assert bing_series.windows(date(2026, 11, 4), 7) == ((date(2026, 10, 23), date(2026, 10, 29)), (date(2026, 11, 6), date(2026, 11, 12)))


def test_lift_regression_on_amazon_clicks_with_exact_test(data_root):
    result = lift.build(cfg(), [edit("/a/")], today=date(2026, 12, 30), data_root=data_root, reports_root=data_root / "none")
    [e] = result["edits"]
    w7, w28 = e["windows"]["7"], e["windows"]["28"]
    assert (w7["metric"], w7["before"], w7["after"]) == ("amazon_clicks", 10, 2)  # the edit's own week (100) is left out
    assert w7["p"] == pytest.approx(79 / 4096, rel=1e-2) and w7["status"] == "regression"
    assert (w28["before"], w28["after"], w28["ratio"], w28["status"]) == (40, 8, 0.2, "regression")
    assert e["status"] == "regression" and set(e) >= {"url", "site", "date", "change", "status", "windows"}


def test_lift_falls_back_to_search_clicks_then_impressions(data_root):
    result = lift.build(cfg(), [edit("/b/"), edit("/c/"), edit("/d/")], today=date(2026, 12, 30), data_root=data_root,
                        reports_root=data_root / "none")
    b, c, d = result["edits"]
    # /b/ has 3 Amazon clicks a week (< 8 in 7 days) but Google + Bing clicks: 6 + 4 before, 7 + 9 after
    assert (b["windows"]["7"]["metric"], b["windows"]["7"]["before"], b["windows"]["7"]["after"]) == ("search_clicks", 10, 16)
    assert b["windows"]["7"]["status"] == "inconclusive" and b["windows"]["28"]["metric"] == "amazon_clicks"  # small counts: not "no change"  # 12 Amazon clicks in 28 days
    assert c["windows"]["7"]["metric"] == "impressions" and c["windows"]["7"]["status"] == "inconclusive"  # 0 clicks, 40 impressions: too few for equivalence
    assert d["status"] == "insufficient_data" and d["windows"]["7"]["status"] == "insufficient_data"


def test_lift_is_pending_until_the_after_window_is_covered(data_root):
    # GA4 data through Nov 18 (today - 2): the 7-day window (Nov 9-15) is complete, 14 and 28 days are not
    result = lift.build(cfg(), [edit("/a/")], today=date(2026, 11, 20), data_root=data_root, reports_root=data_root / "none")
    [e] = result["edits"]
    assert e["windows"]["7"]["status"] == "regression"
    assert e["windows"]["14"]["status"] == "pending" and e["windows"]["14"]["before"] == 20 and e["windows"]["14"]["after"] is None
    assert e["status"] == "regression"  # the longest window with a verdict
    assert result["data_through"]["ga4"] == "2026-11-18" and result["data_through"]["gsc"] == "2026-11-17"
    early = lift.build(cfg(), [edit("/a/")], today=date(2026, 11, 12), data_root=data_root, reports_root=data_root / "none")
    assert early["edits"][0]["status"] == "pending" and all(w["status"] == "pending" for w in early["edits"][0]["windows"].values())
    # an edit whose before window is not complete yet is pending, not insufficient
    fresh = lift.build(cfg(), [edit("/d/", day="2026-11-30")], today=date(2026, 12, 1), data_root=data_root, reports_root=data_root / "none")
    assert fresh["edits"][0]["status"] == "pending"


def test_lift_without_weekly_data_is_pending_and_old_edits_are_insufficient(tmp_path, data_root):
    none = lift.build(cfg(), [edit("/a/")], today=date(2026, 12, 30), data_root=tmp_path / "empty", reports_root=tmp_path / "none")
    assert none["edits"][0]["status"] == "pending" and none["data_through"] == {}
    old = lift.build(cfg(), [edit("/a/", day="2026-09-10")], today=date(2026, 12, 30), data_root=data_root, reports_root=tmp_path / "none")
    assert old["edits"][0]["status"] == "insufficient_data"  # the before window starts before the stored series


def test_lift_flags_a_later_edit_and_skips_rows_without_url(data_root):
    rows = [edit("/a/"), edit("/a/", day="2026-11-20", change="box_updated"), {**edit("/x/"), "url": ""}]
    result = lift.build(cfg(), rows, today=date(2026, 12, 30), data_root=data_root, reports_root=data_root / "none")
    assert result["skipped_rows"] == 1 and result["edits"][0]["later_edit"] == "2026-11-20" and "later_edit" not in result["edits"][1]


# ---------- lift: hard rules ----------

def write_report(root: Path, day: str, rows: list[dict]) -> None:
    folder = root / day
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "pages.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["site", "url", "status", "amazon_links", "issues", "words"])
        w.writeheader()
        w.writerows(rows)


def test_lift_hard_rules_make_a_regression_whatever_the_statistics(tmp_path, data_root):
    reports = tmp_path / "reports"
    page = lambda path, links, issues="", status=200: {"site": DOMAIN, "url": f"https://{DOMAIN}{path}", "status": status,
                                                         "amazon_links": links, "issues": issues}
    write_report(reports, "2026-11-04", [page("/n/", 3), page("/g/", 4), page("/i/", 2), page("/ok/", 2), page("/x/", 2)])
    write_report(reports, "2026-11-11", [page("/n/", 3, "noindex"), page("/g/", 0), page("/i/", 2), page("/ok/", 2, "noindex"),
                                         page("/x/", 0, status=404)])
    history = data_root / "gsc" / DOMAIN / "index_history.csv"
    history.write_text("url,date,verdict,coverage\n"
                       f"https://{DOMAIN}/i/,2026-10-01,PASS,Submitted and indexed\n"
                       f"https://{DOMAIN}/i/,2026-11-12,NEUTRAL,Crawled - currently not indexed\n"
                       f"https://{DOMAIN}/ok/,2026-11-12,NEUTRAL,Crawled - currently not indexed\n")
    rows = [edit(p) for p in ("/n/", "/g/", "/i/", "/ok/", "/x/")]
    result = lift.build(cfg(noindex_ok=r"^/ok/"), rows, today=date(2026, 11, 12), data_root=data_root, reports_root=reports)
    by = {e["url"].rsplit("/", 2)[-2]: e for e in result["edits"]}
    # noindex comes from outside the engine (a prune, a person): recorded, never the edit's regression
    assert "hard_rules" not in by["n"] and by["n"]["external"] == ["noindex"] and by["n"]["status"] != "regression"
    assert by["g"]["hard_rules"] == ["amazon_links_gone"]
    assert by["i"]["hard_rules"] == ["lost_index"]
    assert "hard_rules" not in by["ok"] and by["ok"]["status"] == "insufficient_data"  # noindex allowed; never PASS before the edit
    assert "hard_rules" not in by["x"]  # a failed fetch is not a lost link
    # the report on the edit day is the "before" (the audit runs before the fixer)
    assert lift.hard_rules(f"https://{DOMAIN}/n/", "2026-11-11", lift.load_reports(reports), {}) == []


# ---------- lift: cohorts ----------

def test_lift_cohort_25_percent_rule_needs_175_events(tmp_path):
    root = tmp_path / "data"
    rows = []
    for i in range(10):  # 10 pages x 20 clicks before, 14 after: 200 -> 140 (-30%) at 7 days
        rows += weeks(f"https://c.com/p{i}/", {ISO_BEFORE[-1]: 20, ISO_AFTER[0]: 14}, "clicks", impressions=500)
    for i in range(10):  # 10 pages x 9 -> 6: 90 events, a -33% that a cohort this small cannot show
        rows += weeks(f"https://c.com/q{i}/", {ISO_BEFORE[-1]: 9, ISO_AFTER[0]: 6}, "clicks", impressions=500)
    write_series(root, "gsc", "c.com", rows, "2026-09-07", "2026-12-27")
    edits = ([edit(f"/p{i}/", change="box_added", domain="c.com") for i in range(10)]
             + [edit("/p0/", day="2026-11-05", change="box_added", domain="c.com")]  # same page again: counted once
             + [edit(f"/q{i}/", change="rel_added", domain="c.com") for i in range(10)])
    result = lift.build(cfg("c.com"), edits, today=date(2026, 12, 30), data_root=root, reports_root=tmp_path / "none")
    cohorts = {c["change"]: c for c in result["cohorts"]}
    box, rel = cohorts["box_added"], cohorts["rel_added"]
    assert box["windows"]["7"]["before"] == 200 and box["windows"]["7"]["after"] == 140 and box["windows"]["7"]["edits"] == 10
    assert box["windows"]["7"]["status"] == "regression" and box["status"] == "regression" and box["n"] == 10
    assert box["metric"] == "search_clicks" and "-30%" in box["detail"]
    # 90 clicks is too few for a cohort: it is read on impressions instead (10 x 500, unchanged)
    assert rel["metric"] == "impressions" and rel["windows"]["7"]["before"] == 5000
    assert rel["windows"]["7"]["status"] == "no_change"
    # each page on its own: 20 -> 14 is no significant change
    assert all(e["windows"]["7"]["status"] == "inconclusive" for e in result["edits"] if "/p" in e["url"])  # per page too few


# ---------- lift: output ----------

def test_lift_json_matches_the_dashboard_contract(tmp_path, data_root):
    from ace import dashdata
    result = lift.build(cfg(), [edit("/a/"), edit("/b/")], today=date(2026, 12, 30), data_root=data_root, reports_root=tmp_path / "none")
    lift.write(result, tmp_path / "lift.json")
    raw = json.loads((tmp_path / "lift.json").read_text())
    assert set(raw) >= {"generated", "data_through", "edits", "cohorts"}
    for e in raw["edits"]:
        assert set(e) >= {"url", "site", "date", "change", "status", "windows"} and set(e["windows"]) == {"7", "14", "28"}
        assert all(set(w) >= {"before", "after", "ratio", "p"} for w in e["windows"].values())
        assert all(not isinstance(v, (dict, list)) for w in e["windows"].values() for v in w.values())  # the dashboard prints them
    loaded = dashdata.load_lift(tmp_path)
    assert [e["status"] for e in loaded["edits"]] == [e["status"] for e in raw["edits"]]
    assert all(s in dashdata.LIFT_STATUSES for s in [e["status"] for e in raw["edits"]] + [c["status"] for c in raw["cohorts"]])
    assert loaded["data_through"] == {"gsc": "2026-12-27", "bing": "2026-12-24", "ga4": "2026-12-27"}
    assert lift.load(tmp_path / "lift.json") == raw


def test_lift_dashboard_keeps_measured_windows_and_drops_empty_ones():
    from ace import dashdata
    windows = {"7": {"metric": "amazon_clicks", "before": 10, "after": 2, "ratio": 0.2, "p": 0.019, "status": "regression"},
               "14": {"metric": "amazon_clicks", "before": 20, "after": None, "ratio": None, "p": None, "status": "pending"},
               "28": {"metric": "search_clicks", "before": None, "after": None, "ratio": None, "p": None, "status": "pending"}}
    assert dashdata._lift_windows(windows) == {"7": windows["7"], "14": {"metric": "amazon_clicks", "before": 20, "status": "pending"}}
    assert dashdata._lift_windows(None) == {} and dashdata._lift_windows({"7": "text"}) == {"7": "text"}


def test_lift_cli_writes_data_lift_json(tmp_path, monkeypatch):
    from ace import cli
    monkeypatch.chdir(tmp_path)
    (tmp_path / "sites.yaml").write_text("account_tag_prefix: papalex\nsites:\n  - domain: example.com\n")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "edits.csv").write_text("date,site,url,post_id,change,asins,run,detail\n"
                                                 "2026-11-26,example.com,https://example.com/a/,1,box_added,,2026-11-26,fixed\n")
    cli.main(["lift"])
    out = json.loads((tmp_path / "data" / "lift.json").read_text())
    assert out["edits"][0]["url"] == "https://example.com/a/" and out["edits"][0]["status"] == "pending"


# ---------- regression alerts ----------

def _lift_doc():
    w = {"metric": "search_clicks", "before": 20, "after": 4, "ratio": 0.2, "p": 0.001, "status": "regression"}
    return {"generated": "2026-12-01T06:00:00+00:00", "data_through": {"gsc": "2026-11-29"}, "edits": [
        {"url": "https://example.com/a/", "site": "example.com", "date": "2026-11-04", "change": "box_added", "status": "regression",
         "windows": {"7": w}},
        {"url": "https://example.com/b/", "site": "example.com", "date": "2026-11-04", "change": "rel_added", "status": "regression",
         "windows": {"7": w}, "hard_rules": ["noindex"]},
        {"url": "https://example.com/c/", "site": "example.com", "date": "2026-11-04", "change": "box_added", "status": "no_change",
         "windows": {}},
        {"url": "https://other.com/x/", "site": "other.com", "date": "2026-11-04", "change": "box_added", "status": "improved", "windows": {}},
    ], "cohorts": [{"site": "other.com", "change": "box_added", "n": 12, "status": "regression", "detail": "28 days: 300 -> 150"}]}


def test_alerts_raise_one_regression_alert_per_site_with_urls_and_counts_only(tmp_path):
    from ace import alerts
    data_root = tmp_path / "data"
    data_root.mkdir()
    (data_root / "lift.json").write_text(json.dumps(_lift_doc()))
    cfg_ = Config("papalex", "www.amazon.com", [Site(domain="example.com", name="E"), Site(domain="other.com", name="O")])
    now = datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc)
    found, checked = alerts.compute(cfg_, reports_root=tmp_path / "reports", data_root=data_root, now=now, workflows=tmp_path)
    reg = {a.key: a for a in found if a.key.startswith("regression:")}
    assert set(reg) == {"regression:example.com", "regression:other.com"} and "regression" in checked
    ex = reg["regression:example.com"]
    assert ex.severity == "critical" and ex.urls == ["https://example.com/b/", "https://example.com/a/"]  # hard rule first
    assert "2 page(s)" in ex.body and "turned noindex after the edit: 1" in ex.body and "/c/" not in ex.body
    assert "box_added" not in ex.body and "rel_added" not in ex.body  # URLs and counts only
    other = reg["regression:other.com"]
    assert other.severity == "warning" and other.urls == [] and "12" in other.body and "300" not in other.body
    safe = alerts.safe_alert(ex, alerts.hosts_for(cfg_))
    assert safe.body == ex.body and safe.urls == ex.urls  # nothing the public-safety filter has to remove


def test_alerts_without_lift_json_leave_regression_issues_alone(tmp_path):
    from ace import alerts
    cfg_ = Config("papalex", "www.amazon.com", [Site(domain="example.com", name="E")])
    now = datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc)
    found, checked = alerts.compute(cfg_, reports_root=tmp_path, data_root=tmp_path / "data", now=now, workflows=tmp_path)
    assert "regression" not in checked and not alerts.in_scope("regression:example.com", checked)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "lift.json").write_text(json.dumps({**_lift_doc(), "edits": [], "cohorts": []}))
    found, checked = alerts.compute(cfg_, reports_root=tmp_path, data_root=tmp_path / "data", now=now, workflows=tmp_path)
    assert alerts.in_scope("regression:example.com", checked) and not [a for a in found if a.key.startswith("regression")]  # clears


def test_weekly_workflow_measures_lift_after_the_pull_and_before_alerts():
    import yaml
    wf = yaml.safe_load((Path(__file__).resolve().parent.parent / ".github" / "workflows" / "weekly-audit.yml").read_text())
    steps = [s for job in wf["jobs"].values() for s in job["steps"]]
    ids = [s.get("id") or s.get("name") for s in steps]
    lift_step = next(s for s in steps if s.get("id") == "lift")
    assert lift_step["run"].strip() == "python -m ace lift" and lift_step["continue-on-error"] is True
    assert ids.index("pull") < ids.index("lift") < ids.index("Publish alerts")
    assert "env" not in lift_step  # no secret needed


# ---------- Associates ingestion ----------

PRODUCT_TITLES = ["SUPER SECRET WIDGET DELUXE 3000", "Hyper Garden Hose Reel Pro", "Mystery Yoga Mat Ultra"]

SUMMARY_EXPORT = ("﻿Fee-Tracking ID Summary Report from 2026-11-01 to 2026-11-30\n\n"
                  "Tracking ID,Clicks,Items Ordered,Items Shipped,Revenue($),Total Earnings($)\n"
                  'papalex-ph-20,"1,200",10,9,"$1,050.00",$45.50\n'
                  "papalex-gutf-20,100,4,4,$60.00,$0.00\n"
                  'Total,"1,300",14,13,"$1,110.00",$45.50\n')

EARNINGS_TSV = ("Fee-Earnings report from 11/01/2026 to 11/30/2026\n"
                "Category\tName\tASIN\tSeller\tTracking ID\tDate Shipped\tPrice($)\tItems Shipped\tReturns\tRevenue($)\tAd Fees($)\tDevice Type Group\n"
                f"Home\t{PRODUCT_TITLES[0]}\tB0TESTAAAA\tAmazon\tpapalex-mdg-20\t11/05/2026\t$25.00\t1\t0\t$25.00\t$1.00\tDESKTOP\n"
                f"Garden\t{PRODUCT_TITLES[1]}\tB0TESTBBBB\tAmazon\tpapalex-mdg-20\t11/05/2026\t$1,200.00\t2\t0\t$2,400.00\t$72.00\tPHONE\n"
                f"Sports\t{PRODUCT_TITLES[2]}\tB0TESTCCCC\tAmazon\t\t11/06/2026\t$30.00\t1\t0\t$30.00\t$0.90\tPHONE\n"
                f"Sports\t{PRODUCT_TITLES[2]}\tB0TESTCCCC\tAmazon\tpapalex-mdg-20\tnot a date\t$30.00\t1\t0\t$30.00\t$0.90\tPHONE\n"
                "Total\t\t\t\t\t\t\t3\t0\t$2,425.00\t$73.00\t\n")

ORDERS_CSV = ("Fee-Orders report 2026-11-01 - 2026-11-30\n"
              "Category,Name,ASIN,Date,Qty,Price($),Link Type,Tag,Indirect Sales,Device Type Group\n"
              f"Home,{PRODUCT_TITLES[0]},B0TESTAAAA,2026-11-03,2,$25.00,Text,papalex-mdg-20,No,DESKTOP\n"
              f'Garden,"{PRODUCT_TITLES[1]}, 50ft",B0TESTBBBB,2026-11-04,1,"$1,200.00",Image,papalex-mdg-20,No,PHONE\n')

DAILY_CSV = ("Fee-DailyTrends report for papalex-ph-20 from 2026-11-01 to 2026-11-03\n"
             "Date,Clicks,Items Ordered (Amazon),Items Ordered (3rd Party),Total Items Ordered,Conversion\n"
             "2026-11-01,10,1,0,1,10%\n2026-11-02,20,0,1,1,5%\n2026-11-03,30,2,0,2,6.7%\n")
DAILY_OVERLAP = ("Fee-DailyTrends report for papalex-ph-20 from 2026-11-03 to 2026-11-04\n"
                 "Date,Clicks,Items Ordered (Amazon),Items Ordered (3rd Party),Total Items Ordered,Conversion\n"
                 "2026-11-03,30,2,0,2,6.7%\n2026-11-04,5,0,0,0,0%\n")


def test_associates_tracking_summary_bom_thousands_currency_and_total_row(tmp_path):
    from ace import associates
    (tmp_path / "tracking.csv").write_text(SUMMARY_EXPORT, encoding="utf-8")
    summary = associates.ingest(tmp_path, now=datetime(2026, 12, 1, tzinfo=timezone.utc))
    ph = summary["tags"]["papalex-ph-20"]
    assert (ph["clicks"], ph["items_shipped"], ph["earnings"], ph["revenue"]) == (1200, 9, 45.5, 1050)
    assert (ph["period_start"], ph["period_end"]) == ("2026-11-01", "2026-11-30")
    assert "Total" not in summary["tags"] and summary["validation"]["rows_skipped"] == {"total row": 1}
    [f] = summary["validation"]["files"]
    assert f["report_type"] == "tracking_summary" and f["rows_read"] == 3 and f["rows_used"] == 2
    assert (tmp_path / "tracking.csv").exists()  # an aggregate export may stay where it is
    assert json.loads((tmp_path / "summary.json").read_text())["tags"]["papalex-gutf-20"]["earnings"] == 0


def test_associates_duplicate_exports_count_once(tmp_path):
    from ace import associates
    (tmp_path / "tracking.csv").write_text(SUMMARY_EXPORT)
    (tmp_path / "tracking (1).csv").write_text(SUMMARY_EXPORT)  # the same download twice
    (tmp_path / "daily-a.csv").write_text(DAILY_CSV)
    (tmp_path / "daily-b.csv").write_text(DAILY_OVERLAP)  # 2026-11-03 is in both
    summary = associates.ingest(tmp_path)
    assert summary["tags"]["papalex-ph-20"]["clicks"] == 1200  # the summary is preferred and counted once
    daily = [r for r in summary["records"] if r["report_type"] == "daily_trends"]
    assert [(r["period_start"], r["period_end"], r["clicks"], r["items_ordered"]) for r in daily] == [("2026-11-01", "2026-11-04", 65, 4)]
    v = summary["validation"]
    assert v["duplicate_days_dropped"] == 1 and v["overlapping_records_dropped"] == 2  # the second copy, for each of its two tags


def test_associates_overlapping_periods_are_not_double_counted(tmp_path):
    from ace import associates
    oct_ = SUMMARY_EXPORT.replace("2026-11-01 to 2026-11-30", "2026-10-01 to 2026-10-31")
    part = SUMMARY_EXPORT.replace("2026-11-01 to 2026-11-30", "2026-10-15 to 2026-11-15")
    (tmp_path / "oct.csv").write_text(oct_)
    (tmp_path / "nov.csv").write_text(SUMMARY_EXPORT)
    (tmp_path / "part.csv").write_text(part)
    summary = associates.ingest(tmp_path)
    periods = sorted((r["period_start"], r["period_end"]) for r in summary["records"] if r["tag"] == "papalex-ph-20")
    assert periods == [("2026-10-01", "2026-10-31"), ("2026-11-01", "2026-11-30")]
    assert summary["tags"]["papalex-ph-20"]["clicks"] == 2400
    assert any("overlaps" in n for n in summary["validation"]["notes"])


def test_associates_per_item_exports_never_land_in_committed_files(tmp_path):
    from ace import associates
    (tmp_path / "Fee-Earnings.tsv").write_text(EARNINGS_TSV)
    (tmp_path / "orders.csv").write_text(ORDERS_CSV)
    summary = associates.ingest(tmp_path)
    mdg = summary["tags"]["papalex-mdg-20"]
    assert (mdg["earnings"], mdg["items_shipped"], mdg["revenue"], mdg["items_ordered"]) == (73.0, 3, 2425.0, 3)
    files = {f["file"]: f for f in summary["validation"]["files"]}
    assert files["Fee-Earnings.tsv"]["report_type"] == "earnings" and files["orders.csv"]["report_type"] == "orders"
    assert files["Fee-Earnings.tsv"]["rows_skipped"] == {"no tracking ID": 1, "unreadable date": 1, "total row": 1}
    assert files["Fee-Earnings.tsv"]["moved_to"] == "raw/" and (tmp_path / "raw" / "Fee-Earnings.tsv").exists()
    # nothing outside raw/ names a product, an ASIN or a price
    for path in tmp_path.rglob("*"):
        if path.is_file() and "raw" not in path.relative_to(tmp_path).parts:
            text = path.read_text()
            assert not any(t.lower() in text.lower() for t in PRODUCT_TITLES), path
            assert "B0TEST" not in text and "1,200.00" not in text and '"price"' not in text
    # a second run reads raw/ and the summary again: same numbers, nothing new outside raw/
    again = associates.ingest(tmp_path)
    assert again["tags"]["papalex-mdg-20"] == mdg and sorted(p.name for p in tmp_path.iterdir()) == ["raw", "summary.json"]
    # summary.json is the durable store: without the exports (raw/ is not committed) the numbers stay
    import shutil
    shutil.rmtree(tmp_path / "raw")
    assert associates.ingest(tmp_path)["tags"]["papalex-mdg-20"] == mdg


def test_associates_raw_folder_is_git_ignored():
    root = Path(__file__).resolve().parent.parent
    assert "data/associates/raw/" in (root / ".gitignore").read_text().splitlines()
    committed = [p for p in (root / "data" / "associates").rglob("*") if p.is_file() and "raw" not in p.parts]
    for path in committed:  # whatever is committed there holds no product-level column
        text = path.read_text(errors="replace").lower()
        assert "asin" not in text and "product title" not in text and "\tname\t" not in text


def test_associates_header_detection_tsv_utf16_and_unknown_layouts(tmp_path):
    from ace import associates
    preamble = "".join(f"note line {i}\n" for i in range(8))
    (tmp_path / "late-header.csv").write_text(preamble + "Tracking Id,Clicks,Ad Fees\npapalex-ph-20,50,$2.50\n")
    (tmp_path / "too-late.csv").write_text(preamble + "x\ny\nTracking Id,Clicks,Ad Fees\npapalex-gutf-20,50,$2.50\n")
    (tmp_path / "utf16.tsv").write_bytes(("Tracking ID\tClicks\tTotal Earnings\npapalex-mg-20\t70\t$7.00\n").encode("utf-16"))
    (tmp_path / "notes.txt").write_text("just some notes\n")
    summary = associates.ingest(tmp_path)
    assert summary["tags"]["papalex-ph-20"]["earnings"] == 2.5 and summary["tags"]["papalex-mg-20"]["clicks"] == 70
    assert "papalex-gutf-20" not in summary["tags"]
    files = {f["file"]: f for f in summary["validation"]["files"]}
    assert files["too-late.csv"]["report_type"] is None and "first 10 lines" in files["too-late.csv"]["note"]
    assert files["notes.txt"]["report_type"] is None
    report = associates.validation_report(summary)
    assert "too-late.csv: not read" in report and "late-header.csv: tracking_summary" in report


def test_associates_number_and_date_formats():
    from ace import associates
    assert [associates.number(v) for v in ("$1,234.56", "(1.20)", "1.234,56", "-", "", "€ 9,99", "1,234")] == [1234.56, -1.2, 1234.56, 0, 0, 9.99, 1234]
    assert associates.parse_date("11/30/2026") == date(2026, 11, 30) == associates.parse_date("Nov 30, 2026")
    assert associates.parse_date("2026-11-30T10:00:00") == date(2026, 11, 30) and associates.parse_date("soon") is None
    assert associates.dates_in("report from 11-01-2026 to 11-30-2026 (generated 2026-12-01)") == [date(2026, 11, 1), date(2026, 11, 30)]


def test_load_associates_returns_tag_stats_from_the_summary(tmp_path):
    from ace import data
    (tmp_path / "tracking.csv").write_text(SUMMARY_EXPORT)
    stats = data.load_associates(tmp_path)
    assert stats["papalex-ph-20"].clicks == 1200 and stats["papalex-ph-20"].items == 9 and stats["papalex-gutf-20"].epc == 0
    (tmp_path / "tracking.csv").unlink()
    assert data.load_associates(tmp_path)["papalex-ph-20"].earnings == 45.5


def test_associates_cli_prints_the_validation_report(tmp_path, monkeypatch, capsys):
    from ace import cli
    monkeypatch.chdir(tmp_path)
    (tmp_path / "sites.yaml").write_text("account_tag_prefix: papalex\ndefault_tag: papalex-20\nsites:\n"
                                         "  - domain: example.com\n    tags: [papalex-ph-20]\n")
    (tmp_path / "data" / "associates").mkdir(parents=True)
    (tmp_path / "data" / "associates" / "tracking.csv").write_text(SUMMARY_EXPORT)
    cli.main(["associates"])
    out = capsys.readouterr().out
    assert "tracking.csv: tracking_summary 2026-11-01..2026-11-30, 2 of 3 rows used (skipped: 1 total row)" in out
    assert "not in sites.yaml (left out of earnings per click): papalex-gutf-20" in out
    assert (tmp_path / "data" / "associates" / "summary.json").exists()


# ---------- EPC weighting ----------

def _weights(stats, sites=None, default_tag="papalex-20"):
    from ace import score
    sites = sites or [Site(domain="a.com", name="A", tags=["papalex-a-20"]), Site(domain="b.com", name="B", tags=["papalex-b-20"])]
    return score.value_weights(Config("papalex", "www.amazon.com", sites, default_tag=default_tag), stats)


def test_epc_zero_earning_tag_weighs_zero_not_average():
    from ace.data import TagStats
    w = _weights({"papalex-a-20": TagStats(100, 0, 0.0), "papalex-b-20": TagStats(100, 5, 10.0)})
    assert w["a.com"] == 0.0 and w["b.com"] == pytest.approx(2.0)  # portfolio EPC 10/200 = 0.05; b's 0.10


def test_epc_needs_50_clicks_per_tag_else_neutral():
    from ace.data import TagStats
    w = _weights({"papalex-a-20": TagStats(49, 1, 40.0), "papalex-b-20": TagStats(100, 5, 10.0)})
    assert w["a.com"] == 1.0 and w["b.com"] == pytest.approx(1.0)  # a's 49 clicks are left out of the portfolio too
    assert _weights({}) == {"a.com": 1.0, "b.com": 1.0}
    assert _weights({"papalex-a-20": TagStats(100, 0, 0.0), "papalex-b-20": TagStats(100, 0, 0.0)}) == {"a.com": 1.0, "b.com": 1.0}


def test_epc_ignores_tags_not_in_sites_yaml_and_uses_default_tag():
    from ace.data import TagStats
    sites = [Site(domain="a.com", name="A", tags=["papalex-a-20"]), Site(domain="c.com", name="C", tags=[])]
    stats = {"papalex-a-20": TagStats(100, 1, 5.0), "papalex-20": TagStats(100, 1, 15.0),
             "someone-else-20": TagStats(10000, 0, 0.0), "papalex-pseudo-20": TagStats(5000, 0, 1000.0)}
    w = _weights(stats, sites)
    assert w["a.com"] == pytest.approx(0.5) and w["c.com"] == pytest.approx(1.5)  # portfolio 20/200 = 0.10


def test_epc_is_a_click_weighted_mean_across_a_sites_tags():
    from ace.data import TagStats
    sites = [Site(domain="a.com", name="A", tags=["papalex-a-20", "papalex-a2-20"]), Site(domain="b.com", name="B", tags=["papalex-b-20"])]
    stats = {"papalex-a-20": TagStats(100, 1, 10.0), "papalex-a2-20": TagStats(300, 1, 2.0), "papalex-b-20": TagStats(400, 1, 12.0)}
    w = _weights(stats, sites)
    # a: 12 / 400 = 0.03 (not the mean of 0.10 and 0.0067); portfolio 24 / 800 = 0.03
    assert w["a.com"] == pytest.approx(1.0) and w["b.com"] == pytest.approx(1.0)


def test_epc_weight_flows_into_the_score():
    from ace import data, score
    from ace.page import Page
    site = Site(domain="a.com", name="A", tags=["papalex-a-20"])
    other = Site(domain="b.com", name="B", tags=["papalex-b-20"])
    page = Page(url="https://a.com/x/", status=200, words=1000, meta_description="d")
    rows = score.build_rows(Config("papalex", "www.amazon.com", [site, other]), {"a.com": [page]},
                            {"a.com": {"a.com/x": data.GscRow(10, 0, 0)}},
                            {"papalex-a-20": data.TagStats(100, 0, 0.0), "papalex-b-20": data.TagStats(100, 1, 5.0)})
    assert rows[0].reachable_clicks == 10 and rows[0].score == 0  # a site whose clicks earn nothing ranks last


def test_a_box_taken_down_later_undoes_its_box_edit_only(data_root):
    """Regression: ace heal withdrew a regressing box (box_removed), yet the box_added edit kept
    paging as a critical regression; another kind of edit on the page is not undone by it."""
    rows = [edit("/a/"), edit("/a/", change="claims_rewritten"), edit("/a/", day="2026-12-09", change="box_removed")]
    result = lift.build(cfg(), rows, today=date(2026, 12, 30), data_root=data_root, reports_root=data_root / "none")
    by = {e["change"]: e for e in result["edits"]}
    assert by["box_added"].get("undone") == "2026-12-09" and "undone" not in by["claims_rewritten"]
    from ace import alerts
    found = alerts.regression_alerts({"edits": [by["box_added"]]})
    assert found == []
