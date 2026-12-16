"""The remote control plane, engine side: the purge queue (ace/purgequeue.py) and the single-page
commands the dashboard's buttons run through .github/workflows/control.yml (`ace check-url`,
`ace fix --url`, `ace withdraw`, `ace submit --url`, `ace purge-queue`). No network: pages,
WordPress and IndexNow are stand-ins."""
from __future__ import annotations

import functools
import json
from pathlib import Path

import pytest

from ace import cli, fixer, indexnow, products, purgequeue
from ace.amazon import Item
from ace.page import Page, parse

ROOT = Path(__file__).resolve().parents[1]
URL = "https://example.com/best-trowels/"
SITES = ("account_tag_prefix: ex\ndefault_tag: ex-20\nauto_fix: [rel, box, disclosure]\nbox_min_clicks: 0\n"
         "sites:\n  - domain: example.com\n    name: Example\n    tags: [ex-20]\n    cloudflare_zone: zone-ex\n"
         "  - domain: other.org\n    name: Other\n")
LOG_HEAD = "site,url,post_id,fixes,status,changes,still_failing_on_live_page\n"


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "sites.yaml").write_text(SITES)
    from datetime import datetime, timezone
    monkeypatch.setenv("ACE_ENABLE_SINGLE_WRITES", "1")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("ACE_LOCKS_URL", (tmp_path / "locks").as_uri())
    monkeypatch.setattr(cli.guard, "load", lambda *a: {
        "generated": datetime.now(timezone.utc).isoformat(), "lift_generated": True,
        "sites": {"example.com": {"state": "closed", "evidence": {"gsc": "fresh", "ga4": "measured"}}}})
    for k in ("AMAZON_CREATORS_CREDENTIAL_ID", "AMAZON_CREATORS_CREDENTIAL_SECRET", "INDEXNOW_KEY", "ACE_REQUESTED_BY"):
        monkeypatch.delenv(k, raising=False)
    return tmp_path


def _box() -> str:
    item = Item(asin="B0TROWEL01", title="Garden Trowel", url="https://www.amazon.com/dp/B0TROWEL01?tag=ex-20",
                image="https://m.media-amazon.com/B0TROWEL01.jpg", available=True)
    return products.render([products.Product(item, "Garden Trowel", "", "search")], "trowels", "Example")


def _html(body: str) -> str:
    return f"<html><head><title>Best Trowels</title></head><body><article><h1>Best Trowels</h1>{body}</article></body></html>"


def _live(body_of):
    """crawl.audit_url stand-in: the live page parsed from what `body_of(url)` returns."""
    def fetch(url, site):
        page = parse(url, _html(body_of(url)))
        page.status = 200
        return page
    return fetch


# ---------------------------------------------------------------- ace check-url

@pytest.mark.parametrize("url,ok", [
    ("https://example.com/best-trowels/", True),
    ("https://www.example.com/a/?x=1", True),
    ("https://EXAMPLE.com/a/", True),
    ("http://example.com/a/", False),            # not https
    ("https://evil.com/example.com/", False),    # another host
    ("https://example.com.evil.com/", False),
    ("https://user@example.com/", False),        # user info
    ("https://example.com:8443/", False),        # a port
    ("https://example.com/a b", False),          # whitespace
    ("https://example.com/$(id)'", False),       # a quote
    ("https://example.com/\n", False),
    ("javascript:alert(1)", False),
    ("", False),
])
def test_check_url_accepts_only_https_pages_of_sites_in_sites_yaml(project, url, ok, capsys):
    if ok:
        cli.main(["check-url", url])
        assert capsys.readouterr().out.startswith("ok:")
    else:
        with pytest.raises(SystemExit) as exc:
            cli.main(["check-url", url])
        assert exc.value.code not in (0, None)


def test_single_page_commands_refuse_other_sites(project):
    for argv in (["fix", "--url", "https://evil.com/x/"], ["withdraw", "--url", "http://example.com/x/"],
                 ["submit", "--url", "https://evil.com/"], ["purge-queue", "--url", "https://evil.com/"]):
        with pytest.raises(SystemExit) as exc:
            cli.main(argv)
        assert "sites.yaml" in str(exc.value.code) or "https://" in str(exc.value.code), argv


# ---------------------------------------------------------------- the purge queue

