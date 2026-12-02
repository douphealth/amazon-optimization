"""The owner's decisions of 2026-12-02: programs identified by their link's path (NeuronWriter,
QuillBot on its tracking host), Kinsta, and the `retired` status (MarketMuse) whose owner links the
weekly fix takes out of the posts. Offline: no network, no WordPress."""
from __future__ import annotations

import re
from collections import Counter
from datetime import date
from pathlib import Path

import pytest

from ace import affiliates as aff
from ace import fixer, ledger, lift, purgequeue, saves, score, verification
from ace import page as pagemod
from ace.config import Config, Site
from tests.test_lift import data_root  # noqa: F401 (a fixture)

ROOT = Path(__file__).resolve().parent.parent
STATUS_FIXTURE = ROOT / "tests" / "fixtures" / "affiliate-status-2026-11-30.json"
PROGRAMS = aff.load(ROOT / "data" / "affiliates" / "programs.yaml", inventory=STATUS_FIXTURE)
BY = {p.name: p for p in PROGRAMS}
AMFS, EGP = "affiliatemarketingforsuccess.com", "efficientgptprompts.com"
AMFS_SITE = Site(domain=AMFS, name="Affiliate Marketing for Success")
NW, KINSTA, QB, MM = (BY[n] for n in ("NeuronWriter", "Kinsta", "QuillBot", "MarketMuse"))
NW_LINK = "https://app.neuronwriter.com/ar/f112d1bf73cd665641057acc448f2e60"
QB_LINK = "https://quillbot.sjv.io/qWXYBL"
MM_LINK = "https://www.marketmuse.com/?via=alexios"
QUERY_PROGRAMS = [p for p in PROGRAMS if p.id_param]
TODAY = "2026-12-07"
LIVE = ('<html><head><title>T</title><meta name="description" content="d"></head><body><nav><a href="/">Home</a></nav>'
        '<article><div class="entry-content">{}</div></article><aside><p>sidebar</p></aside></body></html>')


def _entry(**over):
    entry = {"name": "QuillBot", "domain": "quillbot.com", "tracking_host": "quillbot.sjv.io", "link": QB_LINK,
             "brand": "QuillBot", "sites": [AMFS]}
    return {**entry, **over}


# ---------- programs.yaml ----------

def test_the_three_new_programs_and_the_retired_one_load_as_the_owner_set_them():
    from ace import config
    known = {s.domain for s in config.load(ROOT / "sites.yaml").sites}
    got = {p.name: p for p in aff.load(ROOT / "data" / "affiliates" / "programs.yaml", known_sites=known, inventory=STATUS_FIXTURE)}
    assert (NW.domain, NW.id_param, NW.link, NW.tracking_host, NW.sites) == ("neuronwriter.com", "", NW_LINK, "", [AMFS, EGP])
    assert (KINSTA.domain, KINSTA.id_param, KINSTA.link, KINSTA.sites) == ("kinsta.com", "kaid", "https://kinsta.com?kaid=TIPIULOFLGWF", [AMFS])
    assert (QB.domain, QB.id_param, QB.link, QB.tracking_host, QB.sites) == ("quillbot.com", "", QB_LINK, "quillbot.sjv.io", [AMFS, EGP])
    assert all(got[n].status == "active" for n in ("NeuronWriter", "Kinsta", "QuillBot"))  # not in the fixture: active
    assert got["MarketMuse"].status == "retired" and "retired" in aff.STATUSES
    assert "Grammarly" not in got
    assert (NW.owner_id, QB.owner_id, KINSTA.owner_id) == ("/ar/f112d1bf73cd665641057acc448f2e60", "/qWXYBL", "TIPIULOFLGWF")


def test_a_retired_status_in_programs_yaml_wins_over_the_inventory():
    inv = {"status": {"MarketMuse": {"status": "active", "checked": "2026-12-07"}}}
    programs = aff.parse_programs({"programs": [{"name": "MarketMuse", "domain": "marketmuse.com", "id_param": "via",
                                                  "link": MM_LINK, "brand": "MarketMuse", "sites": [AMFS], "status": "retired"}]})
    aff.apply_status(programs, inv)
    assert programs[0].status == "retired" and not programs[0].allowed_on(AMFS)


@pytest.mark.parametrize("text, names", [
    ("We tried NeuronWriter, NEURONwriter and Neuron Writer.", ["NeuronWriter"] * 3),
    ("NeuronWriters, MyNeuronWriter, neuronwriter.com, NeuronWriter-like, user@NeuronWriter", []),
    ("Kinsta hosting", ["Kinsta"]),
    ("Kinstagram, kinsta.com, Kinstas", []),
    ("QuillBot and Quillbot", ["QuillBot", "QuillBot"]),
    ("QuillBots, quillbot.com, AQuillBot", []),
])
def test_the_new_brands_match_whole_words_only(text, names):
    found = [p.name for p in (NW, KINSTA, QB) for _ in p.pattern.finditer(text)]
    assert sorted(found) == sorted(names)


