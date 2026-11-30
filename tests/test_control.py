"""The remote control plane, engine side: the purge queue (ace/purgequeue.py) and the single-page
commands the dashboard's buttons run through .github/workflows/control.yml (`ace check-url`,
`ace fix --url`, `ace withdraw`, `ace submit --url`, `ace purge-queue`). No network: pages,
WordPress and IndexNow are stand-ins."""
from __future__ import annotations

import functools
import json
from pathlib import Path

import pytest

from ace import cli, fixer, indexnow, products, purgequeue
from ace.amazon import Item
from ace.page import Page, parse

ROOT = Path(__file__).resolve().parents[1]
URL = "https://example.com/best-trowels/"
SITES = ("account_tag_prefix: ex\ndefault_tag: ex-20\nauto_fix: [rel, box, disclosure]\nbox_min_clicks: 0\n"
         "sites:\n  - domain: example.com\n    name: Example\n    tags: [ex-20]\n    cloudflare_zone: zone-ex\n"
         "  - domain: other.org\n    name: Other\n")
LOG_HEAD = "site,url,post_id,fixes,status,changes,still_failing_on_live_page\n"


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "sites.yaml").write_text(SITES)
    for k in ("AMAZON_CREATORS_CREDENTIAL_ID", "AMAZON_CREATORS_CREDENTIAL_SECRET", "INDEXNOW_KEY", "ACE_REQUESTED_BY"):
        monkeypatch.delenv(k, raising=False)
    return tmp_path


def _box() -> str:
    item = Item(asin="B0TROWEL01", title="Garden Trowel", url="https://www.amazon.com/dp/B0TROWEL01?tag=ex-20",
                image="https://m.media-amazon.com/B0TROWEL01.jpg", available=True)
    return products.render([products.Product(item, "Garden Trowel", "", "search")], "trowels", "Example")


def _html(body: str) -> str:
    return f"<html><head><title>Best Trowels</title></head><body><article><h1>Best Trowels</h1>{body}</article></body></html>"


def _live(body_of):
    """crawl.audit_url stand-in: the live page parsed from what `body_of(url)` returns."""
    def fetch(url, site):
        page = parse(url, _html(body_of(url)))
        page.status = 200
        return page
    return fetch


# ---------------------------------------------------------------- ace check-url

@pytest.mark.parametrize("url,ok", [
    ("https://example.com/best-trowels/", True),
    ("https://www.example.com/a/?x=1", True),
    ("https://EXAMPLE.com/a/", True),
    ("http://example.com/a/", False),            # not https
    ("https://evil.com/example.com/", False),    # another host
    ("https://example.com.evil.com/", False),
    ("https://user@example.com/", False),        # user info
    ("https://example.com:8443/", False),        # a port
    ("https://example.com/a b", False),          # whitespace
    ("https://example.com/$(id)'", False),       # a quote
    ("https://example.com/\n", False),
    ("javascript:alert(1)", False),
    ("", False),
])
def test_check_url_accepts_only_https_pages_of_sites_in_sites_yaml(project, url, ok, capsys):
    if ok:
        cli.main(["check-url", url])
        assert capsys.readouterr().out.startswith("ok:")
    else:
        with pytest.raises(SystemExit) as exc:
            cli.main(["check-url", url])
        assert exc.value.code not in (0, None)


def test_single_page_commands_refuse_other_sites(project):
    for argv in (["fix", "--url", "https://evil.com/x/"], ["withdraw", "--url", "http://example.com/x/"],
                 ["submit", "--url", "https://evil.com/"], ["purge-queue", "--url", "https://evil.com/"]):
        with pytest.raises(SystemExit) as exc:
            cli.main(argv)
        assert "sites.yaml" in str(exc.value.code) or "https://" in str(exc.value.code), argv


# ---------------------------------------------------------------- the purge queue