def test_purge_queue_from_log_takes_every_save_with_the_right_marker(project, monkeypatch):
    monkeypatch.delenv("GITHUB_RUN_ATTEMPT", raising=False)  # a re-run of this CI job would suffix the run id
    log = project / "reports" / "2026-11-30" / "fix-log.csv"
    log.parent.mkdir(parents=True)
    log.write_text(LOG_HEAD +
                   f"example.com,{URL},1,box,live_stale_cache,box_added=1 | B0X (search),\n"
                   "example.com,https://example.com/b/,2,box,fixed,box_added=1,\n"
                   "example.com,https://example.com/c/,3,box,live_unverified,box_withdrawn_by_plan=1,\n"
                   "example.com,https://example.com/d/,4,box,live_stale_cache,box_removed_no_product=1,\n"
                   "other.org,https://other.org/e/,5,rel,live_stale_cache,rel_added=2,\n"
                   "example.com,https://example.com/f/,6,box,live_stale_cache,box_updated=1,\n")
    cli.main(["purge-queue", "--from-log", str(log)])
    entries = purgequeue.load()
    by_url = {e["url"]: e for e in entries}
    # every save, "fixed" too: one fresh fetch proves only that one edge cache server missed
    assert set(by_url) == {URL, "https://example.com/b/", "https://example.com/c/", "https://example.com/d/",
                           "https://other.org/e/", "https://example.com/f/"}
    assert by_url[URL]["expect"] == "data-ace-box" and by_url["https://example.com/f/"]["expect"] == "data-ace-box"
    assert by_url["https://example.com/c/"]["expect"] == "!data-ace-box" == by_url["https://example.com/d/"]["expect"]
    assert by_url["https://other.org/e/"]["expect"] == ""      # no box involved: purge and check it loads
    assert by_url[URL]["zone"] == "zone-ex" and "zone" not in by_url["https://other.org/e/"]
    assert all(e["run"] == "2026-11-30" and e["saved"].endswith("Z") for e in entries)
    # the same log again (a re-run step) adds nothing and keeps the first `saved`
    before = (project / "data" / "purge-queue.json").read_text()
    cli.main(["purge-queue", "--from-log", str(log)])
    assert (project / "data" / "purge-queue.json").read_text() == before
    # a missing log (nothing saved) is not an error
    cli.main(["purge-queue", "--from-log", str(project / "reports" / "nope" / "fix-log.csv")])


def test_purge_queue_keeps_one_entry_per_url_and_the_last_keep():
    old = [{"url": f"https://example.com/p{i}/", "expect": "", "saved": f"2026-11-01T00:{i // 60:02d}:{i % 60:02d}Z", "run": "a"}
           for i in range(299)]
    newer = {"url": "https://example.com/p0", "expect": "!data-ace-box", "saved": "2026-11-30T00:00:00Z", "run": "b"}
    out = purgequeue.combine(old, [newer, {"url": "https://example.com/x/", "expect": "", "saved": "2026-11-30T00:00:01Z", "run": "b"}], keep=300)
    assert len(out) == 300 and out[-2] == newer and out[-1]["url"] == "https://example.com/x/"
    assert [e["url"] for e in out].count("https://example.com/p0/") == 0  # superseded by the newer save of the same page
    out = purgequeue.combine(out, [{"url": "https://example.com/y/", "expect": "", "saved": "2026-11-30T00:00:02Z", "run": "b"}], keep=300)
    assert len(out) == 300 and out[0]["url"] == "https://example.com/p2/"  # the oldest falls off


def test_purge_queue_url_takes_its_marker_from_the_box_registry(project):
    reg = project / "data" / "products" / "boxes.json"
    reg.parent.mkdir(parents=True)
    reg.write_text(json.dumps({URL: {"asins": ["B0X"], "site": "example.com"},
                               "https://example.com/gone/": {"asins": ["B0Y"], "site": "example.com", "withdrawn_by_plan": "r"}}))
    cli.main(["purge-queue", "--url", "https://www.example.com/best-trowels", "--url", "https://example.com/gone/",
              "--url", "https://example.com/plain/", "--run", "control-1"])
    by_url = {e["url"]: e["expect"] for e in purgequeue.load()}
    # the address is spelled as the registry spells it
    assert by_url == {URL: "data-ace-box", "https://example.com/gone/": "!data-ace-box", "https://example.com/plain/": ""}


