"""The purge queue's markers (ace/purgequeue.py) tell the fresh page from the cached old one.

The gateway Worker (infra/gateway/worker.js, checked by infra/gateway/worker.test.mjs) purges each
queued page and fetches it as a visitor would: an entry counts as fresh when the page carries its
`expect` marker. A marker the old page carries too proves nothing; one the new page cannot carry
reports a good save as stale forever.
"""
from __future__ import annotations

from pathlib import Path

from ace import fixes, products, purgequeue
from ace.amazon import Item
from ace.page import parse

ROOT = Path(__file__).resolve().parent.parent
LOG_HEAD = "site,url,post_id,fixes,status,changes,still_failing_on_live_page\n"


def _engine_box(*asins: str) -> str:
    picked = [products.Product(Item(asin=a, title=f"Item {a}", url=f"https://www.amazon.com/dp/{a}?tag=ex-20",
                                    image=f"https://m.media-amazon.com/{a}.jpg", available=True), f"Item {a}", "", "search")
              for a in asins]
    return products.render(picked, "trowels", "Example")


def _shows(html: str, expect: str) -> bool:
    """The Worker's check (worker.js shows())."""
    if not expect:
        return True
    return expect[1:] not in html if expect.startswith("!") else expect in html


def test_an_updated_box_is_checked_by_its_new_products_not_by_a_marker_the_old_box_has_too():
    old_page = f"<p>Intro</p>{_engine_box('B0OLD00001', 'B0OLD00002')}"
    new_page = f"<p>Intro</p>{_engine_box('B0NEW00001', 'B0NEW00002')}"
    expect = purgequeue.expect_for("box_updated=1 | B0NEW00001 (page); B0NEW00002 (search)")
    assert expect == 'data-asins="B0NEW00001,B0NEW00002"'
    assert _shows(new_page, expect) and not _shows(old_page, expect)
    assert _shows(old_page, purgequeue.MARKER)   # what the old marker checked: the stale copy passed it
    # the program list after the products is not read as products
    assert purgequeue.expect_for("box_updated=1 | B0NEW00001 (page) | programs: Frase") == 'data-asins="B0NEW00001"'


def test_a_hand_written_or_text_box_is_checked_by_the_class_every_box_carries():
    curated = sorted((ROOT / "boxes").glob("*/*.html"))
    assert curated, "the repository's hand-written boxes"
    expect = purgequeue.expect_for("box_added=1, rel_added=2")
    assert expect == purgequeue.BOX_CLASS_MARKER
    for path in curated:
        box = path.read_text()
        assert _shows(box, expect) and not _shows(box, purgequeue.MARKER), path.name
    assert _shows(fixes.BOX_DIV, expect) and not _shows(fixes.BOX_DIV, purgequeue.MARKER)
    assert parse("https://example.com/a/", f"<html><body>{fixes.BOX_DIV}</body></html>").has_box  # the same test the audit uses
    assert not _shows("<p>Intro</p><h2>One</h2>", expect)   # the page before: insert_box only adds to a page without a box


def test_the_engines_new_box_keeps_its_own_marker():
    expect = purgequeue.expect_for("box_added=1 | B0NEW00001 (page)")
    assert expect == purgequeue.MARKER and _shows(_engine_box("B0NEW00001"), expect)
    assert purgequeue.expect_for("box_added=1 | programs: Frase") == purgequeue.BOX_CLASS_MARKER   # programs are not products
    assert purgequeue.expect_for("box_removed_no_product=1") == "!" + purgequeue.MARKER


def test_from_log_queues_each_box_save_with_a_marker_its_fresh_page_carries(tmp_path):
    log = tmp_path / "2026-12-01" / "fix-log.csv"
    log.parent.mkdir()
    log.write_text(LOG_HEAD +
                   "example.com,https://example.com/hand/,1,box,fixed,box_added=1,\n"
                   "example.com,https://example.com/engine/,2,box,live_stale_cache,box_added=1 | B0NEW00001 (page),\n"
                   'example.com,https://example.com/daily/,3,box,live_stale_cache,"box_updated=1 | B0NEW00001 (page); B0NEW00002 (search)",\n')
    by_url = {e["url"]: e["expect"] for e in purgequeue.from_log(None, log)}
    assert by_url == {"https://example.com/hand/": 'class="ace-quick-picks"', "https://example.com/engine/": "data-ace-box",
                      "https://example.com/daily/": 'data-asins="B0NEW00001,B0NEW00002"'}
