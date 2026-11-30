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


# ---------- disclosure after a dead box is removed ----------

class NoProducts:
    def get_items(self, asins, tag):
        return {}

    def search(self, keywords, tag, index="All", count=10):
        return []


def _gone_box():
    item = Item(asin="B0GONE0001", title="Old Thing", url="https://www.amazon.com/dp/B0GONE0001?tag=t-20",
                image="https://m.media-amazon.com/B0GONE0001.jpg", available=True)
    return products.render([products.Product(item, "Old Thing", "", "page")], "", "Example")


def _removal(auto_fix, own_link=True, notice=""):
    site = Site(domain="example.com", name="Example", tags=["ex-20"])
    cfg = Config(account_tag_prefix="ex", marketplace="www.amazon.com", sites=[site], auto_fix=auto_fix, default_tag="ex-20")
    row = Row(site=site, page=Page(url="https://example.com/privacy/", status=200, has_box=True), gsc=None)
    link = '<p><a href="https://www.amazon.com/dp/B000000002?tag=ex-20">our pick</a></p>' if own_link else ""
    post = "<p>" + "w " * 40 + "</p>" + _gone_box() + "<h2>x</h2>" + link + notice
    picker = products.Picker(NoProducts(), {}, image_check=lambda url: True, log=lambda *a: None)
    action = fixer.Action(row=row, fixes=["box"])
    new, counts = fixer.transform_post(cfg, action, post, picker)
    assert counts["box_removed_no_product"] == 1 and "ace-quick-picks" not in new
    return new, counts, action


def test_removing_the_last_box_adds_the_disclosure_when_allowed():
    new, counts, action = _removal(["box", "disclosure"])
    assert counts["disclosure_added"] == 1 and 'class="ace-disclosure"' in new and "disclosure" in action.fixes
    assert "B000000002" in new  # the article's own link stays


def test_removing_the_last_box_only_counts_disclosure_needed_when_not_allowed():
    new, counts, action = _removal(["box"])
    assert counts["disclosure_needed"] == 1 and "ace-disclosure" not in new and "disclosure_added" not in counts
    assert action.fixes == ["box"]


def test_removing_the_last_box_adds_nothing_without_amazon_links_or_with_a_statement():
    new, counts, _ = _removal(["box", "disclosure"], own_link=False)
    assert "ace-disclosure" not in new and not counts["disclosure_added"] and not counts["disclosure_needed"]
    notice = "<p>As an Amazon Associate, Example earns from qualifying purchases.</p>"
    new, counts, _ = _removal(["box", "disclosure"], notice=notice)
    assert "ace-disclosure" not in new and not counts["disclosure_added"] and not counts["disclosure_needed"]


# ---------- set_tag and &#038; ----------

@pytest.mark.parametrize("href, want", [
    ("https://www.amazon.com/dp/B0ABCDEFGH?th=1&#038;tag=papalex-other-20",
     "https://www.amazon.com/dp/B0ABCDEFGH?th=1&#038;tag=papalex-gutf-20"),
    ("https://www.amazon.com/dp/B0ABCDEFGH?th=1&#038;psc=1",
     "https://www.amazon.com/dp/B0ABCDEFGH?th=1&#038;psc=1&#038;tag=papalex-gutf-20"),
    ("https://www.amazon.com/dp/B0ABCDEFGH?th=1&#38;psc=1#reviews",
     "https://www.amazon.com/dp/B0ABCDEFGH?th=1&#38;psc=1&#38;tag=papalex-gutf-20#reviews"),
    ("https://www.amazon.com/dp/B0ABCDEFGH?th=1&#x26;tag=old-20&#x26;psc=1",
     "https://www.amazon.com/dp/B0ABCDEFGH?th=1&#x26;tag=papalex-gutf-20&#x26;psc=1"),
])
def test_set_tag_reads_an_encoded_ampersand_as_a_separator_not_a_fragment(href, want):
    assert transform.set_tag(href, "papalex-gutf-20") == want
    assert transform.set_tag(want, "papalex-gutf-20") == want


def test_fix_tags_keeps_parameters_after_an_encoded_ampersand():
    html = '<p><a href="https://www.amazon.com/dp/B0ABCDEFGH?th=1&#038;psc=1">x</a></p>'
    out, n = transform.fix_tags(html, "papalex-gutf-20", ["papalex-gutf-20"], "papalex")
    assert n == 1 and "?th=1&#038;psc=1&#038;tag=papalex-gutf-20\"" in out and "#038;psc" not in out.split("psc=1")[1]
    assert transform.fix_tags(out, "papalex-gutf-20", ["papalex-gutf-20"], "papalex") == (out, 0)


# ---------- short-link expansion respects htmlscan ----------

CACHE = {"https://amzn.to/x": {"status": "resolved", "asin": "B000000001", "tag": "site-20", "final_host": "www.amazon.com"}}
LONG = "https://www.amazon.com/dp/B000000001?tag=site-20"