def test_purge_queue_git_merge_driver_keeps_both_sides(tmp_path):
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    purgequeue.save([{"url": "https://example.com/1/", "expect": "", "saved": "2026-11-30T01:00:00Z", "run": "x"}], a)
    purgequeue.save([{"url": "https://example.com/2/", "expect": "", "saved": "2026-11-30T02:00:00Z", "run": "y"},
                     {"url": "https://example.com/1/", "expect": "data-ace-box", "saved": "2026-11-30T03:00:00Z", "run": "y"}], b)
    assert purgequeue.main(["merge", str(tmp_path / "base"), str(a), str(b)]) == 0
    merged = purgequeue.load(a)
    assert [(e["url"], e["run"]) for e in merged] == [("https://example.com/2/", "y"), ("https://example.com/1/", "y")]
    (tmp_path / "bad.json").write_text("{not json")
    assert purgequeue.main(["merge", "x", str(tmp_path / "bad.json"), str(b)]) == 1
    attributes = (ROOT / ".gitattributes").read_text().splitlines()
    assert "data/purge-queue.json merge=ace-purge-queue" in attributes
    assert "ace.purgequeue merge" in (ROOT / "tools" / "push.sh").read_text()


# ---------------------------------------------------------------- ace fix --url

def test_fix_url_limits_the_run_to_that_page_and_rebuilds_its_registered_box(project, monkeypatch):
    reg = project / "data" / "products" / "boxes.json"
    reg.parent.mkdir(parents=True)
    reg.write_text(json.dumps({URL: {"asins": ["B0X"], "site": "example.com"}, "https://example.com/other/": {"asins": ["B0Y"], "site": "example.com"}}))
    monkeypatch.setenv("AMAZON_CREATORS_CREDENTIAL_ID", "id")
    monkeypatch.setenv("AMAZON_CREATORS_CREDENTIAL_SECRET", "secret")
    monkeypatch.setattr(cli.crawl, "audit_url", _live(lambda u: "<p>" + "w " * 40 + "</p>" + _box()))
    seen = {}

    def run(cfg, rows, out, **kw):
        seen.update(rows=[r.page.url for r in rows], known=set(kw["picker"].known), apply=kw["apply"], out=out)
        return []
    monkeypatch.setattr(cli.fixer, "run", run)
    cli.main(["fix", "--apply", "--url", "https://example.com/best-trowels", "--out", "reports/control-2026-11-30"])
    assert seen["rows"] == [URL]   # just that page, spelled as the registry spells it
    assert URL not in seen["known"] and "https://example.com/other/" in seen["known"]  # its box is rebuilt now
    assert seen["apply"] and seen["out"] == Path("reports/control-2026-11-30")


def test_fix_url_fails_loudly_when_the_page_cannot_be_saved(project, monkeypatch):
    monkeypatch.setattr(cli.crawl, "audit_url", _live(lambda u: '<p><a href="https://www.amazon.com/dp/B0X?tag=ex-20">x</a></p>'))

    class Locked:
        def __init__(self, domain, ua):
            pass

        def find(self, url, title=""):
            from ace.wp import NoAccess
            raise NoAccess("no WP_AUTH_EXAMPLE_COM")
    monkeypatch.setattr(cli.fixer, "run", functools.partial(fixer.run, wp_factory=Locked, backups=project / "bk", log=lambda *a: None))
    with pytest.raises(SystemExit) as exc:
        cli.main(["fix", "--apply", "--url", URL, "--out", str(project / "reports" / "control-x")])
    assert "no_access" in str(exc.value.code)


# ---------------------------------------------------------------- ace withdraw

class _WP:
    store: dict = {}

    def __init__(self, domain, ua):
        pass

    def find(self, url, title=""):
        raw = _WP.store.get(url)
        return None if raw is None else {"kind": "posts", "id": 11, "link": url, "modified": "", "raw": raw}

    def save(self, kind, post_id, content):
        url = next(iter(_WP.store))
        _WP.store[url] = content
        return content


