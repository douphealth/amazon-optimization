"""Transform hardening: the tolerant anchor scanner, disclosure and block-editor rules, backups
without Amazon content, live verification and rollback. Everything here is offline."""
import html as htmllib
import json
import re
from collections import Counter
from pathlib import Path

import pytest

from ace import fixer, htmlscan, products, rollback, saves, score
from ace import transform as t
from ace.amazon import Item
from ace.config import Config, Site
from ace.page import Page, classify, parse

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


# ---------- backups ----------

SITE = Site(domain="example.com", name="Example", tags=["papalex-ex-20"])
URL = "https://example.com/soil-guide/"
FAKE_NAME, FAKE_IMG = "Zeta Fictional Moisture Meter", "https://m.media-amazon.com/images/I/fictional-zeta._SL160_.jpg"
PAGE = "<html><head><title>Soil</title></head><body><article>{}</article></body></html>"


def engine_box(asins=("B0AAAA0001", "B0BBBB0001")):
    chosen = [products.Product(Item(asin=a, title=f"{FAKE_NAME} {i}", url=f"https://www.amazon.com/dp/{a}?tag=papalex-ex-20",
                                    image=FAKE_IMG, available=True), f"{FAKE_NAME} {i}", "Checks soil", "search")
              for i, a in enumerate(asins)]
    return products.render(chosen, "soil care", "Example")


def boxed_post(box=None):
    intro = "<p>" + "Intro words here. " * 30 + "</p>"
    return (f"{intro}\n\n<!-- wp:html -->\n{box or engine_box()}\n<!-- /wp:html -->\n\n"
            f'<h2>Soil</h2><p><a href="{UNTAGGED}?tag=papalex-ex-20">meter</a></p>')


class WP:
    """Stands in for WordPress: posts by URL, records saves."""
    store: dict = {}
    ids: dict = {}
    saves: list = []

    def __init__(self, domain, user_agent):
        pass

    def find(self, url, title=""):
        raw = WP.store.get(url)
        return None if raw is None else {"kind": "posts", "id": WP.ids.get(url, 7), "link": url, "modified": "x", "raw": raw}

    def save(self, kind, post_id, content):
        WP.saves.append(post_id)
        url = next(u for u in WP.store if WP.ids.get(u, 7) == post_id)
        WP.store[url] = content
        return content


def live(pages):
    """A verifier serving (page, html): pages maps "visitor"/"busted" to an HTML body or None (down)."""
    asked = []

    def fetch(url, site):
        kind = "busted" if "ace_verify=" in url else "visitor"
        asked.append(kind)
        body = pages[kind]() if callable(pages[kind]) else pages[kind]
        if body is None:
            return Page(url=url, status=503), ""
        page = parse(url, PAGE.format(body))
        page.status = 200
        return page, PAGE.format(body)

    fetch.asked = asked
    return fetch


def run_fix(tmp_path, raw, verify, fixes=("rel",), run="2026-11-30", **kw):
    WP.store, WP.ids, WP.saves = {URL: raw}, {}, []
    cfg = Config("papalex", "www.amazon.com", [SITE], auto_fix=list(fixes))
    page = parse(URL, PAGE.format(raw))
    page.status = 200
    rows = score.build_rows(cfg, {"example.com": [page]}, {}, {})
    return fixer.run(cfg, rows, tmp_path / "reports" / run, apply=True, backups=tmp_path / "backups", pause=0,
                     wp_factory=WP, verify=verify, log=lambda *_: None, **kw)[0], cfg


def test_backup_has_no_amazon_content(tmp_path):
    raw = boxed_post()
    assert FAKE_NAME in raw and FAKE_IMG in raw
    action, _ = run_fix(tmp_path, raw, live({"visitor": lambda: WP.store[URL], "busted": None}))
    assert action.status == "fixed" and WP.saves == [7]
    backup = (tmp_path / "backups" / "example.com" / "7-2026-11-30.html").read_text()
    assert FAKE_NAME not in backup and FAKE_IMG not in backup and "media-amazon" not in backup
    assert "data-ace-box" not in backup and "Zeta" not in backup
    assert '<!-- wp:html -->\n<!-- ace-box asins="B0AAAA0001,B0BBBB0001" removed-from-backup -->\n<!-- /wp:html -->' in backup
    assert backup.replace('<!-- ace-box asins="B0AAAA0001,B0BBBB0001" removed-from-backup -->', engine_box()) == raw
    assert t.backup_box_asins(backup) == [["B0AAAA0001", "B0BBBB0001"]]
    assert t.restore_body(backup) == t.remove_box(raw)[0]  # the article, without the box
    # What the engine saved is remembered as a fingerprint only.
    record = json.loads((tmp_path / "data" / "products" / "saved-fingerprints.json").read_text())["example.com/soil-guide"]
    assert record["post_id"] == 7 and record["saves"][0]["run"] == "2026-11-30"
    assert record["saves"][0]["sha"] == saves.fingerprint(WP.store[URL]) and FAKE_NAME not in json.dumps(record)


