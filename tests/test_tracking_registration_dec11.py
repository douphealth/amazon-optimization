"""A tracking ID counts as registered only on evidence (an Associates export that lists it, or the owner's
dated check in sites.yaml); links are never re-tagged to an ID that is not confirmed."""
from ace import associates, fixer, health
from ace.config import Config, Site
from ace.page import Page
from ace.score import Row

SUMMARY = {"tags": {"papalex-20": {"sources": {"clicks": "tracking_summary", "earnings": "tracking_summary"},
                                   "clicks": 40.0, "earnings": 3.1, "period_end": "2026-12-08"}}}


def test_registration_needs_evidence():
    reg = associates.registration(SUMMARY, ["papalex-20", "papalex-gutf-20", "papalex-ph-20"], {"papalex-ph-20": "2026-12-11"})
    assert reg["papalex-20"] == {"status": "confirmed", "source": "Associates export through 2026-12-08"}
    assert reg["papalex-ph-20"]["status"] == "confirmed" and "2026-12-11" in reg["papalex-ph-20"]["source"]
    assert reg["papalex-gutf-20"]["status"] == "unconfirmed"
    assert associates.registration(None, ["papalex-20"])["papalex-20"]["status"] == "unconfirmed"  # no data: unknown


def test_revenue_states_and_health_carry_registration():
    states = associates.revenue_states(None, {"a.com": ["papalex-gutf-20"]}, verified={})
    assert states["registration"]["papalex-gutf-20"]["status"] == "unconfirmed"
    assert states["sites"]["a.com"]["state"] == "missing"   # unknown revenue is never $0
    h = health.build({"refresh": "ran"}, "Daily product box refresh", "schedule", revenue=states)
    assert h["tracking_ids"] == {"papalex-gutf-20": "unconfirmed"} and h["revenue"]["sites"] == {"a.com": "missing"}


def test_registered_tags_merges_exports_and_owner_checks():
    cfg = Config("papalex", "www.amazon.com", [Site(domain="a.com", name="A", tags=["papalex-gutf-20"])], default_tag="papalex-20",
                 tracking_ids_verified={"papalex-gutf-20": "2026-12-11"})
    assert associates.registered_tags(SUMMARY, cfg) == {"papalex-20", "papalex-gutf-20"}
    cfg.tracking_ids_verified = {}
    assert associates.registered_tags(SUMMARY, cfg) == {"papalex-20"}


def _row():
    site = Site(domain="a.com", name="A", tags=["papalex-gutf-20"])
    return site, Row(site=site, page=Page(url="https://a.com/p/", status=200, h1="T"), gsc=None, issues=["other_site_tag"])


def test_tags_fix_only_to_a_confirmed_id(capsys):
    site, row = _row()
    cfg = Config("papalex", "www.amazon.com", [site], auto_fix=["tags"])
    assert fixer.plan(cfg, [row], programs=[], leases={}, registered=set()) == []
    assert "papalex-gutf-20 not confirmed as registered" in capsys.readouterr().out
    [a] = fixer.plan(cfg, [row], programs=[], leases={}, registered={"papalex-gutf-20"})
    assert a.fixes == ["tags"]


def test_tags_fix_off_reads_nothing(monkeypatch):
    site, row = _row()
    monkeypatch.setattr(associates, "load_summary", lambda *a: (_ for _ in ()).throw(AssertionError("not needed")))
    cfg = Config("papalex", "www.amazon.com", [site], auto_fix=["rel"])
    assert fixer.plan(cfg, [row], programs=[], leases={}) == []
