"""Dashboard build: data.json checks, optional signal files present and absent, the refresh-folder
fix, and the browser smoke test on fixtures. Everything is offline: no test reaches a website."""
from __future__ import annotations

import csv
import json
import re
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
        # The other affiliate programs: the reviewed programs file and the inventory (ace/affiliates.py).
        (data / "affiliates").mkdir()
        (data / "affiliates" / "programs.yaml").write_text(
            "programs:\n"
            "  - {name: Writesonic, domain: writesonic.com, id_param: via, link: 'https://writesonic.com?via=alexios32',\n"
            "     brand: Writesonic, sites: [example.com], status: active, checked: '2026-11-30'}\n"
            "  - {name: Frase, domain: frase.io, id_param: via, link: 'https://www.frase.io/?via=alexios70',\n"
            "     brand: 'Frase(?:\\.io)?', sites: [example.com], status: dead, checked: '2026-12-07'}\n")
        (data / "affiliates" / "inventory.json").write_text(json.dumps({
            "generated": "2026-11-30", "source": "reports/2026-11-26/audit.json",
            "programs": [{"name": "Writesonic", "domain": "writesonic.com", "status": "active", "links": 2, "pages": 1, "sites": ["example.com"],
                          "ids": {"via=alexios32": 2}, "missing_sponsored": 1, "mention_pages": 1, "allowed_sites": ["example.com"]}],
            "networks": [{"name": "clickbank", "links": 1, "pages": 1, "sites": ["other.org"], "ids": {"tid=X": 1}, "missing_sponsored": 1}],
            "pages": {"https://example.com/a/": [["Writesonic", "https://writesonic.com?via=alexios32", True],
                                                 ["Writesonic", "https://writesonic.com?via=alexios32", False]],
                      "https://other.org/d/": [["clickbank", "https://x.hop.clickbank.net/?tid=X", False]]},
            "mentions": {"https://example.com/b/": ["Writesonic"]},
            "check": {"date": "2026-12-07", "results": {"Writesonic": {"result": "blocked"}, "Frase": {"result": "dead"}}}}))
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
    assert (data["alerts"], data["health"], data["lift"], data["affiliates"]) == (None, None, None, None)
    assert data["edits"] == [] and data["removed_boxes"] == {} and data["action_packs"] == []
    assert all(s["onelink"] == {"checked": False, "state": "", "pages": 0, "native_ads": 0, "native_ads_tags": [], "legacy_widgets": [],
                                "broken": 0, "script_problems": [], "config": None} for s in data["sites"])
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
    assert one["config"] == {"ad_instance_id": "abc123", "global_earning": False, "regional_tags": {"uk": "me-21"}, "verified": "2026-11-29"}
    assert data["sites"][1]["onelink"]["config"] is None
    aff = data["affiliates"]
    assert [(p["name"], p["status"], p["links"], p["missing_sponsored"], p["mention_pages"], p["check"]) for p in aff["programs"]] == [
        ("Writesonic", "active", 2, 1, 1, "blocked"), ("Frase", "dead", 0, 0, 0, "dead")]  # programs.yaml decides the list and status
    assert aff["networks"][0]["name"] == "clickbank" and "ids" not in aff["networks"][0]
    assert aff["pages"]["https://other.org/d/"] == [["clickbank", "https://x.hop.clickbank.net/?tid=X", False]]
    assert (aff["generated"], aff["checked"], aff["mentions"]) == ("2026-11-30", "2026-12-07", {"https://example.com/b/": ["Writesonic"]})
    # the daily refresh's change is the page's latest; the weekly one is older
    fix = data["fixes"][0]
    assert (fix["url"], fix["source"], fix["date"], fix["report"]) == ("https://example.com/c/", "daily refresh", "2026-11-27", "refresh-2026-11-27")
    assert site.validate(data) == []


def test_last_refresh_reaches_the_dashboard(repo, tmp_path):
    kw = repo(optional=False)
    assert site.build_data(**kw)["last_refresh"] is None
    (tmp_path / "data" / "last-refresh.json").write_text(json.dumps({"run_number": 2, "url": "https://github.com/o/r/actions/runs/2", "event": "schedule",
        "workflow": "Daily product box refresh", "finished": "2026-11-30T14:34:34+00:00", "refresh": "success", "did_work": True}))
    data = site.build_data(**kw)
    assert data["last_refresh"] == {"finished": "2026-11-30T14:34:34+00:00", "url": "https://github.com/o/r/actions/runs/2", "event": "schedule",
                                    "result": "success", "did_work": True}
    assert site.validate(data) == []
    (tmp_path / "data" / "last-refresh.json").write_text("{broken")
    assert site.build_data(**kw)["last_refresh"] is None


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



