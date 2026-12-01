"""Regression tests for the write-path sweep: a damaged fingerprint file found before (or during) a
run, rollback of a post found by the title fallback, verifying a box taken down, and the ledger's
name for a plan withdrawal. Everything here is offline."""
import json

import pytest

from ace import fixer, ledger, products, rollback, saves, score
from ace.config import Config, Site
from ace.page import Page, parse
from ace.score import Row
from ace.wp import WordPress
from tests.test_products import FakeAPI, FakeWP, chosen_products
from tests.test_transform import PAGE, SITE, URL, WP, _saved, boxed_post, live

URL2 = "https://example.com/compost-guide/"


def _fingerprints(tmp_path):
    return tmp_path / "data" / "products" / "saved-fingerprints.json"


def _rows(cfg, raws):
    pages = []
    for url, raw in raws.items():
        page = parse(url, PAGE.format(raw))
        page.status = 200
        pages.append(page)
    return score.build_rows(cfg, {"example.com": pages}, {}, {})


def _run(tmp_path, raws, wp_factory=WP, apply=True):
    WP.store, WP.ids, WP.saves = dict(raws), {URL2: 8}, []
    cfg = Config("papalex", "www.amazon.com", [SITE], auto_fix=["rel"])
    return fixer.run(cfg, _rows(cfg, raws), tmp_path / "reports" / "2026-11-30", apply=apply, backups=tmp_path / "backups",
                     pause=0, wp_factory=wp_factory, verify=live({"visitor": lambda: "", "busted": None}), log=lambda *_: None)


# ---------- 0: a damaged fingerprint file never lets a live save go unrecorded ----------