@pytest.mark.parametrize("over, problem", [
    ({"link": "https://quillbot.sjv.io/"}, "no id_param and no path"),
    ({"tracking_host": "", "link": QB_LINK}, "is not quillbot.com"),
    ({"link": "https://other.sjv.io/qWXYBL"}, "is not the tracking_host quillbot.sjv.io"),
    ({"tracking_host": "go.quillbot.com", "link": "https://go.quillbot.com/x"}, "is on quillbot.com"),
    ({"link": "http://quillbot.sjv.io/qWXYBL"}, "https"),
    ({"link": ""}, "missing link"),
    ({"id_param": "via"}, "ID parameter via="),
])
def test_check_entry_names_each_problem_of_a_path_program(over, problem):
    problems = aff.check_entry(_entry(**over), known_sites={AMFS})
    assert any(problem in p for p in problems), problems


def test_check_entry_accepts_a_path_program_and_a_tracking_host():
    assert aff.check_entry(_entry(), known_sites={AMFS}) == []
    assert aff.check_entry({"name": "NeuronWriter", "domain": "neuronwriter.com", "link": NW_LINK, "brand": "NeuronWriter",
                            "sites": [AMFS]}) == []


# ---------- classify, owner and foreign ----------

@pytest.mark.parametrize("href, foreign", [
    (NW_LINK, False), (NW_LINK + "/", False), (NW_LINK + "?utm=x", False), (NW_LINK.replace("https", "http"), False),
    ("https://app.neuronwriter.com/ar/0000someoneelse", True), ("https://app.neuronwriter.com/ar/0000/deeper", True),
    (QB_LINK, False), (QB_LINK + "/", False), (QB_LINK + "?subId1=x", False),
    ("https://quillbot.sjv.io/zzZZ99", True), ("https://quillbot.sjv.io/c/1/2/3", True),
])
def test_a_path_program_link_is_the_owners_only_on_its_host_and_path(href, foreign):
    hit = aff.classify(href, PROGRAMS)
    assert hit is not None and hit.kind == "program" and hit.foreign is foreign, hit
    assert hit.name == ("NeuronWriter" if "neuronwriter" in href else "QuillBot")


@pytest.mark.parametrize("href", [
    "https://neuronwriter.com/", "https://neuronwriter.com/pricing/", "https://app.neuronwriter.com/login",
    "https://www.neuronwriter.com/ar/f112d1bf73cd665641057acc448f2e60",  # another host: not the owner's link
    "https://quillbot.com/", "https://quillbot.com/paraphrasing-tool",
])
def test_a_plain_link_to_a_path_program_is_no_program_link(href):
    assert aff.classify(href, PROGRAMS) is None


def test_the_tracking_host_root_and_other_impact_hosts_stay_network_links():
    assert aff.classify("https://quillbot.sjv.io/", PROGRAMS).name == "impact"
    assert aff.classify("https://other.sjv.io/qWXYBL", PROGRAMS).name == "impact"


def test_owns_accepts_the_tracking_host_and_on_domain_does_not():
    assert QB.owns("quillbot.sjv.io") and QB.owns("quillbot.com") and QB.owns("www.quillbot.com")
    assert not QB.on_domain("quillbot.sjv.io") and not QB.owns("other.sjv.io") and not NW.owns("neuronwriter.com.evil")


def test_a_foreign_path_link_is_not_the_owners_and_a_plain_link_counts_as_linked():
    post = "<p>QuillBot rewrites text.</p>"
    out, added = aff.link_mentions(post, PROGRAMS, AMFS)
    assert [p.name for p in added] == ["QuillBot"] and f'<a href="{QB_LINK}" rel="sponsored nofollow noopener" target="_blank">QuillBot</a>' in out
    foreign = '<p><a href="https://quillbot.sjv.io/zzZZ99">x</a> QuillBot rewrites text.</p>'
    assert [p.name for p in aff.link_mentions(foreign, PROGRAMS, AMFS)[1]] == ["QuillBot"]
    plain = '<p><a href="https://quillbot.com/">x</a> QuillBot rewrites text.</p>'
    assert aff.link_mentions(plain, PROGRAMS, AMFS) == (plain, [])
    links, _ = aff.audit_html(LIVE.format(foreign), PROGRAMS, AMFS)
    assert links == [{"program": "QuillBot", "href": "https://quillbot.sjv.io/zzZZ99", "rel_ok": False, "id_ok": False}]


