"""Edit ledger (data/edits.csv) and Amazon short links (data/products/shortlinks.json).
No network: HTTP is a scripted fake session."""
import csv
import json

import pytest
import requests

from ace import cli, fixer, ledger, products, score, shortlinks
from ace.amazon import Item
from ace.config import Config, Site
from ace.page import Link, Page, parse
from ace.score import Row

TODAY = "2026-11-30"


# ---------- the ledger ----------

def _csv(path):
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def test_ledger_append_only(tmp_path):
    path = tmp_path / "edits.csv"
    first = [{"date": "2026-11-26", "site": "a.com", "url": "https://a.com/x/", "post_id": 1, "change": "box_added",
              "asins": ["B0AAAA0001", "B0AAAA0002"], "run": "2026-11-26", "detail": "fixed; box_added=1"}]
    assert ledger.record(path, first) == 1
    before = path.read_text()
    assert before.splitlines()[0] == ",".join(ledger.FIELDS)
    ledger.record(path, [{**first[0], "date": "2026-11-28", "change": "box_updated", "asins": "B0AAAA0003"}])
    after = path.read_text()
    assert after.startswith(before)  # earlier rows are never rewritten
    rows = ledger.load(path)
    assert [r["change"] for r in rows] == ["box_added", "box_updated"]
    assert rows[0]["asins"] == "B0AAAA0001 B0AAAA0002" and rows[0]["post_id"] == "1"
    assert ledger.record(path, []) == 0 and path.read_text() == after
    assert ledger.load(tmp_path / "missing.csv") == []


def test_rows_for_one_row_per_change_and_nothing_for_unsaved_statuses():
    rows = ledger.rows_for("a.com", "https://a.com/x/", 7, "fixed", "rel_added=2, box_added=1, no_matching_product=1 | B0AAAA0001 (page); B0AAAA0002 (search)",
                           "2026-11-28", day="2026-11-28")
    assert [(r["change"], r["asins"]) for r in rows] == [("rel_added", ""), ("box_added", "B0AAAA0001 B0AAAA0002")]
    assert ledger.rows_for("a.com", "u", 7, "live_unverified", "box_updated=1", "r", day="2026-11-28")[0]["change"] == "box_updated"
    assert ledger.rows_for("a.com", "u", 7, "saved_but_live_page_unchanged", "box_removed_no_product=1", "r", day="d",
                           remaining=["first_link_late"])[0]["detail"].endswith("still failing: first_link_late")
    for status in ("error", "site_unavailable", "would_change", "nothing_to_change_in_post_body", "aborted_would_shrink_post", "no_access"):
        assert ledger.rows_for("a.com", "u", 7, status, "box_removed_no_product=1", "r") == []
    assert ledger.rows_for("a.com", "u", 7, "restored_old_box", "old box put back", "r", day="d")[0]["change"] == "restored"
    assert ledger.rows_for("a.com", "u", 7, "box_removed_no_safe_place", "", "r", day="d")[0]["change"] == "box_removed"
    assert ledger.rows_for("a.com", "u", 7, "fixed", "", "r", day="d")[0]["change"] == "edited"
    assert ledger.parse_changes("ReadTimeout: HTTPSConnectionPool(host='x', port=443)") == {}


SITE = Site(domain="example.com", name="Example", tags=["ex-20"])
BODY = ('<p>Intro paragraph. ' + "word " * 200 + '</p><p><a href="https://www.amazon.com/dp/B000000001?tag=ex-20">Soil meter</a></p>'
        '<p>' + "more " * 50 + '</p>')


class FakeWP:
    store: dict = {}

    def __init__(self, domain, ua):
        pass

    def find(self, url, title=""):
        raw = FakeWP.store.get(url)
        return None if raw is None else {"kind": "posts", "id": 7, "link": url, "modified": "x", "raw": raw}

    def save(self, kind, post_id, content):
        url = next(iter(FakeWP.store))
        FakeWP.store[url] = content
        return content


def _wrap(body):
    return f"<html><head><title>Soil</title><meta name='description' content='d'></head><body><article>{body}</article></body></html>"