def test_the_host_build_command_fails_when_data_fails_its_checks(tmp_path):
    """package.json's build (what Cloudflare Pages runs) must exit non-zero on a validation error,
    so the host keeps serving the last good deployment."""
    import os
    import shutil
    import subprocess
    if not shutil.which("sh"):
        pytest.skip("no POSIX shell")
    script = json.loads((ROOT / "package.json").read_text())["scripts"]["build"]
    (tmp_path / "sites.yaml").write_text("sites:\n  - domain: example.com\n")
    _write_csv(tmp_path / "reports" / "2026-11-26" / "pages.csv", PAGES_HEAD,
               [["example.com", "https://example.com/a/", 200, 1, 0.1, "me-20", "", "", "", 0, ""]])
    (tmp_path / "docs").mkdir()
    env = {**os.environ, "PYTHONPATH": str(ROOT), "PIP_NO_INDEX": "1", "PIP_DISABLE_PIP_VERSION_CHECK": "1"}
    ok = subprocess.run(["sh", "-c", script], cwd=tmp_path, capture_output=True, text=True, timeout=300, env=env)
    assert ok.returncode == 0 and (tmp_path / "dist" / "data.json").exists(), ok.stdout + ok.stderr
    (tmp_path / "docs" / "leak.md").write_text("# Leak\n\nhttps://m.media-amazon.com/images/I/abc.jpg\n")
    bad = subprocess.run(["sh", "-c", script], cwd=tmp_path, capture_output=True, text=True, timeout=300, env=env)
    assert bad.returncode != 0 and "failed its checks" in bad.stderr, bad.stdout + bad.stderr
    assert "leak" not in (tmp_path / "dist" / "data.json").read_text()  # the previous output is untouched

# ---------- app.js: nothing reads D before data.json has loaded ----------

JS_KEYWORDS_BEFORE_REGEX = {"return", "typeof", "case", "in", "of", "void", "delete", "throw", "else", "new", "instanceof", "yield", "await"}


def js_code_only(js: str) -> str:
    """The script with comments, string text, template text and regex literals blanked out (same
    length, newlines kept). Template ${...} expressions stay, since they run."""
    out = list(js)
    i, n = 0, len(js)
    stack: list[str] = []  # "brace" or "tpl" for each open { in code

    def blank(a, b):
        for k in range(a, b):
            if out[k] != "\n":
                out[k] = " "

    def template(k):  # k is just after an opening backtick or the } closing a ${...}; returns (resume at, opened ${)
        start = k
        while k < n:
            if js[k] == "\\":
                k += 2
                continue
            if js[k] == "`":
                blank(start, k)
                return k + 1, False
            if js[k] == "$" and k + 1 < n and js[k + 1] == "{":
                blank(start, k)
                return k + 2, True
            k += 1
        blank(start, n)
        return n, False

    def regex_allowed(k):
        j = k - 1
        while j >= 0 and out[j] in " \t\r\n":
            j -= 1
        if j < 0 or out[j] in "(,=:[!&|?{};+-*%<>~^":
            return True
        word = re.search(r"([A-Za-z_$][\w$]*)$", "".join(out[max(0, j - 11):j + 1]))
        return bool(word and word.group(1) in JS_KEYWORDS_BEFORE_REGEX)

    while i < n:
        c = js[i]
        if c == "/" and js[i + 1:i + 2] == "/":
            j = js.find("\n", i)
            j = n if j < 0 else j
            blank(i, j)
            i = j
        elif c == "/" and js[i + 1:i + 2] == "*":
            j = js.find("*/", i + 2)
            j = n if j < 0 else j + 2
            blank(i, j)
            i = j
        elif c in "'\"":
            j = i + 1
            while j < n and js[j] != c:
                j += 2 if js[j] == "\\" else 1
            blank(i + 1, j)
            i = j + 1
        elif c == "`":
            i, opened = template(i + 1)
            if opened:
                stack.append("tpl")
        elif c == "/" and regex_allowed(i):
            k, in_class = i + 1, False
            while k < n:
                ch = js[k]
                if ch == "\\":
                    k += 2
                    continue
                if ch == "[":
                    in_class = True
                elif ch == "]":
                    in_class = False
                elif ch == "/" and not in_class:
                    break
                k += 1
            blank(i + 1, k)
            i = k + 1
        elif c == "{":
            stack.append("brace")
            i += 1
        elif c == "}":
            if stack and stack.pop() == "tpl":
                i, opened = template(i + 1)
                if opened:
                    stack.append("tpl")
            else:
                i += 1
        else:
            i += 1
    return "".join(out)