def test_purge_queue_from_log_takes_unseen_saves_with_the_right_marker(project):
    log = project / "reports" / "2026-11-30" / "fix-log.csv"
    log.parent.mkdir(parents=True)
    log.write_text(LOG_HEAD +
                   f"example.com,{URL},1,box,live_stale_cache,box_added=1 | B0X (search),\n"
                   "example.com,https://example.com/b/,2,box,fixed,box_added=1,\n"
                   "example.com,https://example.com/c/,3,box,live_unverified,box_withdrawn_by_plan=1,\n"
                   "example.com,https://example.com/d/,4,box,live_stale_cache,box_removed_no_product=1,\n"
                   "other.org,https://other.org/e/,5,rel,live_stale_cache,rel_added=2,\n"
                   "example.com,https://example.com/f/,6,box,live_stale_cache,box_updated=1,\n")
    cli.main(["purge-queue", "--from-log", str(log)])
    entries = purgequeue.load()
    by_url = {e["url"]: e for e in entries}
    assert set(by_url) == {URL, "https://example.com/c/", "https://example.com/d/", "https://other.org/e/", "https://example.com/f/"}
    assert by_url[URL]["expect"] == "data-ace-box" and by_url["https://example.com/f/"]["expect"] == "data-ace-box"
    assert by_url["https://example.com/c/"]["expect"] == "!data-ace-box" == by_url["https://example.com/d/"]["expect"]
    assert by_url["https://other.org/e/"]["expect"] == ""      # no box involved: purge and check it loads
    assert by_url[URL]["zone"] == "zone-ex" and "zone" not in by_url["https://other.org/e/"]
    assert all(e["run"] == "2026-11-30" and e["saved"].endswith("Z") for e in entries)
    # the same log again (a re-run step) adds nothing and keeps the first `saved`
    before = (project / "data" / "purge-queue.json").read_text()
    cli.main(["purge-queue", "--from-log", str(log)])
    assert (project / "data" / "purge-queue.json").read_text() == before
    # a missing log (nothing saved) is not an error
    cli.main(["purge-queue", "--from-log", str(project / "reports" / "nope" / "fix-log.csv")])


def test_purge_queue_keeps_one_entry_per_url_and_the_last_300():
    old = [{"url": f"https://example.com/p{i}/", "expect": "", "saved": f"2026-11-01T00:{i // 60:02d}:{i % 60:02d}Z", "run": "a"}
           for i in range(299)]
    newer = {"url": "https://example.com/p0", "expect": "!data-ace-box", "saved": "2026-11-30T00:00:00Z", "run": "b"}
    out = purgequeue.combine(old, [newer, {"url": "https://example.com/x/", "expect": "", "saved": "2026-11-30T00:00:01Z", "run": "b"}])
    assert len(out) == 300 and out[-2] == newer and out[-1]["url"] == "https://example.com/x/"
    assert [e["url"] for e in out].count("https://example.com/p0/") == 0  # superseded by the newer save of the same page
    out = purgequeue.combine(out, [{"url": "https://example.com/y/", "expect": "", "saved": "2026-11-30T00:00:02Z", "run": "b"}])
    assert len(out) == 300 and out[0]["url"] == "https://example.com/p2/"  # the oldest falls off


def test_purge_queue_url_takes_its_marker_from_the_box_registry(project):
    reg = project / "data" / "products" / "boxes.json"
    reg.parent.mkdir(parents=True)
    reg.write_text(json.dumps({URL: {"asins": ["B0X"], "site": "example.com"},
                               "https://example.com/gone/": {"asins": ["B0Y"], "site": "example.com", "withdrawn_by_plan": "r"}}))
    cli.main(["purge-queue", "--url", "https://www.example.com/best-trowels", "--url", "https://example.com/gone/",
              "--url", "https://example.com/plain/", "--run", "control-1"])
    by_url = {e["url"]: e["expect"] for e in purgequeue.load()}
    # the address is spelled as the registry spells it
    assert by_url == {URL: "data-ace-box", "https://example.com/gone/": "!data-ace-box", "https://example.com/plain/": ""}


def test_purge_queue_git_merge_driver_keeps_both_sides(tmp_path):
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    purgequeue.save([{"url": "https://example.com/1/", "expect": "", "saved": "2026-11-30T01:00:00Z", "run": "x"}], a)
    purgequeue.save([{"url": "https://example.com/2/", "expect": "", "saved": "2026-11-30T02:00:00Z", "run": "y"},
                     {"url": "https://example.com/1/", "expect": "data-ace-box", "saved": "2026-11-30T03:00:00Z", "run": "y"}], b)
    assert purgequeue.main(["merge", str(tmp_path / "base"), str(a), str(b)]) == 0
    merged = purgequeue.load(a)
    assert [(e["url"], e["run"]) for e in merged] == [("https://example.com/2/", "y"), ("https://example.com/1/", "y")]
    (tmp_path / "bad.json").write_text("{not json")
    assert purgequeue.main(["merge", "x", str(tmp_path / "bad.json"), str(b)]) == 1
    attributes = (ROOT / ".gitattributes").read_text().splitlines()
    assert "data/purge-queue.json merge=ace-purge-queue" in attributes
    assert "ace.purgequeue merge" in (ROOT / "tools" / "push.sh").read_text()