def test_backups_of_posts_without_a_product_box_are_unchanged():
    for html in [f'<p><a href="{AMZ}">x</a></p><!-- wp:html --><div>y</div><!-- /wp:html -->', boxed_post('<div class="ace-quick-picks" style="border:1px solid #d6e4d6">hand-written</div>')]:
        assert t.backup_copy(html) == html


# ---------- verification ----------

def test_verify_checks_the_change(tmp_path, monkeypatch):
    old_box, new_box = engine_box(), engine_box(("B0CCCC0001", "B0DDDD0001"))
    raw = boxed_post(old_box)
    monkeypatch.setattr(fixer, "transform_post", lambda cfg, action, body, picker=None: (t.fix_rel(body.replace(old_box, new_box))[0], Counter(box_updated=1)))
    new = lambda: WP.store[URL]

    fetch = live({"visitor": new, "busted": new})
    action, _ = run_fix(tmp_path, raw, fetch)
    assert (action.status, action.remaining, fetch.asked) == ("fixed", [], ["visitor"])  # visitors see it: done

    fetch = live({"visitor": raw, "busted": new})  # a cache still serves the old box
    action, _ = run_fix(tmp_path, raw, fetch)
    assert action.status == "live_stale_cache" and fetch.asked == ["visitor", "busted"]
    assert {"box_not_live", "old_box_still_live"} <= set(action.remaining)

    action, _ = run_fix(tmp_path, raw, live({"visitor": None, "busted": new}))
    assert (action.status, action.remaining) == ("live_unverified", ["live page did not load"])
    action, _ = run_fix(tmp_path, raw, live({"visitor": None, "busted": None}))
    assert action.status == "live_unverified"

    action, _ = run_fix(tmp_path, raw, live({"visitor": raw, "busted": raw}))  # the save did not show anywhere
    assert action.status == "saved_but_live_page_unchanged" and "box_not_live" in action.remaining

    log = (tmp_path / "reports" / "2026-11-30" / "fix-log.csv").read_text()
    # Each run here is a fresh save: the latest save's row replaces the earlier one (sweep 7), so the
    # log and the purge queue describe what is live now.
    assert ",saved_but_live_page_unchanged," in log and ",fixed," not in log


def test_verify_without_html_checks_the_box_asins_are_linked():
    from ace import verification as v
    want, gone = v.box_expectations(boxed_post(), boxed_post(engine_box(("B0CCCC0001",))))
    assert (want, gone) == (["B0CCCC0001"], ["B0AAAA0001,B0BBBB0001"])
    assert v.box_expectations(boxed_post(), boxed_post()) == ([], [])
    assert v.box_expectations(boxed_post(), t.remove_box(boxed_post())[0]) == ([], ["B0AAAA0001,B0BBBB0001"])
    linked = parse(URL, PAGE.format(boxed_post(engine_box(("B0CCCC0001",)))))
    assert v.box_problems(linked, None, want, gone) == []
    assert v.box_problems(parse(URL, PAGE.format(boxed_post())), None, want, gone) == ["box_not_live"]


# ---------- rollback ----------

def _saved(tmp_path):
    """A post the engine edited (rel added) in run 2026-11-30, with its box registered."""
    raw = boxed_post()
    run_fix(tmp_path, raw, live({"visitor": lambda: WP.store[URL], "busted": None}))
    registry = tmp_path / "data" / "products" / "boxes.json"
    products.save_registry({URL: {"site": "example.com", "asins": ["B0AAAA0001", "B0BBBB0001"]}}, registry)
    return raw, Config("papalex", "www.amazon.com", [SITE]), registry


def test_rollback_is_a_dry_run_by_default_then_restores_the_article(tmp_path):
    raw, cfg, registry = _saved(tmp_path)
    edited = WP.store[URL]
    kw = dict(backups=tmp_path / "backups", registry=registry, wp_factory=WP, today="2026-11-30")
    dry = rollback.rollback(cfg, URL, **kw)
    assert dry.status == "would_restore" and WP.store[URL] == edited and WP.saves == [7]
    assert dry.run == "2026-11-30" and "not restored" in dry.detail
    done = rollback.rollback(cfg, URL, run="2026-11-30", apply=True, **kw)
    # The box carried the page's only disclosure and the article still links Amazon: one is added.
    assert done.status == "restored" and WP.store[URL] == t.add_disclosure(t.remove_box(raw)[0], "Example")[0] and WP.saves == [7, 7]
    assert FAKE_NAME not in WP.store[URL] and "ace-box" not in WP.store[URL]  # no marker left in the post
    assert products.load_registry(registry) == {}  # the engine will place a fresh box
    record = saves.latest(tmp_path / "data" / "products" / "saved-fingerprints.json", URL)
    assert record["saves"][-1]["run"] == "rollback-2026-11-30" and record["saves"][-1]["sha"] == saves.fingerprint(WP.store[URL])
    assert rollback.rollback(cfg, URL, run="2026-11-30", **kw).status == "nothing_to_restore"