def test_fixer_run_appends_every_save_to_the_ledger(tmp_path, monkeypatch):
    url = "https://example.com/soil-guide/"
    FakeWP.store = {url: BODY}
    cfg = Config("ex", "www.amazon.com", [SITE], auto_fix=["rel", "disclosure"])
    page = parse(url, _wrap(BODY))
    page.status = 200
    rows = score.build_rows(cfg, {"example.com": [page]}, {}, {})
    monkeypatch.setattr(ledger, "today", lambda: TODAY)

    def verify(live_url, site):
        live = parse(url, _wrap(FakeWP.store[url]))
        live.status = 200
        return live

    edits = tmp_path / "data" / "edits.csv"
    kw = dict(backups=tmp_path / "b", pause=0, wp_factory=FakeWP, verify=verify, log=lambda *_: None, edits=edits)
    dry = fixer.run(cfg, rows, tmp_path / "2026-11-30", **kw)
    assert dry[0].status == "would_change" and not edits.exists()  # a dry run records nothing
    a = fixer.run(cfg, rows, tmp_path / "2026-11-30", apply=True, **kw)[0]
    assert a.status == "fixed"
    got = ledger.load(edits)
    assert [(r["date"], r["site"], r["url"], r["post_id"], r["change"], r["run"]) for r in got] == [
        (TODAY, "example.com", url, "7", "rel_added", "2026-11-30"), (TODAY, "example.com", url, "7", "disclosure_added", "2026-11-30")]
    again = fixer.run(cfg, rows, tmp_path / "2026-11-30", apply=True, **kw)[0]
    assert again.status == "nothing_to_change_in_post_body" and len(ledger.load(edits)) == 2


def test_box_rows_carry_the_asins_and_the_registry_keeps_the_first_placement(tmp_path, monkeypatch):
    reg = tmp_path / "boxes.json"
    row = Row(site=SITE, page=Page(url="https://example.com/x/", status=200, h1="X"), gsc=None)
    it = Item(asin="B0AAAA0001", title="Soil Meter", url="https://www.amazon.com/dp/B0AAAA0001?tag=ex-20", image="https://m.media-amazon.com/i.jpg")
    action = fixer.Action(row=row, fixes=["box"], post_id=7, products=[products.Product(it, "Soil Meter", "", "page")])
    monkeypatch.setattr(ledger, "today", lambda: "2026-11-26")
    fixer.record_box(reg, action, "2026-11-26")
    monkeypatch.setattr(ledger, "today", lambda: "2026-11-29")
    fixer.record_box(reg, action, "refresh-2026-11-29")
    rec = json.loads(reg.read_text())["https://example.com/x/"]
    assert (rec["placed"], rec["checked"], rec["run"]) == ("2026-11-26", "2026-11-29", "refresh-2026-11-29")
    assert ledger.mark_checked(reg, ["https://example.com/x/", "https://example.com/unknown/"], day="2026-11-30") == 1
    assert json.loads(reg.read_text())["https://example.com/x/"]["checked"] == "2026-11-30"


LOG_HEADER = "site,url,post_id,fixes,status,changes,still_failing_on_live_page\n"