def top_level_d_reads(js: str) -> list[str]:
    """Statements directly inside the script's outer function that read D.something while the
    script loads, i.e. not inside a function or an arrow function. A heuristic, not a parser:
    a statement is flagged when D. (or D[ / D?.) comes before any => or function keyword in it."""
    code = js_code_only(js)
    start = code.index("{") + 1  # the body of the outer (() => { ... })()
    found, depth, paren, stmt_start = [], 0, 0, start
    d_read = re.compile(r"(?<![\w$.])D\s*(?:\.|\?\.|\[)")
    fn = re.compile(r"=>|\bfunction\b")

    def check(a, b):
        text = code[a:b]
        stripped = text.strip()
        if not stripped or stripped.startswith(("function", "async function")):
            return
        m = d_read.search(text)
        if m and not fn.search(text[:m.start()]):
            line = code.count("\n", 0, a + m.start()) + 1
            found.append(f"line {line}: {js.splitlines()[line - 1].strip()[:120]}")

    for k in range(start, len(code)):
        c = code[k]
        if c == "{":
            depth += 1
        elif c == "}":
            if depth == 0:  # the end of the outer function
                check(stmt_start, k)
                break
            depth -= 1
            if depth == 0 and paren == 0 and code[stmt_start:k].strip().startswith(("function", "async function")):
                check(stmt_start, k + 1)
                stmt_start = k + 1
        elif c in "([":
            paren += 1
        elif c in ")]":
            paren -= 1
        elif c == ";" and depth == 0 and paren == 0:
            check(stmt_start, k)
            stmt_start = k + 1
    return found


def test_the_top_level_d_scan_finds_reads_and_ignores_functions():
    bad = ('(() => {\n"use strict";\nlet D;\nconst a = D.sites.length;\nconst f = () => D.sites;\nfunction g() { return D.pages; }\n'
           'const re = /[{"]/g, s = "D.not code {", t = `x ${D.notes.length} y`;\nh.after = route => D.x;\n'
           'fetch("x").then(d => { D = d; D.y; });\nconst q = x / 2, r = D?.z;\n})();\n')
    assert [f.split(":")[0] for f in top_level_d_reads(bad)] == ["line 4", "line 7", "line 10"]


def test_app_js_reads_no_data_at_load_time():
    js = (site.ASSETS / "app.js").read_text()
    assert top_level_d_reads(js) == []


def test_app_js_defaults_cover_every_section_the_build_writes(repo):
    js = (site.ASSETS / "app.js").read_text()
    block = re.search(r"const DEFAULTS = \{(.*?)\};", js, re.S).group(1)
    defaults = set(re.findall(r"(\w+):", block))
    data = site.build_data(**repo(optional=True))
    assert set(data) <= defaults, set(data) - defaults
    assert set(dashdata.REQUIRED) | set(dashdata.OPTIONAL) <= defaults


# ---------- in a real browser ----------

def _browser():
    """(node, NODE_PATH) when Node.js and Playwright are installed, else skip."""
    import shutil
    import subprocess
    node = shutil.which("node")
    roots = [ROOT / "node_modules"]
    if shutil.which("npm"):
        roots.insert(0, Path(subprocess.run(["npm", "root", "-g"], capture_output=True, text=True).stdout.strip()))
    found = next((r for r in roots if (r / "playwright").exists()), None)
    if not node or not found:
        pytest.skip("Node.js with Playwright is not installed")
    return node, str(found)


def _serve_and_run(folder: Path, script: Path, *args: str):
    import functools
    import http.server
    import os
    import subprocess
    import threading
    node, node_path = _browser()

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(folder)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        return subprocess.run([node, str(script), f"http://127.0.0.1:{server.server_port}", *args], capture_output=True, text=True,
                              timeout=240, env={**os.environ, "NODE_PATH": node_path, "NODE_NO_WARNINGS": "1"})
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("optional", [False, True], ids=["without-optional-files", "with-optional-files"])
def test_smoke_on_fixture(repo, tmp_path, optional):
    _browser()
    out = site.build(tmp_path / "dist", **repo(optional=optional))
    result = _serve_and_run(out, ROOT / "tests" / "dashboard_smoke.cjs")
    assert result.returncode == 0, result.stdout + result.stderr