def _withdraw_setup(project, monkeypatch):
    plan = project / "data" / "products" / "plan.json"
    plan.parent.mkdir(parents=True)
    plan.write_text(json.dumps({"example.com/best-trowels": {"url": URL, "box": True, "why": "reviewed", "topic": "trowels",
                                                              "picks": [{"keywords": "garden trowel"}]},
                                "example.com/keep": {"url": "https://example.com/keep/", "box": True, "why": "x", "topic": "", "picks": []}},
                               indent=1) + "\n")
    reg = project / "data" / "products" / "boxes.json"
    reg.write_text(json.dumps({URL: {"asins": ["B0TROWEL01"], "site": "example.com"}}))
    raw = "<p>" + "Trowel words. " * 60 + "</p>" + _box() + "<h2>More</h2><p>end</p>"
    _WP.store = {URL: raw}
    monkeypatch.setattr(cli.crawl, "audit_url", _live(lambda u: _WP.store[URL]))

    def verify(url, site):
        page = parse(url, _html(_WP.store[URL]))
        page.status = 200
        return page, _html(_WP.store[URL])
    monkeypatch.setattr(cli.fixer, "run", functools.partial(fixer.run, wp_factory=_WP, verify=verify, backups=project / "backups",
                                                          log=lambda *a: None, pause=0))
    monkeypatch.setattr(fixer.time, "sleep", lambda s: None)
    return plan, reg, raw


def test_withdraw_dry_run_changes_nothing(project, monkeypatch, capsys):
    plan, reg, raw = _withdraw_setup(project, monkeypatch)
    before = plan.read_text()
    cli.main(["withdraw", "--url", URL, "--out", str(project / "reports" / "control-1")])
    assert plan.read_text() == before and _WP.store[URL] == raw
    out = capsys.readouterr().out
    assert "would be set" in out and "would_change" in out and "dry run" in out


def test_withdraw_apply_marks_the_plan_and_takes_the_box_down_without_amazon(project, monkeypatch):
    plan, reg, raw = _withdraw_setup(project, monkeypatch)
    monkeypatch.setenv("ACE_REQUESTED_BY", "owner@example.com")
    cli.main(["withdraw", "--apply", "--url", "https://www.example.com/best-trowels", "--out", str(project / "reports" / "control-1")])
    entry = json.loads(plan.read_text())["example.com/best-trowels"]
    assert entry["box"] is False and entry["withdrawn"] is True and entry["why"] == "removed from the dashboard by the owner"  # never the email
    assert entry["topic"] == "trowels" and entry["picks"]   # the rest of the reviewed entry is kept
    assert json.loads(plan.read_text())["example.com/keep"]["box"] is True
    assert plan.read_text().endswith("}\n")
    assert 'data-ace-box="' not in _WP.store[URL] and "Trowel words." in _WP.store[URL]
    assert json.loads(reg.read_text())[URL]["withdrawn_by_plan"] == "control-1"
    log = (project / "reports" / "control-1" / "fix-log.csv").read_text()
    assert "box_withdrawn_by_plan=1" in log
    # a later weekly run's picker reads the withdrawal from the plan and never places the box again
    assert products.load_plan()["example.com/best-trowels"].withdrawn


def test_withdraw_reports_a_page_wordpress_does_not_know(project, monkeypatch):
    _withdraw_setup(project, monkeypatch)
    _WP.store = {"https://example.com/elsewhere/": "x"}
    monkeypatch.setattr(cli.crawl, "audit_url", _live(lambda u: "<p>" + "w " * 40 + "</p>" + _box()))
    with pytest.raises(SystemExit) as exc:
        cli.main(["withdraw", "--apply", "--url", URL, "--out", str(project / "reports" / "control-1")])
    assert "not_in_wordpress" in str(exc.value.code)


# ---------------------------------------------------------------- ace submit --url

def test_submit_url_sends_just_that_page_even_when_unchanged(project, monkeypatch, tmp_path):
    monkeypatch.setattr(cli.crawl, "audit_url", _live(lambda u: "<p>Same text as last time.</p>"))
    rows = cli._rows_for_urls(cli.config.load("sites.yaml"), [URL, "https://example.com/two/"])
    state = project / "data" / "indexnow"
    state.mkdir(parents=True)
    (state / "example.com.json").write_text(json.dumps({"submitted": {r.page.url: indexnow.fingerprint(r) for r in rows}}))
    posts = []
    monkeypatch.setenv("INDEXNOW_KEY", "k" * 32)
    monkeypatch.setattr(indexnow, "key_file_ok", lambda host, key, get=None: True)
    real_run = indexnow.run
    monkeypatch.setattr(indexnow, "run", lambda *a, **kw: real_run(*a, post=lambda url, json, **k: posts.append(json) or type("R", (), {"status_code": 200})(), **kw))
    cli.main(["submit", "--apply", "--url", URL, "--out", str(project / "reports" / "control-1")])
    assert [p["urlList"] for p in posts] == [[URL]]   # unchanged, sent anyway; the other page is not
    # the normal run still skips it: nothing changed
    batches, _ = indexnow.plan(rows, state)
    assert all(not b.urls for b in batches)