def test_the_13_query_programs_keep_their_behaviour():
    assert len(QUERY_PROGRAMS) == 14 and KINSTA in QUERY_PROGRAMS  # the 13 of 2026-11-30, and Kinsta
    for p in QUERY_PROGRAMS:
        hit = aff.classify(p.link, PROGRAMS)
        assert (hit.name, hit.foreign, hit.ids) == (p.name, False, {p.id_param: p.owner_id}), p.name
        other = re.sub(rf"([?&]{p.id_param}=)[^&]+", r"\1someoneelse", p.link)
        assert aff.classify(other, PROGRAMS).foreign is True
        assert p.match(p.link) == "owner" and p.match(other) == "foreign" and p.match(f"https://{p.domain}/") == ""
        assert not p.tracking_host and p.owns(p.domain) and not p.owns("x" + p.domain)
        if p.name not in ("Jasper",):
            assert purgequeue._program_marker(p.name, PROGRAMS) == f'{p.id_param}={p.owner_id}"'


# ---------- link check ----------

class _Resp:
    def __init__(self, code, url):
        self.status_code, self.url = code, url


def test_a_tracking_link_is_alive_only_when_it_lands_on_the_programs_domain():
    calls = []

    def get(final):
        def _get(url):
            calls.append(url)
            return _Resp(200, final)
        return _get
    assert aff.check_links([QB], get("https://quillbot.com/?utm=impact"), pause=0)["QuillBot"]["result"] == "alive"
    assert aff.check_links([QB], get("https://quillbot.sjv.io/qWXYBL"), pause=0)["QuillBot"]["result"] == "dead"
    assert aff.check_links([NW], get("https://neuronwriter.com/"), pause=0)["NeuronWriter"]["status"] == "active"
    calls.clear()
    got = aff.check_links([MM], get("https://www.siteimprove.com/"), pause=0)
    assert got["MarketMuse"] == {"result": "retired", "code": None, "final_host": "", "status": "retired"} and calls == []


# ---------- purge-queue markers ----------

def test_purge_markers_for_path_programs_and_retired_removals():
    assert purgequeue.expect_for("affiliate_links_added=1 | programs: QuillBot", PROGRAMS) == 'quillbot.sjv.io/qWXYBL"'
    assert purgequeue.expect_for("affiliate_links_added=1 | programs: NeuronWriter", PROGRAMS) == \
        'app.neuronwriter.com/ar/f112d1bf73cd665641057acc448f2e60"'
    assert purgequeue.expect_for("affiliate_links_added=1 | programs: Kinsta", PROGRAMS) == 'kaid=TIPIULOFLGWF"'
    assert purgequeue.expect_for("affiliate_links_added=1 | programs: Frase, Jasper", PROGRAMS) == 'via=alexios70"'
    with_query = aff.Program("NW", "neuronwriter.com", "", NW_LINK + "?x=1", "NW")
    assert purgequeue._program_marker("NW", [with_query]) == ""  # a path link with a query gets no marker
    assert purgequeue.expect_for("affiliate_links_removed=2 | retired: MarketMuse", PROGRAMS) == '!href="https://www.marketmuse.com/?via=alexios"'
    both = "affiliate_links_removed=1, affiliate_links_added=1 | retired: MarketMuse | programs: Frase"
    assert purgequeue.expect_for(both, PROGRAMS) == 'via=alexios70"'
    retired_qb = aff.Program("QuillBot", "quillbot.com", "", QB_LINK, "QuillBot", status="retired", tracking_host="quillbot.sjv.io")
    assert purgequeue.expect_for("affiliate_links_removed=1 | retired: QuillBot", [retired_qb]) == '!href="https://quillbot.sjv.io/qWXYBL"'
    box = "box_added=1, affiliate_links_removed=1 | retired: MarketMuse"
    assert purgequeue.expect_for(box, PROGRAMS) == purgequeue.BOX_CLASS_MARKER  # "retired: " is no product


# ---------- retired: never added, links taken out ----------

def test_a_retired_program_is_never_linked_or_reported_as_a_mention():
    post = "<p>MarketMuse plans content.</p>"
    assert aff.link_mentions(post, PROGRAMS, AMFS) == (post, [])
    assert aff.would_link(post, PROGRAMS, AMFS) == []
    assert aff.audit_html(LIVE.format(post), PROGRAMS, AMFS)[1] == []


BODY = ('<!-- wp:paragraph --><p>Try <a href="https://www.marketmuse.com/?via=alexios" rel="sponsored nofollow">Market<b>Muse</b> &amp; co</a> now.</p><!-- /wp:paragraph -->'
        '<p>Again: <a href="https://marketmuse.com/?via=alexios" target="_blank">MarketMuse</a>.</p>'
        '<p>Someone else: <a href="https://www.marketmuse.com/?via=someoneelse">their link</a>.</p>'
        '<p>Plain: <a href="https://www.marketmuse.com/pricing">pricing</a>; '
        '<a href="https://www.copy.ai?via=alexios">Copy.ai</a>; <a href="https://originality.ai/ai-checker?via=alexios">O</a></p>')