def _backfill_tree(tmp_path):
    (tmp_path / "reports" / "2026-11-26").mkdir(parents=True)
    (tmp_path / "reports" / "2026-11-26" / "fix-log.csv").write_text(
        LOG_HEADER
        + "a.com,https://a.com/one/,11,box,fixed,box_added=1 | B0AAAA0001 (page),\n"
        + "a.com,https://a.com/two/,12,blocked box,fixed,blocked_links_repointed=2,\n"
        + "a.com,https://a.com/three/,13,box,box_removed_no_safe_place,,first_link_very_late\n"
        + "a.com,https://a.com/four/,14,box,restored_old_box,old box with Amazon search links put back from backup (removal rule fixed),\n"
        + "a.com,https://a.com/five/,15,box,error,\"ReadTimeout: HTTPSConnectionPool(host='a.com', port=443)\",\n"
        + "a.com,https://a.com/six/,16,box,site_unavailable,,\n")
    (tmp_path / "reports" / "refresh-2026-11-29").mkdir(parents=True)
    (tmp_path / "reports" / "refresh-2026-11-29" / "fix-log.csv").write_text(
        LOG_HEADER + "a.com,https://a.com/one/,11,box,saved_but_live_page_unchanged,box_updated=1 | B0AAAA0002 (search),first_link_late\n")
    (tmp_path / "reports" / "2026-11-27").mkdir(parents=True)
    (tmp_path / "reports" / "2026-11-27" / "fix-log.csv").write_text(LOG_HEADER)
    b = tmp_path / "backups" / "a.com"
    b.mkdir(parents=True)
    for name in ("11-2026-11-26.html", "12-2026-11-26.html", "11-2026-11-26-before-toc-repair.html", "99-2026-11-25.html", "notes.txt", "x.html"):
        (b / name).write_text("<p>old</p>")
    (tmp_path / "backups" / "2026-11-26").mkdir()
    (tmp_path / "backups" / "2026-11-26" / "theme.diff").write_text("diff")
    reg = tmp_path / "boxes.json"
    reg.write_text(json.dumps({"https://a.com/one/": {"site": "a.com", "post_id": 11, "run": "refresh-2026-11-29", "asins": ["B0AAAA0002"]},
                               "https://a.com/nine/": {"site": "a.com", "post_id": 99, "run": "2026-11-28", "asins": ["B0AAAA0009"]}}))
    return reg


def test_backfill(tmp_path):
    reg = _backfill_tree(tmp_path)
    edits = tmp_path / "edits.csv"
    added = ledger.backfill(edits, tmp_path / "reports", tmp_path / "backups", registry=reg)
    got = [(r["date"], r["url"], r["change"], r["asins"], r["run"]) for r in ledger.load(edits)]
    assert got == [
        ("2026-11-25", "https://a.com/nine/", "edited", "", "backup"),        # a backup with no log row; url from the registry
        ("2026-11-26", "https://a.com/four/", "restored", "", "2026-11-26"),
        ("2026-11-26", "https://a.com/one/", "box_added", "B0AAAA0001", "2026-11-26"),
        ("2026-11-26", "https://a.com/one/", "edited", "", "backup"),         # the separate "before-toc-repair" edit
        ("2026-11-26", "https://a.com/three/", "box_removed", "", "2026-11-26"),
        ("2026-11-26", "https://a.com/two/", "blocked_repointed", "", "2026-11-26"),
        ("2026-11-29", "https://a.com/one/", "box_updated", "B0AAAA0002", "refresh-2026-11-29"),
    ]
    assert len(added) == 7
    # Running it again adds nothing; existing rows are untouched.
    text = edits.read_text()
    assert ledger.backfill(edits, tmp_path / "reports", tmp_path / "backups", registry=reg) == [] and edits.read_text() == text
    boxes = json.loads(reg.read_text())
    assert (boxes["https://a.com/one/"]["placed"], boxes["https://a.com/one/"]["checked"]) == ("2026-11-26", "2026-11-29")
    assert (boxes["https://a.com/nine/"]["placed"], boxes["https://a.com/nine/"]["checked"]) == ("2026-11-28", "2026-11-28")
    assert boxes["https://a.com/one/"]["run"] == "refresh-2026-11-29"  # kept for compatibility


def test_backfill_skips_rows_the_live_hook_already_wrote(tmp_path):
    reg = _backfill_tree(tmp_path)
    edits = tmp_path / "edits.csv"
    ledger.record(edits, ledger.rows_for("a.com", "https://a.com/one/", 11, "saved_but_live_page_unchanged",
                                         "box_updated=1 | B0AAAA0002 (search)", "refresh-2026-11-29", day="2026-11-29"))
    ledger.backfill(edits, tmp_path / "reports", tmp_path / "backups", registry=reg)
    assert [r["change"] for r in ledger.load(edits) if r["date"] == "2026-11-29"] == ["box_updated"]


def test_cli_ledger_backfill(tmp_path, monkeypatch, capsys):
    _backfill_tree(tmp_path)
    (tmp_path / "sites.yaml").write_text("account_tag_prefix: ex\nsites:\n  - domain: a.com\n    tags: [ex-20]\n")
    (tmp_path / "data" / "products").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    cli.main(["ledger", "--backfill"])
    assert "7 rows added" in capsys.readouterr().out and len(ledger.load(tmp_path / "data" / "edits.csv")) == 7


