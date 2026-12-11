"""A new product box goes only where Google can index the page: an unintended noindex or a canonical
naming another URL routes the page to the Index Engine (data/evidence) instead of adding a box."""
from datetime import date

from ace import evidence, fixer
from ace.config import Config, Site
from ace.page import Page
from ace.score import Row, index_blocker

SITE = Site(domain="example.com", name="Ex", noindex_ok=r"^/tools/")
CFG = Config("papalex", "www.amazon.com", [SITE], auto_fix=["rel", "box"], box_min_clicks=0)


class Picker:
    known, registered, fallback = set(), set(), {}

    def withdrawn(self, url):
        return False

    def wants_box(self, url, title):
        return True


def row(path="/x/", issues=(), **page):
    return Row(site=SITE, page=Page(url=f"https://example.com{path}", status=200, h1="T", **page), gsc=None,
               issues=list(issues), sessions=5)


def plan(*rows, picker=Picker()):
    return fixer.plan(CFG, list(rows), picker=picker, programs=[], leases={}, no_product={})


def test_index_blocker_names_what_stops_google():
    assert index_blocker(row()) == ""
    assert index_blocker(row(noindex=True)) == "noindex"
    assert index_blocker(row("/tools/calc/", noindex=True)) == ""            # sites.yaml says it is meant
    assert index_blocker(row(canonical="https://example.com/other/")) == "canonical_elsewhere"
    assert index_blocker(row(canonical="https://example.com/x")) == ""          # itself, slash aside
    assert index_blocker(row(canonical="/other/")) == ""                         # relative: not judged


def test_no_new_box_on_a_page_google_cannot_index(capsys):
    [a] = plan(row(noindex=True))
    assert a.fixes == [] and a.status == fixer.ROUTED_INDEX and a.held == [f"box:{fixer.ROUTED_INDEX}"]
    assert "noindex" in a.detail and "routed to the Index Engine" in capsys.readouterr().out
    [b] = plan(row(canonical="https://example.com/other/"))
    assert b.status == fixer.ROUTED_INDEX and "canonical_elsewhere" in b.detail
    [c] = plan(row("/tools/calc/", noindex=True))                               # intended noindex: still boxed
    assert c.fixes == ["box"]
    [d] = plan(row())
    assert d.fixes == ["box"] and not d.held


def test_compliance_still_runs_and_an_existing_box_is_kept():
    [a] = plan(row(issues=["missing_rel_sponsored"], noindex=True))
    assert a.fixes == ["rel"] and a.held == [f"box:{fixer.ROUTED_INDEX}"]
    # A box already on the page is the refresh step's, not a new one: it is never routed away.
    [b] = plan(row(noindex=True, has_box=True))
    assert b.status != fixer.ROUTED_INDEX


def test_run_never_opens_wordpress_for_a_routed_page(tmp_path):
    def no_wp(*_):
        raise AssertionError("a routed page must not reach WordPress")
    acts = fixer.run(CFG, [row(noindex=True)], tmp_path / "r", apply=True, picker=Picker(), programs=[], wp_factory=no_wp,
                     leases={}, log=lambda *a: None, backups=tmp_path / "bk")
    assert [a.status for a in acts] == [fixer.ROUTED_INDEX]


def test_evidence_sends_a_canonical_elsewhere_to_review():
    r = row(canonical="https://example.com/other/")
    recs, _, _ = evidence.build(CFG, [r], [], today=date(2026, 12, 11), leases={}, telemetry={"example.com": "measured"})
    assert recs[0]["index_action"] == "review_canonical" and "_canonical_elsewhere" not in recs[0]
    plain, _, _ = evidence.build(CFG, [row()], [], today=date(2026, 12, 11), leases={}, telemetry={"example.com": "measured"})
    assert plain[0]["index_action"] != "review_canonical"
