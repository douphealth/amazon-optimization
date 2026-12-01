"""Sweep 4: where the engine's product box goes (ace/transform.py _intro_spot), which opening
statements count as a general affiliate disclosure, and the article root of a post body
(ace/affiliates.py). Offline: realistic HTML shaped like the live pages in the findings."""
from __future__ import annotations

from pathlib import Path

from ace import affiliates as aff
from ace import transform as t

ROOT = Path(__file__).resolve().parent.parent
PROGRAMS = aff.load(ROOT / "data" / "affiliates" / "programs.yaml",
                    inventory=ROOT / "tests" / "fixtures" / "affiliate-status-2026-11-30.json")
BY = {p.name: p for p in PROGRAMS}
AMFS = "affiliatemarketingforsuccess.com"
BOX = '<div class="ace-quick-picks" data-ace-box="2"><p>Quick picks</p><ul><li><a href="https://www.amazon.com/dp/B000000001?tag=x-20">X</a></li></ul></div>'
INTRO = " ".join(["Running burns calories at a rate set by your weight, pace and distance."] * 4)  # 52 words
SHORT = "A short dek."


def _box_at(out: str) -> int:
    return out.index("ace-quick-picks")


# ---------- 3: a paragraph in a sibling hero or callout is not the H2's level ----------

def test_box_not_inside_sibling_hero_banner():
    post = ('<div class="rc-wrap"><div class="rc-hero-banner"><h1>Running Calorie Calculator</h1>'
            f'<p class="rc-hero-lead">{INTRO}</p> <div class="rc-byline">By the editors</div></div>'
            '<div class="rc-quick-answer"><h2>Quick answer</h2><p>About 100 calories a mile.</p></div></div>')
    out, n = t.insert_box(post, BOX)
    assert n == 1
    hero_end = out.index("</div></div>") + len("</div></div>")  # the byline's and the hero's end tags
    assert hero_end <= _box_at(out) < out.index('<div class="rc-quick-answer">')


def test_box_not_inside_egp_hero_section():
    post = (f'<section class="egp-hero"><h1>CTA copy prompt</h1><p class="dek">{INTRO}</p>'
            '<nav class="toc"><p>In this guide</p><ul><li><a href="#a">A</a></li></ul></nav></section>'
            '<section class="egp-body"><h2>The prompt</h2><p>Body.</p></section>')
    out, n = t.insert_box(post, BOX)
    assert n == 1 and out.index("</section>") < _box_at(out) < out.index('<section class="egp-body">')


def test_hero_with_too_little_intro_is_refused():
    post = (f'<div class="hero"><p>{SHORT}</p></div><div class="geo-direct-answer"><h2>Q</h2><p>A</p></div>')
    assert t.insert_box(post, BOX) == (post, 0)


def test_box_still_goes_after_paragraph_whose_container_holds_the_h2():
    post = f'<div class="md-article"><p>{INTRO}</p><h2>One</h2><p>Body</p></div>'
    out, n = t.insert_box(post, BOX)
    assert n == 1 and out.index(f"{INTRO}</p>") < _box_at(out) < out.index("<h2>One")


# ---------- 4: a site's own disclosure paragraph is not the intro ----------

PLANTASTIC_NOTICE = ('<p><strong>Transparency:</strong> Some product links on this page are affiliate links. If you buy '
                     'through them, Plantastic Haven may earn a commission at no extra cost to you.</p>')


def test_site_disclosure_paragraph_is_not_the_intro():
    post = f'{PLANTASTIC_NOTICE}\n\n<p>{INTRO}</p>\n\n<h2>What goes in a succulent soil mix</h2><p>Body</p>'
    out, n = t.insert_box(post, BOX)
    assert n == 1 and out.index(f"{INTRO}</p>") < _box_at(out) < out.index("<h2>")
    gear = f'<p>Disclosure: GearUpToFit may earn a commission from links on this page.</p><p>{INTRO}</p><h2>One</h2>'
    out, n = t.insert_box(gear, BOX)
    assert n == 1 and out.index(f"{INTRO}</p>") < _box_at(out)