def test_a_damaged_fingerprint_file_stops_the_run_before_any_live_save(tmp_path):
    path = _fingerprints(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text('<<<<<<< ours\n{"a": 1}\n=======\n{"b": 2}\n>>>>>>> theirs\n')  # a merge left conflict markers
    with pytest.raises(saves.Unreadable):
        _run(tmp_path, {URL: boxed_post()})
    assert WP.saves == [] and not (tmp_path / "backups").exists()
    assert path.read_text().startswith("<<<<<<<")  # never overwritten
    # A dry run writes nothing, so it still plans.
    assert [a.status for a in _run(tmp_path, {URL: boxed_post()}, apply=False)] == ["would_change"]


def test_a_fingerprint_file_damaged_mid_run_stops_further_saves_and_keeps_the_fix_log(tmp_path):
    path = _fingerprints(tmp_path)

    class Damaging(WP):
        def save(self, kind, post_id, content):
            stored = super().save(kind, post_id, content)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("[not, json")  # damaged by another process after the run started
            return stored

    acts = _run(tmp_path, {URL: boxed_post(), URL2: boxed_post()}, wp_factory=Damaging)
    assert WP.saves == [7]  # one live save, then no more
    assert ledger.saved(acts[0].status)
    assert acts[1].status == "left_for_next_run_fingerprints_unreadable"
    assert (tmp_path / "reports" / "2026-11-30" / "fix-log.csv").exists()


# ---------- 1: rollback reaches a post the slug lookup misses ----------

def test_rollback_finds_a_post_the_slug_lookup_misses_by_its_saved_id(tmp_path):
    raw, cfg, registry = _saved(tmp_path)

    class CustomPermalinks(WP):
        asked: list = []

        def find(self, url, title=""):
            return None  # the URL is not the post's slug

        def find_by_id(self, post_id, url):
            CustomPermalinks.asked.append(post_id)
            return super().find(url)

    kw = dict(backups=tmp_path / "backups", registry=registry, wp_factory=CustomPermalinks, today="2026-11-30")
    result = rollback.rollback(cfg, URL, apply=True, **kw)
    assert result.status == "restored" and CustomPermalinks.asked == [7] and WP.saves == [7, 7]


class _Resp:
    def __init__(self, status, body=None):
        self.status_code, self.body, self.url = status, body, "https://example.com/wp-json/x"

    def json(self):
        return self.body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class _Session:
    def __init__(self, routes):
        self.routes, self.asked, self.headers = routes, [], {}

    def get(self, url, params=None, timeout=None):
        self.asked.append(url.rsplit("/v2/", 1)[1])
        return self.routes.get(self.asked[-1], _Resp(404, {"code": "rest_post_invalid_id"}))


def test_find_by_id_tries_posts_then_pages_and_checks_the_url():
    page = {"id": 7, "link": "https://example.com/garden/soil-guide/", "modified": "x", "status": "publish",
            "content": {"raw": "<p>body</p>"}}
    session = _Session({"pages/7": _Resp(200, page)})
    wp = WordPress("example.com", "ua", session=session)
    found = wp.find_by_id(7, "https://example.com/garden/soil-guide/")
    assert found["kind"] == "pages" and found["id"] == 7 and found["raw"] == "<p>body</p>"
    assert session.asked == ["posts/7", "pages/7"]
    assert wp.find_by_id(7, "https://example.com/other/") is None  # another URL: never the post to restore
    assert WordPress("example.com", "ua", session=_Session({})).find_by_id(7, URL) is None


# ---------- 2: a box taken down is verified as gone, not as an added box ----------

def _withdraw(tmp_path, live_html):
    site = Site(domain="example.com", name="Example", tags=["ex-20"])
    cfg = Config(account_tag_prefix="ex", marketplace="www.amazon.com", sites=[site], auto_fix=["box"], default_tag="papalex-20")
    url = "https://example.com/fat-burners/"
    pk = products.Picker(FakeAPI(), {"example.com/fat-burners": products.PlanEntry(url=url, box=False, withdrawn=True)},
                         image_check=lambda u: True, log=lambda *a: None)
    pk.known = pk.registered = {url}
    raw = "<p>Short article.</p>" + products.render(chosen_products(), "x", "Example") + "<h2>x</h2><p>More.</p>"

    class OnePost(FakeWP):
        def find(self, u, title=""):
            return {"kind": "posts", "id": 7, "link": u, "modified": "", "raw": raw}

    def verify(u, s):
        body = live_html(raw)
        page = parse(u, body)
        page.status = 200
        return page, body

    edits = tmp_path / "edits.csv"
    acts = fixer.run(cfg, [Row(site=site, page=Page(url=url, status=200, has_box=True), gsc=None)], tmp_path / "r", apply=True,
                     picker=pk, registry=tmp_path / "boxes.json", backups=tmp_path / "bk", wp_factory=OnePost, pause=0,
                     verify=verify, log=lambda *a: None, edits=edits)
    return acts[0], edits


def test_a_withdrawn_box_that_is_gone_from_the_live_page_is_fixed(tmp_path):
    action, edits = _withdraw(tmp_path, lambda raw: "<p>Short article.</p><h2>x</h2><p>More.</p>")
    assert "box_withdrawn_by_plan=1" in action.detail
    assert action.status == "fixed" and action.remaining == []  # no Amazon links left is the point, not a failure
    assert [r["change"] for r in ledger.load(edits)] == ["box_removed"]


def test_a_withdrawn_box_still_on_the_live_page_is_not_fixed(tmp_path):
    action, _ = _withdraw(tmp_path, lambda raw: raw)  # the cache-busted copy too: the save did not take
    assert action.status == "saved_but_live_page_unchanged" and action.remaining == ["old_box_still_live"]


# ---------- 3: the ledger names a plan withdrawal a box removal ----------

def test_the_ledger_records_a_plan_withdrawal_as_a_box_removal():
    rows = ledger.rows_for("example.com", URL, 7, "fixed", "box_withdrawn_by_plan=1", "2026-11-30", day="2026-11-30")
    assert [r["change"] for r in rows] == ["box_removed"]
    rows = ledger.rows_for("example.com", URL, 7, "fixed", "box_withdrawn_by_plan=1, disclosure_added=1", "2026-11-30", day="2026-11-30")
    assert sorted(r["change"] for r in rows) == ["box_removed", "disclosure_added"]
    assert json.dumps(rows)  # plain rows, ready for the CSV
