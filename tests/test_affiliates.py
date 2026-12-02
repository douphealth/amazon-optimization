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
# Statuses as of the reviewed crawl of 2026-11-30: the live inventory changes with every weekly link
# check (MarketMuse redirected to siteimprove.com on 2026-12-01), the behaviour under test does not.
STATUS_FIXTURE = ROOT / "tests" / "fixtures" / "affiliate-status-2026-11-30.json"
PROGRAMS = aff.load(ROOT / "data" / "affiliates" / "programs.yaml", inventory=STATUS_FIXTURE)
BY = {p.name: p for p in PROGRAMS}
AMFS, EGP, MYSTIC = "affiliatemarketingforsuccess.com", "efficientgptprompts.com", "mysticaldigits.com"

# The owner's links as they appear on the live pages (crawl of 2026-11-30), and the three the owner
# supplied on 2026-12-02 (verified to land on the program's site). Nothing else may be linked.
OWNER_LINKS = {
    "originality.ai": "https://originality.ai/ai-checker?via=alexios", "writesonic.com": "https://writesonic.com?via=alexios32",
    "frase.io": "https://www.frase.io/?via=alexios70", "copy.ai": "https://www.copy.ai?via=alexios",
    "marketmuse.com": "https://www.marketmuse.com/?via=alexios", "pictory.ai": "https://pictory.ai?ref=i2l35",
    "spreadsimple.com": "https://spreadsimple.com?via=alexios73", "bramework.com": "https://bramework.com/?fpr=alexios58",
    "wordpress.com": "https://wordpress.com/create/?aff=16591", "blogify.ai": "https://blogify.ai?fpr=743wm",
    "wpx.net": "https://wpx.net/?affid=2050", "jasper.ai": "https://jasper.ai?utm_source=partner&fpr=alexios81",
    "elfsight.com": "https://elfsight.com/?ref=d9f362df-f1ad-40ff-8fa4-80c8b0088105",
    "neuronwriter.com": "https://app.neuronwriter.com/ar/f112d1bf73cd665641057acc448f2e60",
    "kinsta.com": "https://kinsta.com?kaid=TIPIULOFLGWF", "quillbot.com": "https://quillbot.sjv.io/qWXYBL",
}
AI_WRITING = {"writesonic.com", "copy.ai", "jasper.ai", "frase.io", "originality.ai", "blogify.ai", "bramework.com",
              "marketmuse.com", "pictory.ai", "neuronwriter.com", "quillbot.com"}
ADDED = {"NeuronWriter", "Kinsta", "QuillBot"}  # programs added on 2026-12-02
RETIRED = {"MarketMuse"}  # the owner's decision of 2026-12-02 (programs.yaml `status: retired`)


def _entry(**over):
    entry = {"name": "Writesonic", "domain": "writesonic.com", "id_param": "via", "link": "https://writesonic.com?via=alexios32",
             "brand": "Writesonic", "sites": [AMFS], "status": "active", "checked": "2026-11-30"}
    return {**entry, **over}


# ---------- programs.yaml ----------

def test_the_programs_file_holds_exactly_the_owners_links_and_loads():
    known = {s.domain for s in config.load(ROOT / "sites.yaml").sites}
    programs = aff.load(ROOT / "data" / "affiliates" / "programs.yaml", known_sites=known, inventory=STATUS_FIXTURE)
    assert {p.domain: p.link for p in programs} == OWNER_LINKS
    for p in programs:
        assert AMFS in p.sites and p.status == ("retired" if p.name in RETIRED else "active")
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
    ({"id_param": ""}, "no id_param and no path"),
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


def test_a_broken_programs_file_never_stops_the_audit_or_the_fixer(tmp_path, capsys):
    path = tmp_path / "broken.yaml"
    path.write_text(yaml.safe_dump({"programs": [_entry(link="https://evil.example/?via=x")]}))
    with pytest.raises(aff.ProgramError):
        aff.default_programs(path)
    assert aff.usable_programs(path) == [] and aff.usable_programs(path) == []
    assert capsys.readouterr().out.count("does not load") == 1  # said once, not once per page
    path.write_text("programs: [unclosed")
    assert aff.usable_programs(path) == []