# ---------------------------------------------------------------- ace fix --url

def test_fix_url_limits_the_run_to_that_page_and_rebuilds_its_registered_box(project, monkeypatch):
    reg = project / "data" / "products" / "boxes.json"
    reg.parent.mkdir(parents=True)
    reg.write_text(json.dumps({URL: {"asins": ["B0X"], "site": "example.com"}, "https://example.com/other/": {"asins": ["B0Y"], "site": "example.com"}}))
    monkeypatch.setenv("AMAZON_CREATORS_CREDENTIAL_ID", "id")
    monkeypatch.setenv("AMAZON_CREATORS_CREDENTIAL_SECRET", "secret")
    monkeypatch.setattr(cli.crawl, "audit_url", _live(lambda u: "<p>" + "w " * 40 + "</p>" + _box()))
    seen = {}

    def run(cfg, rows, out, **kw):
        seen.update(rows=[r.page.url for r in rows], known=set(kw["picker"].known), apply=kw["apply"], out=out)
        return []
    monkeypatch.setattr(cli.fixer, "run", run)
    cli.main(["fix", "--apply", "--url", "https://example.com/best-trowels", "--out", "reports/control-2026-11-30"])
    assert seen["rows"] == [URL]   # just that page, spelled as the registry spells it
    assert URL not in seen["known"] and "https://example.com/other/" in seen["known"]  # its box is rebuilt now
    assert seen["apply"] and seen["out"] == Path("reports/control-2026-11-30")


def test_fix_url_fails_loudly_when_the_page_cannot_be_saved(project, monkeypatch):
    monkeypatch.setattr(cli.crawl, "audit_url", _live(lambda u: '<p><a href="https://www.amazon.com/dp/B0X?tag=ex-20">x</a></p>'))

    class Locked:
        def __init__(self, domain, ua):
            pass

        def find(self, url, title=""):
            from ace.wp import NoAccess
            raise NoAccess("no WP_AUTH_EXAMPLE_COM")
    monkeypatch.setattr(cli.fixer, "run", functools.partial(fixer.run, wp_factory=Locked, backups=project / "bk", log=lambda *a: None))
    with pytest.raises(SystemExit) as exc:
        cli.main(["fix", "--apply", "--url", URL, "--out", str(project / "reports" / "control-x")])
    assert "no_access" in str(exc.value.code)


# ---------------------------------------------------------------- ace withdraw

class _WP:
    store: dict = {}

    def __init__(self, domain, ua):
        pass

    def find(self, url, title=""):
        raw = _WP.store.get(url)
        return None if raw is None else {"kind": "posts", "id": 11, "link": url, "modified": "", "raw": raw}

    def save(self, kind, post_id, content):
        url = next(iter(_WP.store))
        _WP.store[url] = content
        return content


def _withdraw_setup(project, monkeypatch):
    plan = project / "data" / "products" / "plan.json"
    plan.parent.mkdir(parents=True)
    plan.write_text(json.dumps({"example.com/best-trowels": {"url": URL, "box": True, "why": "reviewed", "topic": "trowels",
                                                              "picks": [{"keywords": "garden trowel"}]},
                                "example.com/keep": {"url": "https://example.com/keep/", "box": True, "why": "x", "topic": "", "picks": []}},
                               indent=1) + "\n")
    reg = project / "data" / "products" / "boxes.json"
    reg.write_text(json.dumps({URL: {"asins": ["B0TROWEL01"], "site": "example.com"}}))
    raw = "<p>" + "Trowel words. " * 60 + "</p>" + _box() + "<h2>More</h2><p>end</p>"
    _WP.store = {URL: raw}
    monkeypatch.setattr(cli.crawl, "audit_url", _live(lambda u: _WP.store[URL]))

    def verify(url, site):
        page = parse(url, _html(_WP.store[URL]))
        page.status = 200
        return page, _html(_WP.store[URL])
    monkeypatch.setattr(cli.fixer, "run", functools.partial(fixer.run, wp_factory=_WP, verify=verify, backups=project / "backups",
                                                          log=lambda *a: None, pause=0))
    monkeypatch.setattr(fixer.time, "sleep", lambda s: None)
    return plan, reg, raw


