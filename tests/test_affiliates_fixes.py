"""Regression tests for the reviewed defects of the affiliate feature (ace/affiliates.py and the
paths that use it). Each test failed before its fix. Offline: no network, no WordPress."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from ace import affiliates as aff
from ace import fixer, ledger, score, transform, verification
from ace import page as pagemod
from ace.config import Config, Site

ROOT = Path(__file__).resolve().parent.parent
# Statuses as of the reviewed crawl of 2026-11-30: the live inventory changes with every weekly link
# check (MarketMuse redirected to siteimprove.com on 2026-12-01), the behaviour under test does not.
STATUS_FIXTURE = ROOT / "tests" / "fixtures" / "affiliate-status-2026-11-30.json"
PROGRAMS = aff.load(ROOT / "data" / "affiliates" / "programs.yaml", inventory=STATUS_FIXTURE)
BY = {p.name: p for p in PROGRAMS}
AMFS, EGP = "affiliatemarketingforsuccess.com", "efficientgptprompts.com"
AMFS_SITE = Site(domain=AMFS, name="AMFS")
TODAY = "2026-12-07"
LIVE = ('<html><head><title>T</title><meta name="description" content="d"></head><body><nav><a href="/">Home</a></nav>'
        '<article><div class="entry-content">{}</div></article></body></html>')
FRASE = BY["Frase"].link
WRITESONIC = BY["Writesonic"].link


def _anchor(program) -> str:
    return f'<a href="{program.link.replace("&", "&amp;")}" rel="sponsored nofollow noopener" target="_blank">'


# ---------- enclosing shortcodes ----------

@pytest.mark.parametrize("body", [
    '<p>[su_button url="/frase-review/"]Read our Frase review[/su_button]</p><p>Frase is nice.</p>',
    '<p>[su_button url="https://frase.io"]Try Frase[/su_button]</p><p>Frase is nice.</p>',
    '<p>[caption id="a1"]<img src="x.png"> Frase dashboard[/caption]</p><p>Frase is nice.</p>',
    '[su_tabs][su_tab title="One"]<p>Frase tab text</p>[/su_tab][/su_tabs]<p>Frase is nice.</p>',
])
def test_text_inside_an_enclosing_shortcode_is_never_linked(body):
    out, added = aff.link_mentions(body, PROGRAMS, AMFS)
    assert [p.name for p in added] == ["Frase"]
    assert out.endswith(f"<p>{_anchor(BY['Frase'])}Frase</a> is nice.</p>")
    assert out.count("frase.io/?via=") == 1


def test_self_closing_shortcodes_stay_excluded_and_text_around_them_is_linkable():
    body = '<p>[su_spacer size="10"/] Frase is nice [gallery ids="1,2"] today.</p>'
    out, added = aff.link_mentions(body, PROGRAMS, AMFS)
    assert [p.name for p in added] == ["Frase"] and '[gallery ids="1,2"]' in out and '[su_spacer size="10"/]' in out
    assert aff.link_mentions('<p>[su_note text="Frase"/]</p>', PROGRAMS, AMFS)[1] == []


def test_verification_refuses_an_added_link_nested_in_another_link_or_button(tmp_path):
    page = pagemod.Page(url="https://x/", status=200)
    nested = f'<p><a class="su-button" href="/frase-review/"><span>Read our <a href="{FRASE}">Frase</a> review</span></a></p>'
    assert verification.affiliate_problems(page, nested, [FRASE]) == [verification.NESTED]
    button = f'<button type="button">Try <a href="{FRASE}">Frase</a></button>'
    assert verification.affiliate_problems(page, button, [FRASE]) == [verification.NESTED]
    ok = f'<p><a href="/x/">x</a> and <a href="{FRASE}">Frase</a></p><button>b</button>'
    assert verification.affiliate_problems(page, ok, [FRASE]) == []

    # In a run: the save happens, the live page shows it nested, so the edit is not counted as fixed.
    url = f"https://{AMFS}/frase-review/"
    body = "<p>Frase is nice.</p>"
    FakeWP.store, FakeWP.saved = {url: body}, []
    cfg = Config("papalex", "www.amazon.com", [AMFS_SITE], auto_fix=["affiliate_links"])

    def rendered_in_a_button(u, site):
        live = f'<a class="su-button" href="/go/">{FakeWP.store[url]}</a>'
        p = pagemod.parse(url, LIVE.format(live), PROGRAMS)
        p.status = 200
        return p, LIVE.format(live)

    a = fixer.run(cfg, _rows(cfg, {url: body}), tmp_path / "reports" / TODAY, apply=True,
                  **_kw(tmp_path, verify=rendered_in_a_button))[0]
    assert a.status == verification.UNCHANGED and a.remaining == [verification.NESTED]


# ---------- helpers: a fake WordPress ----------

class FakeWP:
    store: dict = {}
    saved: list = []

    def __init__(self, domain, ua):
        pass

    def find(self, url, title=""):
        raw = FakeWP.store.get(url)
        return None if raw is None else {"kind": "posts", "id": 100 + list(FakeWP.store).index(url), "link": url, "modified": "x", "raw": raw}

    def save(self, kind, post_id, content):
        url = list(FakeWP.store)[post_id - 100]
        FakeWP.store[url] = content
        FakeWP.saved.append(url)
        return content


def _live(url, site):
    url = url.split("?ace_verify=")[0]
    html = LIVE.format(FakeWP.store[url])
    page = pagemod.parse(url, html, PROGRAMS)
    page.status = 200
    return page, html


def _rows(cfg, bodies, programs=PROGRAMS):
    by_site: dict = {}
    for url, body in bodies.items():
        page = pagemod.parse(url, LIVE.format(body), programs)
        page.status = 200
        by_site.setdefault(url.split("/")[2], []).append(page)
    return score.build_rows(cfg, by_site, {}, {})


def _kw(tmp_path, **over):
    return {**dict(backups=tmp_path / "backups", pause=0, wp_factory=FakeWP, verify=_live, log=lambda *_: None,
                   edits=tmp_path / "data" / "edits.csv", fingerprints=tmp_path / "fp.json", programs=PROGRAMS), **over}


# ---------- character references ----------

def _brand(brand: str) -> aff.Program:
    return aff.Program(name="X", domain="x.com", id_param="via", link="https://x.com/?via=a", brand=brand, sites=[AMFS])


@pytest.mark.parametrize("brand, body", [
    ("amp", "<td>Set word limits &amp; tone</td>"),
    ("gt", "<p>a &gt; b</p>"),
    ("mdash", "<p>one &mdash; two</p>"),
    ("Delta", "<p>&Delta; is a letter</p>"),
    ("Omega", "<p>&Omega;</p>"),
    ("x26", "<p>a &#x26; b</p>"),
    ("copy", "<p>&copy 2026</p>"),
])
def test_a_brand_is_never_matched_inside_a_character_reference(brand, body):
    assert aff.link_mentions(body, [_brand(brand)], AMFS) == (body, [])
    assert aff.audit_html(f'<div class="entry-content">{body}</div>', [_brand(brand)], AMFS)[1] == []


def test_a_brand_next_to_an_entity_or_before_a_semicolon_is_still_linked():
    out, added = aff.link_mentions("<p>&amp; Frase; then more.</p>", PROGRAMS, AMFS)
    assert [p.name for p in added] == ["Frase"] and out == f"<p>&amp; {_anchor(BY['Frase'])}Frase</a>; then more.</p>"
    out, added = aff.link_mentions("<p>Q&amp;A on Writesonic&nbsp;today</p>", PROGRAMS, AMFS)
    assert [p.name for p in added] == ["Writesonic"] and f"{_anchor(BY['Writesonic'])}Writesonic</a>&nbsp;today" in out


# ---------- someone else's ID on the owner's program ----------

def test_a_program_link_with_someone_elses_id_is_foreign_flagged_and_not_the_owners():
    from ace import report, site as sitemod
    foreign = "https://www.frase.io/?via=someoneelse"
    hit = aff.classify(foreign, PROGRAMS)
    assert (hit.kind, hit.name, hit.foreign) == ("program", "Frase", True)
    assert aff.classify(FRASE, PROGRAMS).foreign is False

    post = f'<p>Try Frase today. <a href="{foreign}" rel="sponsored">here</a></p>'
    out, added = aff.link_mentions(post, PROGRAMS, AMFS)
    assert [p.name for p in added] == ["Frase"] and out.startswith(f"<p>Try {_anchor(BY['Frase'])}Frase</a> today.")
    assert f'href="{foreign}"' in out  # never rewritten automatically

    links, mentions = aff.audit_html(f'<div class="entry-content">{post}</div>', PROGRAMS, AMFS)
    assert links == [{"program": "Frase", "href": foreign, "rel_ok": True, "id_ok": False}] and mentions == ["Frase"]
    page = pagemod.parse(f"https://{AMFS}/x/", LIVE.format(post), PROGRAMS)
    page.status = 200
    issues, _ = score.page_issues(page, AMFS_SITE, Config("papalex", "www.amazon.com", [AMFS_SITE]))
    assert "affiliate_foreign_id" in issues
    assert sitemod.SEVERITY["affiliate_foreign_id"] == "warning" and "never rewrites" in sitemod.ACTION["affiliate_foreign_id"]
    assert sitemod.SHORT["affiliate_foreign_id"] and "affiliate_foreign_id" in report.ISSUE_TEXT

    # A foreign link does not take one of the post's MAX_PROGRAMS slots.
    three = "".join(f'<a href="https://{d}/?{p}=other">x</a>' for d, p in (("writesonic.com", "via"), ("www.copy.ai", "via"), ("jasper.ai", "fpr")))
    out, added = aff.link_mentions(f"<p>{three} Frase.</p>", PROGRAMS, AMFS)
    assert [p.name for p in added] == ["Frase"]

    inv = aff.build_inventory([{"page": "u", "site": AMFS, "href": foreign, "rel_ok": True},
                               {"page": "u", "site": AMFS, "href": FRASE, "rel_ok": True}], PROGRAMS)
    assert next(p for p in inv["programs"] if p["name"] == "Frase")["foreign_id"] == 1


def test_the_owners_own_link_or_a_bare_vendor_link_still_counts_as_linked():
    for href in (FRASE, "https://www.frase.io/pricing", "https://frase.io/?via=alexios70&amp;utm=x"):
        post = f'<p>Frase. <a href="{href}">x</a></p>'
        assert aff.link_mentions(post, PROGRAMS, AMFS) == (post, [])


# ---------- classic posts without <p> ----------

def _wpautop(raw: str) -> str:
    """The rendered form of a classic body whose top-level paragraphs are blank-line-separated text."""
    out = []
    for chunk in raw.split("\n\n"):
        chunk = chunk.strip()
        out.append(chunk if chunk.startswith(("<h", "<ul", "<div", "<!--", "<blockquote", "<p")) else f"<p>{chunk}</p>")
    return "\n".join(out)


def test_a_classic_body_without_p_links_the_first_bare_paragraph_mention():
    out, added = aff.link_mentions("Pictory is great.\n\nWritesonic too.", PROGRAMS, EGP)
    assert [p.name for p in added] == ["Pictory", "Writesonic"]
    assert out == f"{_anchor(BY['Pictory'])}Pictory</a> is great.\n\n{_anchor(BY['Writesonic'])}Writesonic</a> too."

    raw = ('<!-- x -->\nWe tested <strong>Pictory</strong> for a week.\n\n<h2>Pictory</h2>\n\n'
           f'<p>Later, <a href="{BY["Pictory"].link}">Pictory</a> again.</p>')
    out, added = aff.link_mentions(raw, PROGRAMS, EGP)
    assert [p.name for p in added] == []  # already linked later on: counts as linked, nothing new
    raw2 = "<!-- x -->\nWe tested Pictory for a week.\n\n<h2>Pictory</h2>\n\n<p>Later, Pictory again.</p>"
    out, added = aff.link_mentions(raw2, PROGRAMS, EGP)
    assert out.startswith(f"<!-- x -->\nWe tested {_anchor(BY['Pictory'])}Pictory</a> for a week.") and "<h2>Pictory</h2>" in out

    # The audit (on the rendered page) and the fixer (on the raw body) agree.
    for raw in (raw2, "Intro text.\n\n<blockquote>Pictory quote</blockquote>\n\n<div class='x'>Pictory box</div>"):
        audit = aff.audit_html(f'<div class="entry-content">{_wpautop(raw)}</div>', PROGRAMS, EGP)[1]
        assert audit == [p.name for p in aff.would_link(raw, PROGRAMS, EGP)]


def test_block_bodies_and_whole_pages_keep_the_paragraph_rule():
    assert aff.link_mentions("<!-- wp:paragraph --><p>x</p><!-- /wp:paragraph -->\nPictory bare", PROGRAMS, EGP)[1] == []
    assert aff.audit_html("<html><body>Pictory bare<div class='entry-content'><p>x</p></div></body></html>", PROGRAMS, EGP)[1] == []
    assert aff.link_mentions("<div>Pictory in a div</div><table><tr>Pictory</tr></table>", PROGRAMS, EGP)[1] == []


def test_the_fixer_drops_affiliate_links_when_the_raw_body_has_nothing_to_link(tmp_path, monkeypatch):
    url = f"https://{AMFS}/note/"
    rendered = "<p>Frase is nice.</p>"           # what the live page shows (a shortcode rendered it)
    raw = "[su_note]Frase is nice.[/su_note]"     # what the post body holds
    FakeWP.store, FakeWP.saved = {url: raw}, []
    cfg = Config("papalex", "www.amazon.com", [AMFS_SITE], auto_fix=["affiliate_links"])
    rows = _rows(cfg, {url: rendered})
    assert [a.fixes for a in fixer.plan(cfg, rows, programs=PROGRAMS)] == [["affiliate_links"]]
    a = fixer.run(cfg, rows, tmp_path / "reports" / TODAY, apply=True, **_kw(tmp_path))[0]
    assert a.status == "no_linkable_mention_in_post_body" and FakeWP.saved == [] and a.fixes == []


# ---------- the general disclosure for non-Amazon links ----------

AMAZON_LINE = '<p class="ace-disclosure"><em>As an Amazon Associate, AMFS earns from qualifying purchases.</em></p>'
GENERAL = "This article contains affiliate links."


def _box() -> str:
    from ace import products
    return products.BOX.format(version="2", asins="B000000001", label="Quick picks", heading="Our picks", site="AMFS",
                               items='<li><a href="https://www.amazon.com/dp/B000000001?tag=papalex-20">x</a></li>')


def _transform(body: str, fixes: list[str]):
    from ace.score import Row
    cfg = Config("papalex", "www.amazon.com", [AMFS_SITE], auto_fix=fixes)
    row = Row(site=AMFS_SITE, page=pagemod.Page(url=f"https://{AMFS}/x/", status=200), gsc=None)
    action = fixer.Action(row=row, fixes=list(fixes), programs=PROGRAMS)
    return fixer.transform_post(cfg, action, body, programs=PROGRAMS)


def _linked(body: str):
    out, added = aff.link_mentions(body, PROGRAMS, AMFS)
    assert added
    return out, "AMFS", aff.first_added(out, added)


def test_an_amazon_only_line_and_the_product_box_do_not_stop_the_general_line():
    body = AMAZON_LINE + _box() + "<p>Try Jasper AI for copywriting.</p>"
    out, counts = _transform(body, ["affiliate_links"])
    assert counts["affiliate_links_added"] == 1 and counts["disclosure_added"] == 1
    assert out.startswith('<p class="ace-disclosure"') and GENERAL in out and out.index(GENERAL) < out.index("jasper.ai")
    only_box = _box() + "<p>Try Jasper AI for copywriting.</p>"
    assert _transform(only_box, ["affiliate_links"])[1]["disclosure_added"] == 1

    # The Amazon disclosure added in the same run does not stand in for the general line either.
    amazon = '<p><a href="https://www.amazon.com/dp/B000000001?tag=papalex-20" rel="sponsored nofollow">x</a> and Writesonic.</p>'
    out, counts = _transform(amazon, ["disclosure", "affiliate_links"])
    assert "As an Amazon Associate" in out and GENERAL in out and counts["disclosure_added"] == 2


def test_editorial_commission_prose_or_a_notice_after_the_link_does_not_count():
    editorial = ("<p>I drafted this with Writesonic.</p><p>The FTC says to state clearly above the first affiliate link that you "
                 "may earn a commission.</p>")
    assert _transform(editorial, ["affiliate_links"])[1]["disclosure_added"] == 1
    out, n = transform.add_affiliate_disclosure(*_linked(editorial))
    assert n == 1 and out.startswith('<p class="ace-disclosure"')
    bottom = "<p>I drafted this with Writesonic.</p>" + "<p>Filler text.</p>" * 3 + "<p>This post contains affiliate links.</p>"
    assert transform.add_affiliate_disclosure(*_linked(bottom))[1] == 1
    late = "<p>Intro. " + "Long opening paragraph. " * 80 + "</p><p>This post contains affiliate links.</p><p>Writesonic.</p>"
    assert transform.add_affiliate_disclosure(*_linked(late))[1] == 1  # past the opening part of the post


def test_a_general_statement_at_the_top_is_enough_and_the_line_is_added_once():
    for top in ("<p>Disclosure: this post contains affiliate links.</p>", "<p>We may earn a commission if you buy.</p>"):
        body = top + "<p>I drafted this with Writesonic.</p>"
        assert transform.add_affiliate_disclosure(*_linked(body))[1] == 0
    out, n = transform.add_affiliate_disclosure(*_linked("<p>I drafted this with Writesonic.</p>"))
    assert n == 1 and transform.add_affiliate_disclosure(out, "AMFS") == (out, 0)
    assert transform.add_affiliate_disclosure(out, "AMFS", aff.first_added(out, [BY["Writesonic"]])) == (out, 0)
    mixed = "<p>As an Amazon Associate we may earn a commission from qualifying purchases.</p><p>Writesonic.</p>"
    assert transform.add_affiliate_disclosure(*_linked(mixed))[1] == 1  # Amazon wording never counts

    block = "<!-- wp:paragraph --><p>I drafted this with Writesonic.</p><!-- /wp:paragraph -->"
    out, counts = _transform(block, ["affiliate_links"])
    assert out.startswith('<!-- wp:html -->\n<p class="ace-disclosure"') and counts["disclosure_added"] == 1
    again, counts = _transform(out, ["affiliate_links"])
    assert again == out and not counts


# ---------- opt-outs: a link the engine added and someone took out ----------

def _first_save(tmp_path, monkeypatch, url, body):
    monkeypatch.setattr(ledger, "today", lambda: TODAY)
    FakeWP.store, FakeWP.saved = {url: body}, []
    cfg = Config("papalex", "www.amazon.com", [AMFS_SITE], auto_fix=["affiliate_links"])
    a = fixer.run(cfg, _rows(cfg, {url: body}), tmp_path / "reports" / TODAY, apply=True, **_kw(tmp_path))[0]
    assert a.status == "fixed" and [p.name for p in a.linked] == ["Writesonic"] and FakeWP.saved == [url]
    return cfg


def test_an_engine_link_an_editor_removed_is_never_added_again(tmp_path, monkeypatch):
    url = f"https://{AMFS}/tools/"
    body = "<p>I tried Writesonic last month and found it lacking.</p>"
    cfg = _first_save(tmp_path, monkeypatch, url, body)
    FakeWP.store[url] = body  # the editor took the link (and the disclosure) out again
    skip = tmp_path / "data" / "affiliates" / "skip.json"

    rows = _rows(cfg, {url: body})  # the audit still sees an unlinked mention
    a = fixer.run(cfg, rows, tmp_path / "reports" / "2026-12-14", apply=True, **_kw(tmp_path))[0]
    assert a.status == "affiliate_links_opted_out_on_page" and FakeWP.saved == [url]  # no second save
    assert [(e["url"], e["program"]) for e in json.loads(skip.read_text())] == [(url, "Writesonic")]
    assert aff.skipped(url, skip) == {"Writesonic"} and aff.skipped(f"https://www.{AMFS}/tools", skip) == {"Writesonic"}

    # The audit, reading the opt-outs, no longer reports the mention; other programs still link there.
    assert aff.audit_html(f'<div class="entry-content">{body}</div>', PROGRAMS, AMFS, skip={"Writesonic"})[1] == []
    more = body + "<p>Frase too.</p>"
    assert [p.name for p in aff.link_mentions(more, PROGRAMS, AMFS, skip=aff.skipped(url, skip))[1]] == ["Frase"]
    again = fixer.run(cfg, _rows(cfg, {url: body}), tmp_path / "reports" / "2026-12-21", apply=True, **_kw(tmp_path))[0]
    assert again.status == "affiliate_links_opted_out_on_page" and FakeWP.saved == [url]
    assert len(json.loads(skip.read_text())) == 1


def test_a_dry_run_honours_but_does_not_record_an_opt_out(tmp_path, monkeypatch):
    url = f"https://{AMFS}/dry/"
    body = "<p>Writesonic.</p>"
    cfg = _first_save(tmp_path, monkeypatch, url, body)
    FakeWP.store[url] = body
    a = fixer.run(cfg, _rows(cfg, {url: body}), tmp_path / "reports" / "x", **_kw(tmp_path))[0]
    assert a.status == "affiliate_links_opted_out_on_page" and not (tmp_path / "data" / "affiliates" / "skip.json").exists()


def test_a_rollback_over_an_affiliate_save_records_the_opt_out(tmp_path, monkeypatch):
    from ace import rollback
    url = f"https://{AMFS}/undo/"
    body = "<p>I tried Writesonic last month.</p>"
    cfg = _first_save(tmp_path, monkeypatch, url, body)
    skip = tmp_path / "data" / "affiliates" / "skip.json"
    result = rollback.rollback(cfg, url, apply=True, backups=tmp_path / "backups", fingerprints=tmp_path / "fp.json",
                               wp_factory=FakeWP, ledger_path=tmp_path / "data" / "edits.csv", today=TODAY)
    assert result.status == "restored" and FakeWP.store[url] == body
    assert "affiliate links to Writesonic will not be added again" in result.detail
    assert [(e["url"], e["program"], e["why"]) for e in json.loads(skip.read_text())] == [(url, "Writesonic", "rolled back")]
    FakeWP.saved = []
    a = fixer.run(cfg, _rows(cfg, {url: body}), tmp_path / "reports" / "2026-12-14", apply=True, **_kw(tmp_path))[0]
    assert a.status == "affiliate_links_opted_out_on_page" and FakeWP.saved == []


def test_skip_files_merge_by_page_and_program(tmp_path):
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_text(json.dumps([{"url": "https://x.com/p/", "program": "Frase", "date": "2026-12-08", "why": "w"}]))
    b.write_text(json.dumps([{"url": "https://x.com/p", "program": "Frase", "date": "2026-12-07", "why": "w"},
                             {"url": "https://x.com/q/", "program": "Jasper", "date": "2026-12-09", "why": "w"}]))
    assert aff.merge_files(None, a, b) == 0
    merged = json.loads(a.read_text())
    assert [(e["program"], e["date"]) for e in merged] == [("Frase", "2026-12-07"), ("Jasper", "2026-12-09")]


# ---------- single-page dashboard actions touch the box only ----------

def test_plan_and_run_take_an_allow_list_of_fixes(tmp_path):
    url = f"https://{AMFS}/one/"
    body = "<p>I write with Writesonic every day.</p>"
    cfg = Config("papalex", "www.amazon.com", [AMFS_SITE], auto_fix=["rel", "box", "disclosure", "affiliate_links", "affiliate_rel"])
    rows = _rows(cfg, {url: body})
    assert [a.fixes for a in fixer.plan(cfg, rows, programs=PROGRAMS)] == [["affiliate_links"]]
    assert fixer.plan(cfg, rows, programs=PROGRAMS, only=fixer.BOX_FIXES) == []
    FakeWP.store, FakeWP.saved = {url: body}, []
    assert fixer.run(cfg, rows, tmp_path / "r", apply=True, only=fixer.BOX_FIXES, **_kw(tmp_path)) == [] and FakeWP.saved == []
    assert fixer.BOX_FIXES == {"box", "disclosure"}


@pytest.mark.parametrize("argv", [["withdraw", "--apply", "--url", "https://x.example/p/"], ["fix", "--apply", "--url", "https://x.example/p/"]])
def test_remove_box_and_rebuild_box_pass_only_the_box_fixes(tmp_path, monkeypatch, argv):
    from ace import cli, products
    monkeypatch.chdir(tmp_path)
    (tmp_path / "sites.yaml").write_text("account_tag_prefix: ex\nsites:\n  - domain: x.example\n    name: Example\n")
    from datetime import datetime, timezone
    monkeypatch.setenv("ACE_ENABLE_SINGLE_WRITES", "1")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("ACE_LOCKS_URL", (tmp_path / "locks").as_uri())
    monkeypatch.setattr(cli, "_coordination", lambda cfg, sites: ({}, {}))
    monkeypatch.setattr(cli.guard, "load", lambda *a: {
        "generated": datetime.now(timezone.utc).isoformat(), "lift_generated": True,
        "sites": {"x.example": {"state": "closed", "evidence": {"gsc": "fresh", "ga4": "measured"}}}})
    seen = {}

    class Picker:
        plan, registered, known, client = {}, set(), set(), None

    monkeypatch.setattr(cli, "_single_urls", lambda cfg, urls: list(urls or []))
    monkeypatch.setattr(cli, "_picker", lambda cfg, need_client=True: Picker() if argv[0] == "withdraw" else None)
    monkeypatch.setattr(cli, "_rows_for_urls", lambda cfg, urls, **kw: [])
    monkeypatch.setattr(cli, "withdraw_in_plan", lambda url, who: {"url": url, "box": False, "withdrawn": True, "why": "w", "picks": [], "topic": ""})
    monkeypatch.setattr(products, "PLAN", tmp_path / "plan.json")
    monkeypatch.setattr(cli.fixer, "run", lambda *a, **kw: seen.update(kw) or [])
    cli.main(argv + ["--out", str(tmp_path / "reports" / "control-1")])
    assert seen["only"] == fixer.BOX_FIXES
    seen.clear()
    if argv[0] == "fix":  # the weekly run (no --url) still plans every auto_fix entry
        monkeypatch.setattr(cli, "_scored", lambda cfg, args: [])
        cli.main(["fix", "--out", str(tmp_path / "reports" / "weekly")])
        assert seen["only"] is None


# ---------- a broken programs.yaml or a failed affiliates step is seen ----------

def test_the_weekly_health_record_includes_the_affiliates_step_and_a_failure_alerts():
    from ace import alerts, health
    steps = yaml.safe_load((ROOT / ".github" / "workflows" / "weekly-audit.yml").read_text())["jobs"]["audit"]["steps"]
    ids = [s.get("id") for s in steps]
    rec = steps[ids.index("health")]
    assert rec["env"]["S_AFFILIATES"] == "${{ steps.affiliates.outcome }}:${{ steps.affiliates.outputs.skip }}"
    assert '--step "affiliates=$S_AFFILIATES"' in rec["run"]
    passed = [part.split("=")[0].strip('"') for part in rec["run"].split("--step ")[1:]]
    assert passed == [i for i in ids if i in passed]
    h = health.build({"audit": "success:", "shortlinks": "success:", "affiliates": "failure:", "fix": "success:"},
                     "Weekly commission audit", "schedule", data_root=Path("/nonexistent"))
    assert h["run"]["steps"]["affiliates"].startswith("failed")
    assert "run-failed:weekly-commission-audit" in [a.key for a in alerts.run_alerts(h)[0]]


def test_a_programs_file_that_does_not_load_is_written_into_health_json(tmp_path, monkeypatch, capsys):
    from ace import cli
    monkeypatch.chdir(tmp_path)
    (tmp_path / "sites.yaml").write_text((ROOT / "sites.yaml").read_text())
    folder = tmp_path / "data" / "affiliates"
    folder.mkdir(parents=True)
    folder.joinpath("programs.yaml").write_text(yaml.safe_dump({"programs": [
        {"name": "NewOne", "domain": "new.example", "link": "https://new.example/?via=me", "brand": "NewOne", "sites": [AMFS]}]}))
    cli.main(["health", "--step", "audit=success:"])
    h = json.loads((tmp_path / "data" / "health.json").read_text())
    assert "NewOne: link has no id_param and no path" in h["affiliate_programs_error"]
    assert "affiliate programs OFF" in capsys.readouterr().out
    folder.joinpath("programs.yaml").write_text((ROOT / "data" / "affiliates" / "programs.yaml").read_text())
    cli.main(["health", "--step", "audit=success:"])
    assert "affiliate_programs_error" not in json.loads((tmp_path / "data" / "health.json").read_text())


# ---------- programs.yaml is the owner's; check results live in the inventory ----------

def test_the_committed_programs_file_holds_no_status_and_statuses_come_from_the_inventory(tmp_path):
    text = (ROOT / "data" / "affiliates" / "programs.yaml").read_text()
    body = text.split("programs:", 1)[1]
    # The one status the owner set by hand: MarketMuse retired (2026-12-02). No other status, no checked day.
    assert body.count("status:") == 1 and "\n    status: retired\n" in body and "checked:" not in body
    inv = json.loads((ROOT / "data" / "affiliates" / "inventory.json").read_text())
    assert set(inv["status"]) <= set(BY) and all(e["status"] in aff.STATUSES for e in inv["status"].values())
    fixture = json.loads(STATUS_FIXTURE.read_text())["status"]
    assert all(p.status == "retired" for p in PROGRAMS if p.name == "MarketMuse")
    assert all(p.status == "active" and p.checked == ("2026-11-30" if p.name in fixture else "")
               for p in PROGRAMS if p.name != "MarketMuse")  # a program the fixture does not name: active

    folder = tmp_path / "affiliates"
    folder.mkdir()
    (folder / "programs.yaml").write_text(text.replace("    link: \"https://www.frase.io/?via=alexios70\"\n",
                                                       "    link: \"https://www.frase.io/?via=alexios70\"\n    status: paused\n"))
    (folder / "inventory.json").write_text(json.dumps({"status": {"Frase": {"status": "active", "checked": "2026-12-07"},
                                                                  "Writesonic": {"status": "dead", "checked": "2026-12-07"}}}))
    got = {p.name: p for p in aff.load(folder / "programs.yaml")}
    assert (got["Frase"].status, got["Writesonic"].status, got["Writesonic"].checked) == ("paused", "dead", "2026-12-07")
    assert got["Copy.ai"].status == "active"  # nothing recorded: active


def test_the_weekly_check_never_writes_programs_yaml(tmp_path, monkeypatch, capsys):
    from ace import cli

    class Resp:
        def __init__(self, code, url):
            self.status_code, self.url = code, url

    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "data" / "affiliates"
    folder.mkdir(parents=True)
    (tmp_path / "sites.yaml").write_text((ROOT / "sites.yaml").read_text())
    original = (ROOT / "data" / "affiliates" / "programs.yaml").read_text()
    (folder / "programs.yaml").write_text(original)
    answers = {p.link: (404 if p.name == "Elfsight" else 200) for p in PROGRAMS}
    monkeypatch.setattr(cli, "affiliates_get", lambda ua: lambda url: Resp(answers[url], url))
    monkeypatch.setattr(aff.time, "sleep", lambda s: None)
    cli.main(["affiliates", "--check"])
    assert "(status changed)" in capsys.readouterr().out
    assert (folder / "programs.yaml").read_text() == original
    inv = json.loads((folder / "inventory.json").read_text())
    assert inv["status"]["Elfsight"]["status"] == "dead" and inv["status"]["Frase"]["status"] == "active"
    assert {p.name: p.status for p in aff.load(folder / "programs.yaml")}["Elfsight"] == "dead"


def _git(cwd, *args):
    import os
    import subprocess
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["git", "-c", "user.name=ace-test", "-c", "user.email=ace-test@example.invalid", *args], cwd=cwd, capture_output=True, text=True, check=True, env=env)


def _push(cwd, *paths):
    import os
    import shutil
    import subprocess
    env = {**os.environ, "PUSH_ATTEMPTS": "2", "PUSH_WAIT": "0", "PYTHON": shutil.which("python") or "python",
           "PYTHONPATH": str(ROOT), "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["bash", str(ROOT / "tools" / "push.sh"), "test run", *paths], cwd=cwd, capture_output=True,
                          text=True, env=env, timeout=120)


def test_push_keeps_this_runs_inventory_and_unions_the_opt_outs(tmp_path):
    import shutil
    if not shutil.which("git") or not shutil.which("bash"):
        pytest.skip("git or bash is not installed")
    remote = tmp_path / "remote.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    seed = tmp_path / "seed"
    _git(tmp_path, "clone", "-q", str(remote), str(seed))
    _git(seed, "checkout", "-q", "-b", "main")
    folder = seed / "data" / "affiliates"
    folder.mkdir(parents=True)
    (folder / "inventory.json").write_text(json.dumps({"generated": "2026-11-30", "status": {}}, indent=1) + "\n")
    (folder / "skip.json").write_text(json.dumps([{"url": "https://x.com/a/", "program": "Frase", "date": "2026-11-30", "why": "w"}], indent=1) + "\n")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-q", "-m", "seed")
    _git(seed, "push", "-q", "origin", "main")
    clones = []
    for name in ("owner", "runner"):
        _git(tmp_path, "clone", "-q", str(remote), str(tmp_path / name))
        clones.append(tmp_path / name)
    for clone, day, url in ((clones[0], "2026-12-03", "https://x.com/b/"), (clones[1], "2026-12-07", "https://x.com/c/")):
        (clone / "data" / "affiliates" / "inventory.json").write_text(json.dumps({"generated": day, "status": {}}, indent=1) + "\n")
        aff.add_skip(clone / "data" / "affiliates" / "skip.json", url, ["Jasper"], "w", day=day)
    assert _push(clones[0], "data").returncode == 0
    second = _push(clones[1], "data")
    assert second.returncode == 0, second.stderr
    check = tmp_path / "check"
    _git(tmp_path, "clone", "-q", str(remote), str(check))
    assert json.loads((check / "data" / "affiliates" / "inventory.json").read_text())["generated"] == "2026-12-07"  # this run wins
    skips = json.loads((check / "data" / "affiliates" / "skip.json").read_text())
    assert sorted((e["url"], e["program"]) for e in skips) == [("https://x.com/a/", "Frase"), ("https://x.com/b/", "Jasper"),
                                                               ("https://x.com/c/", "Jasper")]


def test_the_push_failed_artifacts_keep_the_affiliate_data():
    for name in ("weekly-audit.yml", "control.yml"):
        steps = yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text())["jobs"]
        step = next(s for job in steps.values() for s in job["steps"] if s.get("name", "").startswith("Keep the work"))
        assert "data/affiliates/" in step["with"]["path"].split(), name
    push = (ROOT / "tools" / "push.sh").read_text()
    assert "data/affiliates/inventory.json" in push.split('regenerated="', 1)[1].split('"', 1)[0]


# --- pages about the site itself never get program links -----------------------------------------

def test_utility_pages_are_recognised():
    from ace.affiliates import utility_page
    site = "https://affiliatemarketingforsuccess.com/"
    for path in ("about-alexios-lead-researcher-editor/", "affiliate-disclosure/", "about-us/", "about/",
                 "review-methodology-affiliate-marketing-for-success/", "privacy-policy/", "contact/", "contact-us/",
                 "editorial-policy/", "cookie-policy/", "terms-and-conditions/", "disclaimer/", "refund-policy/",
                 "author/alex/"):
        assert utility_page(site + path), path
    # articles that only start with such a word (the review of 2026-12-01 found the first four)
    for path in ("affiliate-marketing/affiliate-disclosure-examples/", "legal-ai-tools-for-lawyers/",
                 "contact-center-ai-software/", "editorial-calendar-tools/", "about-face/",
                 "affiliate-marketing/how-to-build-a-team/", "review/frase-vs-surfer/",
                 "affiliate-marketing/affiliate-marketing-terms-glossary/", "privacy-tools-for-bloggers/", ""):
        assert not utility_page(site + path), path
    assert not utility_page("https://frenchyfab.com/legal-considerations-for-french-bulldog-ownership/")


def test_a_statement_after_a_long_lead_still_counts_when_it_precedes_the_new_link():
    from ace import transform
    lead = "<p>" + ("NeuronWriter is a content research tool for solo publishers. " * 14) + "</p>"  # about 900 characters
    html = lead + "<p>Affiliate disclosure: This review contains affiliate links.</p><p>Alternatives: Frase.</p>"
    assert transform.has_general_statement(html, before=html.index("Alternatives"))
    late = "<p>" + ("Filler sentence about something else entirely here. " * 40) + "</p>" + html
    assert not transform.has_general_statement(late, before=late.index("Alternatives"))  # past the opening: not a disclosure


def test_an_affiliate_save_is_purged_with_the_first_programs_owner_id_as_its_marker():
    from ace import purgequeue
    from ace.affiliates import Program
    progs = [Program("Frase", "frase.io", "via", "https://www.frase.io/?via=alexios70", r"Frase"),
             Program("Jasper", "jasper.ai", "fpr", "https://jasper.ai?utm_source=partner&fpr=alexios81", r"Jasper")]
    assert purgequeue.expect_for("affiliate_links_added=2, disclosure_added=1 | programs: Jasper, Frase", progs) == 'fpr=alexios81"'
    assert purgequeue.expect_for("affiliate_links_added=1 | programs: Unknown", progs) == ""
    assert purgequeue.expect_for("box_added=1", progs) == purgequeue.BOX_CLASS_MARKER  # no products logged: a hand-written box
    assert purgequeue.expect_for("rel_added=2", progs) == ""



def test_the_inventory_never_lists_mentions_on_pages_about_the_site(tmp_path):
    import json
    from ace import affiliates
    from ace.affiliates import Program
    progs = [Program("Writesonic", "writesonic.com", "via", "https://writesonic.com?via=alexios32", r"Writesonic",
                     sites=["affiliatemarketingforsuccess.com"])]
    site = "https://affiliatemarketingforsuccess.com/"
    pages = [{"url": site + p, "status": 200, "affiliate_links": [], "mentions": ["Writesonic"]}
             for p in ("affiliate-disclosure/", "about-us/", "review/writesonic-review/")]
    (tmp_path / "audit.json").write_text(json.dumps({"pages": {"affiliatemarketingforsuccess.com": pages}, "sitemaps": {}}))
    inv = affiliates.discover(None, tmp_path, progs, out=tmp_path / "inventory.json")
    assert list(inv["mentions"]) == [site + "review/writesonic-review/"]


# --- only a sentence that discloses counts as a statement (review of 2026-12-01) --------------------

def test_prose_about_affiliate_links_inside_the_opening_is_not_a_statement():
    from ace import transform
    lead = "<p>" + "Pinterest is a visual search engine that rewards fresh pins and consistent posting. " * 9 + "</p>"
    link = "<p>I draft with Writesonic.</p>"
    for prose in ("Most bloggers use affiliate links to monetise their pins.",
                  "This guide explains why posts that contain affiliate links need a clear disclosure.",
                  "As a creator you may earn a commission on every sale you refer.",
                  "The FTC says to state clearly above the first affiliate link that you may earn a commission."):
        html = lead + f"<p>{prose}</p>" + link
        assert not transform.has_general_statement(html, before=html.index("Writesonic")), prose
    toc = lead + '<div class="toc"><ul><li>How to Use Affiliate Links on Pinterest</li></ul></div>' + link
    assert not transform.has_general_statement(toc, before=toc.index("Writesonic"))
    for statement in ("Affiliate disclosure: This review contains affiliate links.", "This post may contain affiliate links.",
                      "We may earn a commission when you buy through links on our site.",
                      "Affiliate Marketing for Success may receive a commission if you purchase through them."):
        html = lead + f"<p>{statement}</p>" + link
        assert transform.has_general_statement(html, before=html.index("Writesonic")), statement



def test_the_affiliate_marker_is_exact_when_one_owner_id_starts_another():
    from ace import purgequeue
    from ace.affiliates import Program
    progs = [Program("Copy.ai", "copy.ai", "via", "https://www.copy.ai?via=alexios", r"Copy\.ai"),
             Program("Writesonic", "writesonic.com", "via", "https://writesonic.com?via=alexios32", r"Writesonic"),
             Program("Odd", "odd.com", "ref", "https://odd.com/?ref=me&utm=x", r"Odd")]
    marker = purgequeue.expect_for("affiliate_links_added=1 | programs: Copy.ai", progs)
    stale = '<a href="https://writesonic.com?via=alexios32" rel="sponsored">Writesonic</a> and Copy.ai'
    fresh = stale.replace("and Copy.ai", 'and <a href="https://www.copy.ai?via=alexios" rel="sponsored nofollow noopener">Copy.ai</a>')
    assert marker not in stale and marker in fresh
    assert purgequeue.expect_for("affiliate_links_added=1 | programs: Odd", progs) == ""  # ID not last: no exact marker


def test_a_queue_past_its_cap_says_what_it_dropped(tmp_path, capsys, monkeypatch):
    from ace import purgequeue
    monkeypatch.setattr(purgequeue, "MAX_ENTRIES", 3)
    monkeypatch.setattr(purgequeue, "MAX_AGE_DAYS", 10**6)  # this test is about the cap, not the age limit
    new = [{"url": f"https://a.com/p{i}/", "expect": "", "saved": f"2026-12-01T00:00:0{i}Z", "run": "r"} for i in range(5)]
    purgequeue.add(new, tmp_path / "q.json")
    assert [e["url"] for e in purgequeue.load(tmp_path / "q.json")] == [f"https://a.com/p{i}/" for i in (2, 3, 4)]
    assert "2 oldest entries dropped" in capsys.readouterr().err
    assert purgequeue.add(new[:1], tmp_path / "fresh.json") and capsys.readouterr().err == ""   # under the cap: silent


# --- a program the post links but the shown page does not (a render layer removes it) -------------

def test_a_link_removed_at_render_is_reported_and_leaves_the_to_link_list(tmp_path):
    import csv, json
    from ace import affiliates
    from ace.affiliates import Program
    progs = [Program("MarketMuse", "marketmuse.com", "via", "https://www.marketmuse.com/?via=alexios", r"MarketMuse",
                     sites=["affiliatemarketingforsuccess.com"])]
    raw = '<p>Use <a class="wpil_keyword_link" href="https://www.marketmuse.com/?via=alexios">MarketMuse</a> daily.</p>'
    assert affiliates.linked_programs(raw, progs, "affiliatemarketingforsuccess.com") == {"MarketMuse"}
    url = "https://affiliatemarketingforsuccess.com/content-strategy-guide/"
    week = tmp_path / "reports" / "2026-12-01"
    week.mkdir(parents=True)
    with (week / "fix-log.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["site", "url", "post_id", "fixes", "status", "changes", "still_failing_on_live_page"])
        w.writerow(["affiliatemarketingforsuccess.com", url, "1", "", affiliates.RENDER_REMOVED, "programs: MarketMuse", ""])
    (tmp_path / "reports" / "refresh-2026-12-02").mkdir()
    (tmp_path / "reports" / "refresh-2026-12-02" / "fix-log.csv").write_text("site,url,post_id,fixes,status,changes,x\n"
                                                                                f"a,{url},1,box,fixed,box_updated=1,\n")
    assert affiliates.render_removed(tmp_path / "reports") == {url: ["MarketMuse"]}   # a box refresh says nothing about links
    audit = {"pages": {"affiliatemarketingforsuccess.com": [{"url": url, "status": 200, "affiliate_links": [], "mentions": ["MarketMuse"]}]}, "sitemaps": {}}
    (week / "audit.json").write_text(json.dumps(audit))
    inv = affiliates.discover(None, week, progs, out=tmp_path / "inventory.json")
    assert inv["mentions"] == {} and inv["removed_at_render"] == {url: ["MarketMuse"]}