def test_reading_a_long_page_stays_fast():
    import time
    body = "".join(f'<h2>S{i}</h2><p>Text {i} on Writesonic, <a href="https://example.com/{i}">a link</a> <b>x</b>.</p>'
                   f"<ul><li>one</li><li>two</li></ul><table><tr><td>a</td><td>b</td></tr></table>" for i in range(800))
    started = time.perf_counter()
    out, added = aff.link_mentions(body, PROGRAMS, AMFS)
    aff.audit_html(f'<div class="entry-content">{body}</div>', PROGRAMS, AMFS)
    assert [p.name for p in added] == ["Writesonic"] and time.perf_counter() - started < 2.0  # was quadratic: seconds per page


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
    post = "<p>Writesonic, Copy.ai, Frase, Kinsta and Pictory.</p>"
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
    fields = ("name", "domain", "id_param", "link", "brand", "sites", "status", "checked", "tracking_host")
    return aff.Program(**{**{k: getattr(program, k) for k in fields}, **over})


def test_check_links_marks_dead_and_alive_and_leaves_bot_walls_and_paused_alone():
    ws, fr, cp, mm, pc = (BY[n] for n in ("Writesonic", "Frase", "Copy.ai", "MarketMuse", "Pictory"))
    get = _getter({
        ws.link: (200, "https://app.writesonic.com/signup"),       # alive: 200 on the program's domain
        fr.link: (404, "https://www.frase.io/404"),                 # dead
        cp.link: (200, "https://parked-domains.example/copy"),      # 200, but off the program's domain: dead
        mm.link: (403, "https://www.marketmuse.com/?via=alexios"),  # a bot wall: unknown, status unchanged
    })
    got = aff.check_links([ws, fr, cp, _with(mm, status="active"), _with(pc, status="paused")], get, pause=0)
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


def test_record_status_writes_the_inventory_and_never_programs_yaml(tmp_path):
    folder = tmp_path / "affiliates"
    folder.mkdir()
    programs_file = folder / "programs.yaml"
    original = (ROOT / "data" / "affiliates" / "programs.yaml").read_text()
    programs_file.write_text(original)
    inventory = folder / "inventory.json"
    results = {"Frase": {"result": "dead", "status": "dead"}, "Writesonic": {"result": "alive", "status": "active"},
               "MarketMuse": {"result": "blocked", "status": "active"}}
    assert aff.record_status(inventory, results, day="2026-12-07") == ["Frase"]
    assert programs_file.read_text() == original
    after = {p.name: p for p in aff.load(programs_file)}
    assert [n for n, p in after.items() if p.status == "dead"] == ["Frase"]
    assert (after["Frase"].checked, after["Writesonic"].checked, after["MarketMuse"].checked) == ("2026-12-07", "2026-12-07", "")
    assert "MarketMuse" not in json.loads(inventory.read_text())["status"]  # a bot wall says nothing
    assert aff.record_status(inventory, results, day="2026-12-14") == []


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
    assert set(inv) == {"generated", "source", "programs", "networks", "pages", "mentions", "check", "status", "removed_at_render"}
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


def test_affiliate_disclosure_only_when_no_general_statement_is_visible():
    out, n = transform.add_affiliate_disclosure("<p>Body</p>", "A & B")
    assert n == 1 and out.startswith('<p class="ace-disclosure"') and "A &amp; B may earn a commission at no extra cost to you." in out
    assert "This article contains affiliate links. If you buy through them," in out
    assert transform.add_affiliate_disclosure(out, "A & B") == (out, 0)
    for has in ("<p>This post contains affiliate links.</p>", "<p>We may earn a commission.</p>"):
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


