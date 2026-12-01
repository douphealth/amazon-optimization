"""Sweep 3 regressions in ace/transform.py: the product box and the engine's disclosure line."""
import re

from ace import transform as t

BOX = '<div class="ace-quick-picks" data-ace-box="2" data-asins="B0AAAA0001"><p>Quick picks</p></div>'
INTRO = ("Choosing a pair of running shoes is easier once you know what your feet need, how far you run "
         "each week and which surfaces you train on most often during the year.")
BLOCK_POST = (
    f"<!-- wp:paragraph -->\n<p>{INTRO}</p>\n<!-- /wp:paragraph -->\n\n"
    '<!-- wp:heading -->\n<h2 class="wp-block-heading">Our top picks</h2>\n<!-- /wp:heading -->\n\n'
    "<!-- wp:paragraph -->\n<p>More text.</p>\n<!-- /wp:paragraph -->"
)


def _balanced(html: str) -> bool:
    return html.count("<!-- wp:html -->") == html.count("<!-- /wp:html -->")


def test_box_goes_after_the_real_intro_not_the_engine_disclosure():
    html, added = t.add_disclosure(BLOCK_POST, "Example Site")
    assert added
    placed, n = t.insert_box(html, BOX)
    assert n
    disclosure_block_end = placed.index("<!-- /wp:html -->")
    box_at, intro_at = placed.index(BOX), placed.index(INTRO)
    assert box_at > intro_at > disclosure_block_end  # not inside the disclosure's HTML block
    assert box_at < placed.index("<h2")
    assert _balanced(placed)


def test_box_is_skipped_past_an_affiliate_disclosure_too():
    html, _ = t.add_affiliate_disclosure(BLOCK_POST, "Example Site")
    placed, n = t.insert_box(html, BOX)
    assert n and placed.index(BOX) > placed.index(INTRO)


def test_removing_a_bare_box_keeps_the_enclosing_html_block_closed():
    # A post written before the placement fix: the box sits last inside the disclosure's HTML block.
    html, _ = t.add_disclosure(BLOCK_POST, "Example Site")
    legacy = html.replace("</em></p>\n<!-- /wp:html -->", f"</em></p>\n\n{BOX}\n\n<!-- /wp:html -->", 1)
    assert BOX in legacy and _balanced(legacy)
    out, box = t.remove_box(legacy)
    assert box == BOX and t.BOX_CLASS not in out
    assert _balanced(out)
    assert re.search(r'class="ace-disclosure".*?</p>\s*<!-- /wp:html -->', out, re.S)
    assert t.find_box(legacy) == BOX


def test_insert_then_remove_round_trips_on_a_block_post_with_disclosure():
    html, _ = t.add_disclosure(BLOCK_POST, "Example Site")
    placed, _ = t.insert_box(html, BOX)
    out, box = t.remove_box(placed)
    assert box == BOX and _balanced(out)
    assert " ".join(out.split()) == " ".join(html.split())


def test_a_wrapped_box_is_still_removed_with_its_own_wrapper():
    placed, _ = t.insert_box(BLOCK_POST, BOX)
    assert f"<!-- wp:html -->\n{BOX}\n<!-- /wp:html -->" in placed
    out, box = t.remove_box(placed)
    assert box == BOX and "wp:html" not in out
    assert " ".join(out.split()) == " ".join(BLOCK_POST.split())


def test_a_box_at_the_top_of_a_larger_html_block_never_takes_content_past_its_own_div():
    # The wrapped form must stop at the box's own </div>, not reach on to a later </div> and the
    # block's closing comment, which would delete the reader's content with the box.
    html = f"<!-- wp:html -->\n{BOX}\n<p>Keep me.</p>\n</div>\n<!-- /wp:html -->"
    out, box = t.remove_box(html)
    assert box == BOX
    assert "<p>Keep me.</p>" in out and "</div>" in out and _balanced(out)
