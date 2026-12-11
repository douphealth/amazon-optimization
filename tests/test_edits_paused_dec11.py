"""The owner's per-site pause (sites.yaml `edits_paused`): optional edits held, compliance kept."""
from pathlib import Path

from test_coordination_dec10 import CFG, DOMAIN, Picker, _row
from test_seocopy_dec8 import ROW as SEO_ROW

from ace import config, fixer, seocopy
from ace.config import Config, Site

WHY = {DOMAIN: "edits paused in sites.yaml: pilot"}


def test_pause_reason_reads_strings_and_booleans():
    assert config.pause_reason(Site(domain="a.com", name="A")) == ""
    for off in (False, None, "", "false", "no", "off", "0", "  "):
        assert config.pause_reason(Site(domain="a.com", name="A", edits_paused=off)) == "", off
    assert config.pause_reason(Site(domain="a.com", name="A", edits_paused=True)) == "paused in sites.yaml"
    assert config.pause_reason(Site(domain="a.com", name="A", edits_paused=" pilot ")) == "pilot"
    cfg = Config("p", "www.amazon.com", [Site(domain="a.com", name="A", edits_paused="pilot"), Site(domain="b.com", name="B")])
    assert config.paused(cfg) == {"a.com": "edits paused in sites.yaml: pilot"}
    assert config.paused(cfg, ["b.com"]) == {}


def test_sites_yaml_pauses_the_two_pilot_sites_only():
    cfg = config.load(Path(__file__).resolve().parents[1] / "sites.yaml")
    assert sorted(config.paused(cfg)) == ["affiliatemarketingforsuccess.com", "gearuptofit.com"]


def test_paused_site_keeps_compliance_and_holds_the_rest():
    rows = [_row("/rel/", ["missing_rel_sponsored"]), _row("/box/")]
    acts = {a.row.page.url.rsplit("/", 2)[-2]: a for a in fixer.plan(CFG, rows, picker=Picker(), programs=[], leases={},
                                                                         no_product={}, coordination={}, paused=WHY)}
    assert acts["rel"].fixes == ["rel"] and acts["rel"].held == [f"box:{fixer.HELD_PAUSED}"]
    assert acts["box"].fixes == [] and acts["box"].status == fixer.HELD_PAUSED and "pilot" in acts["box"].detail
    assert f"held box:{fixer.HELD_PAUSED}" in fixer.summarize(list(acts.values()))
    other = fixer.plan(CFG, rows, picker=Picker(), programs=[], leases={}, no_product={}, coordination={},
                       paused={"other.com": "x"})
    assert sorted(a.fixes for a in other) == [["box"], ["rel", "box"]]


def test_paused_site_still_gets_the_fallback_box():
    class Fallback(Picker):
        fallback = {f"https://{DOMAIN}/box/": "<div>fallback</div>"}
    acts = fixer.plan(CFG, [_row("/box/")], picker=Fallback(), programs=[], leases={}, no_product={}, paused=WHY)
    assert [a.fixes for a in acts] == [["box"]] and not acts[0].held


def test_run_never_opens_wordpress_for_a_paused_page(tmp_path):
    def no_wp(*_):
        raise AssertionError("a paused page must not reach WordPress")
    acts = fixer.run(CFG, [_row("/box/")], tmp_path / "r", apply=True, picker=Picker(), programs=[], wp_factory=no_wp,
                     leases={}, paused=WHY, log=lambda *a: None, backups=tmp_path / "bk")
    assert [a.status for a in acts] == [fixer.HELD_PAUSED]


def test_seo_copy_saves_nothing_on_a_paused_site_unless_named(tmp_path):
    domain = SEO_ROW["url"].split("/")[2]
    cfg = Config("p", "www.amazon.com", [Site(domain=domain, name="S", edits_paused="pilot")])

    def no_wp(*_):
        raise AssertionError("a paused site must not reach WordPress")
    out = seocopy.run(cfg, [dict(SEO_ROW)], run_id="t", apply=True, wp_factory=no_wp, leases={}, coordination={},
                      paused=config.paused(cfg), ledger_path=tmp_path / "edits.csv", queue_path=tmp_path / "q.json",
                      log=lambda *a: None)
    assert [(r.status, "edits paused" in r.detail) for r in out] == [("skipped", True)]


def test_cmd_fix_passes_the_pause_to_the_weekly_run_but_not_to_a_named_page(monkeypatch, tmp_path):
    import argparse
    from ace import cli, guard
    cfg = Config("p", "www.amazon.com", [Site(domain="a.com", name="A", edits_paused="pilot"), Site(domain="b.com", name="B")])
    seen = []
    monkeypatch.setattr(cli, "_picker", lambda *a, **k: None)
    monkeypatch.setattr(cli, "_scored", lambda *a, **k: [])
    monkeypatch.setattr(cli, "_rows_for_urls", lambda *a, **k: [])
    monkeypatch.setattr(cli, "_single_urls", lambda cfg, urls: list(urls or []))
    monkeypatch.setattr(cli, "_fail_single", lambda *a, **k: None)
    monkeypatch.setattr(cli, "_coordination", lambda cfg, sites=None: ({}, {}))
    monkeypatch.setattr(guard, "load", lambda *a, **k: {"sites": {}})
    monkeypatch.setattr(fixer, "run", lambda *a, **k: seen.append(k.get("paused")) or [])
    base = dict(apply=False, site=None, limit=None, only_with_login=False, max_minutes=None, pause=0.5,
                out=tmp_path, rebuild_boxes=False)
    cli.cmd_fix(cfg, argparse.Namespace(url=None, **base))
    cli.cmd_fix(cfg, argparse.Namespace(url=["https://a.com/x/"], **base))
    assert seen == [{"a.com": "edits paused in sites.yaml: pilot"}, None]
