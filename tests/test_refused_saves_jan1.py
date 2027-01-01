"""The expiry sweep of gearuptofit.com failed 22 times from 2026-12-23 on with nothing but "403": the login worked
(raw posts were read), the save was refused. The refusal's own code says which of the possible causes it is, so it
is recorded with the page, the alert names the remedy, and one cause is reported once."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from ace import alerts, cli, fixer, integrity, locks, products, verification, wp

HOST = "gearuptofit.com"
URLS = [f"https://{HOST}/review/a/", f"https://{HOST}/review/b/"]
GATE = {"code": "gutf_gate_blocked_source", "message": "Single Writer Gate: closed. user someone", "data": {"status": 403}}


def _resp(status, body, url=f"https://{HOST}/wp-json/wp/v2/posts/7?context=edit"):
    text = body if isinstance(body, str) else json.dumps(body)
    return SimpleNamespace(status_code=status, url=url, text=text, json=lambda: json.loads(text), headers={})


def _refused(resp) -> wp.NoAccess:
    with pytest.raises(wp.NoAccess) as exc:
        wp.WordPress(HOST, "t", session=SimpleNamespace(headers={}))._check(resp)
    return exc.value


def test_a_refusal_carries_the_sites_own_code_and_no_text():
    exc = _refused(_resp(403, GATE))
    assert exc.code == "gutf_gate_blocked_source"
    assert str(exc) == f"403 (gutf_gate_blocked_source) from https://{HOST}/wp-json/wp/v2/posts/7"
    assert "someone" not in str(exc)   # the answer's text may name accounts


@pytest.mark.parametrize("status,body,code", [
    (401, {"code": "rest_cannot_edit", "message": "x"}, "rest_cannot_edit"),
    (403, "<html>Attention Required! | Cloudflare</html>", ""),
    (403, "", ""),
    (403, {"code": "a b<script>", "message": "x"}, ""),
    (403, ["not", "an", "object"], ""),
    (403, {"code": "wp_die", "message": "Single Writer Gate: closed (7 /review/a/)"}, "gutf_gate"),
])
def test_codes_of_other_refusals(status, body, code):
    exc = _refused(_resp(status, body))
    assert exc.code == code
    assert str(exc).startswith(f"{status} ({code}) from" if code else f"{status} from")


@pytest.fixture
def sweep(tmp_path, monkeypatch):
    """`ace expire-boxes --apply` with two due boxes on a site that lets the engine read and refuses its saves."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data/products").mkdir(parents=True)
    old = (datetime.now(timezone.utc) - timedelta(hours=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    site = SimpleNamespace(domain=HOST, tags=["papalex-gutf-20"], name="GearUpToFit", user_agent="t")
    cfg = SimpleNamespace(site=lambda d: site, default_tag="", marketplace="www.amazon.com")
    monkeypatch.setattr(products, "load_registry", lambda *a: {
        u: {"site": HOST, "asins": ["B08KD2VYYX"], "sources": ["page"], "confirmed_at": old} for u in URLS})
    monkeypatch.setattr(products, "render_fallback", lambda *a, **k: "fallback")
    monkeypatch.setattr(cli, "_picker", lambda *a, **k: SimpleNamespace(known=set(URLS), fallback={}))
    monkeypatch.setattr(locks, "locker_from", lambda *a, **k: None)
    monkeypatch.setattr(verification, "live_page", lambda url, sc: (SimpleNamespace(status=0, final_url=url), ""))

    def run(statuses):
        monkeypatch.setattr(fixer, "run", lambda cfg, rows, out, **k: [
            SimpleNamespace(row=r, status=s, detail=d) for r, (s, d) in zip(rows, statuses)])
        with pytest.raises(SystemExit) as exc:
            cli.cmd_expire_boxes(cfg, SimpleNamespace(site=None, apply=True, only_with_login=True, out=tmp_path, max_minutes=65))
        return str(exc.value), json.loads((tmp_path / "data/products/deadline-health.json").read_text())["unresolved"]
    return run


WHY = f"403 (gutf_gate_blocked_source) from https://{HOST}/wp-json/wp/v2/posts/7"


def test_the_sweep_still_fails_and_says_that_the_site_refused(sweep, capsys):
    error, unresolved = sweep([("no_access", WHY), ("no_access", f"not tried: the site already refused this run ({WHY})")])
    assert error == "Deadline sweep: 2 pages still require live verification; 2 of them because the site refused the save"
    assert sorted(unresolved) == URLS and all(w.startswith(verification.REFUSED) and "gutf_gate" in w for w in unresolved.values())
    assert f"::error::{HOST} refused the saves" in capsys.readouterr().out


def test_another_kind_of_failure_is_not_called_a_refusal(sweep):
    error, unresolved = sweep([("error", "ReadTimeout"), ("left_for_next_run_time_budget", "")])
    assert error == "Deadline sweep: 2 pages still require live verification"
    assert set(unresolved.values()) == {"deadline: live confirmation required"}


def test_the_alert_names_the_cause_and_its_remedy():
    body = lambda why: alerts.deadline_alert({u: why for u in URLS}).body
    gate = body(verification.REFUSED + WHY)
    assert f"{HOST}, 2 page(s): the site's own write switch is off" in gate and "Writer Control" in gate
    assert "did not accept the login" in body(verification.REFUSED + f"401 (incorrect_password) from https://{HOST}/wp-json/wp/v2/posts")
    assert "security plugins" in body(verification.REFUSED + f"403 from https://{HOST}/wp-json/wp/v2/posts/7")
    assert "cache purge" in body("deadline: live confirmation required")
    a = alerts.deadline_alert({URLS[0]: verification.REFUSED + WHY, "https://www.b.com/x/": "deadline: live confirmation required"})
    assert a.key == "product-deadline:unverified" and a.severity == "critical" and len(a.urls) == 2
    assert f"- {HOST}, 1 page(s)" in a.body and "- b.com, 1 page(s)" in a.body
    public = alerts.safe_alert(a, {HOST, "b.com"}, env={})
    assert "gutf_gate_blocked_source" in public.body and "[redacted]" not in public.body


def test_the_journal_and_the_untried_pages_keep_the_reason(tmp_path, monkeypatch):
    """Through the real fixer: the first save is refused, the second page is not tried, both say why."""
    from ace.config import Config, Site
    from ace.page import Page
    from ace.score import Row
    monkeypatch.chdir(tmp_path)
    site = Site(domain=HOST, name="G", tags=["papalex-gutf-20"])
    cfg = Config(account_tag_prefix="papalex", marketplace="www.amazon.com", sites=[site], auto_fix=["rel"])
    raw = '<p>Text <a href="https://www.amazon.com/dp/B08KD2VYYX?tag=papalex-gutf-20">shoe</a> more text.</p>'

    class Refusing:
        saves = 0

        def __init__(self, *a):
            self.last_modified = None

        def find(self, url, title=""):
            return {"kind": "posts", "id": 7, "link": url, "modified": "2026-12-21T10:00:00", "raw": raw}

        def find_by_id(self, post_id, url, kind=None):
            return self.find(url)

        def keeps_modified(self):
            return True

        def helper(self):
            return {"version": 2, "features": frozenset({"keep_modified"})}

        def save(self, *a, **k):
            Refusing.saves += 1
            raise wp.NoAccess(WHY, "gutf_gate_blocked_source")
    rows = [Row(site=site, page=Page(url=u, status=200), gsc=None) for u in URLS]
    monkeypatch.setattr(fixer, "plan", lambda cfg, rows, *a, **k: [fixer.Action(row=r, fixes=["rel"]) for r in rows])
    actions = fixer.run(cfg, rows, tmp_path / "out", apply=True, backups=tmp_path / "backups", pause=0,
                        wp_factory=Refusing, log=lambda *a: None)
    assert [a.status for a in actions] == ["no_access", "no_access"] and Refusing.saves == 1
    assert actions[0].detail == WHY and WHY in actions[1].detail and actions[1].detail.startswith("not tried")
    journal = (tmp_path / "data" / "write-journal.jsonl").read_text()
    assert "no write access (gutf_gate_blocked_source)" in journal


LOST = f"https://{HOST}/review/lost/"


def _edit(url, **extra):
    return {"url": url, "site": HOST, "date": "2026-12-17", "change": "box_updated", "status": "regression",
            "windows": {}, **extra}


def test_a_box_another_writer_dropped_is_reported_once(tmp_path):
    (tmp_path / "products").mkdir()
    doc = integrity.summary({HOST: {LOST: {"class": integrity.LOST}, URLS[0]: {"class": integrity.OK}}}, "2026-12-30")
    (tmp_path / "products" / "conflicts.json").write_text(json.dumps(doc))
    lost = alerts.lost_boxes(tmp_path)
    assert lost == {LOST}
    gone = {"hard_rules": ["amazon_links_gone"]}
    assert alerts.regression_alerts({"edits": [_edit(LOST, **gone)]}, lost) == []
    assert alerts.regression_alerts({"edits": [_edit(URLS[0], **gone)]}, lost)           # no proof: stays the engine's
    assert alerts.regression_alerts({"edits": [_edit(LOST, hard_rules=["amazon_links_gone", "lost_index"])]}, lost)
    fell = {"28": {"status": "regression"}}
    assert alerts.regression_alerts({"edits": [_edit(LOST, **{**gone, "windows": fell})]}, lost)  # visits fell as well
    by = {"removed_by": {"editor": "not_engine", "window": ["2026-12-14", "2026-12-21"], "days": []}, "status": "no_change"}
    [a] = alerts.sibling_removed_alerts({"edits": [_edit(LOST, **by), _edit(URLS[0], **by)]}, lost)
    assert a.urls == [URLS[0]]
    [c] = [x for x in alerts.conflict_alerts(tmp_path)[0] if x.key == f"conflict-lost:{HOST}"]
    assert c.urls == [LOST]


def test_without_the_integrity_file_nothing_is_left_out(tmp_path):
    assert alerts.lost_boxes(tmp_path) == set()
    (tmp_path / "products").mkdir()
    (tmp_path / "products" / "conflicts.json").write_text("[]")
    assert alerts.lost_boxes(tmp_path) == set()


def test_the_demand_alert_counts_sites_not_the_notes_about_them():
    """8 sites were announced as 10: the line naming their shared week (and the blank one before it) counted too."""
    doc = {"sites": {d: {"state": "never_ranked"} for d in ("a.com", "b.com")}, "shared_drop_weeks": {"2026-04-27": ["a.com", "b.com"]}}
    assert [a.title for a in alerts.search_alerts(doc)] == ["2 site(s) have no Google search demand to monetize"]