def test_submit_url_fails_for_a_page_that_is_not_submittable_or_without_a_key(project, monkeypatch):
    monkeypatch.setattr(cli.crawl, "audit_url", _live(lambda u: "<p>x</p>"))
    with pytest.raises(SystemExit) as exc:   # no INDEXNOW_KEY
        cli.main(["submit", "--apply", "--url", URL, "--out", str(project / "r")])
    assert "no_key" in str(exc.value.code)

    def gone(url, site):
        return Page(url=url, status=404)
    monkeypatch.setattr(cli.crawl, "audit_url", gone)
    monkeypatch.setenv("INDEXNOW_KEY", "k" * 32)
    with pytest.raises(SystemExit) as exc:
        cli.main(["submit", "--apply", "--url", URL, "--out", str(project / "r")])
    assert "not submittable" in str(exc.value.code)


# ---------------------------------------------------------------- the workflows

WORKFLOWS = ROOT / ".github" / "workflows"
PAGE_ACTIONS = ["rebuild-box", "remove-box", "undo-change", "purge-page", "resubmit-page"]
ACTIONS = ["run-weekly", "refresh-boxes", "plan-new"] + PAGE_ACTIONS


def _wf(name):
    import yaml
    return yaml.safe_load((WORKFLOWS / name).read_text())


def _steps(wf):
    return [s for job in wf["jobs"].values() for s in job.get("steps", [])]


def test_control_workflow_takes_the_contract_inputs_and_matches_the_gateway():
    import re
    wf = _wf("control.yml")
    inputs = wf[True]["workflow_dispatch"]["inputs"]   # YAML reads the key `on` as true
    assert set(wf[True]) == {"workflow_dispatch"}
    assert inputs["action"]["type"] == "choice" and inputs["action"]["options"] == ACTIONS
    assert inputs["url"]["default"] == "" and inputs["requested_by"]["type"] == "string"
    # The optional opaque marker preserves direct/manual dispatches and correlates gateway jobs.
    assert inputs["request_id"]["type"] == "string" and inputs["request_id"]["default"] == ""
    assert wf["run-name"] == "Control: ${{ inputs.request_id && format('[job:{0}] ', inputs.request_id) || '' }}${{ inputs.action }} ${{ inputs.url }}"
    assert wf["permissions"] == {"contents": "write", "issues": "write", "actions": "write"}
    # contract changed (P9): a group per request, not wordpress-writes, where a third run cancelled a waiting one
    assert wf["concurrency"] == {"group": "control-${{ inputs.action }}-${{ inputs.url }}", "cancel-in-progress": False}
    worker = (ROOT / "infra" / "gateway" / "worker.js").read_text()
    block = re.search(r"export const ACTIONS = \{(.*?)\};", worker, re.S).group(1)
    assert dict(re.findall(r'"([a-z-]+)": (true|false)', block)) == {a: "true" if a in PAGE_ACTIONS else "false" for a in ACTIONS}
    uses = {s["uses"] for s in _steps(wf) if "uses" in s}
    assert uses <= {s["uses"] for s in _steps(_wf("weekly-audit.yml")) if "uses" in s}  # the same pinned actions