def test_unlink_retired_unwraps_only_the_owners_links_and_keeps_their_text_exactly():
    out, programs, n = aff.unlink_retired(BODY, PROGRAMS, AMFS)
    assert [p.name for p in programs] == ["MarketMuse"] and n == 2
    assert "<p>Try Market<b>Muse</b> &amp; co now.</p>" in out and "<p>Again: MarketMuse.</p>" in out
    for kept in ('<a href="https://www.marketmuse.com/?via=someoneelse">their link</a>', '<a href="https://www.marketmuse.com/pricing">pricing</a>',
                 '<a href="https://www.copy.ai?via=alexios">Copy.ai</a>', '<a href="https://originality.ai/ai-checker?via=alexios">O</a>'):
        assert kept in out
    assert out.replace("Market<b>Muse</b> &amp; co", "").count("<a ") == BODY.count("<a ") - 2
    assert aff.unlink_retired(out, PROGRAMS, AMFS) == (out, [], 0)  # a second run removes nothing
    assert aff.unlink_retired(BODY, PROGRAMS, "gearuptofit.com") == (BODY, [], 0)  # not one of the program's sites
    assert aff.unlink_retired(BODY, [p for p in PROGRAMS if p.name != "MarketMuse"], AMFS)[2] == 0
    entity = '<p><a href="https://quillbot.sjv.io/qWXYBL/">Q</a></p>'
    retired_qb = aff.Program("QuillBot", "quillbot.com", "", QB_LINK, "QuillBot", sites=[AMFS], status="retired", tracking_host="quillbot.sjv.io")
    assert aff.unlink_retired(entity, [retired_qb], AMFS)[0] == "<p>Q</p>"


def test_retired_pages_come_from_the_inventory():
    inv = {"pages": {f"https://{AMFS}/a/": [["MarketMuse", MM_LINK, True], ["Frase", BY["Frase"].link, True]],
                     f"https://{AMFS}/b/": [["MarketMuse", "https://www.marketmuse.com/?via=someoneelse", True]],
                     "https://gearuptofit.com/c/": [["MarketMuse", MM_LINK, True]]}}
    assert aff.retired_pages(inv, PROGRAMS) == {f"{AMFS}/a": ["MarketMuse"]}
    # The actual inventory changes as the fixer removes retired links. Empty is a valid result.
    assert aff.retired_pages({"pages": {}}, PROGRAMS) == {}
    committed = aff.retired_pages(aff.load_inventory(ROOT / "data" / "affiliates" / "inventory.json"), PROGRAMS)
    assert all(names == ["MarketMuse"] for names in committed.values())


# ---------- the fixer, against a fake WordPress ----------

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


def _readded(url, site):  # a render layer puts the owner's MarketMuse link back into every page
    page, html = _live(url, site)
    html = html.replace("</div></article>", f'<p><a href="{MM_LINK}">MarketMuse</a></p></div></article>')
    page = pagemod.parse(url.split("?ace_verify=")[0], html, PROGRAMS)
    page.status = 200
    return page, html


def _rows(cfg, bodies, render=lambda body: body):
    by_site: dict = {}
    for url, body in bodies.items():
        page = pagemod.parse(url, LIVE.format(render(body)), PROGRAMS)
        page.status = 200
        by_site.setdefault(url.split("/")[2], []).append(page)
    return score.build_rows(cfg, by_site, {}, {})


def _kw(tmp_path, **over):
    return {**dict(backups=tmp_path / "backups", pause=0, wp_factory=FakeWP, verify=_live, log=lambda *_: None,
                   edits=tmp_path / "data" / "edits.csv", fingerprints=tmp_path / "fp.json", programs=PROGRAMS,
                   inventory={}), **over}


def test_planning_wants_the_removal_with_affiliate_links_in_auto_fix_only(tmp_path):
    url = f"https://{AMFS}/review/marketmuse-review/"
    cfg = Config("papalex", "www.amazon.com", [AMFS_SITE], auto_fix=["affiliate_links"])
    rows = _rows(cfg, {url: BODY})
    assert [a.fixes for a in fixer.plan(cfg, rows, programs=PROGRAMS, inventory={})] == [["affiliate_retired"]]
    off = Config("papalex", "www.amazon.com", [AMFS_SITE], auto_fix=["rel", "affiliate_rel"])
    assert [a.fixes for a in fixer.plan(off, rows, programs=PROGRAMS, inventory={})] == [["affiliate_rel"]]
    assert fixer.plan(cfg, rows, programs=PROGRAMS, inventory={}, only=fixer.BOX_FIXES) == []
    # The audit saw no link (a render layer hid it), the inventory lists the page: still planned.
    clean = _rows(cfg, {url: "<p>MarketMuse.</p>"})
    assert fixer.plan(cfg, clean, programs=PROGRAMS, inventory={}) == []
    inv = {"pages": {url: [["MarketMuse", MM_LINK, True]]}}
    assert [a.fixes for a in fixer.plan(cfg, clean, programs=PROGRAMS, inventory=inv)] == [["affiliate_retired"]]
    assert "affiliate_retired" not in fixer.FIXES and fixer.RIDES_WITH["affiliate_retired"] == "affiliate_links"


