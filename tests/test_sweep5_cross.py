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
        client=types.SimpleNamespace(get_items=lambda asins, tag, **k: {"B000000001": _Item()}, calls=1),
        blocked=set(), known=set(), image_state=lambda url: image_state)
    ran = []
    monkeypatch.setattr(cli, "_picker", lambda cfg: picker)
    monkeypatch.setattr(products, "load_registry", lambda: registry)
    monkeypatch.setattr(cli, "_record_creators", lambda *a: None)
    monkeypatch.setattr(cli, "_coordination", lambda cfg, sites=None: ({}, {}))  # the shared lease (2026-12-17)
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


def test_the_gateway_deploy_checks_the_password_first():
    import importlib.util
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("deploy_gateway_pw", root / "infra" / "deploy_gateway.py")
    dg = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dg)
    seen = {}

    class S:
        def __init__(self, code):
            self.code = code

        def get(self, url, headers, allow_redirects, timeout):
            seen.update(url=url, auth=headers["Authorization"])
            return types.SimpleNamespace(status_code=self.code)
    assert dg.password_accepted("https://dash.pages.dev/", "pw", S(200)) is True
    assert seen["url"] == "https://dash.pages.dev/data.json" and seen["auth"] == "Basic Z2F0ZXdheTpwdw=="
    assert dg.password_accepted("https://dash.pages.dev", "pw", S(401)) is False


def test_the_gateway_deploy_refuses_a_password_the_dashboard_rejects(monkeypatch, capsys):
    import importlib.util
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("deploy_gateway_pw2", root / "infra" / "deploy_gateway.py")
    dg = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dg)
    monkeypatch.setenv("CF_API_TOKEN", "t")
    monkeypatch.setattr(dg, "password_accepted", lambda origin, password: False)
    monkeypatch.setattr(dg.sa, "Client", lambda *a: (_ for _ in ()).throw(AssertionError("must not reach Cloudflare")))
    monkeypatch.setenv("DASHBOARD_PASSWORD", "wrong")
    assert dg.main(["owner@example.com"]) == 2 and "refuses" in capsys.readouterr().out
    monkeypatch.setenv("DASHBOARD_PASSWORD", "Commission Engine dashboard\nPassword: x")
    assert dg.main(["owner@example.com"]) == 2 and "line breaks" in capsys.readouterr().out