def _rewrite(out: Path, data: dict) -> None:
    """Write changed dashboard data back as the build lays it out: data.json and the parts it names."""
    first, files = site.split_data(data)
    for old in out.glob("data-*.json"):
        old.unlink()
    (out / "data.json").write_text(json.dumps(first))
    for name, text in files.items():
        (out / name).write_text(text)


def test_smoke_on_a_data_file_from_before_the_optional_sections(repo, tmp_path):
    """A data.json written by an older build (one file with no parts, no optional sections, sites
    without newer fields) still renders: the defaults fill every gap."""
    _browser()
    out = site.build(tmp_path / "dist", **repo(optional=False))
    data = site.read_built(out)
    for old in out.glob("data-*.json"):
        old.unlink()
    for key in ("alerts", "health", "lift", "edits", "removed_boxes", "action_packs", "product_boxes", "box_plan", "trend", "last_run", "affiliates"):
        data.pop(key, None)
    for s in data["sites"]:
        for key in ("onelink", "trend", "sitemaps", "ga_sources", "coverage", "history"):
            s.pop(key, None)
    (out / "data.json").write_text(json.dumps(data))
    result = _serve_and_run(out, ROOT / "tests" / "dashboard_smoke.cjs")
    assert result.returncode == 0, result.stdout + result.stderr


ISOLATION = r"""
const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch(); const p = await b.newPage();
  await p.route('https://api.github.com/**', r => r.fulfill({ status: 200, contentType: 'application/json', body: '{"workflow_runs":[]}' }));
  const out = {};
  for (const hash of ['', '#/today', '#/overview', '#/activity', '#/results']) {
    await p.goto('about:blank'); await p.goto(process.argv[2] + '/' + hash); await p.waitForSelector('h1');
    out[hash || 'home'] = { h1: await p.textContent('h1'), errors: await p.$$eval('.card.error', e => e.map(x => x.textContent)),
                                cards: await p.$$eval('section.card, a.card', e => e.length) };
  }
  console.log(JSON.stringify(out)); await b.close();
})().catch(e => { console.error(e); process.exit(1); });
"""


def test_one_broken_card_does_not_blank_the_view(repo, tmp_path):
    """Data that breaks a card (a search trend without its series, an unreadable lift record) shows
    that card's inline error; the rest of the view still renders."""
    _browser()
    out = site.build(tmp_path / "dist", **repo(optional=True))
    data = site.read_built(out)
    data["trend"] = {"dates": ["2026-11-01", "2026-11-02"]}  # no google/bing series: the chart card throws
    data["lift"]["edits"].append(None)  # an unreadable lift record (in its lazily loaded part): the cards that list lift records throw
    _rewrite(out, data)
    script = tmp_path / "isolation.cjs"
    script.write_text(ISOLATION)
    result = _serve_and_run(out, script)
    assert result.returncode == 0, result.stderr
    seen = json.loads(result.stdout.strip().splitlines()[-1])
    home, today, overview, activity = seen["home"], seen["#/today"], seen["#/overview"], seen["#/activity"]
    assert home["h1"] == "Command Center" and home["cards"] >= 3 and home["errors"] == [], home
    assert today["h1"] == "Today" and today["cards"] >= 3 and today["errors"] == [], today
    assert overview["h1"] == "Overview" and overview["cards"] >= 6, overview
    assert sorted(e.split(":")[0].strip() for e in overview["errors"]) == ["Search clicks per day"], overview["errors"]
    assert activity["h1"] == "Activity" and activity["cards"] > 3, activity
    # Indexed lift lookup ignores malformed records; unaffected activity rows now render normally.
    assert activity["errors"] == [], activity["errors"]
    # Results lists the lift records, so it is the view that says one of them cannot be read.
    results = seen["#/results"]
    assert results["h1"] == "Results" and results["cards"] >= 3, results
    assert sorted(e.split(":")[0].strip() for e in results["errors"]) == ["After the edits"], results["errors"]


def test_smoke_fails_on_a_broken_card(repo, tmp_path):
    """The smoke test is not satisfied by an inline error card: CI must notice a broken card."""
    _browser()
    out = site.build(tmp_path / "dist", **repo(optional=True))
    data = json.loads((out / "data.json").read_text())
    data["trend"] = {"dates": ["2026-11-01"]}
    (out / "data.json").write_text(json.dumps(data))
    result = _serve_and_run(out, ROOT / "tests" / "dashboard_smoke.cjs")
    assert result.returncode == 1 and "error card on overview: Search clicks per day" in result.stderr, result.stdout + result.stderr