# ---------- short links: resolving ----------

class R:
    def __init__(self, status, location=""):
        self.status_code, self.headers = status, ({"Location": location} if location else {})

    def close(self):
        pass


class FakeSession:
    """Answers HEAD and GET from a script: {url: (status, location) | exception} or {(method, url): ...}."""

    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def _answer(self, method, url, allow_redirects, timeout, headers):
        assert allow_redirects is False and timeout == 10 and headers["User-Agent"].startswith("ace-shortlink-check/")
        self.calls.append((method, url))
        answer = self.routes.get((method, url), self.routes.get(url))
        assert answer is not None, f"unexpected {method} {url}"
        if isinstance(answer, Exception):
            raise answer
        return R(*answer)

    def head(self, url, allow_redirects=True, timeout=None, headers=None):
        return self._answer("HEAD", url, allow_redirects, timeout, headers)

    def get(self, url, allow_redirects=True, timeout=None, headers=None, stream=False):
        return self._answer("GET", url, allow_redirects, timeout, headers)


def test_shortlink_two_hop_chain():
    s = FakeSession({"https://amzn.to/3abcDEF": (301, "https://a.co/d/xyz"),
                     "https://a.co/d/xyz": (302, "https://www.amazon.com/Soil-Meter/dp/B0AAAA0001/?tag=ex-20&linkCode=sl1")})
    e = shortlinks.resolve("https://amzn.to/3abcDEF", session=s, today=TODAY)
    assert e == {"status": "resolved", "asin": "B0AAAA0001", "tag": "ex-20", "final_host": "www.amazon.com", "checked": TODAY}
    assert [u for _, u in s.calls] == ["https://amzn.to/3abcDEF", "https://a.co/d/xyz"]  # Amazon's store itself is never fetched


def test_shortlink_head_refused_falls_back_to_get_and_relative_locations_resolve():
    s = FakeSession({("HEAD", "https://amzn.to/x"): (405, ""), ("GET", "https://amzn.to/x"): (301, "/y"),
                     "https://amzn.to/y": (301, "https://www.amazon.com/gp/product/B0AAAA0002?tag=ex-20")})
    e = shortlinks.resolve("https://amzn.to/x", session=s, today=TODAY)
    assert (e["status"], e["asin"], e["tag"]) == ("resolved", "B0AAAA0002", "ex-20")
    assert s.calls[:2] == [("HEAD", "https://amzn.to/x"), ("GET", "https://amzn.to/x")]


def test_shortlink_loop():
    s = FakeSession({"https://amzn.to/a": (301, "https://amzn.to/b"), "https://amzn.to/b": (302, "https://amzn.to/a")})
    e = shortlinks.resolve("https://amzn.to/a", session=s, today=TODAY)
    assert (e["status"], e["detail"]) == ("error", "redirect loop") and len(s.calls) == 2


def test_shortlink_too_many_hops():
    routes = {f"https://amzn.to/h{i}": (301, f"https://amzn.to/h{i + 1}") for i in range(10)}
    s = FakeSession(routes)
    e = shortlinks.resolve("https://amzn.to/h0", session=s, today=TODAY)
    assert e["status"] == "error" and "more than 6" in e["detail"] and len(s.calls) == 6


def test_shortlink_timeout():
    s = FakeSession({"https://amzn.to/slow": requests.exceptions.ReadTimeout("read timed out")})
    e = shortlinks.resolve("https://amzn.to/slow", session=s, today=TODAY)
    assert (e["status"], e["detail"]) == ("error", "timeout after 10 s")


@pytest.mark.parametrize("answer,detail", [
    ((503, ""), "HTTP 503"), ((429, ""), "HTTP 429"), ((403, ""), "HTTP 403"),
    (requests.exceptions.ProxyError("403 Forbidden"), "proxy refused: ProxyError"),
])
def test_shortlink_blocked(answer, detail):
    e = shortlinks.resolve("https://amzn.to/b", session=FakeSession({"https://amzn.to/b": answer}), today=TODAY)
    assert (e["status"], e["detail"], e["asin"], e["tag"]) == ("blocked", detail, "", "")