def test_the_fixer_removes_the_owners_links_through_the_safe_write_path(tmp_path, monkeypatch):
    url = f"https://{AMFS}/review/marketmuse-review/"
    FakeWP.store, FakeWP.saved = {url: BODY}, []
    cfg = Config("papalex", "www.amazon.com", [AMFS_SITE], auto_fix=["affiliate_links"])
    rows = _rows(cfg, {url: BODY})
    monkeypatch.setattr(ledger, "today", lambda: TODAY)
    out = tmp_path / "reports" / TODAY

    dry = fixer.run(cfg, rows, out, **_kw(tmp_path))[0]
    assert dry.status == "would_change" and FakeWP.saved == [] and FakeWP.store[url] == BODY
    assert not (tmp_path / "data" / "edits.csv").exists() and not (tmp_path / "backups").exists() and not (tmp_path / "fp.json").exists()

    a = fixer.run(cfg, rows, out, apply=True, **_kw(tmp_path))[0]
    assert a.status == "fixed" and a.remaining == [] and FakeWP.saved == [url]
    assert FakeWP.store[url] == aff.unlink_retired(BODY, PROGRAMS, AMFS)[0]
    assert a.detail == "affiliate_links_removed=2 | retired: MarketMuse"
    backups = list((tmp_path / "backups" / AMFS).glob("*.html"))
    assert len(backups) == 1 and backups[0].read_text() == BODY
    record = saves.latest(tmp_path / "fp.json", url)
    assert record["saves"][-1]["sha"] == saves.fingerprint(FakeWP.store[url]) and record["saves"][-1]["before"] == saves.fingerprint(BODY)
    rows_ = ledger.load(tmp_path / "data" / "edits.csv")
    assert [(r["change"], r["detail"]) for r in rows_] == [
        ("affiliate_link_removed", "fixed; affiliate_links_removed=2; programs: MarketMuse")]
    queued = purgequeue.from_log(None, out / "fix-log.csv", run=TODAY)
    assert [(e["url"], e["expect"]) for e in queued] == [(url, '!href="https://www.marketmuse.com/?via=alexios"')]
    assert aff.engine_linked(rows_, url) == set()

    again = fixer.run(cfg, _rows(cfg, {url: FakeWP.store[url]}), out, apply=True, **_kw(tmp_path))
    assert again == [] and FakeWP.saved == [url]  # nothing left to plan
    # An inventory from before the removal still lists the page: the post body is read, nothing is saved.
    stale = {"pages": {url: [["MarketMuse", MM_LINK, True]]}}
    again = fixer.run(cfg, _rows(cfg, {url: FakeWP.store[url]}), out, apply=True, **_kw(tmp_path, inventory=stale))
    assert [x.status for x in again] == ["no_retired_link_in_post_body"] and FakeWP.saved == [url]


def test_a_render_layer_that_adds_the_link_back_is_reported_and_never_fought(tmp_path, monkeypatch):
    url = f"https://{AMFS}/ai/surfer-seo-alternatives/"
    FakeWP.store, FakeWP.saved = {url: BODY}, []
    cfg = Config("papalex", "www.amazon.com", [AMFS_SITE], auto_fix=["affiliate_links"])
    monkeypatch.setattr(ledger, "today", lambda: TODAY)
    out = tmp_path / "reports" / TODAY
    a = fixer.run(cfg, _rows(cfg, {url: BODY}), out, apply=True, **_kw(tmp_path, verify=_readded))[0]
    assert a.status == verification.UNCHANGED and verification.RETIRED_LIVE in a.remaining
    assert ledger.load(tmp_path / "data" / "edits.csv")[0]["change"] == "affiliate_link_removed"

    # Next week: the post body holds no owner link, the page a reader gets does. No save, a report.
    shown = lambda body: body + f'<p><a href="{MM_LINK}">MarketMuse</a></p>'
    rows = _rows(cfg, {url: FakeWP.store[url]}, render=shown)
    b = fixer.run(cfg, rows, out, apply=True, **_kw(tmp_path, verify=_readded))[0]
    assert (b.status, b.detail) == (aff.RETIRED_AT_RENDER, "programs: MarketMuse") and FakeWP.saved == [url]
    assert aff.render_removed(tmp_path / "reports") == {}  # not mistaken for a removed link
    assert fixer.run(cfg, _rows(cfg, {url: FakeWP.store[url]}), out, apply=True, **_kw(tmp_path)) == []


