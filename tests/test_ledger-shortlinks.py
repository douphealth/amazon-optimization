"""Edit ledger (data/edits.csv)."""
import csv
import json

from ace import cli, fixer, ledger, products, score
from ace.amazon import Item
from ace.config import Config, Site
from ace.page import Page, parse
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