def test_shortlink_non_amazon_target():
    s = FakeSession({"https://amzn.to/n": (301, "https://example.org/deal?tag=ex-20")})
    e = shortlinks.resolve("https://amzn.to/n", session=s, today=TODAY)
    assert (e["status"], e["final_host"], e["asin"], e["tag"]) == ("not_amazon", "example.org", "", "")


def test_shortlink_missing_tag():
    s = FakeSession({"https://amzn.to/m": (301, "https://www.amazon.com/dp/B0AAAA0003")})
    e = shortlinks.resolve("https://amzn.to/m", session=s, today=TODAY)
    assert (e["status"], e["asin"], e["tag"]) == ("resolved", "B0AAAA0003", "")


def test_refresh_caches_rechecks_after_30_days_and_stops_when_blocked(tmp_path):
    path = tmp_path / "shortlinks.json"
    good = {"status": "resolved", "asin": "B0AAAA0001", "tag": "ex-20", "final_host": "www.amazon.com", "checked": "2026-11-20"}
    old = {**good, "asin": "B0AAAA0002", "checked": "2026-10-01"}
    shortlinks.save({"https://amzn.to/fresh": good, "https://amzn.to/old": old}, path)
    s = FakeSession({"https://amzn.to/old": (503, ""), "https://amzn.to/new": (301, "https://www.amazon.com/dp/B0AAAA0004?tag=ex-20")})
    slept = []
    counts = shortlinks.refresh(["https://amzn.to/fresh", "http://www.amzn.to/old/", "https://amzn.to/new", "https://www.amazon.com/dp/B0X"],
                                path, session=s, today=TODAY, log=lambda *a: None, sleep=slept.append)
    assert counts == {"fresh": 1, "blocked": 1, "skipped_after_block": 1}
    assert [u for _, u in s.calls] == ["https://amzn.to/old", "https://amzn.to/old"]  # HEAD, GET, then nothing more
    cache = json.loads(path.read_text())
    assert cache["https://amzn.to/old"] == old and "https://amzn.to/new" not in cache  # blocked never replaces a good entry
    # Next run (no longer blocked): the old one and the new one are checked, the fresh one is not.
    s = FakeSession({"https://amzn.to/old": (301, "https://www.amazon.com/dp/B0AAAA0005?tag=ex-20"),
                     "https://amzn.to/new": (301, "https://www.amazon.com/dp/B0AAAA0004?tag=ex-20")})
    counts = shortlinks.refresh(["https://amzn.to/fresh", "https://amzn.to/old", "https://amzn.to/new"], path, session=s, today=TODAY,
                                log=lambda *a: None, sleep=slept.append)
    assert counts == {"fresh": 1, "resolved": 2} and slept == [1.0]
    cache = json.loads(path.read_text())
    assert cache["https://amzn.to/old"]["asin"] == "B0AAAA0005" and cache["https://amzn.to/old"]["checked"] == TODAY
    assert set(cache["https://amzn.to/new"]) == {"status", "asin", "tag", "final_host", "checked"}  # ASIN and tag only, no Amazon content
    assert not shortlinks.due(cache["https://amzn.to/new"], "2026-12-29") and shortlinks.due(cache["https://amzn.to/new"], "2026-12-30")


# ---------- short links: what the audit, the box and the fixer do with them ----------

CACHE = {
    "https://amzn.to/own": {"status": "resolved", "asin": "B0SHRT0001", "tag": "ex-20", "final_host": "www.amazon.com", "checked": TODAY},
    "https://amzn.to/none": {"status": "resolved", "asin": "B0SHRT0002", "tag": "", "final_host": "www.amazon.com", "checked": TODAY},
    "https://amzn.to/other": {"status": "resolved", "asin": "B0SHRT0003", "tag": "someoneelse-20", "final_host": "www.amazon.com", "checked": TODAY},
    "https://amzn.to/sister": {"status": "resolved", "asin": "B0SHRT0004", "tag": "ex-other-20", "final_host": "www.amazon.com", "checked": TODAY},
    "https://amzn.to/away": {"status": "not_amazon", "asin": "", "tag": "", "final_host": "example.org", "checked": TODAY},
    "https://amzn.to/uk": {"status": "resolved", "asin": "B0SHRT0005", "tag": "ex-20", "final_host": "www.amazon.co.uk", "checked": TODAY},
}


