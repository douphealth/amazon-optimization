"""Dashboard build: data.json checks, optional signal files present and absent, the refresh-folder
fix, and the browser smoke test on fixtures. Everything is offline: no test reaches a website."""
from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from ace import dashdata, site
from ace.config import Config, Site

ROOT = Path(__file__).resolve().parent.parent
PAGES_HEAD = ["site", "url", "status", "amazon_links", "first_link_depth", "tags", "ga_amazon_clicks", "gsc_clicks",
              "gsc_impressions", "score", "issues"]


def _write_csv(path: Path, header: list[str], rows: list[list]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def make_repo(root: Path, optional: bool) -> dict:
    """A small repository: two reports, two sites, a work queue with an open page. With `optional`,
    every optional signal file exists too (alerts, health, lift, edit ledger, editor-removed box,
    action pack, OneLink settings and audit fields, a daily refresh folder)."""
    head = PAGES_HEAD + (["onelink", "native_ads", "native_ads_tags"] if optional else [])
    extra = (lambda *v: list(v)) if optional else (lambda *v: [])
    rows = [
        ["example.com", "https://example.com/a/", 200, 2, 0.8, "me-20", 4, 12, 300, 3.5, "first_link_very_late", *extra(0, 1, "me-20")],
        ["example.com", "https://example.com/b/", 200, 1, 0.6, "me-20", 1, 5, 120, 2.0, "first_link_very_late", *extra(0, 0, "")],
        ["example.com", "https://example.com/c/", 200, 3, 0.1, "me-20", 2, 9, 200, 0, "", *extra(0, 0, "")],
        ["other.org", "https://other.org/d/", 200, 0, "", "", "", 1, 30, 0.5, "no_amazon_links", *extra(0, 0, "")],
    ]
    _write_csv(root / "reports" / "2026-11-25" / "pages.csv", head, rows[:2])
    rep = root / "reports" / "2026-11-26"
    _write_csv(rep / "pages.csv", head, rows)
    _write_csv(rep / "links.csv", ["site", "page", "href", "kind", "tag", "asin", "rel_ok", "in_site_chrome", "name"],
               [["example.com", "https://example.com/a/", "https://www.amazon.com/dp/B0TEST0001?tag=me-20", "product", "me-20", "B0TEST0001", 1, 0, ""]])
    _write_csv(rep / "fix-log.csv", ["site", "url", "post_id", "fixes", "status", "changes", "still_failing_on_live_page"],
               [["example.com", "https://example.com/c/", 7, "box", "fixed", "box_added=1 | B0TEST0002 (page)", ""]])
    _write_csv(rep / "indexnow-log.csv", ["site", "host", "status", "urls_new_or_changed", "urls_unchanged", "detail"],
               [["example.com", "example.com", "submitted", 2, 0, "HTTP 200 accepted"]])
    (rep / "summary.md").write_text("# Audit\n\nText.\n")
    (root / "docs").mkdir(parents=True, exist_ok=True)
    (root / "docs" / "notes.md").write_text("# Notes\n\nA plant costs about $15.\n")
    (root / "data" / "products").mkdir(parents=True, exist_ok=True)
    registry = {"https://example.com/c/": {"site": "example.com", "title": "Page C", "run": "2026-11-26", "asins": ["B0TEST0002"], "sources": ["page"]}}
    if optional:
        refresh = root / "reports" / "refresh-2026-11-27"
        _write_csv(refresh / "fix-log.csv", ["site", "url", "post_id", "fixes", "status", "changes", "still_failing_on_live_page"],
                   [["example.com", "https://example.com/c/", 7, "box", "fixed", "box_updated=1 | B0TEST0003 (search)", ""]])
        registry["https://example.com/b/"] = {"site": "example.com", "title": "Page B", "run": "2026-11-20", "asins": ["B0TEST0004"],
                                              "sources": ["search"], "removed_by_editor": "2026-11-26"}
        data = root / "data"
        (data / "alerts.json").write_text(json.dumps({"generated": "2026-11-30T06:00:00Z", "alerts": [
            {"key": "schedule_missed", "severity": "critical", "title": "The weekly run did not start", "body": "No run since 2026-11-23.", "urls": [], "since": "2026-11-30"},
            {"key": "links_lost", "severity": "warning", "title": "example.com lost Amazon links", "body": "2 pages.", "urls": ["https://example.com/a/"], "since": "2026-11-29"},
            {"key": "note", "severity": "info", "title": "Search data is two days behind", "body": "", "urls": [], "since": "2026-11-29"}]}))
        (data / "health.json").write_text(json.dumps({"generated": "2026-11-30T06:00:00Z", "run": {"workflow": "weekly-audit", "event": "schedule",
            "steps": {"audit": "ran", "pull": "skipped: no credentials", "fix": "failed: HTTP 500"}}, "did_work": False,
            "breaker_tripped": True, "stale_sources": ["gsc"], "creators_calls": 3}))
        (data / "lift.json").write_text(json.dumps({"generated": "2026-11-30T06:00:00Z", "data_through": {"gsc": "2026-11-28", "ga4": "2026-11-29", "bing": "2026-11-27"},
            "edits": [{"url": "https://other.org/d/", "site": "other.org", "date": "2026-11-01", "change": "box_added", "status": "regression",
                       "windows": {"7": {"clicks_before": 10, "clicks_after": 2}, "14": {}, "28": {}}},
                      {"url": "https://example.com/c/", "site": "example.com", "date": "2026-11-26", "change": "box_added", "status": "pending", "windows": {}},
                      {"url": "https://example.com/c/", "site": "example.com", "date": "2026-11-10", "change": "rel_added", "status": "improved", "windows": {"7": {"clicks_before": 1, "clicks_after": 9}}}],
            "cohorts": [{"site": "other.org", "change": "box_added", "n": 4, "status": "regression", "detail": "-40% clicks"}]}))
        _write_csv(data / "edits.csv", list(dashdata.EDIT_FIELDS), [
            ["2026-11-26", "example.com", "https://example.com/c/", 7, "box_added", "B0TEST0002", "2026-11-26", ""],
            ["2026-11-27", "example.com", "https://example.com/c/", 7, "box_updated", "B0TEST0003", "refresh-2026-11-27", "B0TEST0002 gone"],
            ["2026-11-01", "other.org", "https://other.org/d/", 9, "box_added", "B0TEST0005", "2026-11-01", ""]])
        packs = data / "actionpacks"
        packs.mkdir()
        (packs / "other.org.md").write_text("# Other Org: changes to paste\n\nText.\n")
        (packs / "index.json").write_text(json.dumps({"generated": "2026-11-30"}))
        (root / "sites.yaml").write_text("sites:\n  - domain: example.com\n    onelink:\n      ad_instance_id: abc123\n"
                                         "      regional_tags: {uk: me-21}\n      verified: '2026-11-29'\n")
    (root / "data" / "products" / "boxes.json").write_text(json.dumps(registry))
    cfg = Config(account_tag_prefix="me", marketplace="www.amazon.com", repository="owner/repo", auto_fix=["box"],
                 sites=[Site(domain="example.com", name="Example", tags=["me-20"]), Site(domain="other.org", name="Other")])
    return {"cfg": cfg, "reports": root / "reports", "docs": root / "docs", "state": root / "state",
            "gsc": root / "gsc", "ga4": root / "ga4", "bing": root / "bing"}


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """Build inputs inside tmp_path, with the working directory there (data/ and sites.yaml are read from it)."""
    monkeypatch.setattr(site, "repository_public", lambda slug: None)  # no network in tests
    monkeypatch.chdir(tmp_path)

    def make(optional: bool) -> dict:
        return make_repo(tmp_path, optional)
    return make


# ---------- optional sections ----------

def test_build_without_optional_files_gives_empty_sections(repo):
    data = site.build_data(**repo(optional=False))
    assert (data["alerts"], data["health"], data["lift"]) == (None, None, None)
    assert data["edits"] == [] and data["removed_boxes"] == {} and data["action_packs"] == []
    assert all(s["onelink"] == {"checked": False, "pages": 0, "native_ads": 0, "native_ads_tags": [], "config": None} for s in data["sites"])
    assert [f["url"] for f in data["fixes"]] == ["https://example.com/c/"] and data["fixes"][0]["source"] == "weekly"
    assert site.validate(data) == []


def test_build_with_optional_files_loads_every_signal(repo):
    data = site.build_data(**repo(optional=True))
    assert data["generated"] == "2026-11-26"  # the refresh folder is never the latest report
    assert [a["severity"] for a in data["alerts"]["alerts"]] == ["critical", "warning", "info"]
    h = data["health"]
    assert (h["did_work"], h["breaker_tripped"], h["stale_sources"], h["creators_calls"]) == (False, True, ["gsc"], 3)
    assert h["run"]["steps"] == {"audit": "ran", "pull": "skipped: no credentials", "fix": "failed: HTTP 500"}
    assert [e["status"] for e in data["lift"]["edits"]] == ["regression", "pending", "improved"] and data["lift"]["cohorts"][0]["n"] == 4
    assert [e["date"] for e in data["edits"]] == ["2026-11-27", "2026-11-26", "2026-11-01"]  # newest first
    assert set(data["edits"][0]) == set(dashdata.EDIT_FIELDS)
    assert data["removed_boxes"] == {"https://example.com/b/": {"asins": ["B0TEST0004"], "run": "2026-11-20", "removed": "2026-11-26"}}
    assert "https://example.com/b/" not in data["product_boxes"] and "title" not in data["product_boxes"]["https://example.com/c/"]
    assert data["action_packs"] == [{"domain": "other.org", "path": "data/actionpacks/other.org.md", "title": "Other Org: changes to paste", "generated": "2026-11-30"}]
    one = data["sites"][0]["onelink"]
    assert (one["checked"], one["pages"], one["native_ads"], one["native_ads_tags"]) == (True, 0, 1, ["me-20"])
    assert one["config"] == {"ad_instance_id": "abc123", "regional_tags": {"uk": "me-21"}, "verified": "2026-11-29"}
    assert data["sites"][1]["onelink"]["config"] is None
    # the daily refresh's change is the page's latest; the weekly one is older
    fix = data["fixes"][0]
    assert (fix["url"], fix["source"], fix["date"], fix["report"]) == ("https://example.com/c/", "daily refresh", "2026-11-27", "refresh-2026-11-27")
    assert site.validate(data) == []


def test_broken_optional_files_are_ignored(repo, tmp_path, capsys):
    kw = repo(optional=True)
    (tmp_path / "data" / "alerts.json").write_text("{not json")
    (tmp_path / "data" / "health.json").write_text("[]")
    (tmp_path / "data" / "lift.json").write_text(json.dumps({"edits": [{"url": "https://x/", "status": "exploded"}, "junk"], "cohorts": "x"}))
    data = site.build_data(**kw)
    assert data["alerts"] is None and data["health"] is None and "ignoring" in capsys.readouterr().out
    assert data["lift"]["edits"] == [{"url": "https://x/", "site": "", "date": "", "change": "", "status": "pending", "windows": {}}]
    assert data["lift"]["cohorts"] == []
    assert site.validate(data) == []


def test_report_dirs_skip_refresh_folders(tmp_path):
    for name in ("2026-11-25", "2026-11-26", "refresh-2026-11-27", "scratch"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "pages.csv").write_text("site,url\n")
    (tmp_path / "refresh-2026-11-27" / "fix-log.csv").write_text("site,url,status\n")
    assert [d.name for d in site.report_dirs(tmp_path)] == ["2026-11-25", "2026-11-26"]
    assert [d.name for d in site.refresh_dirs(tmp_path)] == ["refresh-2026-11-27"]
    assert site.report_dirs(tmp_path / "missing") == [] and site.refresh_dirs(tmp_path / "missing") == []


def test_edit_ledger_uses_the_ledger_module_when_present(tmp_path, monkeypatch):
    import sys
    import types
    path = tmp_path / "edits.csv"
    path.write_text("date,site,url\n")
    fake = types.ModuleType("ace.ledger")
    fake.load = lambda p: [{"date": "2026-11-28", "site": "a.com", "url": "https://a.com/x/", "change": "rel_added", "extra": "dropped"}]
    monkeypatch.setitem(sys.modules, "ace.ledger", fake)
    import ace
    monkeypatch.setattr(ace, "ledger", fake, raising=False)
    rows = dashdata.load_edits(path)
    assert rows == [{"date": "2026-11-28", "site": "a.com", "url": "https://a.com/x/", "post_id": "", "change": "rel_added",
                     "asins": "", "run": "", "detail": ""}]


# ---------- validate() ----------

def _valid() -> dict:
    return {"generated": "2026-11-26", "sites": [{"domain": "a.com", "name": "A", "issues": {}}], "cols": ["site", "url"],
            "pages": [[0, "https://a.com/x/"]], "issues": {}, "attention": [], "fixes": [], "submissions": [], "notes": [],
            "history": [], "product_boxes": {"https://a.com/x/": {"asins": ["B0TEST0001"], "sources": ["page"], "run": "2026-11-26"}}}


def test_validate_accepts_a_minimal_build():
    assert site.validate(_valid()) == []


@pytest.mark.parametrize("change, expected", [
    (lambda d: d.pop("sites"), "missing sites"),
    (lambda d: d.update(pages={}), "pages must be a list"),
    (lambda d: d.update(alerts=[]), "alerts must be an object or absent"),
    (lambda d: d["pages"].append([0]), "has 1 values for 2 columns"),
    (lambda d: d["pages"].append([5, "https://a.com/y/"]), "names a site that is not in sites"),
    (lambda d: d["sites"].append({"name": "no domain"}), "sites[1] needs a domain and a name"),
    (lambda d: d.update(alerts={"alerts": [{"title": "x", "severity": "urgent"}]}), "alerts[0] needs a title and a severity"),
    (lambda d: d.update(health={"run": {"steps": []}}), "health.run.steps must be an object"),
    (lambda d: d.update(lift={"edits": [{"url": "u", "status": "great"}]}), "lift.edits[0] has an unknown status"),
])
def test_validate_rejects_bad_shapes(change, expected):
    data = _valid()
    change(data)
    with pytest.raises(site.DataError) as err:
        site.validate(data)
    assert any(expected in p for p in err.value.problems), err.value.problems


def test_validate_rejects_non_object():
    with pytest.raises(site.DataError):
        site.validate([])


def test_validate_size_budget():
    data = _valid()
    data["notes"] = [{"slug": "big", "title": "Big", "html": "x" * 1_600_000}]
    assert any("loads slowly" in w for w in site.validate(data))
    data["notes"][0]["html"] = "x" * 5_100_000
    with pytest.raises(site.DataError) as err:
        site.validate(data)
    assert any("over the 5 MB limit" in p for p in err.value.problems)


@pytest.mark.parametrize("change, expected", [
    (lambda d: d["notes"].append({"slug": "n", "title": "n", "html": '<img src="https://m.media-amazon.com/images/I/x.jpg">'}), "Amazon image URL"),
    (lambda d: d["fixes"].append({"url": "u", "changes": "box_added | B0TEST0001 now $19.99"}), "price next to ASIN B0TEST0001"),
    (lambda d: d["fixes"].append({"url": "u", "changes": "B0TEST0001 costs USD 20"}), "price next to ASIN"),
    (lambda d: d["product_boxes"]["https://a.com/x/"].update(title="Acme Soil Meter 3-in-1"), "stores title beside an ASIN"),
    (lambda d: d.update(removed_boxes={"u": {"asin": "B0TEST0001", "image_url": "x"}}), "stores image_url beside an ASIN"),
])
def test_validate_rejects_amazon_product_content(change, expected):
    data = _valid()
    change(data)
    with pytest.raises(site.DataError) as err:
        site.validate(data)
    assert any(expected in p for p in err.value.problems), err.value.problems


def test_validate_allows_prices_away_from_asins_and_bare_asins():
    data = _valid()
    data["notes"].append({"slug": "n", "title": "n", "html": "Shoes cost about $140. " + "x" * 200 + " B0TEST0001 is linked."})
    data["fixes"].append({"url": "u", "changes": "box_updated=1 | B0TEST0001 (page); B0TEST0002 (search)"})
    assert site.validate(data) == []


def test_a_build_that_fails_its_checks_keeps_the_last_good_dashboard(repo, tmp_path):
    kw = repo(optional=False)
    out = tmp_path / "dist"
    site.build(out, **kw)
    good = (out / "data.json").read_text()
    (tmp_path / "docs" / "leak.md").write_text("# Leak\n\n![x](https://m.media-amazon.com/images/I/abc.jpg)\n")
    with pytest.raises(SystemExit) as err:
        site.build(out, **kw)
    assert "failed its checks" in str(err.value) and "Amazon image URL" in str(err.value)
    assert (out / "data.json").read_text() == good and (out / "index.html").exists()


def test_the_repository_build_passes_its_checks(tmp_path, monkeypatch):
    """The real latest report, as committed, builds and passes validate()."""
    monkeypatch.setattr(site, "repository_public", lambda slug: None)
    monkeypatch.chdir(ROOT)
    from ace import config
    data = site.build_data(config.load("sites.yaml"))
    assert isinstance(site.validate(data), list)
