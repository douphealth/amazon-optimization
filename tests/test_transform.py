"""Transform hardening: the tolerant anchor scanner, disclosure and block-editor rules, backups
without Amazon content, live verification and rollback. Everything here is offline."""
from collections import Counter

import pytest

from ace import htmlscan
from ace import transform as t

AMZ = "https://www.amazon.com/dp/B000000001?tag=papalex-ex-20"
UNTAGGED = "https://www.amazon.com/dp/B000000002"
NEW_REL = 'rel="sponsored nofollow noopener"'


# ---------- the scanner ----------

def test_scanner_reads_attributes_the_way_a_browser_does():
    html = (f'<a data-href="/x" title="5 > 3" href={AMZ} rel=nofollow class=\'b c\' download>'
            "x</a><A HREF = 'y' >y</A>")
    first, second = list(htmlscan.start_tags(html, "a"))
    assert html[first.start:first.end].endswith("download>") and first.attr("title").value == "5 > 3"
    assert first.attr("href").value == AMZ and first.attr("href").quote == ""
    assert first.attr("rel").value == "nofollow" and first.attr("class").value == "b c"
    assert first.attr("download").value is None and first.attr("data-href").value == "/x"
    assert second.attr("href").value == "y" and second.attr("href").quote == "'"


def test_scanner_skips_what_is_not_markup():
    hidden = [
        f'<!-- <a href="{AMZ}">old</a> -->',
        f'<script>var s = \'<a href="{AMZ}">\';</script>',
        f'<style>/* <a href="{AMZ}"> */</style>',
        f'<textarea><a href="{AMZ}">code</a></textarea>',
        f'<noscript><a href="{AMZ}">x</a></noscript>',
        f'[button link="<a href=\'{AMZ}\'>x</a>" size="big"]',
    ]
    assert [list(htmlscan.start_tags(h, "a")) for h in hidden] == [[]] * len(hidden)
    caption = f'[caption id="a1" align="alignnone"]<a href="{AMZ}"><img src="x.jpg"></a> Mix[/caption]'
    assert len(list(htmlscan.start_tags(caption, "a"))) == 1  # a shortcode's content is markup
    text = f'<p>[Updated 2026] see <a href="{AMZ}">this</a> and [note it\'s great]</p>'
    assert len(list(htmlscan.start_tags(text, "a"))) == 1  # brackets in prose hide nothing


def test_scanner_records_the_blocks_around_each_tag():
    html = ('<!-- wp:group --><div><!-- wp:acme/product {"id":3} --><a href="a">x</a><!-- /wp:acme/product -->'
            '<!-- wp:paragraph --><p><a href="b">y</a></p><!-- /wp:paragraph --></div><!-- /wp:group -->'
            '<!-- wp:acme/card {"x":1} /--><a href="c">z</a>')
    a, b, c = htmlscan.start_tags(html, "a")
    assert a.blocks == ("group", "acme/product") and a.in_foreign_block
    assert b.blocks == ("group", "paragraph") and not b.in_foreign_block
    assert c.blocks == () and not c.in_foreign_block  # a self-closing block holds nothing
    core = htmlscan.start_tags('<!-- wp:core/paragraph --><a href="a">x</a><!-- /wp:core/paragraph -->', "a")
    assert not next(core).in_foreign_block


def test_block_posts_are_detected_by_real_delimiters():
    assert htmlscan.is_block_post("\n  <!-- wp:paragraph -->\n<p>x</p>\n<!-- /wp:paragraph -->")
    assert htmlscan.is_block_post("<p>Classic intro</p>\n<!-- wp:html -->\n<div>x</div>\n<!-- /wp:html -->")
    assert not htmlscan.is_block_post("<p>Classic</p><pre><code><!-- wp:paragraph --></code></pre>")
    assert not htmlscan.is_block_post("<p>Classic</p><!-- wp: notes for the editor -->")
    assert not htmlscan.is_block_post("<p>How to write <code>&lt;!-- wp:paragraph --&gt;</code></p>")
    assert not htmlscan.is_block_post("<script>var x = '<!-- wp:paragraph -->';</script><p>Classic</p>")


# ---------- rel ----------