def test_ci_runs_the_browser_smoke_test_with_pinned_actions():
    import yaml
    flow = yaml.safe_load((ROOT / ".github" / "workflows" / "dashboard.yml").read_text())
    steps = flow["jobs"]["smoke"]["steps"]
    uses = [st["uses"] for st in steps if "uses" in st]
    assert uses and all(re.fullmatch(r"[\w-]+/[\w-]+@[0-9a-f]{40}", u) for u in uses), uses
    runs = "\n".join(st.get("run", "") for st in steps)
    assert "playwright install --with-deps chromium" in runs and "python -m ace site" in runs
    assert "node tests/dashboard_smoke.cjs" in runs and "pytest -q tests/test_dashboard.py" in runs
    assert flow["permissions"] == {"contents": "read"}


# ---------- a fast first screen: data.json split into parts, content-named assets, headers ----------

def _first(out: Path) -> dict:
    return json.loads((out / "data.json").read_text())


def test_data_json_keeps_the_first_screen_and_names_its_parts(repo, tmp_path):
    kw = repo(optional=True)
    out = site.build(tmp_path / "dist", **kw)
    first = _first(out)
    assert set(first["parts"]) == set(site.PARTS)  # every big section is a part when the build has it
    assert not set(site.PARTS) & set(first) and "intelligence" not in first
    assert first["sites"] and first["attention"] and first["alerts"] and first["today_summary"]  # the first screen
    assert first["revenue_summary"]["tags"] is not None  # commission state for the Command Center, never a guessed figure
    # each site's own detail (trends, history, GA sources, sitemaps...) is a part; its headline numbers stay
    assert not any(set(site.SITE_DETAIL) & set(s) for s in first["sites"]) and all("google_clicks_28" in s for s in first["sites"])
    files = {k: json.loads((out / name).read_text()) for k, name in first["parts"].items()}
    assert "leaders" not in files["intelligence"] and files["intelligence"]["portfolio"]
    assert set(files["site_detail"]) == {s["domain"] for s in first["sites"]}
    for key, name in first["parts"].items():
        assert re.fullmatch(r"data-[a-z-]+\.[0-9a-f]{8}\.json", name), name
        text = (out / name).read_text()
        assert name.split(".")[1] == site._short_hash(text.encode()), name  # named by content
    # Put back together, the parts give exactly the data the build checked.
    assert site.read_built(out) == json.loads(json.dumps(site.build_data(**kw)))


def test_the_repository_first_screen_is_a_small_part_of_its_data(monkeypatch):
    """On the committed report the first download is a small share of the data (it was all of it)."""
    monkeypatch.setattr(site, "repository_public", lambda slug: None)
    monkeypatch.chdir(ROOT)
    from ace import config
    first, files = site.split_data(site.build_data(config.load("sites.yaml")))
    size = len(json.dumps(first, separators=(",", ":")).encode())
    assert size * 5 < size + sum(len(t.encode()) for t in files.values()), size
    assert size < site.FIRST_LOAD_BUDGET, f"data.json is {size} bytes, over the {site.FIRST_LOAD_BUDGET} byte first-load budget"


def test_split_data_round_trips_whatever_order_the_parts_come_in():
    """intelligence, leaders and site_detail are put back together in any order (as app.js does)."""
    data = {"generated": "2026-12-01", "sites": [{"domain": "a.com", "name": "A", "trend": {"dates": []}, "history": [], "google_clicks_28": 3},
                                                 {"domain": "b.com", "name": "B", "google_clicks_28": None}],
            "intelligence": {"portfolio": {"score": 1}, "leaders": {"ctr": []}}, "pages": [], "affiliates": None}
    first, files = site.split_data(json.loads(json.dumps(data)))
    assert first["sites"] == [{"domain": "a.com", "name": "A", "google_clicks_28": 3}, {"domain": "b.com", "name": "B", "google_clicks_28": None}]
    assert "affiliates" in first and first["affiliates"] is None and "affiliates" not in first["parts"]  # empty stays inline
    by_key = {k: json.loads(files[name]) for k, name in first["parts"].items()}
    assert by_key["site_detail"] == {"a.com": {"trend": {"dates": []}, "history": []}, "b.com": {}}
    assert by_key["intelligence"] == {"portfolio": {"score": 1}} and by_key["leaders"] == {"ctr": []}
    # read_built: the same data back, leaders inside intelligence and the detail inside each site
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        (out / "data.json").write_text(json.dumps({**first, "parts": dict(reversed(list(first["parts"].items())))}))
        for name, text in files.items():
            (out / name).write_text(text)
        assert site.read_built(out) == data