def test_expand_leaves_foreign_blocks_comments_and_scripts_alone():
    foreign = '<!-- wp:hermes/box {"x":1} --><div><a href="https://amzn.to/x">Buy</a></div><!-- /wp:hermes/box -->'
    kadence = ('<!-- wp:kadence/advancedbtn {"btns":[{"link":"https://amzn.to/x"}]} --><a href="https://amzn.to/x">Go</a>'
               '<!-- /wp:kadence/advancedbtn -->')
    comment = '<!-- <a href="https://amzn.to/x">old</a> -->'
    script = '<script>el.href = "https://amzn.to/x"; var a = \'<a href="https://amzn.to/x">\';</script>'
    ok = '<!-- wp:paragraph --><p><a href="https://amzn.to/x">ok</a></p><!-- /wp:paragraph -->'
    html = foreign + kadence + comment + script + ok
    stats = {"skipped_dynamic_block": 0}
    out, expanded, left = shortlinks.expand(html, ["site-20"], "www.amazon.com", CACHE, stats=stats)
    assert expanded == 1 and out.count(LONG) == 1
    assert out == html.replace(ok, ok.replace("https://amzn.to/x", LONG))
    assert stats["skipped_dynamic_block"] == 2


def test_expand_short_in_the_fixer_counts_skipped_dynamic_blocks(monkeypatch):
    monkeypatch.setattr(shortlinks, "load", lambda path=None: CACHE)
    site = Site(domain="example.com", name="Example", tags=["site-20"])
    cfg = Config(account_tag_prefix="site", marketplace="www.amazon.com", sites=[site], auto_fix=["expand_short"])
    row = Row(site=site, page=Page(url="https://example.com/p/", status=200), gsc=None)
    html = '<!-- wp:affiliate/button --><a href="https://amzn.to/x">Buy</a><!-- /wp:affiliate/button --><p><a href="https://amzn.to/x">ok</a></p>'
    new, counts = fixer.transform_post(cfg, fixer.Action(row=row, fixes=["expand_short"]), html)
    assert counts["short_links_expanded"] == 1 and counts["skipped_dynamic_block"] == 1
    assert new.startswith('<!-- wp:affiliate/button --><a href="https://amzn.to/x">')


# ---------- per-site cap and time budget ----------

class ScriptedWP:
    """Posts by URL: None (not in WordPress) or a body. Saves are recorded and echoed."""
    posts: dict = {}
    saved: list = []

    def __init__(self, domain, ua):
        pass

    def find(self, url, title=""):
        body = self.posts[url]
        return None if body is None else {"kind": "posts", "id": int(url.rstrip("/").rsplit("-", 1)[1]), "link": url, "raw": body}

    def save(self, kind, post_id, content):
        ScriptedWP.saved.append(post_id)
        return content


def _disclosure_rows(site, n):
    return [Row(site=site, page=Page(url=f"https://{site.domain}/post-{i}/", status=200), gsc=None, issues=["no_disclosure"])
            for i in range(n)]


def _run(tmp_path, monkeypatch, site, rows, **kw):
    monkeypatch.setattr(fixer.time, "sleep", lambda s: None)
    cfg = Config(account_tag_prefix="ex", marketplace="www.amazon.com", sites=[site], auto_fix=["disclosure"])
    return fixer.run(cfg, rows, tmp_path / "r", apply=True, backups=tmp_path / "bk", wp_factory=ScriptedWP,
                     verify=lambda u, s: Page(url=u, status=200, affiliate_notice=True), log=lambda *a: None, **kw)


def test_the_per_site_cap_counts_saves_not_planned_actions(tmp_path, monkeypatch):
    site = Site(domain="example.com", name="Example", tags=["ex-20"], max_fixes_per_run=2)
    rows = _disclosure_rows(site, 6)
    needs = '<p><a href="https://www.amazon.com/dp/B000000002?tag=ex-20">x</a></p>'
    has = "<p>As an Amazon Associate, Example earns from qualifying purchases.</p>" + needs
    ScriptedWP.posts = {rows[0].page.url: None, rows[1].page.url: has, rows[2].page.url: needs,
                        rows[3].page.url: needs, rows[4].page.url: needs, rows[5].page.url: needs}
    ScriptedWP.saved = []
    acts = _run(tmp_path, monkeypatch, site, rows)
    assert [a.status for a in acts][:2] == ["not_in_wordpress", "nothing_to_change_in_post_body"]
    assert ScriptedWP.saved == [2, 3]  # two real saves, the cap
    assert [a.status for a in acts][4:] == ["left_for_next_run_site_limit"] * 2


def test_a_zero_minute_budget_starts_no_page(tmp_path, monkeypatch):
    site = Site(domain="example.com", name="Example", tags=["ex-20"])
    rows = _disclosure_rows(site, 3)
    ScriptedWP.posts = {r.page.url: '<p><a href="https://www.amazon.com/dp/B000000002?tag=ex-20">x</a></p>' for r in rows}
    ScriptedWP.saved = []
    acts = _run(tmp_path, monkeypatch, site, rows, max_minutes=0)
    assert [a.status for a in acts] == ["left_for_next_run_time_budget"] * 3 and ScriptedWP.saved == []