def test_rollback_refuses_when_it_cannot_be_sure(tmp_path):
    raw, cfg, registry = _saved(tmp_path)
    kw = dict(backups=tmp_path / "backups", registry=registry, wp_factory=WP)
    assert rollback.rollback(cfg, "https://example.com/other/", **kw).status == "refused_no_record"
    assert rollback.rollback(cfg, URL, run="2026-01-01", **kw).status == "refused_no_save_in_run"

    WP.ids[URL] = 8  # another post now lives at this URL
    assert rollback.rollback(cfg, URL, apply=True, **kw).status == "refused_post_id_mismatch"
    WP.ids[URL] = 7

    saved = WP.store[URL]
    WP.store[URL] = saved.replace("Intro words", "Intro words, edited by hand,", 1)  # someone edited after the engine
    result = rollback.rollback(cfg, URL, apply=True, **kw)
    assert result.status == "refused_edited_since_save" and result.refused and WP.saves == [7]
    WP.store[URL] = saved.replace("<p>", "\n<p>", 1)  # whitespace alone is not an edit
    assert rollback.rollback(cfg, URL, **kw).status == "would_restore"

    (tmp_path / "backups" / "example.com" / "7-2026-11-30.html").unlink()
    assert rollback.rollback(cfg, URL, apply=True, **kw).status == "refused_no_backup"
    assert WP.saves == [7] and products.load_registry(registry) != {}


def test_rollback_command(tmp_path, monkeypatch, capsys):
    from ace import cli
    _saved(tmp_path)
    (tmp_path / "sites.yaml").write_text("account_tag_prefix: papalex\nsites:\n  - domain: example.com\n    name: Example\n    tags: [papalex-ex-20]\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ACE_ENABLE_SINGLE_WRITES", "1")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("ACE_LOCKS_URL", (tmp_path / "locks").as_uri())
    monkeypatch.setattr(rollback, "WordPress", WP)
    edited = WP.store[URL]
    cli.main(["rollback", "--url", URL])
    assert "would_restore" in capsys.readouterr().out and WP.store[URL] == edited
    cli.main(["rollback", "--url", URL, "--run", "2026-11-30", "--apply"])
    assert "restored" in capsys.readouterr().out and WP.store[URL] != edited
    with pytest.raises(SystemExit):
        cli.main(["rollback", "--url", "https://example.com/other/"])


# ---------- idempotency ----------

TRICKY = [
    f'<p>Intro words here. {"word " * 40}</p><h2>Soil</h2>'
    f'<p><a href="{UNTAGGED}" title="5 > 3">a</a> <a href={UNTAGGED} rel=noopener>b</a> <a href=\'{AMZ}\'/>'
    f'<a data-href="{AMZ}" href="/x">c</a> <a href="https://www.amazon.com/dp/B084KRDD5F">All-purpose potting mix</a>'
    f'<a href="https://amzn.to/abc" rel="noopener" rel="external">short</a></p>'
    f'<!-- <a href="{UNTAGGED}">old</a> --><script>var a = \'<a href="{UNTAGGED}">\';</script>'
    f'[button link="<a href=\'{UNTAGGED}\'>x</a>"]',
    f'<!-- wp:paragraph --><p>{"word " * 40}</p><!-- /wp:paragraph --><!-- wp:acme/box --><a href="{UNTAGGED}">x</a>'
    f'<!-- /wp:acme/box --><!-- wp:heading --><h2>One</h2><!-- /wp:heading -->',
]
TRANSFORMS = {
    "tags": lambda h: t.fix_tags(h, "papalex-ex-20", ["papalex-ex-20"], "papalex")[0],
    "rel": lambda h: t.fix_rel(h)[0],
    "blocked": lambda h: t.replace_blocked(h, {"B084KRDD5F": "potting mix", "B000000002": None}, "www.amazon.com", "papalex-ex-20")[0],
    "disclosure": lambda h: t.add_disclosure(h, "Example")[0],
    "box": lambda h: t.insert_box(h, '<div class="ace-quick-picks" data-ace-box="2" data-asins="B0AAAA0001">x</div>')[0],
    "backup": t.backup_copy,
    "restore": t.restore_body,
}