def test_disclosure_only_opening_gets_no_box():
    post = f'{PLANTASTIC_NOTICE}<h2>One</h2><p>Body</p>'
    assert t.insert_box(post, BOX) == (post, 0)


def test_engine_disclosure_words_do_not_make_an_intro():
    body = ('<h2>First section</h2><p>Use <a href="https://www.amazon.com/dp/B000000001?tag=x-20">this</a> and '
            'Writesonic for drafts.</p>')
    html, _ = t.add_disclosure(body, "Affiliate Marketing for Success")
    html, added = t.add_affiliate_disclosure(html, "Affiliate Marketing for Success")
    assert added == 1
    assert t.insert_box(html, BOX) == (html, 0)


def test_long_intro_that_also_discloses_is_still_the_intro():
    intro = INTRO + " We may earn a commission if you buy through our links."
    post = f'<p>{intro}</p><h2>One</h2>'
    out, n = t.insert_box(post, BOX)
    assert n == 1 and out.index(f"{intro}</p>") < _box_at(out)


# ---------- 6: link cards, dialogs and enclosing shortcodes ----------

def test_box_never_nests_in_a_link_card():
    post = f'<a class="card" href="/x"><p>{INTRO}</p></a>\n<h2>S</h2><p>Body</p>'
    out, n = t.insert_box(post, BOX)
    assert n == 1 and out.index("</a>") < _box_at(out) < out.index("<h2>")
    assert t.insert_box(f'<a class="card" href="/x"><p>{SHORT}</p></a>\n<h2>S</h2>', BOX)[1] == 0


def test_box_not_hidden_in_dialog_button_or_label():
    for wrap in ("dialog", "button", "label", "span"):
        post = f'<{wrap}><p>{INTRO}</p></{wrap}>\n<h2>S</h2>'
        out, n = t.insert_box(post, BOX)
        assert n == 1 and out.index(f"</{wrap}>") < _box_at(out) < out.index("<h2>"), wrap


def test_box_not_inside_enclosing_shortcode():
    post = f'[su_note note_color="#eef"]<p>{INTRO}</p>[/su_note]\n<h2>S</h2>'
    out, n = t.insert_box(post, BOX)
    assert n == 1 and out.index("[/su_note]") < _box_at(out) < out.index("<h2>")
    tabbed = f'[tabs][tab title="A"]<p>{INTRO}</p><h2>S</h2>[/tab][/tabs]'
    assert t.insert_box(tabbed, BOX) == (tabbed, 0)


def test_unclosed_list_items_do_not_block_a_top_level_intro():
    post = f'<ul><li>one<li>two</ul><p>{INTRO}</p><h2>S</h2>'
    out, n = t.insert_box(post, BOX)
    assert n == 1 and out.index(f"{INTRO}</p>") < _box_at(out) < out.index("<h2>")


# ---------- 7: common disclosure wording counts as a general statement ----------

def test_common_disclosure_wording_is_a_general_statement():
    for opening in (PLANTASTIC_NOTICE,
                    "<p>Some links in this post are affiliate links, which means we get paid if you sign up.</p>",
                    "<p><em>Affiliate disclosure</em> - links below may earn us a commission.</p>"):
        html = f'{opening}<p>Try <a href="https://writesonic.com?via=alexios32">Writesonic</a>.</p>'
        assert t.has_general_statement(html), opening
        assert t.add_affiliate_disclosure(html, "Plantastic Haven") == (html, 0), opening


def test_prose_about_commissions_is_still_not_a_statement():
    for prose in ("<p>As a blogger you may earn a commission at no extra cost to your readers.</p>",
                  "<p>A disclosure-free page is a risk.</p>",
                  "<p>Most bloggers use affiliate links.</p>"):
        assert not t.has_general_statement(prose), prose
        assert t.add_affiliate_disclosure(prose, "Site")[1] == 1, prose