@pytest.fixture
def cache_file(tmp_path, monkeypatch):
    path = tmp_path / "shortlinks.json"
    shortlinks.save(CACHE, path)
    monkeypatch.setattr(shortlinks, "CACHE", path)
    return path


def _short_page(*codes):
    page = Page(url="https://example.com/p/", status=200, words=400, text_len=1000, affiliate_notice=True, meta_description="d")
    page.links = [Link(href=f"https://amzn.to/{c}", kind="short", rel_ok=True) for c in codes]
    return page


@pytest.mark.parametrize("codes,expected", [
    (("own",), []),
    (("none",), ["short_link_untagged"]),
    (("other",), ["short_link_foreign_tag"]),
    (("sister",), ["short_link_foreign_tag"]),       # same account, another site's ID
    (("away", "unknown"), []),                        # not Amazon, or not resolved yet: nothing to say about tags
    (("none", "other", "own"), ["short_link_untagged", "short_link_foreign_tag"]),
])
def test_audit_reports_short_links_with_a_missing_or_foreign_tag(cache_file, codes, expected):
    cfg = Config("ex", "www.amazon.com", [SITE])
    issues, _ = score.page_issues(_short_page(*codes), SITE, cfg)
    assert "short_link" in issues
    assert [i for i in issues if i.startswith("short_link_")] == expected


def test_a_site_without_its_own_tags_accepts_any_tag_of_the_account(cache_file):
    bare = Site(domain="example.com", name="Example", tags=[])
    cfg = Config("ex", "www.amazon.com", [bare])
    assert "short_link_foreign_tag" not in score.page_issues(_short_page("sister"), bare, cfg)[0]
    assert "short_link_foreign_tag" in score.page_issues(_short_page("other"), bare, cfg)[0]


def test_new_findings_have_severity_action_and_text():
    from ace import report, site
    assert site.SEVERITY["short_link_untagged"] == site.SEVERITY["untagged_link"]
    assert site.SEVERITY["short_link_foreign_tag"] == site.SEVERITY["other_site_tag"]
    for code in ("short_link_untagged", "short_link_foreign_tag"):
        assert site.ACTION[code] and site.SHORT[code] and report.ISSUE_TEXT[code] and code in site.TO_FIX


def test_own_asins_include_products_behind_resolved_short_links(cache_file):
    body = ('<a href="https://amzn.to/own">a</a> <a href="https://www.amazon.com/dp/B0AAAA0001?tag=x">b</a>'
            ' <a href="https://amzn.to/away">c</a> <a href="https://amzn.to/unknown">d</a> <a href="https://amzn.to/own/">again</a>')
    assert products.own_asins(body) == ["B0SHRT0001", "B0AAAA0001"]
    page = _short_page("none", "away")
    page.links.insert(1, Link(href="https://www.amazon.com/dp/B0AAAA0001", kind="product", asin="B0AAAA0001"))
    assert products.own_asins(page) == ["B0SHRT0002", "B0AAAA0001"]
    assert products.own_asins(body, short_cache={}) == ["B0AAAA0001"]


def test_the_box_uses_the_article_s_own_product_behind_a_short_link(cache_file):
    class API:
        calls = 0

        def __init__(self):
            self.asked = []

        def get_items(self, asins, tag):
            self.asked.append(tuple(asins))
            return {a: Item(asin=a, title="Soil Moisture Meter", url=f"https://www.amazon.com/dp/{a}?tag={tag}",
                            image="https://m.media-amazon.com/i.jpg", available=True) for a in asins}

        def search(self, *a, **k):
            return []

    cfg = Config("ex", "www.amazon.com", [SITE], auto_fix=["box"])
    api = API()
    picker = products.Picker(api, {}, image_check=lambda url: True, log=lambda *a: None)
    row = Row(site=SITE, page=Page(url="https://example.com/p/", status=200, has_box=True), gsc=None)
    action = fixer.Action(row=row, fixes=["box"])
    post = "<p>" + "w " * 40 + '</p><h2>x</h2><p><a href="https://amzn.to/own">our pick</a></p>'
    new, counts = fixer.transform_post(cfg, action, post, picker)
    assert counts["box_added"] == 1 and api.asked == [("B0SHRT0001",)]
    assert [p.item.asin for p in action.products] == ["B0SHRT0001"] and 'data-asins="B0SHRT0001"' in new