def test_a_section_the_build_left_empty_stays_in_data_json(repo, tmp_path):
    out = site.build(tmp_path / "dist", **repo(optional=False))
    first = _first(out)
    assert first["lift"] is None and "lift" not in first["parts"]
    assert "pages" in first["parts"] and "pages" not in first
    assert site.read_built(out)["lift"] is None


def test_app_js_knows_every_part_and_defaults_data_json(repo):
    js = (site.ASSETS / "app.js").read_text()
    work = re.findall(r'"(\w+)"', re.search(r"^const WORK = \[(.*?)\];$", js, re.M).group(1))
    needs = re.search(r"^const NEEDS = \{(.*?)\};$", js, re.M).group(1)
    named = set(work) | set(re.findall(r'"(\w+)"', needs))
    assert named == set(site.PARTS), named ^ set(site.PARTS)  # every part is loaded by some view, and only parts
    views = set(re.findall(r"(\w+): ", needs))
    assert views <= set(re.search(r"^const VIEWS = \{ (.*?) \};$", js, re.M).group(1).split(", "))
    block = re.search(r"const DEFAULTS = \{(.*?)\};", js, re.S).group(1)
    first, _ = site.split_data(site.build_data(**repo(optional=True)))
    assert set(first) <= set(re.findall(r"(\w+):", block))


def test_four_workspaces_hold_every_view_and_keep_every_address():
    """The primary navigation is four workspaces; each view (and so each old #/<view> address) is a
    sub-tab of exactly one of them. The views themselves and their route names are unchanged."""
    js = (site.ASSETS / "app.js").read_text()
    views = re.search(r"^const VIEWS = \{ (.*?) \};$", js, re.M).group(1).split(", ")
    assert {"today", "money", "overview", "site", "pages", "queue", "findings", "activity", "notes", "controls"} <= set(views)
    block = re.search(r"^const WORKSPACES = \[\n(.*?)\n\];$", js, re.M | re.S).group(1)
    spaces = re.findall(r'\["(\w+)", "([^"]+)", "\w+", \[(.*?)\]\]', block)
    assert [(k, label) for k, label, _ in spaces] == [("command", "Command Center"), ("opportunities", "Opportunities"),
                                                       ("autopilot", "Autopilot"), ("results", "Results")]
    held = [v for _, _, inner in spaces for v in re.findall(r'"(\w+)"', inner)]
    assert sorted(held) == sorted(v for v in views if v != "site") and len(held) == len(set(held))  # each view once; a site page sits in the Command Center
    nav = dict(re.findall(r'\["(\w+)", "([^"]+)"\]', re.search(r"^const NAV = \[(.*)\];$", js, re.M).group(1)))
    assert set(nav) == set(views) - {"site"}
    assert 'location.hash.replace(/^#\\/?/, "") || "command"' in js  # the default address is the Command Center
    # tabs: roles, aria-selected, a roving tab stop, and the arrow keys
    assert 'role="tab"' in js and 'aria-selected="${selected}"' in js and 'tabindex="${focusable ? 0 : -1}"' in js
    assert '"ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"' in js
    page = (site.ASSETS / "index.html").read_text()
    assert '<div id="subnav"></div><div id="view" role="tabpanel"' in page


def test_command_center_never_shows_unmeasured_commission_as_a_number():
    """Commission is a dollar figure only from current Associates exports; otherwise it says unknown."""
    js = (site.ASSETS / "app.js").read_text()
    body = re.search(r"^function commissionTile\(\) \{\n(.*?)\n\}$", js, re.M | re.S).group(1)
    assert 'const CURRENT_REVENUE = ["measured", "measured_zero"];' in js
    assert body.count('"Unknown"') >= 3 and "moneyUsd(amount)" in body and "CURRENT_REVENUE.includes(v.state)" in body
    assert 'basis("measured", "Measured")' in body and "partial" in body


def test_revenue_summary_keeps_states_and_never_invents_earnings():
    from datetime import date
    from ace import associates
    summary = {"tags": {"a-20": {"sources": {"clicks": "r.csv", "earnings": "r.csv"}, "clicks": 10, "earnings": 4.5,
                                 "period_end": "2026-12-10"}}}
    states = associates.revenue_states(summary, {"a.com": ["a-20"], "b.com": ["b-20"]}, today=date(2026, 12, 13))
    out = site._revenue_summary(states)
    assert out["tags"]["a-20"]["state"] == "measured" and out["tags"]["a-20"]["earnings"] == 4.5
    assert out["tags"]["b-20"]["state"] == "missing" and out["tags"]["b-20"]["earnings"] is None  # unknown, never $0
    assert set(out) == {"as_of", "stale_days", "tags"}


