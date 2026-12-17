"""Fail-closed coordination with the AEO engine (ace/coord.py), honoured by the fixer and seo-copy,
and the optimistic-concurrency check before every save, with or without the lock store."""
import json
from datetime import date

from test_seocopy_dec8 import ROW as SEO_ROW
from test_seocopy_dec8 import URL as SEO_URL
from test_seocopy_dec8 import FakeWP as MetaWP

from ace import coord, fixer, seocopy
from ace.config import Config, Site
from ace.page import Page
from ace.score import Row

TODAY = date(2026, 12, 10)
DOMAIN = "example.com"


def doc(**over):
    base = {"schema": coord.SCHEMA, "repo": coord.AEO, "domain": DOMAIN, "updated": "2026-12-10", "keep_days": 30,
            "claims": [{"kind": "edit", "url": f"https://{DOMAIN}/a/", "day": "2026-12-09", "post_id": "1", "detail": "faq_schema"},
                       {"kind": "edit", "url": f"https://{DOMAIN}/m/", "day": "2026-12-09", "post_id": "2", "detail": "meta_trim"},
                       {"kind": "edit", "url": f"https://{DOMAIN}/both/", "day": "2026-12-08", "detail": "meta_trim"},
                       {"kind": "edit", "url": f"https://{DOMAIN}/both/", "day": "2026-12-09", "detail": "internal_links"},
                       {"kind": "edit", "url": f"https://{DOMAIN}/old/", "day": "2026-11-20", "detail": "faq_schema"},
                       {"kind": "inspect", "url": f"https://{DOMAIN}/i/", "day": "2026-12-09"}]}
    base.update(over)
    return base


def served(status, body):
    return lambda url: (status, body if isinstance(body, str) else json.dumps(body))


# ---------- coord.state: unknown is never "no claims" ----------

def test_state_distinguishes_ok_from_missing_invalid_and_stale():
    assert coord.state(DOMAIN, served(200, doc()), TODAY).ok
    cases = {
        "missing": [served(404, "Not Found"), served(0, "connection reset"), served(500, "")],
        "invalid": [served(200, "{not json"), served(200, doc(schema="other/2")), served(200, doc(claims=None)),
                    served(200, doc(domain="other.com")), served(200, doc(updated="soon")), served(200, "[]")],
        "stale": [served(200, doc(updated="2026-12-07"))],
    }
    for status, fetches in cases.items():
        for f in fetches:
            c = coord.state(DOMAIN, f, TODAY)
            assert c.status == status and not c.ok and c.reason, (status, c)
    assert coord.state(DOMAIN, served(200, doc(updated="2026-12-08")), TODAY).ok  # two days: still current
    states = {DOMAIN: coord.state(DOMAIN, served(404, ""), TODAY), "b.com": coord.state("b.com", served(200, doc(domain="b.com")), TODAY)}
    assert list(coord.unknown_sites(states)) == [DOMAIN]


def test_lease_scope_follows_what_aeo_changed():
    leases = coord.sibling_leases(DOMAIN, today=TODAY, doc=doc())
    assert leases[f"{DOMAIN}/a"]["scope"] == ["content", "links"]
    assert leases[f"{DOMAIN}/m"]["scope"] == ["meta"]
    both = leases[f"{DOMAIN}/both"]
    assert both["scope"] == ["content", "links", "meta"] and both["until"] == "2026-12-12"  # union, latest expiry
    assert f"{DOMAIN}/old" not in leases and f"{DOMAIN}/i" not in leases  # expired; not an edit


# ---------- the fixer: compliance only where coordination is unknown ----------

SITE = Site(domain=DOMAIN, name="Ex")
CFG = Config("papalex", "www.amazon.com", [SITE], auto_fix=["rel", "box"], box_min_clicks=0)


class Picker:
    known, registered = set(), set()

    def withdrawn(self, url):
        return False

    def wants_box(self, url, title):
        return True


def _row(path, issues=()):
    return Row(site=SITE, page=Page(url=f"https://{DOMAIN}{path}", status=200, h1="T"), gsc=None, issues=list(issues))


def test_unknown_coordination_holds_everything_compliance_included():
    """Every page of a site whose AEO state is unknown is leased: compliance fixes wait too (2026-12-17)."""
    rows = [_row("/rel/", ["missing_rel_sponsored"]), _row("/box/")]
    why = {DOMAIN: "missing: aeo coordination file unreadable (HTTP 404)"}
    acts = {a.row.page.url.rsplit("/", 2)[-2]: a for a in fixer.plan(CFG, rows, picker=Picker(), programs=[], leases={},
                                                                         no_product={}, coordination=why)}
    assert acts["rel"].fixes == [] and acts["rel"].held == [f"rel:{fixer.HELD_COORDINATION}", f"box:{fixer.HELD_COORDINATION}"]
    assert acts["box"].fixes == [] and acts["box"].status == fixer.HELD_COORDINATION and "HTTP 404" in acts["box"].detail
    assert f"held box:{fixer.HELD_COORDINATION}" in fixer.summarize(list(acts.values()))
    # known coordination: unchanged behaviour
    ok = fixer.plan(CFG, rows, picker=Picker(), programs=[], leases={}, no_product={}, coordination={})
    assert sorted(a.fixes for a in ok) == [["box"], ["rel", "box"]]