@pytest.mark.parametrize("before,after", [
    # ">" inside a quoted attribute: the old regex cut the tag there and wrote rel into the title
    (f'<a href="{AMZ}" title="5 > 3">x</a>', f'<a href="{AMZ}" title="5 > 3" {NEW_REL}>x</a>'),
    # single-quoted and unquoted rel values keep their tokens; one rel attribute, never two
    (f"<a href='{AMZ}' rel='noopener'>x</a>", f"<a href='{AMZ}' rel='noopener sponsored nofollow'>x</a>"),
    (f'<a href="{AMZ}" rel=noopener>x</a>', f'<a href="{AMZ}" rel="noopener sponsored nofollow">x</a>'),
    (f'<a href="{AMZ}" rel>x</a>', f'<a href="{AMZ}" rel="sponsored nofollow">x</a>'),
    # an unquoted href is still a link
    (f"<a href={AMZ}>x</a>", f"<a href={AMZ} {NEW_REL}>x</a>"),
    # self-closing: the attribute goes before the slash
    (f'<a href="{AMZ}" />', f'<a href="{AMZ}" {NEW_REL} />'),
    (f'<a href="{AMZ}"/>', f'<a href="{AMZ}" {NEW_REL}/>'),
    # two rel attributes, the first (the one browsers read) lacking both: merged into one
    (f'<a href="{AMZ}" rel="noopener" target="_blank" rel="nofollow">x</a>', f'<a href="{AMZ}" rel="noopener nofollow" target="_blank">x</a>'),
    (f'<a href="{AMZ}" rel="noopener" rel="external">x</a>', f'<a href="{AMZ}" rel="noopener external sponsored nofollow">x</a>'),
    # inside a core block: edited; a shortcode's content is markup
    (f'<!-- wp:paragraph --><p><a href="{AMZ}">x</a></p><!-- /wp:paragraph -->',
     f'<!-- wp:paragraph --><p><a href="{AMZ}" {NEW_REL}>x</a></p><!-- /wp:paragraph -->'),
    (f'[caption id="1"]<a href="{AMZ}"><img src="a.jpg"></a>[/caption]', f'[caption id="1"]<a href="{AMZ}" {NEW_REL}><img src="a.jpg"></a>[/caption]'),
])
def test_rel_is_added_without_corrupting_the_tag(before, after):
    out, n = t.fix_rel(before)
    assert (out, n) == (after, 1)
    assert t.fix_rel(out) == (out, 0)
    tag = next(htmlscan.start_tags(out, "a"))
    assert len(tag.all("rel")) == 1 and {"sponsored", "nofollow"} & set(tag.attr("rel").value.split())


@pytest.mark.parametrize("html", [
    f'<a data-href="{AMZ}" href="/internal/">internal</a>',          # data-href is not href
    f'<a href="/internal/" data-amazon="{AMZ}">internal</a>',
    f'<a href="{AMZ}" rel=nofollow>x</a>',                           # unquoted rel already has it
    f"<a href='{AMZ}' rel='Sponsored'>x</a>",
    f'<a href="{AMZ}" rel="nofollow" rel="noopener">x</a>',          # first rel counts and is fine
    f'<!-- <a href="{AMZ}">old</a> -->',
    f'<script>document.write(\'<a href="{AMZ}">x</a>\')</script>',
    f'<style>a[href="{AMZ}"]{{color:red}}</style>',
    f'<textarea><a href="{AMZ}">x</a></textarea>',
    f'<noscript><a href="{AMZ}">x</a></noscript>',
    f'[button url="<a href=\'{AMZ}\'>Buy</a>"]',
    f'<div data-tpl="<a href=\'{AMZ}\'>x</a>"><a href="/x">y</a></div>',
])
def test_rel_leaves_these_alone(html):
    assert t.fix_rel(html) == (html, 0)


def test_rel_stays_out_of_blocks_other_plugins_own():
    html = f'<!-- wp:acme/product {{"asin":"B000000001"}} --><div><a href="{AMZ}">x</a></div><!-- /wp:acme/product -->'
    stats = Counter()
    assert t.fix_rel(html, stats) == (html, 0) and stats["skipped_dynamic_block"] == 1
    assert t.fix_tags(html.replace(AMZ, UNTAGGED), "papalex-ex-20", ["papalex-ex-20"], "papalex", stats)[1] == 0
    assert t.replace_blocked(html, {"B000000001": "soil"}, "www.amazon.com", "papalex-ex-20", stats)[1] == 0
    assert stats["skipped_dynamic_block"] == 3