# ---------- the fixer, against a fake WordPress ----------

from ace import fixer, ledger, verification  # noqa: E402

TODAY = "2026-12-07"


class FakeWP:
    """A WordPress that stores post bodies by URL. The live page is the stored body in a theme."""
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


def _rows(cfg, bodies):
    pages = []
    for url, body in bodies.items():
        page = pagemod.parse(url, LIVE.format(body), PROGRAMS)
        page.status = 200
        pages.append(page)
    by_site: dict = {}
    for p in pages:
        by_site.setdefault(urlsplit_host(p.url), []).append(p)
    return score.build_rows(cfg, by_site, {}, {})


def urlsplit_host(url):
    return url.split("/")[2]


def _kw(tmp_path, **over):
    return {**dict(backups=tmp_path / "backups", pause=0, wp_factory=FakeWP, verify=_live, log=lambda *_: None,
                   edits=tmp_path / "data" / "edits.csv", fingerprints=tmp_path / "fp.json", programs=PROGRAMS), **over}


ARTICLE = ("<!-- wp:paragraph --><p>We compared Writesonic, Copy.ai and Jasper AI for a month.</p><!-- /wp:paragraph -->"
           "<!-- wp:heading --><h2>Frase</h2><!-- /wp:heading -->"
           '<!-- wp:paragraph --><p>Then <a href="https://x.hop.clickbank.net/?tid=T">this offer</a> and Writesonic again.</p><!-- /wp:paragraph -->')


def test_fixer_links_mentions_adds_the_disclosure_hardens_rel_verifies_live_and_writes_the_ledger(tmp_path, monkeypatch):
    url = f"https://{AMFS}/review/ai-writers/"
    FakeWP.store, FakeWP.saved = {url: ARTICLE}, []
    cfg = Config("papalex", "www.amazon.com", [AMFS_SITE], auto_fix=["affiliate_links", "affiliate_rel"])
    rows = _rows(cfg, {url: ARTICLE})
    assert {"affiliate_mention_unlinked", "affiliate_link_missing_sponsored"} <= set(rows[0].issues)
    assert [a.fixes for a in fixer.plan(cfg, rows, programs=PROGRAMS)] == [["affiliate_links", "affiliate_rel"]]
    monkeypatch.setattr(ledger, "today", lambda: TODAY)

    dry = fixer.run(cfg, rows, tmp_path / "reports" / TODAY, **_kw(tmp_path))[0]
    assert dry.status == "would_change" and FakeWP.saved == [] and FakeWP.store[url] == ARTICLE

    a = fixer.run(cfg, rows, tmp_path / "reports" / TODAY, apply=True, **_kw(tmp_path))[0]
    assert a.status == "fixed" and a.remaining == [] and FakeWP.saved == [url]
    body = FakeWP.store[url]
    assert [p.name for p in a.linked] == ["Writesonic", "Copy.ai", "Jasper"]
    for p in a.linked:
        assert f'href="{p.link.replace("&", "&amp;")}"' in body
    assert body.count("writesonic.com?via=") == 1 and "<h2>Frase</h2>" in body  # first mention only; headings untouched
    assert body.startswith('<!-- wp:html -->\n<p class="ace-disclosure"')
    assert 'href="https://x.hop.clickbank.net/?tid=T" rel="sponsored nofollow noopener"' in body
    assert "affiliate_links_added=3" in a.detail and "affiliate_rel_added=1" in a.detail and "disclosure_added=1" in a.detail
    assert a.detail.endswith(" | programs: Writesonic, Copy.ai, Jasper")

    rows_ = ledger.load(tmp_path / "data" / "edits.csv")
    changes = {r["change"]: r for r in rows_}
    assert set(changes) == {"affiliate_link_added", "affiliate_rel_added", "disclosure_added"}
    assert changes["affiliate_link_added"]["detail"] == "fixed; affiliate_links_added=3; programs: Writesonic, Copy.ai, Jasper"
    assert all((r["date"], r["url"], r["post_id"], r["run"]) == (TODAY, url, "100", TODAY) for r in rows_)

    again = fixer.run(cfg, _rows(cfg, {url: body}), tmp_path / "reports" / TODAY, apply=True, **_kw(tmp_path))
    assert again == [] or again[0].status == "nothing_to_change_in_post_body"  # nothing left to plan
    assert FakeWP.saved == [url] and len(ledger.load(tmp_path / "data" / "edits.csv")) == 3