def test_run_never_opens_wordpress_for_a_coordination_hold(tmp_path):
    def no_wp(*_):
        raise AssertionError("a held page must not reach WordPress")
    acts = fixer.run(CFG, [_row("/box/")], tmp_path / "r", apply=True, picker=Picker(), programs=[], wp_factory=no_wp, leases={},
                     coordination={DOMAIN: "stale"}, log=lambda *a: None, backups=tmp_path / "bk")
    assert [a.status for a in acts] == [fixer.HELD_COORDINATION]


# ---------- optimistic concurrency before every save ----------

class RacingWP:
    """The post changes between the fixer's read and its save (another engine, a person in wp-admin)."""
    body = '<p>See <a href="https://www.amazon.com/dp/B0TEST0001?tag=papalex-20">this</a>.</p>' + "<p>" + "w " * 60 + "</p>"

    def __init__(self, domain, ua, race=True):
        self.reads, self.saved, self.race = 0, [], race

    def find(self, url, title=""):
        self.reads += 1
        raw = self.body + ("<p>edited by someone else</p>" if self.race and self.reads > 1 else "")
        return {"kind": "posts", "id": 5, "link": url, "modified": "", "raw": raw}

    def save(self, kind, post_id, content):
        self.saved.append(content)
        return content


def test_a_concurrent_edit_is_never_overwritten_even_without_the_lock_store(tmp_path):
    cfg = Config("papalex", "www.amazon.com", [SITE], auto_fix=["rel"])
    made = []

    def factory(d, ua, race=True):
        made.append(RacingWP(d, ua, race))
        return made[-1]
    row = _row("/rel/", ["missing_rel_sponsored"])
    [a] = fixer.run(cfg, [row], tmp_path / "r", apply=True, programs=[], wp_factory=factory, leases={}, locker=None,
                    verify=lambda u, s: Page(url=u, status=200), log=lambda *a: None, backups=tmp_path / "bk")
    assert a.status == fixer.CHANGED_DURING_RUN and made[0].saved == [] and made[0].reads == 2
    made.clear()
    [b] = fixer.run(cfg, [row], tmp_path / "r2", apply=True, programs=[], wp_factory=lambda d, ua: factory(d, ua, race=False),
                    leases={}, locker=None, verify=lambda u, s: Page(url=u, status=200), log=lambda *a: None, backups=tmp_path / "bk")
    assert len(made[0].saved) == 1 and 'rel="sponsored' in made[0].saved[0] and b.status != fixer.CHANGED_DURING_RUN


# ---------- seo-copy: AEO meta leases and unknown coordination ----------

def _seo(tmp_path, **kw):
    head = f"<title>{SEO_ROW['new_title']}</title><meta name=\"description\" content=\"{SEO_ROW['new_meta_description']}\">"
    wp = MetaWP({seocopy.TITLE_KEY: "Old", seocopy.DESC_KEY: "Old desc"})
    cfg = Config(account_tag_prefix="x", marketplace="www.amazon.com", sites=[Site(domain="example.com", name="Ex")])
    [r] = seocopy.run(cfg, [SEO_ROW], "2026-12-10", apply=True, fetch=lambda u: head, wp_factory=lambda d: wp,
                      yoast=lambda d: True, backups=tmp_path / "b", ledger_path=tmp_path / "edits.csv",
                      queue_path=tmp_path / "q.json", log=lambda *a: None, **kw)
    return r, wp


def test_seo_copy_respects_aeo_meta_leases_and_holds_unknown_sites(tmp_path):
    leases = coord.sibling_leases(DOMAIN, today=TODAY, doc=doc(claims=[
        {"kind": "edit", "url": SEO_URL, "day": "2026-12-09", "detail": "meta_trim"}]))
    r, wp = _seo(tmp_path, leases=leases)
    assert r.status == "skipped" and "leased by aeo" in r.detail and wp.saved == []
    r, wp = _seo(tmp_path, leases={}, coordination={DOMAIN: "stale: aeo coordination file last updated 2026-12-01"})
    assert r.status == "skipped" and "coordination unknown" in r.detail and wp.saved == []
    # a content-only AEO lease does not hold a title change
    content_only = coord.sibling_leases(DOMAIN, today=TODAY, doc=doc(claims=[
        {"kind": "edit", "url": SEO_URL, "day": "2026-12-09", "detail": "faq_schema"}]))
    r, wp = _seo(tmp_path / "c", leases=content_only, coordination={})
    assert r.status == "live" and wp.saved


def test_cli_coordination_reads_each_site_once_and_holds_the_unknown(monkeypatch, capsys):
    from ace import cli, evidence
    cfg = Config("papalex", "www.amazon.com", [Site(domain="a.com", name="A"), Site(domain="b.com", name="B")])
    monkeypatch.setattr(evidence, "load_leases", lambda *a, **k: {})
    calls = []

    def fake_state(domain, fetch=None, today=None, stale_days=coord.STALE_DAYS):
        calls.append(domain)
        if domain == "a.com":
            return coord.Coordination(domain, coord.OK, "", doc(domain="a.com", claims=[
                {"kind": "edit", "url": "https://a.com/x/", "day": coord.utc_today().isoformat(), "detail": "faq_schema"}]))
        return coord.Coordination(domain, "missing", "aeo coordination file unreadable (HTTP 404)")
    monkeypatch.setattr(coord, "state", fake_state)
    leases, unknown = cli._coordination(cfg)
    assert calls == ["a.com", "b.com"] and list(leases) == ["a.com/x"] and list(unknown) == ["b.com"]
    assert "coordination b.com: missing" in capsys.readouterr().out