def test_expansion_keeps_the_same_verified_tag_and_refuses_the_rest(cache_file):
    body = ('<a href="https://amzn.to/own" rel="sponsored">a</a> <a data-href="https://amzn.to/own" href=\'https://amzn.to/own/\'>b</a>'
            ' <a href="https://amzn.to/other">c</a> <a href="https://amzn.to/none">d</a> <a href="https://amzn.to/sister">e</a>'
            ' <a href="https://amzn.to/uk">f</a> <a href="https://amzn.to/away">g</a> <a href="https://amzn.to/unknown">h</a> https://amzn.to/own')
    new, expanded, left = shortlinks.expand(body, ["ex-20"], "www.amazon.com")
    assert (expanded, left) == (2, 6)
    assert new.count("https://www.amazon.com/dp/B0SHRT0001?tag=ex-20") == 2
    assert 'data-href="https://amzn.to/own"' in new and new.endswith(" https://amzn.to/own")  # attributes other than href, and text, are left
    for code in ("other", "none", "sister", "uk", "away", "unknown"):
        assert f'href="https://amzn.to/{code}"' in new


def test_expansion_refused_for_an_unverified_tag(cache_file):
    body = '<a href="https://amzn.to/own">a</a>'
    assert shortlinks.expand(body, [], "www.amazon.com") == (body, 0, 1)            # the site has no verified tag
    assert shortlinks.expand(body, ["ex-ph-20"], "www.amazon.com") == (body, 0, 1)  # the link's tag is not the site's


def test_expand_short_is_a_fixer_fix_that_is_off_unless_listed(cache_file):
    url = "https://example.com/p/"
    body = "<p>" + "w " * 300 + '<a href="https://amzn.to/own" rel="sponsored nofollow">x</a></p><p>As an Amazon Associate, Example earns from qualifying purchases.</p>'
    page = parse(url, _wrap(body))
    page.status = 200
    cfg = Config("ex", "www.amazon.com", [SITE], auto_fix=["rel", "blocked", "box", "disclosure"])
    rows = score.build_rows(cfg, {"example.com": [page]}, {}, {})
    assert "short_link" in rows[0].issues and fixer.plan(cfg, rows) == []
    assert "expand_short" not in fixer.FIXES and "expand_short" not in cli.config.load("sites.yaml").auto_fix
    cfg.auto_fix.append("expand_short")
    [action] = fixer.plan(cfg, rows)
    assert action.fixes == ["expand_short"]
    new, counts = fixer.transform_post(cfg, action, body)
    assert counts == {"short_links_expanded": 1} and 'href="https://www.amazon.com/dp/B0SHRT0001?tag=ex-20"' in new
    assert ledger.rows_for("example.com", url, 7, "fixed", "short_links_expanded=1", "r", day=TODAY)[0]["change"] == "short_expanded"


def test_cli_resolve_short_reads_the_latest_audit(tmp_path, monkeypatch, capsys):
    from ace import report
    (tmp_path / "sites.yaml").write_text("account_tag_prefix: ex\nsites:\n  - domain: example.com\n    tags: [ex-20]\n  - domain: b.com\n")
    page = _short_page("x1", "x2")
    page.links.append(Link(href="https://www.amazon.com/dp/B0AAAA0001", kind="product"))
    other = Page(url="https://b.com/", status=200, links=[Link(href="https://amzn.to/b1", kind="short")])
    report.save_audit(tmp_path / "reports" / "2026-11-28", {"example.com": [page], "b.com": [other]}, {})
    monkeypatch.chdir(tmp_path)
    seen = []
    monkeypatch.setattr(shortlinks, "refresh", lambda urls: seen.append(urls) or {"resolved": len(urls)})
    cli.main(["resolve-short", "--site", "example.com", "--out", str(tmp_path / "reports" / "2026-11-30")])
    assert seen == [["https://amzn.to/x1", "https://amzn.to/x2"]] and "resolved 2" in capsys.readouterr().out
