"""Sweep 5 cross-area fixes: an image the daily refresh could not check is not 'broken'; review drafts
keep the account's tracking-ID rule; an edit the owner rolled back raises no regression alert."""
import argparse
import types
from datetime import date

from ace import alerts, cli, fixes, lift, products
from tests.test_transform import SITE


class _Item:
    available, image = True, "https://m.media-amazon.com/images/I/x.jpg"


def _refresh(monkeypatch, tmp_path, image_state):
    registry = {"https://example.com/a/": {"site": SITE.domain, "asins": ["B000000001"], "title": "A"}}
    picker = types.SimpleNamespace(
        client=types.SimpleNamespace(get_items=lambda asins, tag: {"B000000001": _Item()}, calls=1),
        blocked=set(), known=set(), image_state=lambda url: image_state)
    ran = []
    monkeypatch.setattr(cli, "_picker", lambda cfg: picker)
    monkeypatch.setattr(products, "load_registry", lambda: registry)
    monkeypatch.setattr(cli, "_record_creators", lambda *a: None)
    monkeypatch.setattr(cli.fixer, "run", lambda cfg, stale, *a, **k: ran.append([r.page.url for r in stale]) or [])
    monkeypatch.setattr(cli.fixer, "summarize", lambda actions: "")
    cfg = types.SimpleNamespace(site=lambda d: SITE, default_tag="papalex-20")
    args = argparse.Namespace(apply=False, out=tmp_path, only_with_login=False, max_minutes=0, site=None)
    return cfg, args, ran


def test_an_image_that_could_not_be_checked_leaves_the_box(monkeypatch, tmp_path, capsys):
    cfg, args, ran = _refresh(monkeypatch, tmp_path, None)
    try:
        cli.cmd_refresh_boxes(cfg, args)
    except SystemExit as exc:  # 1 of 1 boxes unknown: the run says so instead of rebuilding
        assert "could not be checked" in str(exc)
    assert ran == [] and "could not check" in capsys.readouterr().out


def test_a_broken_image_still_rebuilds_the_box(monkeypatch, tmp_path):
    cfg, args, ran = _refresh(monkeypatch, tmp_path, False)
    cli.cmd_refresh_boxes(cfg, args)
    assert ran == [["https://example.com/a/"]]


def test_review_drafts_pass_the_account_prefix(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(fixes, "box", lambda row, blocked, prefix="": seen.append(prefix) or None)
    fixes.draft(object(), set(), "papalex")
    assert seen == ["papalex"]


def test_a_rolled_back_regression_raises_no_alert(monkeypatch):
    cfg = types.SimpleNamespace(sites=[])
    monkeypatch.setattr(lift, "load_reports", lambda root: [])
    edits = [{"url": "https://x.com/a/", "site": "x.com", "date": "2026-11-20", "change": "box_added"},
             {"url": "https://x.com/a/", "site": "x.com", "date": "2026-11-25", "change": "rollback"}]
    out = lift.build(cfg, edits, today=date(2026, 12, 1))
    first = next(e for e in out["edits"] if e["change"] == "box_added")
    assert first["undone"] == "2026-11-25" and "undone" not in next(e for e in out["edits"] if e["change"] == "rollback")
    regress = {"edits": [{**first, "status": "regression"}], "cohorts": []}
    assert alerts.regression_alerts(regress) == []
    regress["edits"][0].pop("undone")
    assert len(alerts.regression_alerts(regress)) == 1


def test_the_dashboard_never_reads_a_skipped_run_as_the_last_run():
    from pathlib import Path
    js = (Path(__file__).resolve().parents[1] / "ace" / "dashboard" / "app.js").read_text()
    assert 'r.status === "completed" && !r.skipped_work' in js


def test_a_rollback_never_opts_out_programs_when_programs_yaml_does_not_load(tmp_path, monkeypatch, capsys):
    from ace import affiliates, rollback

    def broken(*a, **k):
        raise affiliates.ProgramError(["brand is not a valid regex"])
    monkeypatch.setattr(affiliates, "engine_linked", lambda rows, url, runs: {"Frase"})
    monkeypatch.setattr(affiliates, "default_programs", broken)
    monkeypatch.setattr(rollback.ledger, "load", lambda path: [])
    added = []
    monkeypatch.setattr(affiliates, "add_skip", lambda *a, **k: added.append(a))
    result = types.SimpleNamespace(detail="")
    rollback._opt_out(tmp_path / "edits.csv", tmp_path / "skip.json", "https://x.com/a/",
                      '<a href="https://www.frase.io/?via=alexios70">Frase</a>', {"2026-11-30"}, "2026-12-01", result)
    assert added == [] and "could not be updated" in capsys.readouterr().out
    monkeypatch.setattr(affiliates, "default_programs", lambda *a, **k: [])
    rollback._opt_out(tmp_path / "edits.csv", tmp_path / "skip.json", "https://x.com/a/", "<p>x</p>", {"2026-11-30"}, "2026-12-01", result)
    assert added == []