def test_assets_are_named_by_content_and_the_page_has_no_inline_script(repo, tmp_path):
    out = site.build(tmp_path / "dist", **repo(optional=False))
    page = (out / "index.html").read_text()
    for name in site.HASHED:
        stem, ext = name.rsplit(".", 1)
        [built] = [p for p in out.iterdir() if re.fullmatch(rf"{stem}\.[0-9a-f]{{8}}\.{ext}", p.name)]
        assert built.read_bytes() == (site.ASSETS / name).read_bytes()
        assert built.name.split(".")[1] == site._short_hash(built.read_bytes())
        assert f'"{built.name}"' in page and f'"{name}"' not in page
        assert not (out / name).exists()
    # The Content-Security-Policy allows no inline script: none in the page, no inline event handler anywhere.
    assert not re.search(r"<script(?![^>]*\bsrc=)", page, re.I)
    for text in (page, (site.ASSETS / "app.js").read_text()):
        assert not re.search(r"""\son[a-z]+\s*=\s*["']""", text, re.I)
        assert "javascript:" not in text


def test_a_build_with_an_asset_missing_from_index_html_fails(repo, tmp_path, monkeypatch):
    assets = tmp_path / "assets"
    import shutil
    shutil.copytree(site.ASSETS, assets)
    (assets / "index.html").write_text((assets / "index.html").read_text().replace('src="theme.js"', 'src="other.js"'))
    monkeypatch.setattr(site, "ASSETS", assets)
    with pytest.raises(SystemExit) as err:
        site.build(tmp_path / "dist", **repo(optional=False))
    assert "theme.js" in str(err.value) and not (tmp_path / "dist").exists()


def _header_blocks(text: str) -> dict[str, list[str]]:
    blocks, path = {}, None
    for line in text.splitlines():
        if line and not line[0].isspace():
            path = line.strip()
            blocks[path] = []
        elif line.strip():
            blocks[path].append(line.strip())
    return blocks


def test_headers_keep_only_content_named_assets_and_set_the_policy(repo, tmp_path):
    out = site.build(tmp_path / "dist", **repo(optional=True))
    blocks = _header_blocks((out / "_headers").read_text())
    every = blocks.pop("/*")
    assert "Cache-Control: private, no-store" in every and f"Content-Security-Policy: {site.CSP}" in every
    assert "X-Frame-Options: DENY" in every and "X-Robots-Tag: noindex, nofollow" in every
    hashed = sorted("/" + p.name for p in out.iterdir() if re.fullmatch(r"(app|theme)\.[0-9a-f]{8}\.(js|css)", p.name))
    assert sorted(blocks) == hashed and len(hashed) == len(site.HASHED)  # nothing else, no JSON, no HTML
    for path, lines in blocks.items():
        assert lines == ["! Cache-Control", "Cache-Control: private, max-age=31536000, immutable"], path


def test_the_policy_is_the_same_in_headers_the_middleware_and_the_gateway():
    mw = (ROOT / "functions" / "_middleware.js").read_text()
    decl = re.search(r"^export const CSP = (.*?);$", mw, re.M | re.S).group(1)
    assert "".join(re.findall(r'"([^"]*)"', decl)) == site.CSP
    assert site.IMMUTABLE in mw
    worker = (ROOT / "infra" / "gateway" / "worker.js").read_text()
    assert re.search(r"import \{[^}]*\bcacheControl\b[^}]*\bCSP\b[^}]*\} from \"\./_middleware\.mjs\"", worker)
    policy = dict(d.strip().split(" ", 1) for d in site.CSP.split(";"))
    assert policy["script-src"] == "'self'" and policy["object-src"] == "'none'" and policy["frame-ancestors"] == "'none'"
    # The dashboard's own requests: its address and the GitHub API, nothing else.
    js = (site.ASSETS / "app.js").read_text()
    hosts = set(re.findall(r"fetch\(\s*[`\"'](https://[^/`\"']+)", js))
    assert hosts <= {"https://api.github.com"} and "https://api.github.com" in policy["connect-src"]