# ---------- 5: a post body is never narrowed to a CONTENT_CLASSES wrapper ----------

def test_post_body_wrapper_does_not_narrow_the_article():
    frase = aff.anchor_open(BY["Frase"])
    body = (f'<p>We like {frase}Frase</a>.</p><div class="post-content"><p>Frase again here.</p>'
            '<p>Writesonic too. Jasper too. Pictory.</p></div>')
    out, linked = aff.link_mentions(body, PROGRAMS, AMFS)
    assert "Frase" not in [p.name for p in linked]
    assert "Frase" in aff.linked_programs(body, PROGRAMS, AMFS)
    assert len(aff.linked_programs(out, PROGRAMS, AMFS)) <= aff.MAX_PROGRAMS
    assert [p.name for p in aff.would_link(body, PROGRAMS, AMFS)] == [p.name for p in linked]
    plain = body.replace('class="post-content"', 'class="md-article"')
    assert [p.name for p in aff.would_link(plain, PROGRAMS, AMFS)] == [p.name for p in linked]


def test_rendered_page_still_uses_its_article_root():
    page = ('<html><body><aside><p>Pictory banner</p><a href="https://writesonic.com?via=alexios32">ad</a></aside>'
            '<article><div class="entry-content"><p>Writesonic drafts fast.</p></div></article></body></html>')
    links, mentions = aff.audit_html(page, PROGRAMS, AMFS)
    assert links == [] and "Writesonic" in mentions and "Pictory" not in mentions


# ---------- review: the article body is never stepped out of; no box in a link even with the H2 ----------

def test_box_stays_near_the_top_when_the_first_h2_is_after_the_article():
    """efficientgptprompts.com: the whole article is one <article> with no H2; the first H2 is in a
    related-guides section after it. The box goes after the kicker, not after the whole article."""
    body = "".join(f"<div class=\"egp-card\"><p>{INTRO}</p></div>" for _ in range(10))
    post = (f'<article class="egp-article"><p class="egp-kicker">{INTRO}</p><div class="egp-answer">Answer</div>'
            f'{body}</article><section class="hermes-related-guides"><h2>Related guides</h2></section>')
    out, n = t.insert_box(post, BOX)
    assert n == 1 and out.index(f"{INTRO}</p>") < _box_at(out) < out.index('<div class="egp-answer">')


def test_long_div_wrapper_is_the_article_not_a_hero():
    body = "".join(f"<p>{INTRO}</p>" for _ in range(8))
    post = f'<div class="md-article"><p>{INTRO}</p>{body}</div><div class="related"><h2>More</h2></div>'
    out, n = t.insert_box(post, BOX)
    assert n == 1 and _box_at(out) < out.index(body)


def test_hero_inside_the_article_is_stepped_out_of_but_not_the_article():
    post = (f'<article><div class="hero"><p>{INTRO}</p><span>By the editors</span></div>'
            f'<p>{SHORT}</p></article><section class="faq"><h2>FAQ</h2></section>')
    out, n = t.insert_box(post, BOX)
    assert n == 1 and out.index("</span></div>") < _box_at(out) < out.index(f"<p>{SHORT}")


def test_no_box_in_a_link_card_even_when_the_h2_is_in_it():
    post = f'<a class="card" href="/x"><p>{INTRO}</p><h2>Card title</h2></a>'
    assert t.insert_box(post, BOX) == (post, 0)


def test_span_left_open_in_the_intro_does_not_move_the_box_to_the_article_end():
    body = "".join(f"<p>{INTRO}</p>" for _ in range(8))
    post = (f'<article><p>{INTRO} <span class="hl">key point</p>{body}</article>'
            '<section class="related"><h2>Related</h2></section>')
    out, n = t.insert_box(post, BOX)
    assert n == 1 and _box_at(out) < out.index(body)