def test_the_fixer_never_touches_someone_elses_or_plain_links(tmp_path, monkeypatch):
    url = f"https://{AMFS}/x/"
    body = ('<p><a href="https://www.marketmuse.com/?via=someoneelse">theirs</a> and '
            '<a href="https://www.marketmuse.com/">plain</a> MarketMuse.</p>')
    FakeWP.store, FakeWP.saved = {url: body}, []
    cfg = Config("papalex", "www.amazon.com", [AMFS_SITE], auto_fix=["affiliate_links"])
    inv = {"pages": {url: [["MarketMuse", MM_LINK, True]]}}  # an inventory older than the post
    actions = fixer.plan(cfg, _rows(cfg, {url: body}), programs=PROGRAMS, inventory=inv)
    assert [a.fixes for a in actions] == [["affiliate_retired"]]
    a = fixer.run(cfg, _rows(cfg, {url: body}), tmp_path / "reports" / TODAY, apply=True, **_kw(tmp_path, inventory=inv))[0]
    assert a.status == "no_retired_link_in_post_body" and FakeWP.saved == [] and FakeWP.store[url] == body


def test_a_retired_program_removed_by_the_engine_is_no_opt_out():
    rows = [{"change": "affiliate_link_added", "url": f"https://{AMFS}/a/", "detail": "fixed; affiliate_links_added=1; programs: MarketMuse"}]
    assert aff.removed_links(rows, f"https://{AMFS}/a/", "<p>MarketMuse</p>", PROGRAMS) == []
    active = [aff.Program(**{**{k: getattr(MM, k) for k in ("name", "domain", "id_param", "link", "brand", "sites")}, "status": "active"})]
    assert aff.removed_links(rows, f"https://{AMFS}/a/", "<p>MarketMuse</p>", active) == ["MarketMuse"]


# ---------- ledger, lift, dashboard ----------

def test_the_ledger_and_lift_know_the_removal():
    assert ledger.CHANGES["affiliate_links_removed"] == "affiliate_link_removed"
    rows = ledger.rows_for(AMFS, f"https://{AMFS}/a/", 7, "fixed", "affiliate_links_removed=1 | retired: MarketMuse", TODAY, day=TODAY)
    assert [(r["change"], r["detail"]) for r in rows] == [("affiliate_link_removed", "fixed; affiliate_links_removed=1; programs: MarketMuse")]
    assert "affiliate_link_removed" in lift.REMOVALS and "affiliate_link_removed" not in lift.AMAZON_REMOVALS
    url = f"https://{AMFS}/a/"
    reports = [("2026-12-01", {f"{AMFS}/a": {"status": "200", "amazon_links": "3", "issues": []}}),
               ("2026-12-14", {f"{AMFS}/a": {"status": "200", "amazon_links": "0", "issues": []}})]
    assert lift.hard_rules(url, "2026-12-07", reports, {}, change="affiliate_link_removed") == []
    assert lift.hard_rules(url, "2026-12-07", reports, {}, change="affiliate_link_added") == ["amazon_links_gone"]


def test_the_dashboard_names_the_removal_and_the_retired_status():
    js = (ROOT / "ace" / "dashboard" / "app.js").read_text()
    for name in ("FIX_CHANGES", "UNDOABLE"):
        assert '"affiliate_link_removed"' in re.search(rf"const {name} = new Set\(\[([^\]]+)\]\)", js).group(1), name
    for name in ("PLAIN_EDIT", "EDIT_LABEL", "EDIT_TONE"):
        assert "affiliate_link_removed:" in re.search(rf"const {name} = \{{(.+?)\}};", js, re.S).group(1), name
    assert 'retired: ["info", "Retired"]' in js


def test_the_live_check_reads_the_article_not_the_site_chrome():
    url = f"https://{AMFS}/a/"
    chrome = LIVE.format("<p>x</p>").replace("<aside><p>sidebar</p></aside>", f'<aside><a href="{MM_LINK}">MM</a></aside>')
    article = LIVE.format(f'<p><a href="{MM_LINK}">MM</a></p>')
    page = pagemod.parse(url, article, PROGRAMS)
    assert verification.retired_problems(page, chrome, [MM], AMFS) == []
    assert verification.retired_problems(page, article, [MM], AMFS) == [verification.RETIRED_LIVE]
    assert verification.retired_problems(page, None, [MM], AMFS) == [verification.RETIRED_LIVE]  # the recorded links
    assert verification.retired_problems(page, article, [], AMFS) == []