def test_control_workflow_never_pastes_inputs_into_a_script_and_checks_the_page_first():
    steps = _steps(_wf("control.yml"))
    for s in steps:
        assert "inputs." not in s.get("run", "") and "github.event" not in s.get("run", ""), s.get("name")
    ids = [s.get("id") for s in steps]
    check = steps[ids.index("check")]
    assert ids.index("check") < ids.index("act") and 'python -m ace check-url "$URL"' in check["run"]
    for action in PAGE_ACTIONS:
        assert action in check["run"].split("check-url")[0]
    assert check["env"]["URL"] == "${{ inputs.url }}"
    writes = [i for i, s in enumerate(steps) if "--apply" in s.get("run", "") or "dispatches" in s.get("run", "")]
    assert writes and min(writes) > ids.index("check")
    act = steps[ids.index("act")]
    assert "ACE_REQUESTED_BY" not in act["env"] and act["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert "secrets.AMAZON_CREATORS_CREDENTIAL_ID" in act["env"]["AMAZON_CREATORS_CREDENTIAL_ID"]
    weekly_logins = {k for s in _steps(_wf("weekly-audit.yml")) for k in (s.get("env") or {}) if k.startswith("WP_AUTH_")}
    assert not weekly_logins and any(k.startswith("WP_AUTH_") for k in act["env"])
    assert act["env"]["ACE_ENABLE_SINGLE_WRITES"] == "${{ vars.ACE_ENABLE_SINGLE_WRITES }}"
    queue, health, push = (steps[ids.index(i)] for i in ("queue", "health", "push"))
    assert ids.index("act") < ids.index("queue") < ids.index("health") < ids.index("push")
    assert queue["if"] == health["if"] == push["if"] == "${{ always() }}" and queue["continue-on-error"] is True
    assert 'purge-queue --from-log "$RUN_REPORT/fix-log.csv"' in queue["run"]
    assert "--record data/last-control.json" in health["run"] and "--health-out data/control-health.json" in health["run"]
    assert "tools/push.sh" in push["run"] and "git push" not in push["run"]
    upload = next(s for s in steps if str(s.get("uses", "")).startswith("actions/upload-artifact@"))
    assert "failure()" in upload["if"] and "data/purge-queue.json" in upload["with"]["path"]


def _run_step(tmp_path, step_id, env, real_python=False):
    import os
    import shutil
    import subprocess
    import sys
    if not shutil.which("bash"):
        pytest.skip("bash is not installed")
    script = next(s for s in _steps(_wf("control.yml")) if s.get("id") == step_id)["run"]
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    log = tmp_path / "calls"
    log.unlink(missing_ok=True)
    if real_python:
        (bin_dir / "python").write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    else:
        (bin_dir / "python").write_text(f'#!/bin/sh\nprintf "python %s\\n" "$*" >> "{log}"\n')
    (bin_dir / "gh").write_text(f'#!/bin/sh\ncase "$*" in *--jq*) echo "${{GH_BUSY:-0}}";; *) printf "gh %s\\n" "$*" >> "{log}";; esac\n')
    for f in ("python", "gh"):
        (bin_dir / f).chmod(0o755)
    output = tmp_path / "github-output"
    output.write_text("")
    full = {"PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}", "GITHUB_OUTPUT": str(output), "GITHUB_REPOSITORY": "o/r",
            "GITHUB_REF_NAME": "main", "RUN_REPORT": "reports/control-2026-11-30-9", "AMAZON_CREATORS_CREDENTIAL_ID": "id",
            "INDEXNOW_KEY": "k", "PYTHONPATH": str(ROOT), **env}
    result = subprocess.run(["bash", "-e", "-c", script], env=full, cwd=ROOT if real_python else tmp_path,
                            capture_output=True, text=True, timeout=60)
    calls = log.read_text().splitlines() if log.exists() else []
    return result, calls, output.read_text()


@pytest.mark.parametrize("action,expected", [
    ("plan-new", ["python -m ace plan-new --verify"]),
    ("rebuild-box", ["python -m ace fix --apply --url {u} --out reports/control-2026-11-30-9"]),
    ("remove-box", ["python -m ace withdraw --url {u} --apply --out reports/control-2026-11-30-9"]),
    ("undo-change", ["python -m ace rollback --url {u} --apply",
                     "python -m ace purge-queue --url {u} --expect !data-ace-box --out reports/control-2026-11-30-9"]),
    ("purge-page", ["python -m ace purge-queue --url {u} --out reports/control-2026-11-30-9"]),
    ("resubmit-page", ["python -m ace submit --apply --url {u} --out reports/control-2026-11-30-9"]),
    ("run-weekly", ["gh api -X POST repos/o/r/actions/workflows/weekly-audit.yml/dispatches -f ref=main"]),
    ("refresh-boxes", ["gh api -X POST repos/o/r/actions/workflows/daily-boxes.yml/dispatches -f ref=main"]),
])
def test_control_actions_run_the_matching_ace_command(tmp_path, action, expected):
    url = "https://example.com/a/$(touch pwned)"   # passed as data, never run
    result, calls, _ = _run_step(tmp_path, "act", {"ACTION": action, "URL": url})
    assert result.returncode == 0, result.stderr
    assert calls == [e.format(u=url) for e in expected]
    assert not (tmp_path / "pwned").exists()


def test_control_start_leaves_a_running_weekly_alone_and_missing_secrets_fail_clearly(tmp_path):
    result, calls, output = _run_step(tmp_path, "act", {"ACTION": "run-weekly", "GH_BUSY": "1"})
    assert result.returncode == 0 and calls == [] and "skip=weekly-audit.yml was already running or queued" in output
    result, calls, _ = _run_step(tmp_path, "act", {"ACTION": "resubmit-page", "URL": URL, "INDEXNOW_KEY": ""})
    assert result.returncode != 0 and calls == [] and "No INDEXNOW_KEY secret" in result.stdout
    result, calls, _ = _run_step(tmp_path, "act", {"ACTION": "rebuild-box", "URL": URL, "AMAZON_CREATORS_CREDENTIAL_ID": ""})
    assert result.returncode != 0 and calls == [] and "No Creators API secrets" in result.stdout


def test_control_check_step_refuses_bad_pages_before_anything_runs(tmp_path):
    ok, _, _ = _run_step(tmp_path, "check", {"ACTION": "rebuild-box", "URL": "https://plantastichaven.com/x/"}, real_python=True)
    assert ok.returncode == 0, ok.stderr
    for action, url in (("rebuild-box", "https://evil.example/plantastichaven.com/"), ("remove-box", ""),
                        ("purge-page", "http://plantastichaven.com/x/"), ("format-disk", "")):
        bad, _, _ = _run_step(tmp_path, "check", {"ACTION": action, "URL": url}, real_python=True)
        assert bad.returncode != 0, (action, url)
    fine, _, _ = _run_step(tmp_path, "check", {"ACTION": "run-weekly", "URL": ""}, real_python=True)
    assert fine.returncode == 0


def test_scheduled_jobs_cannot_queue_or_perform_purges():
    for name in ("weekly-audit.yml", "daily-boxes.yml", "expiry-guard.yml"):
        steps = _steps(_wf(name))
        assert not any(s.get("id") == "queue" or "ace purge" in s.get("run", "") for s in steps)
        text = (WORKFLOWS / name).read_text()
        assert "CF_PURGE_TOKEN" not in text and "ace purge --apply" not in text, name
    assert "data/purge-queue.json" in next(s for s in _steps(_wf("daily-boxes.yml")) if s.get("id") == "push")["run"]
    assert " data " in next(s for s in _steps(_wf("weekly-audit.yml")) if s.get("id") == "push")["run"] + " "


# ---------------------------------------------------------------- infra/deploy_gateway.py (no network)

def _deploy_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("deploy_gateway", ROOT / "infra" / "deploy_gateway.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeCF:
    def __init__(self, namespaces=()):
        self.calls, self.namespaces = [], list(namespaces)

    def call(self, method, path, **kw):
        self.calls.append((method, path, kw.get("json"), kw.get("params")))
        if path == "/storage/kv/namespaces" and method == "GET":
            return self.namespaces
        if path == "/storage/kv/namespaces" and method == "POST":
            self.namespaces.append({"id": "kv-new", "title": kw["json"]["title"]})
            return self.namespaces[-1]
        if path == "/workers/subdomain":
            return {"subdomain": "papalexios"}
        return {}


def test_deploy_bindings_carry_the_remote_control_settings_and_skip_empty_secrets():
    dg = _deploy_module()
    env = {"GATEWAY_GITHUB_TOKEN": "ghs_x", "GATEWAY_CF_PURGE_TOKEN": "cf_y"}
    b = {x["name"]: x for x in dg.build_bindings(env, "team.cloudflareaccess.com", "AUD", "https://o", "pw", "kv1", ["a.com", "b.org"])}
    assert b["GITHUB_REPO"] == {"type": "plain_text", "name": "GITHUB_REPO", "text": "douphealth/amazon-optimization"}
    assert b["SITE_DOMAINS"]["text"] == "a.com,b.org" and b["SITE_DOMAINS"]["type"] == "plain_text"
    assert b["ACE_KV"] == {"type": "kv_namespace", "name": "ACE_KV", "namespace_id": "kv1"}
    assert b["GITHUB_TOKEN"] == {"type": "secret_text", "name": "GITHUB_TOKEN", "text": "ghs_x"}
    assert b["CF_PURGE_TOKEN"]["type"] == "secret_text" and b["CF_PURGE_TOKEN"]["text"] == "cf_y"
    assert b["DASHBOARD_PASSWORD"]["type"] == "secret_text" and b["ACCESS_AUD"]["text"] == "AUD"
    bare = {x["name"] for x in dg.build_bindings({"GATEWAY_GITHUB_TOKEN": ""}, "t", "a", "o", "pw", "kv1", [])}
    assert "GITHUB_TOKEN" not in bare and "CF_PURGE_TOKEN" not in bare and "DASHBOARD_PASSWORD" in bare
    domains = dg.site_domains()
    assert "plantastichaven.com" in domains and "gearuptofit.com" in domains and all("/" not in d for d in domains)


def test_deploy_reuses_or_creates_the_kv_namespace_and_sets_the_cron():
    dg = _deploy_module()
    cf = _FakeCF([{"id": "kv-old", "title": "other"}, {"id": "kv-ace", "title": "ace-gateway"}])
    assert dg.ensure_kv(cf) == "kv-ace" and not [c for c in cf.calls if c[0] == "POST"]
    cf = _FakeCF([{"id": "kv-old", "title": "other"}])
    assert dg.ensure_kv(cf) == "kv-new" and ("POST", "/storage/kv/namespaces", {"title": "ace-gateway"}, None) in cf.calls
    dg.set_schedule(cf, "commission-engine")
    assert cf.calls[-1] == ("PUT", "/workers/scripts/commission-engine/schedules", [{"cron": "*/10 * * * *"}], None)


def test_deploy_main_uploads_with_kv_vars_secrets_and_schedules_the_purge(monkeypatch, capsys):
    dg = _deploy_module()
    cf = _FakeCF([{"id": "kv-ace", "title": "ace-gateway"}])
    monkeypatch.setattr(dg.sa, "Client", lambda token, account: cf)
    monkeypatch.setattr(dg.sa, "ensure_organization", lambda cf, team: "team.cloudflareaccess.com")
    monkeypatch.setattr(dg.sa, "ensure_otp", lambda cf: {"id": "otp"})
    monkeypatch.setattr(dg.sa, "ensure_app", lambda cf, host, otp: {"id": "app1", "aud": "AUD1"})
    monkeypatch.setattr(dg.sa, "ensure_policy", lambda cf, app, emails: None)
    monkeypatch.setattr(dg.sa, "access_enforced", lambda host, team: True)
    monkeypatch.setattr(dg, "password_accepted", lambda origin, password: True)  # no network in tests
    uploads = []

    class Resp:
        def json(self):
            return {"success": True}

    def put(url, headers=None, files=None, timeout=None):
        uploads.append((url, json.loads(files["metadata"][1]), sorted(files)))
        cf.calls.append(("UPLOAD", url, None, None))
        return Resp()
    monkeypatch.setattr(dg.requests, "put", put)
    for k, v in {"CF_API_TOKEN": "cf-api", "DASHBOARD_PASSWORD": "pw-secret", "GATEWAY_GITHUB_TOKEN": "ghs_secret_value",
                 "GATEWAY_CF_PURGE_TOKEN": "", "CF_ACCOUNT_ID": "acc"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("GITHUB_REPO", raising=False)
    assert dg.main(["owner@example.com"]) == 0
    [(url, meta, names)] = uploads
    assert url.endswith("/accounts/acc/workers/scripts/commission-engine") and names == ["_middleware.mjs", "metadata", "worker.mjs"]
    assert meta["keep_bindings"] == ["secret_text"] and meta["main_module"] == "worker.mjs"
    by_name = {b["name"]: b for b in meta["bindings"]}
    assert by_name["ACE_KV"]["namespace_id"] == "kv-ace" and by_name["GITHUB_TOKEN"]["text"] == "ghs_secret_value"
    assert "CF_PURGE_TOKEN" not in by_name   # empty variable: the secret already on the Worker is kept
    assert "plantastichaven.com" in by_name["SITE_DOMAINS"]["text"]
    order = [c[1] for c in cf.calls]
    assert order.index(url) < order.index("/workers/scripts/commission-engine/subdomain") < order.index("/workers/scripts/commission-engine/schedules")
    out = capsys.readouterr().out
    assert "ghs_secret_value" not in out and "pw-secret" not in out
    assert "kept as they were: CF_PURGE_TOKEN" in out and "*/10 * * * *" in out