LAZY = r"""
const { chromium } = require('playwright');
(async () => {
  const base = process.argv[2], out = {};
  const b = await chromium.launch(); const p = await b.newPage();
  await p.route('https://api.github.com/**', r => r.fulfill({ status: 200, contentType: 'application/json', body: '{"workflow_runs":[]}' }));
  const errors = []; p.on('pageerror', e => errors.push(e.message));
  let json = []; p.on('request', r => { if (/\.json$/.test(new URL(r.url()).pathname)) json.push(new URL(r.url()).pathname.slice(1)); });
  const done = () => p.waitForSelector('#view:not([aria-busy])', { timeout: 15000 });
  for (const hash of ['#/controls', '#/findings', '#/notes', '']) {
    json = []; await p.goto('about:blank'); await p.goto(base + '/' + hash); await p.waitForSelector('h1'); await done();
    out[hash || 'today'] = { json: json.slice(), h1: await p.textContent('h1'), errors: await p.$$eval('.card.error', e => e.length) };
  }
  // A part that cannot be loaded: an error card with a retry button, then the view once it loads.
  let fail = true;
  await p.route('**/data-pages.*.json', r => (fail ? r.fulfill({ status: 500, body: 'no' }) : r.continue()));
  await p.goto('about:blank'); await p.goto(base + '/#/pages'); await p.waitForSelector('h1'); await done();
  out.failed = { h1: await p.textContent('h1'), error: await p.textContent('.card.error').catch(() => ''), retry: !!(await p.$('[data-retry]')) };
  fail = false; await p.click('[data-retry]'); await done();
  out.retried = { rows: await p.$$eval('tr.row[data-open]', e => e.length), errors: await p.$$eval('.card.error', e => e.length) };
  // The drawer opened before the pages are in: it loads them, then shows the page.
  await p.goto('about:blank'); await p.goto(base + '/#/controls'); await done();
  const url = await p.evaluate(() => fetch('data.json').then(r => r.json()).then(d => fetch(d.parts.pages)).then(r => r.json()).then(rows => rows[0][1]));
  await p.evaluate(u => { const a = document.createElement('a'); a.href = '#'; a.dataset.open = u; a.textContent = 'x'; document.querySelector('#view').append(a); a.click(); }, url);
  await p.waitForSelector('#drawer:not([hidden]) #dr-queries', { timeout: 15000 });
  out.drawer = await p.textContent('#drawer h2');
  console.log(JSON.stringify({ ...out, pageErrors: errors })); await b.close();
})().catch(e => { console.error(e); process.exit(1); });
"""


def test_views_load_only_the_parts_they_need_and_recover_from_a_failed_load(repo, tmp_path):
    _browser()
    out = site.build(tmp_path / "dist", **repo(optional=True))
    parts = _first(out)["parts"]
    script = tmp_path / "lazy.cjs"
    script.write_text(LAZY)
    result = _serve_and_run(out, script)
    assert result.returncode == 0, result.stdout + result.stderr
    seen = json.loads(result.stdout.strip().splitlines()[-1])
    work = sorted(parts[k] for k in ("pages", "edits", "fixes", "lift", "product_boxes", "box_plan"))
    assert seen["#/controls"]["json"] == ["data.json"] and seen["#/controls"]["h1"] == "Controls"
    assert seen["#/notes"]["json"] == ["data.json", parts["notes"]] and seen["#/notes"]["h1"] == "Notes"
    assert seen["#/findings"]["json"][0] == "data.json" and parts["notes"] not in seen["#/findings"]["json"]
    assert seen["today"]["json"] == ["data.json"]  # the Command Center renders from data.json alone (today_summary, revenue_summary)
    assert seen["today"]["h1"] == "Command Center"
    assert all(v["errors"] == 0 for k, v in seen.items() if k.startswith("#/") or k == "today"), seen
    assert seen["failed"]["h1"] == "Pages" and "could not be loaded" in seen["failed"]["error"] and seen["failed"]["retry"], seen
    assert seen["retried"]["rows"] > 0 and seen["retried"]["errors"] == 0, seen
    assert seen["drawer"] == "/a/" and seen["pageErrors"] == [], seen


def test_alerts_carry_only_the_pages_the_dashboard_links(tmp_path):
    """Alerts ride on the first load: keep the linked pages, count the rest."""
    from ace import dashdata
    urls = [f"https://a.com/{i}/" for i in range(30)]
    (tmp_path / "alerts.json").write_text(json.dumps({"generated": "2026-12-15", "alerts": [
        {"key": "dropped:a.com", "severity": "warning", "title": "t", "body": "b", "urls": urls}]}))
    a = dashdata.load_alerts(tmp_path)["alerts"][0]
    assert a["urls"] == urls[:dashdata.ALERT_URLS] and a["urls_total"] == 30
