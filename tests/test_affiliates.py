"""Non-Amazon affiliate programs (ace/affiliates.py): the programs file, link classification,
linking mentions, link checks and the inventory. Offline: no network, no WordPress."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

from ace import affiliates as aff
from ace import config

ROOT = Path(__file__).resolve().parent.parent
PROGRAMS = aff.load(ROOT / "data" / "affiliates" / "programs.yaml")
BY = {p.name: p for p in PROGRAMS}
AMFS, EGP, MYSTIC = "affiliatemarketingforsuccess.com", "efficientgptprompts.com", "mysticaldigits.com"

# The owner's links as they appear on the live pages (crawl of 2026-11-30). Nothing else may be linked.
OWNER_LINKS = {
    "originality.ai": "https://originality.ai/ai-checker?via=alexios", "writesonic.com": "https://writesonic.com?via=alexios32",
    "frase.io": "https://www.frase.io/?via=alexios70", "copy.ai": "https://www.copy.ai?via=alexios",
    "marketmuse.com": "https://www.marketmuse.com/?via=alexios", "pictory.ai": "https://pictory.ai?ref=i2l35",
    "spreadsimple.com": "https://spreadsimple.com?via=alexios73", "bramework.com": "https://bramework.com/?fpr=alexios58",
    "wordpress.com": "https://wordpress.com/create/?aff=16591", "blogify.ai": "https://blogify.ai?fpr=743wm",
    "wpx.net": "https://wpx.net/?affid=2050", "jasper.ai": "https://jasper.ai?utm_source=partner&fpr=alexios81",
    "elfsight.com": "https://elfsight.com/?ref=d9f362df-f1ad-40ff-8fa4-80c8b0088105",
}
AI_WRITING = {"writesonic.com", "copy.ai", "jasper.ai", "frase.io", "originality.ai", "blogify.ai", "bramework.com",
              "marketmuse.com", "pictory.ai"}


def _entry(**over):
    entry = {"name": "Writesonic", "domain": "writesonic.com", "id_param": "via", "link": "https://writesonic.com?via=alexios32",
             "brand": "Writesonic", "sites": [AMFS], "status": "active", "checked": "2026-11-30"}
    return {**entry, **over}


# ---------- programs.yaml ----------

def test_the_programs_file_holds_exactly_the_owners_links_and_loads():
    known = {s.domain for s in config.load(ROOT / "sites.yaml").sites}
    programs = aff.load(ROOT / "data" / "affiliates" / "programs.yaml", known_sites=known)
    assert {p.domain: p.link for p in programs} == OWNER_LINKS
    for p in programs:
        assert AMFS in p.sites and p.status == "active"
        assert (EGP in p.sites) == (p.domain in AI_WRITING)
        assert not set(p.sites) & {MYSTIC, "plantastichaven.com", "frenchyfab.com", "micegoneguide.com", "gearuptofit.com", "gearuptogrow.com"}


@pytest.mark.parametrize("over, problem", [
    ({"link": "https://writesonic.evil.com?via=alexios32"}, "is not writesonic.com"),
    ({"link": "https://notwritesonic.com?via=alexios32"}, "is not writesonic.com"),
    ({"link": "https://writesonic.com?ref=alexios32"}, "ID parameter via="),
    ({"link": "https://writesonic.com?via="}, "ID parameter via="),
    ({"link": "http://writesonic.com?via=alexios32"}, "https"),
    ({"brand": "Writesonic("}, "not a valid regex"),
    ({"brand": "Writesonic|"}, "empty string"),
    ({"status": "live"}, "status must be"),
    ({"checked": "yesterday"}, "YYYY-MM-DD"),
    ({"sites": ["unknown.example"]}, "not in sites.yaml"),
    ({"id_param": ""}, "missing id_param"),
])
def test_config_validation_names_each_problem(over, problem):
    with pytest.raises(aff.ProgramError) as err:
        aff.parse_programs({"programs": [_entry(**over)]}, known_sites={AMFS})
    assert any(problem in p for p in err.value.problems), err.value.problems


def test_config_validation_accepts_a_subdomain_and_refuses_duplicates():
    ok = aff.parse_programs({"programs": [_entry(link="https://app.writesonic.com/x?via=alexios32")]})
    assert ok[0].owns("app.writesonic.com") and ok[0].owns("writesonic.com") and not ok[0].owns("xwritesonic.com")
    with pytest.raises(aff.ProgramError, match="name used twice"):
        aff.parse_programs({"programs": [_entry(), _entry(domain="writesonic.com")]})
    with pytest.raises(aff.ProgramError, match="programs:"):
        aff.parse_programs({"nothing": []})


def test_default_programs_follow_the_file_and_a_missing_file_means_none(tmp_path):
    path = tmp_path / "programs.yaml"
    assert aff.default_programs(path) == []
    path.write_text(yaml.safe_dump({"programs": [_entry()]}))
    assert [p.name for p in aff.default_programs(path)] == ["Writesonic"]


# ---------- classify ----------

@pytest.mark.parametrize("href, kind, name", [
    ("https://writesonic.com?via=alexios32", "program", "Writesonic"),
    ("https://www.frase.io/?via=alexios70", "program", "Frase"),
    ("https://jasper.ai?utm_source=partner&fpr=alexios81", "program", "Jasper"),
    ("https://31018nljqcstt8xdbpi2zk-p20.hop.clickbank.net/?tid=GEARUPTOFIT", "network", "clickbank"),
    ("https://75358bbckaitcrfnnev8wnzg21.hop.clickbank.net", "network", "clickbank"),
    ("https://shop.sjv.io/c/123/456/789", "network", "impact"),
    ("https://goto.walmart.com/c/1/2/3?veh=aff", "network", "walmart"),
    ("https://www.awin1.com/cread.php?awinmid=1&awinaffid=2", "network", "awin"),
    ("https://www.shareasale.com/r.cfm?b=1&u=2", "network", "shareasale"),
    ("https://www.anrdoezrs.net/click-1-2", "network", "cj"),
    ("https://click.linksynergy.com/deeplink?id=x", "network", "rakuten"),
    ("https://go.skimresources.com/?id=1", "network", "skimlinks"),
    ("https://redirect.viglink.com/?key=1", "network", "sovrn"),
    ("https://example.grsm.io/x", "network", "partnerstack"),
    ("https://www.avantlink.com/click.php?tt=cl", "network", "avantlink"),
    ("https://track.flexlinkspro.com/g.ashx?foid=1", "network", "flexoffers"),
    ("https://shop.example.com/?rfsn=123", "network", "refersion"),
    ("https://www.digistore24.com/redir/1/x/", "network", "digistore"),
    ("https://rover.ebay.com/rover/1/711", "network", "ebay"),
    ("https://www.ebay.com/itm/1?campid=533", "network", "ebay"),
    ("https://goto.target.com/c/1/2/3", "network", "target"),
    ("https://bestbuy.7tiv.net/c/1/2/3", "network", "bestbuy"),
])
def test_classify_names_programs_and_networks(href, kind, name):
    hit = aff.classify(href, PROGRAMS)
    assert hit is not None and (hit.kind, hit.name) == (kind, name)


@pytest.mark.parametrize("href", [
    "https://www.awin.com/us/publishers", "https://help.awin.com/advertisers/docs/en/post-upgrade-checklist-sas",
    "https://impact.com/", "https://impact.com/partnerships/types-of-affiliate-publishers/",
    "https://www.shareasale.com/", "https://account.shareasale.com/newsignup.cfm",
    "https://www.vin.com/veterinarypartner/default.aspx?pid=19239&id=9353924", "https://www.rhs.org.uk/advice/profile?pid=841",
    "https://writesonic.com/blog", "https://originality.ai/", "https://www.amazon.com/dp/B000000001?tag=x-20",
    "/go/writesonic/", "mailto:a@b.com", "",
])
def test_classify_ignores_network_homepages_and_ordinary_links(href):
    assert aff.classify(href, PROGRAMS) is None


def test_classify_records_the_ids_it_sees():
    assert aff.classify("https://x.hop.clickbank.net/?tid=GEARUPTOFIT", PROGRAMS).ids == {"tid": "GEARUPTOFIT"}
    assert aff.classify("https://writesonic.com?via=someoneelse", PROGRAMS).ids == {"via": "someoneelse"}


# ---------- link_mentions ----------

def _links(html):
    return re.findall(r'<a href="([^"]+)" rel="sponsored nofollow noopener" target="_blank">([^<]+)</a>', html)


def test_link_mentions_links_the_first_mention_only():
    post = "<p>Writesonic writes fast. Writesonic is cheap.</p><p>More on Writesonic.</p>"
    out, added = aff.link_mentions(post, PROGRAMS, AMFS)
    assert [p.name for p in added] == ["Writesonic"]
    assert out == ('<p><a href="https://writesonic.com?via=alexios32" rel="sponsored nofollow noopener" target="_blank">Writesonic</a>'
                   " writes fast. Writesonic is cheap.</p><p>More on Writesonic.</p>")


def test_link_mentions_escapes_the_link_and_keeps_the_text():
    out, _ = aff.link_mentions("<p>Try Jasper AI today.</p>", PROGRAMS, AMFS)
    assert _links(out) == [("https://jasper.ai?utm_source=partner&amp;fpr=alexios81", "Jasper AI")]


@pytest.mark.parametrize("post", [
    "<h2>Writesonic review</h2>",
    "<h3>Why <em>Writesonic</em></h3>",
    '<p><a href="https://example.com/review">Writesonic</a> is reviewed here.</p>',
    "<!-- <p>Writesonic</p> -->",
    "<p><code>Writesonic</code> and <kbd>x</kbd></p>",
    "<pre>Writesonic</pre>",
    "<script>var x = '<p>Writesonic</p>';</script>",
    "<style>p::after{content:'Writesonic'}</style>",
    "<textarea><p>Writesonic</p></textarea>",
    '<p>[su_note title="Writesonic"]Notes[/su_note]</p>',
    '<div class="ace-quick-picks"><p>Writesonic</p><ul><li>Writesonic</li></ul></div>',
    '<p class="ace-disclosure">Writesonic</p>',
    "<!-- wp:acme/review {\"x\":1} --><p>Writesonic</p><!-- /wp:acme/review -->",
    "<div>Writesonic in a bare div</div>",
    "<blockquote>Writesonic quoted</blockquote>",
    "<p>writesonic in lower case and WRITESONIC in capitals</p>",
    "<p>NotWritesonic and Writesonics and writesonic.com and Writesonic-made</p>",
    "<aside><p>Writesonic in a callout</p></aside>",
])
def test_link_mentions_never_links_outside_reading_text(post):
    out, added = aff.link_mentions(post, PROGRAMS, AMFS)
    assert (out, added) == (post, [])  # byte-identical


@pytest.mark.parametrize("post", ["<ul><li>We use Writesonic.</li></ul>", "<table><tr><td>Writesonic</td></tr></table>",
                                  "<p><strong>Writesonic</strong> leads.</p>", "<!-- wp:paragraph --><p>Writesonic</p><!-- /wp:paragraph -->",
                                  "<!-- wp:core/list --><ul><li>Writesonic</li></ul><!-- /wp:core/list -->"])
def test_link_mentions_links_paragraphs_list_items_and_cells(post):
    out, added = aff.link_mentions(post, PROGRAMS, AMFS)
    assert [p.name for p in added] == ["Writesonic"] and len(_links(out)) == 1


def test_link_mentions_skips_programs_the_post_already_links():
    post = '<p>Writesonic is great.</p><p>See <a href="https://www.writesonic.com/pricing">pricing</a>.</p>'
    assert aff.link_mentions(post, PROGRAMS, AMFS) == (post, [])


def test_link_mentions_is_idempotent_and_byte_identical_when_nothing_is_added():
    post = "<p>Copy.ai, Writesonic and Frase.io compared.</p><h2>Copy.ai</h2><p>Copy.ai again</p>"
    once, added = aff.link_mentions(post, PROGRAMS, AMFS)
    assert {p.name for p in added} == {"Copy.ai", "Writesonic", "Frase"}
    assert _links(once) == [("https://www.copy.ai?via=alexios", "Copy.ai"), ("https://writesonic.com?via=alexios32", "Writesonic"),
                            ("https://www.frase.io/?via=alexios70", "Frase.io")]
    assert aff.link_mentions(once, PROGRAMS, AMFS) == (once, [])


def test_link_mentions_links_at_most_three_programs_and_counts_existing_links():
    post = "<p>Writesonic, Copy.ai, Frase, MarketMuse and Pictory.</p>"
    out, added = aff.link_mentions(post, PROGRAMS, AMFS)
    assert [p.name for p in added] == ["Writesonic", "Copy.ai", "Frase"]  # the earliest mentioned
    assert aff.link_mentions(out, PROGRAMS, AMFS) == (out, [])  # idempotent: the cap is reached
    linked = '<p>Read <a href="https://bramework.com/?fpr=alexios58">this</a>.</p>' + post
    assert len(aff.link_mentions(linked, PROGRAMS, AMFS)[1]) == 2
    assert len(aff.link_mentions(post, PROGRAMS, AMFS, max_programs=5)[1]) == 5


def test_link_mentions_respects_each_programs_sites_and_status():
    post = "<p>WPX Hosting, Writesonic and Jasper AI.</p>"
    assert [p.name for p in aff.link_mentions(post, PROGRAMS, EGP)[1]] == ["Writesonic", "Jasper"]  # WPX is for AMFS only
    assert aff.link_mentions(post, PROGRAMS, "gearuptofit.com") == (post, [])
    paused = [aff.Program(**{**{k: getattr(p, k) for k in ("name", "domain", "id_param", "link", "brand", "sites", "checked")},
                             "status": "dead" if p.name == "Writesonic" else p.status}) for p in PROGRAMS]
    assert [p.name for p in aff.link_mentions(post, paused, AMFS)[1]] == ["WPX Hosting", "Jasper"]


def test_jasper_the_crystal_is_never_linked():
    crystal = "<p>Red Jasper is a grounding stone. Jasper crystals pair with Jasper.</p>"
    for site in (MYSTIC, AMFS):
        assert aff.link_mentions(crystal, PROGRAMS, site) == (crystal, [])
    assert aff.link_mentions("<p>Jasper AI writes.</p>", PROGRAMS, MYSTIC) == ("<p>Jasper AI writes.</p>", [])


def test_link_mentions_is_case_sensitive_and_keeps_entities_and_other_bytes():
    post = "<p>COPY.AI &amp; copy.ai &mdash; then Copy.ai.</p>\n<p>  spaced  </p>"
    out, added = aff.link_mentions(post, PROGRAMS, AMFS)
    assert out == post.replace("then Copy.ai.", 'then <a href="https://www.copy.ai?via=alexios" rel="sponsored nofollow noopener" target="_blank">Copy.ai</a>.')


def test_audit_html_records_links_and_mentions_but_no_text():
    page = ('<html><body><header><a href="https://writesonic.com?via=alexios32">menu</a></header>'
            '<div class="entry-content"><p>Frase and Copy.ai.</p><p><a href="https://x.hop.clickbank.net/?tid=T" rel="nofollow">buy</a>'
            ' <a href="https://www.copy.ai?via=alexios" rel="sponsored">c</a></p></div>'
            '<aside><p>Pictory</p></aside><footer><p>Writesonic</p></footer></body></html>')
    links, mentions = aff.audit_html(page, PROGRAMS, AMFS)
    assert links == [{"program": "clickbank", "href": "https://x.hop.clickbank.net/?tid=T", "rel_ok": False},
                     {"program": "Copy.ai", "href": "https://www.copy.ai?via=alexios", "rel_ok": True}]
    assert mentions == ["Frase"]  # Copy.ai is linked; chrome text and the header link are outside the article
    assert aff.audit_html(page, PROGRAMS, MYSTIC)[1] == []


# ---------- check_links ----------

class Resp:
    def __init__(self, code, url):
        self.status_code, self.url = code, url


def _getter(answers):
    calls = []

    def get(url):
        calls.append(url)
        answer = answers[url]
        if isinstance(answer, Exception):
            raise answer
        return Resp(*answer)
    get.calls = calls
    return get


def _with(program, **over):
    fields = ("name", "domain", "id_param", "link", "brand", "sites", "status", "checked")
    return aff.Program(**{**{k: getattr(program, k) for k in fields}, **over})


def test_check_links_marks_dead_and_alive_and_leaves_bot_walls_and_paused_alone():
    ws, fr, cp, mm, pc = (BY[n] for n in ("Writesonic", "Frase", "Copy.ai", "MarketMuse", "Pictory"))
    get = _getter({
        ws.link: (200, "https://app.writesonic.com/signup"),       # alive: 200 on the program's domain
        fr.link: (404, "https://www.frase.io/404"),                 # dead
        cp.link: (200, "https://parked-domains.example/copy"),      # 200, but off the program's domain: dead
        mm.link: (403, "https://www.marketmuse.com/?via=alexios"),  # a bot wall: unknown, status unchanged
    })
    got = aff.check_links([ws, fr, cp, mm, _with(pc, status="paused")], get, pause=0)
    assert {n: (r["result"], r["status"]) for n, r in got.items()} == {
        "Writesonic": ("alive", "active"), "Frase": ("dead", "dead"), "Copy.ai": ("dead", "dead"),
        "MarketMuse": ("blocked", "active"), "Pictory": ("paused", "paused")}
    assert pc.link not in get.calls and get.calls.count(fr.link) == 2  # a failure is tried twice
    revived = aff.check_links([_with(fr, status="dead")], _getter({fr.link: (200, "https://www.frase.io/")}), pause=0)
    assert revived["Frase"]["status"] == "active"


def test_check_links_counts_no_answer_as_dead():
    import requests
    got = aff.check_links([BY["Blogify"]], _getter({BY["Blogify"].link: requests.ConnectionError("x")}), pause=0)
    assert got["Blogify"]["result"] == "dead" and got["Blogify"]["error"] == "ConnectionError"


def test_write_status_rewrites_only_changed_programs(tmp_path):
    path = tmp_path / "programs.yaml"
    original = (ROOT / "data" / "affiliates" / "programs.yaml").read_text()
    path.write_text(original)
    same = {"Writesonic": {"status": "active"}, "MarketMuse": {"status": "active"}}
    assert aff.write_status(path, same, day="2026-12-07") == [] and path.read_text() == original
    assert aff.write_status(path, {"Frase": {"status": "dead"}, "Writesonic": {"status": "active"}}, day="2026-12-07") == ["Frase"]
    text = path.read_text()
    after = {p.name: p for p in aff.load(path)}
    assert [n for n, p in after.items() if p.status == "dead"] == ["Frase"]
    assert (after["Frase"].checked, after["Writesonic"].checked) == ("2026-12-07", "2026-11-30")
    assert text.splitlines()[:20] == original.splitlines()[:20]  # the comments stay
    assert len(text.splitlines()) == len(original.splitlines())


# ---------- inventory ----------

def _audit(tmp_path, pages):
    report = tmp_path / "reports" / "2026-12-07"
    report.mkdir(parents=True)
    (report / "audit.json").write_text(json.dumps({"pages": pages, "sitemaps": {}}))
    return report


def test_discover_writes_the_inventory_shape_without_text(tmp_path):
    cfg = config.load(ROOT / "sites.yaml")
    report = _audit(tmp_path, {
        AMFS: [
            {"url": f"https://{AMFS}/a/", "status": 200, "title": "SECRET TITLE", "mentions": ["Frase"], "affiliate_links": [
                {"program": "Writesonic", "href": "https://writesonic.com?via=alexios32", "rel_ok": True},
                {"program": "Writesonic", "href": "https://writesonic.com?via=alexios32", "rel_ok": False}]},
            {"url": f"https://{AMFS}/b/", "status": 200, "mentions": [], "affiliate_links": [
                {"program": "Writesonic", "href": "https://writesonic.com?via=alexios32", "rel_ok": True}]},
            {"url": f"https://{AMFS}/gone/", "status": 404, "affiliate_links": [
                {"program": "Frase", "href": "https://www.frase.io/?via=alexios70", "rel_ok": True}]},
        ],
        "gearuptofit.com": [{"url": "https://gearuptofit.com/x/", "status": 200, "mentions": [], "affiliate_links": [
            {"program": "clickbank", "href": "https://x.hop.clickbank.net/?tid=GEARUPTOFIT", "rel_ok": False}]}],
    })
    out = tmp_path / "data" / "affiliates" / "inventory.json"
    inv = aff.discover(cfg, report, PROGRAMS, out=out, check={"date": "2026-12-07", "results": {}})
    assert json.loads(out.read_text()) == inv
    assert set(inv) == {"generated", "source", "programs", "networks", "pages", "mentions", "check"}
    ws = next(p for p in inv["programs"] if p["name"] == "Writesonic")
    assert {k: ws[k] for k in ("links", "pages", "sites", "ids", "missing_sponsored", "status", "mention_pages")} == {
        "links": 3, "pages": 2, "sites": [AMFS], "ids": {"via=alexios32": 3}, "missing_sponsored": 1, "status": "active", "mention_pages": 0}
    frase = next(p for p in inv["programs"] if p["name"] == "Frase")
    assert (frase["links"], frase["mention_pages"]) == (0, 1)  # the 404 page does not count
    assert [p["name"] for p in inv["programs"]] == [p.name for p in PROGRAMS]
    assert inv["networks"] == [{"name": "clickbank", "links": 1, "pages": 1, "sites": ["gearuptofit.com"], "ids": {"tid=GEARUPTOFIT": 1},
                                "missing_sponsored": 1}]
    assert inv["pages"][f"https://{AMFS}/a/"] == [["Writesonic", "https://writesonic.com?via=alexios32", True],
                                                  ["Writesonic", "https://writesonic.com?via=alexios32", False]]
    assert inv["mentions"] == {f"https://{AMFS}/a/": ["Frase"]}
    assert "SECRET" not in out.read_text()
    only = aff.discover(cfg, report, PROGRAMS, out=tmp_path / "only.json", sites=["gearuptofit.com"])
    assert only["pages"] == {"https://gearuptofit.com/x/": [["clickbank", "https://x.hop.clickbank.net/?tid=GEARUPTOFIT", False]]}


def test_discover_refuses_an_audit_without_affiliate_fields_and_keeps_the_last_check(tmp_path):
    cfg = config.load(ROOT / "sites.yaml")
    out = tmp_path / "inventory.json"
    out.write_text(json.dumps({"check": {"date": "2026-12-01", "results": {"Frase": {"result": "alive"}}}}))
    old = _audit(tmp_path, {AMFS: [{"url": f"https://{AMFS}/a/", "status": 200}]})
    with pytest.raises(ValueError, match="predates"):
        aff.discover(cfg, old, PROGRAMS, out=out)
    (old / "audit.json").write_text(json.dumps({"pages": {AMFS: [{"url": f"https://{AMFS}/a/", "status": 200, "affiliate_links": []}]}}))
    inv = aff.discover(cfg, old, PROGRAMS, out=out)
    assert inv["check"]["date"] == "2026-12-01" and inv["pages"] == {}


# ---------- disclosure and rel ----------

from ace import transform  # noqa: E402


def test_affiliate_disclosure_only_when_no_statement_is_visible():
    out, n = transform.add_affiliate_disclosure("<p>Body</p>", "A & B")
    assert n == 1 and out.startswith('<p class="ace-disclosure"') and "A &amp; B may earn a commission at no extra cost to you." in out
    assert "This article contains affiliate links. If you buy through them," in out
    assert transform.add_affiliate_disclosure(out, "A & B") == (out, 0)
    for has in ("<p>As an Amazon Associate, we earn from qualifying purchases.</p>", "<p>This post contains affiliate links.</p>",
                "<p>We may earn a commission.</p>"):
        assert transform.add_affiliate_disclosure(has + "<p>x</p>", "S") == (has + "<p>x</p>", 0)
    hidden = "<!-- contains affiliate links --><p>x</p>"
    assert transform.add_affiliate_disclosure(hidden, "S")[1] == 1  # a comment is not a statement


def test_affiliate_disclosure_is_block_editor_aware():
    block = "<!-- wp:paragraph --><p>x</p><!-- /wp:paragraph -->"
    out, n = transform.add_affiliate_disclosure(block, "S")
    assert n == 1 and out.startswith("<!-- wp:html -->\n<p class=\"ace-disclosure\"") and out.endswith(block)
    classic, _ = transform.add_affiliate_disclosure("<p>x</p>", "S")
    assert "wp:html" not in classic


@pytest.mark.parametrize("before, after", [
    ('<a href="https://writesonic.com?via=alexios32">w</a>', '<a href="https://writesonic.com?via=alexios32" rel="sponsored nofollow noopener">w</a>'),
    ('<a href="https://x.hop.clickbank.net/?tid=GEARUPTOFIT" rel="noopener">b</a>', '<a href="https://x.hop.clickbank.net/?tid=GEARUPTOFIT" rel="noopener sponsored nofollow">b</a>'),
    ("<a href=https://x.hop.clickbank.net/ rel=nofollow>b</a>", '<a href=https://x.hop.clickbank.net/ rel="nofollow sponsored noopener">b</a>'),
    ('<a rel="NoFollow" href="https://www.copy.ai?via=alexios" rel="external">c</a>', '<a rel="NoFollow external sponsored noopener" href="https://www.copy.ai?via=alexios">c</a>'),
    ('<a href="https://jasper.ai?utm_source=partner&amp;fpr=alexios81"/>', '<a href="https://jasper.ai?utm_source=partner&amp;fpr=alexios81" rel="sponsored nofollow noopener"/>'),
])
def test_affiliate_rel_is_merged(before, after):
    out, n = transform.fix_affiliate_rel(before, PROGRAMS)
    assert (out, n) == (after, 1)
    assert transform.fix_affiliate_rel(out, PROGRAMS) == (out, 0)


@pytest.mark.parametrize("post", [
    '<a href="https://www.copy.ai?via=alexios" rel="sponsored">c</a>',
    '<a href="https://impact.com/">network homepage</a>', '<a href="https://www.amazon.com/dp/B000000001?tag=x-20">amazon</a>',
    '<a data-href="https://writesonic.com?via=alexios32">no real href</a>',
    '<!-- <a href="https://writesonic.com?via=alexios32">old</a> -->',
    '[btn url="<a href=\'https://writesonic.com?via=alexios32\'>x</a>"]',
    '<!-- wp:acme/cta --><a href="https://writesonic.com?via=alexios32">x</a><!-- /wp:acme/cta -->',
])
def test_affiliate_rel_leaves_other_links_comments_shortcodes_and_plugin_blocks_alone(post):
    assert transform.fix_affiliate_rel(post, PROGRAMS) == (post, 0)


# ---------- the audit ----------

from ace import page as pagemod, report, score  # noqa: E402
from ace.config import Config, Site  # noqa: E402

AMFS_SITE = Site(domain=AMFS, name="Affiliate Marketing for Success")
LIVE = ('<html><head><title>T</title><meta name="description" content="d"></head><body><nav><a href="/">Home</a></nav>'
        '<article><div class="entry-content">{}</div></article><aside><p>Pictory banner</p></aside></body></html>')


def test_parse_records_affiliate_links_and_mentions_and_scoring_flags_them(tmp_path):
    body = ('<p>We compared Writesonic and Copy.ai.</p>'
            '<p><a href="https://www.copy.ai?via=alexios">Copy.ai</a> and <a href="https://x.hop.clickbank.net/?tid=T" rel="sponsored">hop</a></p>')
    url = f"https://{AMFS}/review/x/"
    page = pagemod.parse(url, LIVE.format(body), PROGRAMS)
    page.status = 200
    assert page.affiliate_links == [{"program": "Copy.ai", "href": "https://www.copy.ai?via=alexios", "rel_ok": False},
                                    {"program": "clickbank", "href": "https://x.hop.clickbank.net/?tid=T", "rel_ok": True}]
    assert page.mentions == ["Writesonic"]
    cfg = Config("papalex", "www.amazon.com", [AMFS_SITE])
    issues, _ = score.page_issues(page, AMFS_SITE, cfg)
    assert {"affiliate_link_missing_sponsored", "affiliate_mention_unlinked"} <= set(issues)
    report.save_audit(tmp_path, {AMFS: [page]}, {AMFS: {}})
    again = report.load_audit(tmp_path)[0][AMFS][0]
    assert (again.affiliate_links, again.mentions) == (page.affiliate_links, page.mentions)
    for code in ("affiliate_link_missing_sponsored", "affiliate_mention_unlinked"):
        assert code in report.ISSUE_TEXT


def test_parse_flags_nothing_on_a_clean_page_or_another_site():
    clean = '<p>Plain text.</p><p><a href="https://writesonic.com?via=alexios32" rel="sponsored nofollow">Writesonic</a></p>'
    page = pagemod.parse(f"https://{AMFS}/x/", LIVE.format(clean), PROGRAMS)
    assert page.mentions == [] and all(l["rel_ok"] for l in page.affiliate_links)
    crystal = pagemod.parse(f"https://{MYSTIC}/jasper/", LIVE.format("<p>Jasper AI and Jasper stones, Writesonic.</p>"), PROGRAMS)
    assert crystal.mentions == [] and crystal.affiliate_links == []


def test_audits_saved_before_the_affiliate_fields_still_load(tmp_path):
    (tmp_path / "audit.json").write_text(json.dumps({"pages": {AMFS: [{"url": f"https://{AMFS}/x/", "status": 200, "links": []}]}, "sitemaps": {}}))
    page = report.load_audit(tmp_path)[0][AMFS][0]
    assert (page.affiliate_links, page.mentions) == ([], [])
