"""Sweep 5, control-plane fixes: a page the owner names never ends green when nothing happened.

- `ace fix --url` / `ace withdraw --url` fail when the live page does not load and there is no
  local audit copy to fall back on (CI never has one: reports/*/audit.json is not committed).
- `ace rollback --apply` fails when WordPress kept the post unchanged (save_had_no_effect), so the
  undo-change step stops before control.yml queues the '!data-ace-box' purge.
- README: remove-box writes "removed from the dashboard by the owner", never the signed-in address.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from ace import cli, rollback
from ace.page import Page

from test_control import URL, _live, _withdraw_setup, project  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parents[1]


def _blocked(url, site):
    return Page(url=url, status=403, error="")


def _timed_out(url, site):
    return Page(url=url, error="fetch failed")


@pytest.mark.parametrize("fetch", [_blocked, _timed_out])
def test_fix_url_fails_when_the_live_page_does_not_load(project, monkeypatch, capsys, fetch):
    monkeypatch.setattr(cli.crawl, "audit_url", fetch)
    assert not list(Path("reports").glob("*/audit.json"))  # as in CI: no audit copy to fall back on
    with pytest.raises(SystemExit) as exc:
        cli.main(["fix", "--apply", "--url", URL, "--out", str(project / "reports" / "control-1")])
    msg = str(exc.value.code)
    assert msg.startswith("fix: ") and URL in msg and "did not load" in msg
    assert ("HTTP 403" in msg) if fetch is _blocked else ("fetch failed" in msg)
    assert "nothing to do" not in capsys.readouterr().out


def test_withdraw_url_fails_when_the_live_page_does_not_load(project, monkeypatch):
    _withdraw_setup(project, monkeypatch)
    monkeypatch.setattr(cli.crawl, "audit_url", _blocked)
    with pytest.raises(SystemExit) as exc:
        cli.main(["withdraw", "--apply", "--url", URL, "--out", str(project / "reports" / "control-1")])
    msg = str(exc.value.code)
    assert msg.startswith("withdraw: ") and "did not load (HTTP 403)" in msg


def test_fix_url_still_says_nothing_to_do_for_a_loaded_page_with_no_fix(project, monkeypatch, capsys):
    monkeypatch.setattr(cli.crawl, "audit_url", _live(lambda u: "<p>" + "plain words " * 50 + "</p>"))
    cli.main(["fix", "--url", URL, "--out", str(project / "reports" / "control-1")])
    assert "nothing to do" in capsys.readouterr().out


def _rollback_returning(monkeypatch, status):
    monkeypatch.setattr(rollback, "rollback", lambda *a, **k: rollback.Result(status=status, url=URL, post_id=7, run="r1"))


def test_rollback_fails_when_wordpress_kept_the_post_unchanged(project, monkeypatch):
    _rollback_returning(monkeypatch, "save_had_no_effect")
    with pytest.raises(SystemExit) as exc:
        cli.main(["rollback", "--url", URL, "--apply"])
    assert exc.value.code not in (0, None)
    assert "unchanged" in str(exc.value.code) and URL in str(exc.value.code)


def test_rollback_succeeds_when_restored(project, monkeypatch, capsys):
    _rollback_returning(monkeypatch, "restored")
    cli.main(["rollback", "--url", URL, "--apply"])
    assert "restored:" in capsys.readouterr().out


def test_readme_does_not_claim_remove_box_publishes_the_requester_email():
    readme = (ROOT / "README.md").read_text()
    row = next(line for line in readme.splitlines() if line.startswith("| `remove-box`"))
    assert "<email>" not in row
    assert "removed from the dashboard by the owner" in row
    assert all(cli.requester_label(v) == "the owner" for v in ("", None, "someone@example.com"))