def test_the_shrink_guard_still_protects_the_article(tmp_path, monkeypatch):
    url = f"https://{AMFS}/x/"
    body = f'<p><a href="{MM_LINK}">MarketMuse</a> is gone.</p>'
    FakeWP.store, FakeWP.saved = {url: body}, []
    cfg = Config("papalex", "www.amazon.com", [AMFS_SITE], auto_fix=["affiliate_links"])
    monkeypatch.setattr(ledger, "today", lambda: TODAY)
    a = fixer.run(cfg, _rows(cfg, {url: body}), tmp_path / "reports" / TODAY, apply=True, **_kw(tmp_path))[0]
    assert a.status == "fixed" and FakeWP.store[url] == "<p>MarketMuse is gone.</p>"  # anchor markup is no lost text
    FakeWP.store, FakeWP.saved = {url: body}, []
    def lossy(cfg, action, raw, picker=None, programs=None):  # an edit that also loses article text
        action.unlinked = [MM]
        return "<p>x</p>", Counter({"affiliate_links_removed": 1})
    monkeypatch.setattr(fixer, "transform_post", lossy)
    a = fixer.run(cfg, _rows(cfg, {url: body}), tmp_path / "reports" / TODAY, apply=True, **_kw(tmp_path))[0]
    assert a.status == "aborted_would_shrink_post" and FakeWP.saved == []


# ---------- review fixes ----------

def test_an_undone_affiliate_link_removal_is_marked_undone_in_lift(tmp_path):
    from tests.test_lift import cfg as lift_cfg, edit as lift_edit
    edits = [lift_edit("/a/", change="affiliate_link_removed"), lift_edit("/a/", day="2026-11-10", change="rollback")]
    result = lift.build(lift_cfg(), edits, today=date(2026, 12, 30), data_root=tmp_path / "data", reports_root=tmp_path / "none")
    removal = next(e for e in result["edits"] if e["change"] == "affiliate_link_removed")
    assert removal["undone"] == "2026-11-10"
    assert "undone" not in next(e for e in result["edits"] if e["change"] == "rollback")  # a rollback is never undone itself


def test_a_fall_after_an_affiliate_link_removal_is_never_a_regression(data_root):
    from tests.test_lift import cfg as lift_cfg, edit as lift_edit
    from ace import alerts
    result = lift.build(lift_cfg(), [lift_edit("/a/", change="affiliate_link_removed")], today=date(2026, 12, 30),
                        data_root=data_root, reports_root=data_root / "none")
    [e] = result["edits"]
    assert e["windows"]["28"]["status"] == "regression" and e["status"] == "no_change"  # the windows are kept for reference
    assert alerts.regression_alerts(result) == []
    same = lift.build(lift_cfg(), [lift_edit("/a/")], today=date(2026, 12, 30), data_root=data_root, reports_root=data_root / "none")
    assert same["edits"][0]["status"] == "regression"  # any other change still is
    # a cohort of removals that fell is no regression either
    windows = {"28": {"status": "regression"}}
    assert lift._deliberate("affiliate_link_removed", lift.edit_status(windows, [])) == "no_change"
    assert lift._deliberate("box_added", lift.edit_status(windows, [])) == "regression"


def test_a_big_cohort_of_removals_that_fell_is_no_regression(tmp_path):
    from tests.test_lift import ISO_AFTER, ISO_BEFORE, cfg as lift_cfg, edit as lift_edit, weeks, write_series
    root = tmp_path / "data"
    rows = []
    for path in ("/a/", "/b/"):
        rows += weeks(path, {**{w: 100 for w in ISO_BEFORE}, **{w: 10 for w in ISO_AFTER}}, "amazon_clicks", sessions=500)
    write_series(root, "ga4", "example.com", rows, "2026-09-07", "2026-12-27")
    for change, want in (("affiliate_link_removed", "no_change"), ("box_added", "regression")):
        result = lift.build(lift_cfg(), [lift_edit("/a/", change=change), lift_edit("/b/", change=change)],
                            today=date(2026, 12, 30), data_root=root, reports_root=tmp_path / "none")
        [cohort] = result["cohorts"]
        assert cohort["windows"]["28"]["status"] == "regression" and cohort["status"] == want, change


PLUGIN_BODY = ('<!-- wp:kadence/advancedbtn --><div class="kb-btns"><a class="kb-button" href="https://www.marketmuse.com/?via=alexios">'
               'Try MarketMuse</a></div><!-- /wp:kadence/advancedbtn -->')
BUTTON_BODY = ('<!-- wp:buttons --><div class="wp-block-buttons"><!-- wp:button --><div class="wp-block-button">'
               '<a class="wp-block-button__link wp-element-button" href="https://www.marketmuse.com/?via=alexios" '
               'target="_blank" rel="noreferrer noopener sponsored">Try <strong>MarketMuse</strong></a></div><!-- /wp:button -->'
               '</div><!-- /wp:buttons -->')