def test_withdraw_dry_run_changes_nothing(project, monkeypatch, capsys):
    plan, reg, raw = _withdraw_setup(project, monkeypatch)
    before = plan.read_text()
    cli.main(["withdraw", "--url", URL, "--out", str(project / "reports" / "control-1")])
    assert plan.read_text() == before and _WP.store[URL] == raw
    out = capsys.readouterr().out
    assert "would be set" in out and "would_change" in out and "dry run" in out


def test_withdraw_apply_marks_the_plan_and_takes_the_box_down_without_amazon(project, monkeypatch):
    plan, reg, raw = _withdraw_setup(project, monkeypatch)
    monkeypatch.setenv("ACE_REQUESTED_BY", "owner@example.com")
    cli.main(["withdraw", "--apply", "--url", "https://www.example.com/best-trowels", "--out", str(project / "reports" / "control-1")])
    entry = json.loads(plan.read_text())["example.com/best-trowels"]
    assert entry["box"] is False and entry["withdrawn"] is True and entry["why"] == "removed from the dashboard by owner@example.com"
    assert entry["topic"] == "trowels" and entry["picks"]   # the rest of the reviewed entry is kept
    assert json.loads(plan.read_text())["example.com/keep"]["box"] is True
    assert plan.read_text().endswith("}\n")
    assert 'data-ace-box="' not in _WP.store[URL] and "Trowel words." in _WP.store[URL]
    assert json.loads(reg.read_text())[URL]["withdrawn_by_plan"] == "control-1"
    log = (project / "reports" / "control-1" / "fix-log.csv").read_text()
    assert "box_withdrawn_by_plan=1" in log
    # a later weekly run's picker reads the withdrawal from the plan and never places the box again
    assert products.load_plan()["example.com/best-trowels"].withdrawn


def test_withdraw_reports_a_page_wordpress_does_not_know(project, monkeypatch):
    _withdraw_setup(project, monkeypatch)
    _WP.store = {"https://example.com/elsewhere/": "x"}
    monkeypatch.setattr(cli.crawl, "audit_url", _live(lambda u: "<p>" + "w " * 40 + "</p>" + _box()))
    with pytest.raises(SystemExit) as exc:
        cli.main(["withdraw", "--apply", "--url", URL, "--out", str(project / "reports" / "control-1")])
    assert "not_in_wordpress" in str(exc.value.code)


# ---------------------------------------------------------------- ace submit --url

def test_submit_url_sends_just_that_page_even_when_unchanged(project, monkeypatch, tmp_path):
    monkeypatch.setattr(cli.crawl, "audit_url", _live(lambda u: "<p>Same text as last time.</p>"))
    rows = cli._rows_for_urls(cli.config.load("sites.yaml"), [URL, "https://example.com/two/"])
    state = project / "data" / "indexnow"
    state.mkdir(parents=True)
    (state / "example.com.json").write_text(json.dumps({"submitted": {r.page.url: indexnow.fingerprint(r) for r in rows}}))
    posts = []
    monkeypatch.setenv("INDEXNOW_KEY", "k" * 32)
    monkeypatch.setattr(indexnow, "key_file_ok", lambda host, key, get=None: True)
    real_run = indexnow.run
    monkeypatch.setattr(indexnow, "run", lambda *a, **kw: real_run(*a, post=lambda url, json, **k: posts.append(json) or type("R", (), {"status_code": 200})(), **kw))
    cli.main(["submit", "--apply", "--url", URL, "--out", str(project / "reports" / "control-1")])
    assert [p["urlList"] for p in posts] == [[URL]]   # unchanged, sent anyway; the other page is not
    # the normal run still skips it: nothing changed
    batches, _ = indexnow.plan(rows, state)
    assert all(not b.urls for b in batches)


def test_submit_url_fails_for_a_page_that_is_not_submittable_or_without_a_key(project, monkeypatch):
    monkeypatch.setattr(cli.crawl, "audit_url", _live(lambda u: "<p>x</p>"))
    with pytest.raises(SystemExit) as exc:   # no INDEXNOW_KEY
        cli.main(["submit", "--apply", "--url", URL, "--out", str(project / "r")])
    assert "no_key" in str(exc.value.code)

    def gone(url, site):
        return Page(url=url, status=404)
    monkeypatch.setattr(cli.crawl, "audit_url", gone)
    monkeypatch.setenv("INDEXNOW_KEY", "k" * 32)
    with pytest.raises(SystemExit) as exc:
        cli.main(["submit", "--apply", "--url", URL, "--out", str(project / "r")])
    assert "not submittable" in str(exc.value.code)