def test_verification_fails_when_the_live_page_lacks_an_added_link(tmp_path, monkeypatch):
    url = f"https://{AMFS}/review/stale/"
    body = "<p>Writesonic review.</p>"
    FakeWP.store, FakeWP.saved = {url: body}, []
    cfg = Config("papalex", "www.amazon.com", [AMFS_SITE], auto_fix=["affiliate_links"])
    rows = _rows(cfg, {url: body})
    monkeypatch.setattr(ledger, "today", lambda: TODAY)

    def stale(u, site):  # a cache keeps serving the old page
        page = pagemod.parse(url, LIVE.format(body), PROGRAMS)
        page.status = 200
        return page, LIVE.format(body)

    a = fixer.run(cfg, rows, tmp_path / "reports" / TODAY, apply=True, **_kw(tmp_path, verify=stale))[0]
    assert a.status == verification.UNCHANGED and "affiliate_link_not_live" in a.remaining
    assert verification.affiliate_problems(rows[0].page, None, ["https://writesonic.com?via=alexios32"]) == ["affiliate_link_not_live"]
    live = pagemod.parse(url, LIVE.format('<p><a href="https://writesonic.com?via=alexios32">W</a></p>'), PROGRAMS)
    assert verification.affiliate_problems(live, None, ["https://writesonic.com?via=alexios32"]) == []
    entity = '<a href="https://jasper.ai?utm_source=partner&#038;fpr=alexios81">J</a>'
    assert verification.affiliate_problems(live, entity, ["https://jasper.ai?utm_source=partner&fpr=alexios81"]) == []


def test_fixer_never_plans_program_links_where_no_program_is_allowed(tmp_path):
    gutf = Site(domain="gearuptofit.com", name="GearUpToFit")
    mystic = Site(domain=MYSTIC, name="Mystical Digits")
    cfg = Config("papalex", "www.amazon.com", [gutf, mystic], auto_fix=["affiliate_links", "affiliate_rel"])
    bodies = {"https://gearuptofit.com/pills/": '<p>Writesonic. <a href="https://x.hop.clickbank.net/?tid=GEARUPTOFIT">Buy</a></p>',
              f"https://{MYSTIC}/jasper/": "<p>Jasper AI and red Jasper.</p>"}
    actions = fixer.plan(cfg, _rows(cfg, bodies), programs=PROGRAMS)
    assert [(a.row.page.url, a.fixes) for a in actions] == [("https://gearuptofit.com/pills/", ["affiliate_rel"])]
    off = Config("papalex", "www.amazon.com", [gutf], auto_fix=["rel"])
    assert fixer.plan(off, _rows(off, {"https://gearuptofit.com/pills/": bodies["https://gearuptofit.com/pills/"]}), programs=PROGRAMS) == []


def test_affiliate_fixes_respect_the_per_site_cap_and_the_time_budget(tmp_path, monkeypatch):
    site = Site(domain=AMFS, name="AMFS", max_fixes_per_run=2)
    cfg = Config("papalex", "www.amazon.com", [site], auto_fix=["affiliate_links"])
    bodies = {f"https://{AMFS}/p{i}/": f"<p>Writesonic number {i}.</p>" for i in range(4)}
    monkeypatch.setattr(ledger, "today", lambda: TODAY)
    FakeWP.store, FakeWP.saved = dict(bodies), []
    acts = fixer.run(cfg, _rows(cfg, bodies), tmp_path / "reports" / TODAY, apply=True, **_kw(tmp_path))
    assert [a.status for a in acts] == ["fixed", "fixed", "left_for_next_run_site_limit", "left_for_next_run_site_limit"]
    assert len(FakeWP.saved) == 2
    FakeWP.store, FakeWP.saved = dict(bodies), []
    acts = fixer.run(cfg, _rows(cfg, bodies), tmp_path / "reports" / "b", apply=True, **_kw(tmp_path, max_minutes=0))
    assert {a.status for a in acts} == {"left_for_next_run_time_budget"} and FakeWP.saved == []