def test_a_link_in_a_block_another_plugin_owns_is_left_alone():
    stats = Counter()
    assert aff.unlink_retired(PLUGIN_BODY, PROGRAMS, AMFS, stats=stats) == (PLUGIN_BODY, [], 0)
    assert stats["retired_left_in_plugin_block"] == 1
    mixed = PLUGIN_BODY + f'<p><a href="{MM_LINK}">MarketMuse</a></p>'
    out, hit, n = aff.unlink_retired(mixed, PROGRAMS, AMFS)
    assert out == PLUGIN_BODY + "<p>MarketMuse</p>" and n == 1 and [p.name for p in hit] == ["MarketMuse"]


def test_a_core_button_keeps_its_anchor_and_loses_only_the_link():
    out, hit, n = aff.unlink_retired(BUTTON_BODY, PROGRAMS, AMFS)
    assert n == 1 and [p.name for p in hit] == ["MarketMuse"]
    assert ('<div class="wp-block-button"><a class="wp-block-button__link wp-element-button">Try <strong>MarketMuse</strong></a></div>'
            in out)
    assert out.count("<!-- wp:") == BUTTON_BODY.count("<!-- wp:") and "marketmuse.com" not in out
    assert aff.unlink_retired(out, PROGRAMS, AMFS) == (out, [], 0)


def test_the_fixer_saves_a_core_button_valid_and_reports_a_plugin_block_for_review(tmp_path, monkeypatch):
    url, other = f"https://{AMFS}/b/", f"https://{AMFS}/k/"
    FakeWP.store, FakeWP.saved = {url: BUTTON_BODY + "<p>MarketMuse text.</p>", other: PLUGIN_BODY}, []
    cfg = Config("papalex", "www.amazon.com", [AMFS_SITE], auto_fix=["affiliate_links"])
    monkeypatch.setattr(ledger, "today", lambda: TODAY)
    actions = fixer.run(cfg, _rows(cfg, dict(FakeWP.store)), tmp_path / "reports" / TODAY, apply=True, **_kw(tmp_path))
    by = {a.row.page.url: a for a in actions}
    assert by[url].status == "fixed" and 'class="wp-block-button__link wp-element-button">' in FakeWP.store[url]
    assert (by[other].status, by[other].detail) == (aff.RETIRED_IN_PLUGIN_BLOCK, "retired_left_in_plugin_block=1")
    assert FakeWP.saved == [url] and FakeWP.store[other] == PLUGIN_BODY


def test_a_rolled_back_removal_is_never_redone(tmp_path, monkeypatch):
    from ace import rollback
    url = f"https://{AMFS}/review/marketmuse-review/"
    FakeWP.store, FakeWP.saved = {url: BODY}, []
    cfg = Config("papalex", "www.amazon.com", [AMFS_SITE], auto_fix=["affiliate_links"])
    monkeypatch.setattr(ledger, "today", lambda: TODAY)
    out = tmp_path / "reports" / TODAY
    assert fixer.run(cfg, _rows(cfg, {url: BODY}), out, apply=True, **_kw(tmp_path))[0].status == "fixed"
    skip = tmp_path / "data" / "affiliates" / "skip.json"
    r = rollback.rollback(cfg, url, apply=True, backups=tmp_path / "backups", fingerprints=tmp_path / "fp.json",
                          wp_factory=FakeWP, ledger_path=tmp_path / "data" / "edits.csv", today=TODAY, skip=skip)
    assert r.status == "restored" and FakeWP.store[url] == BODY and "MarketMuse" in r.detail
    assert aff.retired_kept(url, skip) == {"MarketMuse"} and aff.retired_kept(f"https://{AMFS}/other/", skip) == set()
    FakeWP.saved = []
    for dry in (False, True):
        [a] = fixer.run(cfg, _rows(cfg, {url: BODY}), out, apply=not dry, **_kw(tmp_path))
        assert (a.status, a.detail) == (aff.RETIRED_KEPT, "programs: MarketMuse") and FakeWP.saved == [] and FakeWP.store[url] == BODY
    # an engine-link opt-out for the same program is no reason to keep the owner's retired links
    other = f"https://{AMFS}/x/"
    aff.add_skip(skip, other, ["MarketMuse"], "engine link removed from the post")
    assert aff.retired_kept(other, skip) == set()


def test_a_retired_link_left_in_json_ld_schema_does_not_count_as_still_linked():
    """Live 2026-12-02: the removed MarketMuse URL stayed in each post's ItemList schema (no link)."""
    marker = purgequeue.expect_for("affiliate_links_removed=1 | retired: MarketMuse", PROGRAMS)
    schema = '<script type="application/ld+json">{"name":"MarketMuse","url":"https://www.marketmuse.com/?via=alexios"}</script>'
    assert marker.startswith("!") and marker[1:] not in schema
    assert marker[1:] in '<a href="https://www.marketmuse.com/?via=alexios" rel="sponsored">MarketMuse</a>'