def test_anchors_that_need_no_change_stay_byte_identical():
    html = (f"<p>Odd but valid: <A  HREF = '{AMZ}'  REL = 'nofollow' >one</A> "
            f'<a href="{AMZ}" rel="sponsored"/> <a\nhref="{AMZ}"\nrel="nofollow sponsored"\n>two</a> '
            '<a href="https://example.com/x" title="a > b">internal</a> <a name="top"></a></p>')
    assert t.fix_rel(html) == (html, 0)
    assert t.fix_tags(html, "papalex-ex-20", ["papalex-ex-20"], "papalex") == (html, 0)
    assert t.replace_blocked(html, {"B000000009": "x"}, "www.amazon.com", "papalex-ex-20") == (html, 0, 0)


# ---------- tags and blocked products ----------

def test_tags_use_the_real_href_and_keep_the_rest_of_the_tag():
    html = (f'<a data-href="{UNTAGGED}" href="/internal/">i</a> <a href={UNTAGGED} title="a > b">u</a> '
            f'<!-- <a href="{UNTAGGED}">c</a> --> <a href=\'{UNTAGGED}?th=1\'>q</a>')
    out, n = t.fix_tags(html, "papalex-ex-20", ["papalex-ex-20"], "papalex")
    assert n == 2
    assert f'<a data-href="{UNTAGGED}" href="/internal/">' in out and f'<!-- <a href="{UNTAGGED}">c</a> -->' in out
    assert f'<a href="{UNTAGGED}?tag=papalex-ex-20" title="a > b">u</a>' in out
    assert f"<a href='{UNTAGGED}?th=1&amp;tag=papalex-ex-20'>q</a>" in out
    assert t.fix_tags(out, "papalex-ex-20", ["papalex-ex-20"], "papalex") == (out, 0)


def test_blocked_links_read_the_anchor_text_with_quoted_brackets():
    html = (f'<p><a title="1 > 0" href="https://www.amazon.com/dp/B084KRDD5F?tag=papalex-ex-20">All-purpose '
            f'<b>potting</b> mix</a> <!-- <a href="https://www.amazon.com/dp/B084KRDD5F">x</a> --></p>')
    out, done, manual = t.replace_blocked(html, {"B084KRDD5F": None}, "www.amazon.com", "papalex-ex-20")
    assert (done, manual) == (1, 0)
    assert 'href="https://www.amazon.com/s?k=All-purpose+potting+mix&amp;tag=papalex-ex-20">All-purpose' in out
    assert '<!-- <a href="https://www.amazon.com/dp/B084KRDD5F">x</a> -->' in out
    assert t.replace_blocked(out, {"B084KRDD5F": None}, "www.amazon.com", "papalex-ex-20")[1] == 0


# ---------- disclosure ----------

@pytest.mark.parametrize("notice", [
    "<p>We may earn a commission when you buy through links on this page.</p>",
    "<p>This post contains affiliate links.</p>",
    "<p><em>As an Amazon&nbsp;Associate, Example earns from qualifying purchases.</em></p>",
])
def test_any_visible_affiliate_statement_counts_as_a_disclosure(notice):
    html = f"{notice}<p><a href=\"{AMZ}\">x</a></p>"
    assert t.add_disclosure(html, "Example") == (html, 0)


def test_a_statement_readers_cannot_see_does_not_count():
    for hidden in ("<!-- As an Amazon Associate we earn from qualifying purchases -->",
                   "<script>var d = 'as an amazon associate';</script>",
                   '<img alt="As an Amazon Associate" src="x.png">'):
        out, n = t.add_disclosure(f"{hidden}<p>Body</p>", "Example")
        assert n == 1 and out.startswith('<p class="ace-disclosure"')


def test_disclosure_is_wrapped_only_in_real_block_posts():
    classic = "<p>Classic</p><pre><code><!-- wp:paragraph --></code></pre>"
    out, n = t.add_disclosure(classic, "Example")
    assert n == 1 and out.startswith('<p class="ace-disclosure"') and out.count("wp:html") == 0
    blocks = "\n<!-- wp:paragraph -->\n<p>Hi</p>\n<!-- /wp:paragraph -->"
    out, n = t.add_disclosure(blocks, "Example")
    assert n == 1 and out.startswith('<!-- wp:html -->\n<p class="ace-disclosure"')
    assert t.add_disclosure(out, "Example") == (out, 0)