def test_sites_yaml_switches_both_affiliate_fixes_on():
    cfg = config.load(ROOT / "sites.yaml")
    assert {"affiliate_links", "affiliate_rel"} <= set(cfg.auto_fix) <= set(fixer.FIXES) | {"expand_short"}
    assert fixer.CLEARS["affiliate_links"] == {"affiliate_mention_unlinked"}
    assert fixer.CLEARS["affiliate_rel"] == {"affiliate_link_missing_sponsored"}


# ---------- CLI and workflow ----------

from ace import cli  # noqa: E402


def test_cli_discovers_and_checks_with_mocked_http(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data" / "affiliates").mkdir(parents=True)
    (tmp_path / "sites.yaml").write_text((ROOT / "sites.yaml").read_text())
    (tmp_path / "data" / "affiliates" / "programs.yaml").write_text((ROOT / "data" / "affiliates" / "programs.yaml").read_text())
    report = _audit(tmp_path, {AMFS: [{"url": f"https://{AMFS}/a/", "status": 200, "mentions": ["Pictory"], "affiliate_links": [
        {"program": "Frase", "href": "https://www.frase.io/?via=alexios70", "rel_ok": True}]}]})
    answers = {p.link: (200, p.link) for p in PROGRAMS}
    answers[BY["Elfsight"].link] = (404, BY["Elfsight"].link)
    get = _getter(answers)
    monkeypatch.setattr(cli, "affiliates_get", lambda ua: get)
    monkeypatch.setattr(aff.time, "sleep", lambda s: None)
    cli.main(["affiliates", "--discover", "--check", "--out", str(report)])
    out = capsys.readouterr().out
    assert "Elfsight         dead     HTTP 404" in out and "(status changed)" in out
    assert set(get.calls) == {p.link for p in PROGRAMS if p.name not in RETIRED} and get.calls.count(BY["Elfsight"].link) == 2
    programs = {p.name: p for p in aff.load(tmp_path / "data" / "affiliates" / "programs.yaml")}
    assert programs["Elfsight"].status == "dead" and programs["Frase"].status == "active"
    inv = json.loads((tmp_path / "data" / "affiliates" / "inventory.json").read_text())
    assert next(p for p in inv["programs"] if p["name"] == "Elfsight")["status"] == "dead"
    assert next(p for p in inv["programs"] if p["name"] == "Frase")["links"] == 1
    assert inv["check"]["results"]["Elfsight"]["result"] == "dead" and inv["mentions"] == {f"https://{AMFS}/a/": ["Pictory"]}

    # Checking again later, with no new audit, keeps the inventory and records the revived link.
    get2 = _getter({p.link: (200, p.link) for p in PROGRAMS})
    monkeypatch.setattr(cli, "affiliates_get", lambda ua: get2)
    cli.main(["affiliates", "--check", "--site", AMFS])
    inv = json.loads((tmp_path / "data" / "affiliates" / "inventory.json").read_text())
    assert next(p for p in inv["programs"] if p["name"] == "Elfsight")["status"] == "active"
    assert inv["pages"] == {f"https://{AMFS}/a/": [["Frase", "https://www.frase.io/?via=alexios70", True]]}


def test_cli_refuses_an_invalid_programs_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data" / "affiliates").mkdir(parents=True)
    (tmp_path / "sites.yaml").write_text((ROOT / "sites.yaml").read_text())
    (tmp_path / "data" / "affiliates" / "programs.yaml").write_text(yaml.safe_dump({"programs": [_entry(link="https://evil.example/?via=x")]}))
    with pytest.raises(SystemExit, match="is not writesonic.com"):
        cli.main(["affiliates"])


def test_weekly_workflow_inventories_affiliates_after_the_audit_and_commits_them():
    steps = yaml.safe_load((ROOT / ".github" / "workflows" / "weekly-audit.yml").read_text())["jobs"]["audit"]["steps"]
    ids = [s.get("id") for s in steps]
    step = steps[ids.index("affiliates")]
    assert step["run"].strip() == "python -m ace affiliates --discover --check"
    assert step.get("continue-on-error") is True and not step.get("env")  # needs no secret
    assert ids.index("audit") < ids.index("affiliates") < ids.index("fix")  # the fix step reads the statuses it sets
    push = steps[ids.index("push")]["run"]
    assert " data " in push + " " or " data\n" in push  # data/affiliates/ is committed with the report


# ---------- dashboard ----------

from ace import dashdata, site  # noqa: E402


def test_dashboard_affiliates_section_is_validated_and_holds_no_text(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data" / "affiliates").mkdir(parents=True)
    (tmp_path / "data" / "affiliates" / "programs.yaml").write_text((ROOT / "data" / "affiliates" / "programs.yaml").read_text())
    (tmp_path / "data" / "affiliates" / "inventory.json").write_text(json.dumps({
        "generated": "2026-12-07", "programs": [{"name": "Writesonic", "links": 3, "pages": 2, "sites": [AMFS], "missing_sponsored": 1,
                                                 "mention_pages": 0, "page_text": "SECRET ARTICLE TEXT"}],
        "networks": [{"name": "clickbank", "links": 2, "pages": 1, "sites": ["gearuptofit.com"], "missing_sponsored": 2, "text": "SECRET"}],
        "pages": {f"https://{AMFS}/a/": [["Writesonic", "https://writesonic.com?via=alexios32", False, "SECRET"]]}, "mentions": {}}))
    aff_data = dashdata.load_affiliates()
    raw = json.dumps(aff_data)
    assert "SECRET" not in raw
    assert [p["name"] for p in aff_data["programs"]] == [p.name for p in PROGRAMS]
    ws = aff_data["programs"][1]
    assert (ws["name"], ws["links"], ws["missing_sponsored"], ws["status"]) == ("Writesonic", 3, 1, "active")
    assert aff_data["pages"] == {f"https://{AMFS}/a/": [["Writesonic", "https://writesonic.com?via=alexios32", False]]}
    base = {"generated": "x", "sites": [], "cols": [], "pages": [], "issues": {}, "attention": [], "fixes": [], "submissions": [],
            "notes": [], "history": []}
    assert dashdata.validate({**base, "affiliates": aff_data}) == []
    with pytest.raises(dashdata.DataError, match="affiliates"):
        dashdata.validate({**base, "affiliates": {"programs": {}, "networks": []}})
    with pytest.raises(dashdata.DataError, match="needs a name"):
        dashdata.validate({**base, "affiliates": {"programs": [{"links": 1}], "networks": []}})


def test_dashboard_labels_the_new_findings_and_fixes():
    js = (ROOT / "ace" / "dashboard" / "app.js").read_text()
    for name in ("affiliate_links:", "affiliate_rel:", '"affiliate_link_added"', '"affiliate_rel_added"', "affiliate_link_added:"):
        assert name in js, name
    for code in ("affiliate_link_missing_sponsored", "affiliate_mention_unlinked"):
        assert code in site.SEVERITY and code in site.ACTION and code in site.SHORT and code in site.MONEY
        assert site.FIX_FOR[code] in ("affiliate_links", "affiliate_rel")


AFFILIATE_VIEW = r"""
const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch(); const p = await b.newPage();
  const errors = []; p.on('pageerror', e => errors.push(e.message));
  await p.route('https://api.github.com/**', r => r.fulfill({ status: 200, contentType: 'application/json', body: '{"workflow_runs":[]}' }));
  await p.goto(process.argv[2] + '/#/overview'); await p.waitForSelector('h1');
  const card = await p.$$eval('section.card', els => (els.find(e => /Affiliate programs/.test(e.textContent)) || {}).textContent || '');
  await p.goto('about:blank'); await p.goto(process.argv[2] + '/#/pages'); await p.waitForSelector('h1');
  await p.click('tr.row[data-open="https://example.com/a/"]');
  await p.waitForSelector('#drawer:not([hidden]) h2');
  const drawer = await p.textContent('#drawer');
  const hrefs = await p.$$eval('#drawer a[href*="writesonic.com"]', e => e.map(a => a.getAttribute('href')));
  console.log(JSON.stringify({ card, drawer, hrefs, errors })); await b.close();
})().catch(e => { console.error(e); process.exit(1); });
"""


def test_dashboard_shows_the_programs_card_and_the_pages_affiliate_links(tmp_path, monkeypatch):
    from test_dashboard import _browser, _serve_and_run, make_repo
    _browser()
    monkeypatch.setattr(site, "repository_public", lambda slug: None)
    monkeypatch.chdir(tmp_path)
    out = site.build(tmp_path / "dist", **make_repo(tmp_path, optional=True))
    assert "SECRET" not in (out / "data.json").read_text()
    script = tmp_path / "affiliate_view.cjs"
    script.write_text(AFFILIATE_VIEW)
    result = _serve_and_run(out, script)
    assert result.returncode == 0, result.stdout + result.stderr
    got = json.loads(result.stdout.strip().splitlines()[-1])
    assert got["errors"] == []
    for text in ("Writesonic", "Active", "Frase", "Dead", "clickbank", "Audit only", "last check blocked"):
        assert text in got["card"], text
    assert "Other affiliate links" in got["drawer"] and "No rel=sponsored" in got["drawer"]
    assert got["hrefs"] == ["https://writesonic.com?via=alexios32"] * 2


def test_the_committed_inventory_names_only_known_programs_and_networks():
    inv = aff.load_inventory(ROOT / "data" / "affiliates" / "inventory.json")
    assert inv is not None
    # The programs added on 2026-12-02 join the committed inventory with the next weekly run.
    assert [p["name"] for p in inv["programs"]] == [p.name for p in PROGRAMS][:len(inv["programs"])]
    assert {n["name"] for n in inv["networks"]} <= {name for name, _ in aff.NETWORKS}
    for url, links in inv["pages"].items():
        for name, href, ok in links:
            hit = aff.classify(href, PROGRAMS)
            # Until the next weekly run, the owner's QuillBot link (quillbot.sjv.io) is still listed as an Impact link.
            added = hit is not None and hit.name in ADDED and name in {n for n, _ in aff.NETWORKS}
            assert hit is not None and (hit.name == name or added) and isinstance(ok, bool), (url, href)
    assert set(inv) - {"removed_at_render"} == {"generated", "source", "programs", "networks", "pages", "mentions", "check", "status"}



def test_a_page_about_the_site_gets_no_program_link_finding():
    body = '<p>Our editors use Writesonic to draft outlines.</p>'
    cfg = Config("papalex", "www.amazon.com", [AMFS_SITE])
    for path, wanted in (("affiliate-disclosure/", False), ("about-alexios-lead-researcher-editor/", False),
                         ("review/writesonic-review/", True)):
        page = pagemod.parse(f"https://{AMFS}/{path}", LIVE.format(body), PROGRAMS)
        page.status = 200
        assert page.mentions == ["Writesonic"]
        issues, _ = score.page_issues(page, AMFS_SITE, cfg)
        assert ("affiliate_mention_unlinked" in issues) is wanted, path