@pytest.mark.parametrize("name", sorted(TRANSFORMS))
@pytest.mark.parametrize("html", TRICKY)
def test_every_transform_run_twice_changes_nothing_the_second_time(name, html):
    once = TRANSFORMS[name](html)
    if html is TRICKY[0] and name not in ("restore", "backup"):
        assert once != html  # each one has work to do on this post
    assert TRANSFORMS[name](once) == once


def test_all_transforms_in_sequence_are_idempotent():
    for html in TRICKY:
        once = html
        for fn in TRANSFORMS.values():
            once = fn(once)
        twice = once
        for fn in TRANSFORMS.values():
            twice = fn(twice)
        assert twice == once


# ---------- the real posts in backups/ (read only) ----------

# The regex implementation this scanner replaced, kept here to compare against.
OLD_A_OPEN = re.compile(r"<a\b[^>]*>", re.I | re.S)
OLD_HREF = re.compile(r"""(\bhref\s*=\s*)(["'])(.*?)\2""", re.I | re.S)
OLD_REL = re.compile(r"""(\s+rel\s*=\s*)(["'])(.*?)\2""", re.I | re.S)
CORPUS = sorted(Path(__file__).resolve().parent.parent.glob("backups/*/*.html"))


def _old_rel_reading(html):
    """{offset: (tag text, href, rel or None, would change)} as the old regexes read each anchor."""
    out = {}
    for m in OLD_A_OPEN.finditer(html):
        tag = m.group(0)
        href, rel = OLD_HREF.search(tag), OLD_REL.search(tag)
        link = classify(htmllib.unescape(href.group(3))) if href else None
        values = rel.group(3).split() if rel else []
        change = link is not None and not ({"sponsored", "nofollow"} & {v.lower() for v in values})
        out[m.start()] = (tag, href.group(3) if href else None, rel.group(3) if rel else None, change)
    return out


def _misread(html, old, tag):
    """True when the old regexes got this anchor wrong: not a real tag there (comment, script,
    shortcode attribute), cut short by a quoted ">", data-href taken for href, or a rel missed."""
    if tag is None:
        return True
    text, href, rel, _ = old
    real_href, rels = tag.attr("href"), tag.all("rel")
    return (text != html[tag.start:tag.end] or href != (real_href.value if real_href else None)
            or len(rels) > 1 or (rels and not rels[0].quote) or rel != (rels[0].value if rels else None))


@pytest.mark.skipif(not CORPUS, reason="no backups in this checkout")
def test_rel_on_every_backed_up_post_matches_the_old_edits_except_the_corrupt_ones():
    for path in CORPUS:
        html = path.read_text(errors="replace")
        if "amazon" not in html and "amzn" not in html:
            continue
        tags = {tag.start: tag for tag in htmlscan.start_tags(html, "a")}
        old = _old_rel_reading(html)
        new = {s for s, tag in tags.items() if t._amazon_link(tag, allow_short=True) and t._rel_edits(html, tag)}
        misread = {s for s, reading in old.items() if _misread(html, reading, tags.get(s))}
        misread |= {s for s in tags if s not in old}
        would_old = {s for s, reading in old.items() if reading[3]}
        assert new - misread == would_old - misread, path.name
        out, n = t.fix_rel(html)
        assert n == len(new), path.name
        if not n:
            assert out == html, path.name
            continue
        assert t.fix_rel(out) == (out, 0), path.name
        # Non-Amazon anchors (and everything else that is not an Amazon start tag) are untouched.
        others = lambda h: [h[x.start:x.end] for x in htmlscan.start_tags(h) if not (x.name == "a" and t._amazon_link(x, allow_short=True))]
        assert others(out) == others(html), path.name
        assert len(out) - len(html) <= len(f" {NEW_REL}") * n, path.name


def test_the_corpus_comparison_flags_what_the_old_regexes_corrupted():
    html = TRICKY[0]
    tags = {tag.start: tag for tag in htmlscan.start_tags(html, "a")}
    old = _old_rel_reading(html)
    corrupt = {s for s, reading in old.items() if reading[3] and _misread(html, reading, tags.get(s))}
    snippets = sorted(html[s:s + 30] for s in corrupt)
    assert len(corrupt) == 6, snippets  # "5 > 3" title, data-href, two rels, comment, script, shortcode
    new = {s for s, tag in tags.items() if t._amazon_link(tag, allow_short=True) and t._rel_edits(html, tag)}
    assert not {s for s in corrupt if s not in tags} & new  # nothing outside real markup
    misread = {s for s, reading in old.items() if _misread(html, reading, tags.get(s))}
    assert new - misread == {s for s, reading in old.items() if reading[3]} - misread
    unquoted = html.index("<a href=https")
    assert unquoted in new and not old[unquoted][3]  # an unquoted href the old regex could not read
