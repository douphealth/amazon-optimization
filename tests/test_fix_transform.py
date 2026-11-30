"""Regression tests for the transform/fixer fixes: box placement, disclosure after a box is
removed, set_tag on entity-encoded ampersands, short-link expansion on htmlscan, the per-site
cap and the time budget. Offline: no network, no WordPress, no Amazon."""
from __future__ import annotations

import pytest

from ace import fixer, htmlscan, products, shortlinks, transform
from ace.amazon import Item
from ace.config import Config, Site
from ace.page import Page
from ace.score import Row

BOX = '<div class="ace-quick-picks" data-ace-box="2" data-asins="B0AAAA0001">x</div>'
INTRO = " ".join(["word"] * 40)


def _comment_ranges(html):
    return [(t.start, t.end) for t in htmlscan.scan(html) if isinstance(t, htmlscan.Comment)
            and not htmlscan.BLOCK.match(t.text)]


def _box_inside_a_comment(html):
    at = html.index("ace-quick-picks")
    return any(start < at < end for start, end in _comment_ranges(html))


# ---------- insert_box picks its spot from htmlscan tokens ----------

def test_insert_box_never_lands_in_a_commented_out_paragraph_mixed_post():
    post = (f"<!-- <p>draft</p> -->\n<p>{INTRO}</p><h2>One</h2><p>Body</p>"
            "<!-- wp:paragraph --><p>later</p><!-- /wp:paragraph -->")
    out, n = transform.insert_box(post, BOX)
    assert n == 1 and not _box_inside_a_comment(out)
    assert out.index(f"{INTRO}</p>") < out.index("ace-quick-picks") < out.index("<h2>One")
    assert out.startswith("<!-- <p>draft</p> -->")  # the author's comment is untouched


def test_insert_box_never_lands_in_a_commented_out_paragraph_classic_post():
    post = f"<!-- <p>draft</p> -->\n<p>{INTRO}</p><h2>One</h2><p>Body</p>"
    out, n = transform.insert_box(post, BOX)
    assert n == 1 and not _box_inside_a_comment(out)
    assert out.index(f"{INTRO}</p>") < out.index("ace-quick-picks") < out.index("<h2>One")


def test_insert_box_ignores_a_commented_out_h2_and_shortcode_attributes():
    post = (f'[note text="<p>quoted</p><h2>no</h2>"]<p>{INTRO}</p><!-- <h2>old</h2> --><p>more</p><h2>Real</h2>')
    out, n = transform.insert_box(post, BOX)
    assert n == 1 and not _box_inside_a_comment(out)
    assert '[note text="<p>quoted</p><h2>no</h2>"]' in out  # never inside the shortcode attribute
    assert out.index(f"{INTRO}</p>") < out.index("ace-quick-picks") < out.index("<!-- <h2>old")


def test_insert_box_in_an_html_block_holding_a_comment():
    post = f"<!-- wp:html --><!-- <p>draft</p> --><p>{INTRO}</p><h2>One</h2><!-- /wp:html -->"
    out, n = transform.insert_box(post, BOX)
    assert n == 1 and not _box_inside_a_comment(out)
    assert out.index(f"{INTRO}</p>") < out.index("ace-quick-picks") < out.index("<h2>One")


def test_place_after_directive_refuses_a_spot_inside_a_comment():
    post = f"<!-- <p>draft</p> -->\n<p>{INTRO}</p><h2>One</h2>"
    assert transform.insert_box(post, "<!-- place-after: </p> -->\n" + BOX) == (post, 0)


