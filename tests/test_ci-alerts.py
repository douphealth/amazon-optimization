"""Truthful run records, alerts, the registry merge and the push helper: offline, no real HTTP."""
import csv
import json
import os
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from ace import alerts, health, products, registry_merge
from ace.config import Config, Site

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 11, 30, 6, 0, tzinfo=timezone.utc)


# ---------- registry merge ----------

def rec(run, asins=("B000000001",), **extra):
    return {"site": "example.com", "post_id": 1, "run": run, "title": "T", "asins": list(asins), "sources": ["search"],
            "name_fp": ["a"], "image_fp": ["b"], **extra}


def test_registry_merge_unions_additions_from_both_sides():
    base = {"https://example.com/a/": rec("2026-11-26")}
    ours = {**base, "https://example.com/b/": rec("2026-11-28")}
    theirs = {**base, "https://example.com/c/": rec("refresh-2026-11-29")}
    merged = registry_merge.merge(base, ours, theirs)
    assert list(merged) == ["https://example.com/a/", "https://example.com/b/", "https://example.com/c/"]


def test_registry_merge_prefers_the_newer_record_for_the_same_url():
    base = {"u": rec("2026-11-26")}
    ours = {"u": rec("refresh-2026-11-29", asins=["B000000002"])}
    theirs = {"u": rec("2026-11-28", asins=["B000000003"])}
    assert registry_merge.merge(base, ours, theirs)["u"]["asins"] == ["B000000002"]
    assert registry_merge.merge(base, theirs, ours)["u"]["asins"] == ["B000000002"]  # order does not matter
    # a `checked` date counts as well as the run
    newer_check = {"u": rec("2026-11-26", asins=["B000000004"], checked="2026-11-30")}
    assert registry_merge.merge(base, newer_check, theirs)["u"]["asins"] == ["B000000004"]
    # only one side changed it: that change wins whatever the dates say
    assert registry_merge.merge(base, base, {"u": rec("2026-11-20", asins=["B000000005"])})["u"]["asins"] == ["B000000005"]


def test_registry_merge_never_drops_removed_by_editor():
    base = {"u": rec("2026-11-26")}
    flagged = {"u": rec("2026-11-26", removed_by_editor="2026-11-27")}
    rebuilt = {"u": rec("refresh-2026-11-29", asins=["B000000009"])}  # newer, but lacks the flag
    merged = registry_merge.merge(base, flagged, rebuilt)
    assert merged["u"]["removed_by_editor"] == "2026-11-27"
    # a side deleting a flagged record does not delete it
    assert "u" in registry_merge.merge(flagged, {}, flagged)
    assert registry_merge.merge(base, {}, flagged)["u"]["removed_by_editor"] == "2026-11-27"


def test_registry_merge_respects_a_real_removal():
    base = {"u": rec("2026-11-26"), "v": rec("2026-11-26")}
    removed = {"v": rec("2026-11-26")}            # the box went: no product qualified
    untouched = dict(base)
    assert list(registry_merge.merge(base, removed, untouched)) == ["v"]
    changed = {"u": rec("refresh-2026-11-29"), "v": rec("2026-11-26")}  # the other side rebuilt it
    assert "u" in registry_merge.merge(base, removed, changed)


def test_registry_merge_writes_the_same_layout_as_save_registry(tmp_path):
    reg = {"https://example.com/b/": rec("2026-11-28"), "https://example.com/a/": rec("2026-11-26", title="Café")}
    products.save_registry(reg, tmp_path / "saved.json")
    assert registry_merge.dumps(reg) == (tmp_path / "saved.json").read_text()


def test_registry_merge_cli_writes_over_the_current_version_and_rejects_bad_json(tmp_path):
    base, ours, theirs = tmp_path / "o", tmp_path / "a", tmp_path / "b"
    base.write_text("{}")
    ours.write_text(json.dumps({"x": rec("2026-11-28")}))
    theirs.write_text(json.dumps({"y": rec("2026-11-29")}))
    assert registry_merge.main([str(base), str(ours), str(theirs)]) == 0
    assert set(json.loads(ours.read_text())) == {"x", "y"}
    theirs.write_text("<<<<<<< HEAD\n")
    assert registry_merge.main([str(base), str(ours), str(theirs)]) == 1


# ---------- tools/push.sh ----------

def _git(cwd, *args, check=True):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["git", "-c", "user.name=ace-test", "-c", "user.email=ace-test@example.invalid", *args], cwd=cwd, capture_output=True, text=True, check=check, env=env)


def _push(cwd, *paths, attempts=2):
    env = {**os.environ, "PUSH_ATTEMPTS": str(attempts), "PUSH_WAIT": "0", "PYTHON": shutil.which("python") or "python",
           "PYTHONPATH": str(ROOT), "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["bash", str(ROOT / "tools" / "push.sh"), "test run", *paths], cwd=cwd, capture_output=True,
                          text=True, env=env, timeout=120)


@pytest.fixture
def remote_and_clones(tmp_path):
    if not shutil.which("git"):
        pytest.skip("git is not installed")
    remote = tmp_path / "remote.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    seed = tmp_path / "seed"
    _git(tmp_path, "clone", "-q", str(remote), str(seed))
    _git(seed, "checkout", "-q", "-b", "main")
    (seed / "data" / "products").mkdir(parents=True)
    shutil.copy(ROOT / ".gitattributes", seed / ".gitattributes")
    (seed / "data" / "products" / "boxes.json").write_text(registry_merge.dumps({"https://example.com/a/": rec("2026-11-26")}))
    (seed / "data" / "health.json").write_text("{}\n")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-q", "-m", "seed")
    _git(seed, "push", "-q", "origin", "main")
    clones = []
    for name in ("one", "two"):
        clone = tmp_path / name
        _git(tmp_path, "clone", "-q", str(remote), str(clone))
        clones.append(clone)
    return remote, clones


def test_push_helper_merges_concurrent_registry_additions(remote_and_clones):
    remote, (one, two) = remote_and_clones
    for clone, url, run in ((one, "https://example.com/b/", "2026-11-28"), (two, "https://example.com/c/", "refresh-2026-11-29")):
        path = clone / "data" / "products" / "boxes.json"
        reg = json.loads(path.read_text())
        reg[url] = rec(run)
        path.write_text(registry_merge.dumps(reg))
        (clone / "data" / "health.json").write_text(json.dumps({"from": clone.name}) + "\n")
    first = _push(one, "data")
    assert first.returncode == 0, first.stderr
    second = _push(two, "data")  # behind the remote, and both edited the registry next to each other
    assert second.returncode == 0, second.stderr
    check = remote.parent / "check"
    _git(remote.parent, "clone", "-q", str(remote), str(check))
    merged = json.loads((check / "data" / "products" / "boxes.json").read_text())
    assert set(merged) == {"https://example.com/a/", "https://example.com/b/", "https://example.com/c/"}
    assert json.loads((check / "data" / "health.json").read_text()) == {"from": "two"}  # this run's copy wins
    assert _git(check, "log", "--format=%s").stdout.split("\n")[:2] == ["test run", "test run"]


def test_push_helper_fails_when_it_cannot_push(remote_and_clones, tmp_path):
    remote, (one, _) = remote_and_clones
    (one / "data" / "new.txt").write_text("x")
    _git(one, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    result = _push(one, "data")
    assert result.returncode != 0
    assert "could not push after 2 attempts" in result.stderr


def test_push_helper_fails_on_a_conflict_it_cannot_merge(remote_and_clones):
    remote, (one, two) = remote_and_clones
    for clone in (one, two):
        (clone / "data" / "notes.txt").write_text(f"written by {clone.name}\n")
    assert _push(one, "data").returncode == 0
    result = _push(two, "data")
    assert result.returncode != 0 and "cannot merge data/notes.txt" in result.stderr
    assert not (two / ".git" / "rebase-merge").exists()  # the rebase was cleaned up


# ---------- health ----------

def test_health_step_states_are_truthful():
    assert health.step_state("success") == "ran"
    assert health.step_state("success:no Creators API secrets") == "skipped: no Creators API secrets"
    assert health.step_state("skipped:").startswith("skipped: condition not met")
    assert health.step_state("failure") == "failed: the step failed"
    assert health.step_state("cancelled") == "failed: cancelled"
    assert health.step_state(":") == health.NOT_REACHED and health.step_state("") == health.NOT_REACHED


def test_health_pull_that_skipped_every_source_is_not_success(tmp_path):
    pulled = {"pulled": "2026-11-30", "sources": {k: "skipped: no credentials" for k in ("gsc", "bing", "ga4", "inspect")}}
    h = health.build({"audit": "success", "pull": "success", "rank": "success", "fix": "success:no WordPress logins",
                      "submit": "success:no INDEXNOW_KEY secret"}, "Weekly commission audit", "schedule",
                     pull_status=pulled, now=NOW, data_root=tmp_path)
    assert h["run"]["steps"]["pull"] == "skipped: no credentials for every source"
    assert h["run"]["steps"]["audit"] == "ran"
    assert h["did_work"] is False  # every data and fix step skipped, although every step was green
    assert h["stale_sources"] == ["bing", "ga4", "gsc", "inspect"]
    assert set(h) == {"generated", "run", "did_work", "breaker_tripped", "stale_sources", "creators_calls"}
    assert set(h["run"]) == {"workflow", "event", "steps"}
    record = health.run_record(h, {"last_scheduled": "2026-11-23T05:30:00+00:00"}, run_number=7,
                               url="https://github.com/o/r/actions/runs/1")
    assert record["pull"] == "skipped: no credentials for every source" and record["audit"] == "success"
    assert record["fix"] != "success" and record["did_work"] is False
    assert record["last_scheduled"] == h["generated"]  # this run was the scheduled one


def test_health_partial_pull_counts_as_work_and_names_the_stale_source(tmp_path):
    pulled = {"pulled": "2026-11-30", "sources": {"gsc": "ok", "bing": "skipped: no credentials"}}
    h = health.build({"pull": "success"}, "Weekly", "workflow_dispatch", pull_status=pulled, now=NOW, data_root=tmp_path)
    assert h["run"]["steps"]["pull"] == "ran" and h["did_work"] is True and h["stale_sources"] == ["bing"]
    rec = health.run_record(h, {"last_scheduled": "2026-11-23T05:30:00+00:00"})
    assert rec["last_scheduled"] == "2026-11-23T05:30:00+00:00"  # a manual run keeps the last scheduled one
    failed = health.build({"pull": "failure", "fix": ":"}, "Weekly", "schedule", now=NOW, data_root=tmp_path)
    assert failed["run"]["steps"]["fix"] == health.NOT_REACHED and failed["did_work"] is False
    assert health.run_record(failed, None)["pull"] == "failure"  # the dashboard's run card still sees the failure


def test_health_flags_data_older_than_ten_days(tmp_path):
    for source, pulled in (("gsc", "2026-11-28"), ("bing", "2026-11-12")):
        (tmp_path / source / "example.com").mkdir(parents=True)
        (tmp_path / source / "example.com" / "meta.json").write_text(json.dumps({"pulled": pulled}))
    details = health.stale_details({"sources": {"gsc": "ok", "bing": "ok"}}, tmp_path, NOW.date())
    assert list(details) == ["bing"] and "2026-11-12" in details["bing"]


def test_health_reads_the_breaker_of_this_run_only(tmp_path, monkeypatch):
    class Client:
        calls, failures, broken = 14, 3, True
    path = tmp_path / "amazon-breaker.json"
    monkeypatch.setenv("GITHUB_RUN_ID", "111")
    health.record_creators(Client(), "refresh-boxes", Path("reports/refresh-2026-11-30"), path, now=NOW)
    breaker = json.loads(path.read_text())
    assert breaker["run"] == "refresh-2026-11-30" and breaker["creators_calls"] == 14 and breaker["run_id"] == "111"
    h = health.build({"refresh": "success"}, "Daily product box refresh", "schedule", breaker=breaker, run_id="111",
                     now=NOW, data_root=tmp_path)
    assert h["breaker_tripped"] is True and h["creators_calls"] == 14 and h["did_work"] is True
    old = health.build({"refresh": "success"}, "Daily", "schedule", breaker=breaker, run_id="222", now=NOW, data_root=tmp_path)
    assert old["breaker_tripped"] is False and old["creators_calls"] == 0  # another run's breaker is not this run's
    health.record_creators(None, "fix", Path("reports/x"), path, now=NOW)
    assert json.loads(path.read_text())["credentials"] is False


# ---------- alerts: conditions ----------

def _cfg(**site):
    return Config(account_tag_prefix="papalex", marketplace="www.amazon.com",
                  sites=[Site(domain="example.com", name="Example", **site)])


def _report(root, name, rows):
    folder = root / name
    folder.mkdir(parents=True)
    with (folder / "pages.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["site", "url", "status", "amazon_links", "ga_amazon_clicks", "issues"])
        w.writeheader()
        for r in rows:
            w.writerow({"site": "example.com", "status": "200", "ga_amazon_clicks": "", "issues": "", **r})


def test_alerts_link_loss_on_common_urls_only(tmp_path):
    u = lambda n: f"https://example.com/p{n}/"
    _report(tmp_path, "2026-11-23", [{"url": u(i), "amazon_links": "5"} for i in range(10)] + [{"url": u(99), "amazon_links": "40"}])
    _report(tmp_path, "2026-11-30", [{"url": u(0), "amazon_links": "0"}, {"url": u(1), "amazon_links": "1"}]
            + [{"url": u(i), "amazon_links": "5"} for i in range(2, 9)] + [{"url": u(9), "amazon_links": "0", "status": "503"}])
    (tmp_path / "refresh-2026-11-30").mkdir()  # the daily run's folder is not a report
    found, checked = alerts.compute(_cfg(), reports_root=tmp_path, data_root=tmp_path / "data", now=NOW, workflows=tmp_path)
    loss = [a for a in found if a.key == "link-loss:example.com"]
    # p99 is gone from the crawl and p9 failed to load: neither counts. 45 -> 36 on the 9 common pages = 20%
    assert len(loss) == 1 and loss[0].severity == "warning" and "had 45 Amazon links" in loss[0].body
    assert loss[0].urls == [u(0), u(1)]
    assert "link-loss" in checked and "noindex" in checked


def test_alerts_link_loss_ignores_small_changes(tmp_path):
    _report(tmp_path, "2026-11-23", [{"url": "https://example.com/a/", "amazon_links": "20"}])
    _report(tmp_path, "2026-11-30", [{"url": "https://example.com/a/", "amazon_links": "18"}])  # exactly 10%
    found, _ = alerts.compute(_cfg(), reports_root=tmp_path, data_root=tmp_path / "data", now=NOW, workflows=tmp_path)
    assert not [a for a in found if a.key.startswith("link-loss")]


def test_alerts_noindex_on_earning_pages_with_allowlist(tmp_path):
    _report(tmp_path, "2026-11-23", [{"url": "https://example.com/review/a/", "amazon_links": "3"},
                                     {"url": "https://example.com/tag/x/", "amazon_links": "2"},
                                     {"url": "https://example.com/about/", "amazon_links": "0"},
                                     {"url": "https://example.com/old/", "amazon_links": "2", "issues": "noindex"}])
    _report(tmp_path, "2026-11-30", [{"url": "https://example.com/review/a/", "amazon_links": "3", "issues": "noindex"},
                                     {"url": "https://example.com/tag/x/", "amazon_links": "2", "issues": "noindex"},
                                     {"url": "https://example.com/about/", "amazon_links": "0", "issues": "noindex"},
                                     {"url": "https://example.com/old/", "amazon_links": "2", "issues": "noindex"}])
    found, _ = alerts.compute(_cfg(noindex_ok="^/tag/"), reports_root=tmp_path, data_root=tmp_path / "data", now=NOW, workflows=tmp_path)
    noindex = [a for a in found if a.key.startswith("noindex:")]
    assert len(noindex) == 1 and noindex[0].severity == "critical" and noindex[0].urls == ["https://example.com/review/a/"]


def test_alerts_ga4_zero_against_search_clicks(tmp_path):
    root = tmp_path / "data"
    (root / "ga4" / "example.com").mkdir(parents=True)
    (root / "gsc" / "example.com").mkdir(parents=True)
    (root / "ga4" / "example.com" / "meta.json").write_text(json.dumps({"organic_sessions": 0, "property": "1"}))
    (root / "gsc" / "example.com" / "pages.csv").write_text("page,clicks,impressions,position\nhttps://example.com/a/,25,100,3\n")
    assert alerts.ga4_alerts(["example.com"], root) == []  # 25 clicks: not enough to say
    (root / "bing" / "example.com").mkdir(parents=True)
    (root / "bing" / "example.com" / "meta.json").write_text(json.dumps({"site_clicks_in_window": 6}))
    found = alerts.ga4_alerts(["example.com"], root)
    assert [a.key for a in found] == ["ga4-organic:example.com"] and "31 search clicks" in found[0].title
    (root / "ga4" / "example.com" / "meta.json").write_text(json.dumps({"organic_sessions": 40}))
    assert alerts.ga4_alerts(["example.com"], root) == []


def test_alerts_from_health_idle_failed_and_breaker():
    h = {"run": {"workflow": "Weekly commission audit", "event": "schedule",
                 "steps": {"audit": "ran", "pull": "skipped: no credentials for every source",
                           "fix": "skipped: no WordPress logins", "rank": "failed: the step failed"}},
         "did_work": False, "breaker_tripped": True, "creators_calls": 3}
    found, checked = alerts.run_alerts(h)
    assert [a.key for a in found] == ["run-idle:weekly-commission-audit", "run-failed:weekly-commission-audit",
                                      "breaker:weekly-commission-audit"]
    assert "GSC_SERVICE_ACCOUNT_JSON" in found[0].body and "`rank`" in found[1].body
    assert checked == [a.key for a in found]
    quiet = {**h, "did_work": True, "breaker_tripped": False, "run": {**h["run"], "steps": {}}}
    assert alerts.run_alerts(quiet)[0] == []


def test_alerts_schedule_missed_and_late():
    last_run = {"finished": "2026-11-27T18:44:26Z", "event": "workflow_dispatch"}  # manual runs only
    found, checked = alerts.schedule_alerts(last_run, None, NOW, weekly_cron="17 5 * * 1")
    assert [a.key for a in found] == ["schedule:weekly"] and "no scheduled run" in found[0].body
    assert checked == ["schedule:weekly"]
    assert alerts.schedule_alerts({"last_scheduled": "2026-11-30T05:40:00Z"}, None, NOW)[0] == []
    assert alerts.schedule_alerts({"last_scheduled": "2026-11-16T05:40:00Z"}, None, NOW)[0][0].severity == "warning"
    runs = {"workflow_runs": [{"event": "workflow_dispatch", "created_at": "2026-11-29T10:00:00Z"},
                              {"event": "schedule", "created_at": "2026-11-30T09:30:00Z"}]}  # Monday 05:17 slot, 4 h late
    late, _ = alerts.schedule_alerts(None, None, datetime(2026, 11, 30, 12, tzinfo=timezone.utc), runs=runs, weekly_cron="17 5 * * 1")
    assert late[0].severity == "info" and "late" in late[0].title
    stale_daily, checked = alerts.schedule_alerts(None, {"finished": "2026-11-27T03:50:00Z"}, NOW)
    assert [a.key for a in stale_daily] == ["schedule:daily"] and checked == ["schedule:daily"]
    assert alerts.schedule_alerts(None, None, NOW) == ([], [])  # nothing to judge by: not checked


def test_alerts_keep_their_since_date(tmp_path):
    previous = {"alerts": [{"key": "stale-data", "since": "2026-11-20"}]}
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "pull-status.json").write_text(
        json.dumps({"pulled": "2026-11-27", "sources": {"gsc": "skipped: no credentials"}}))
    found, _ = alerts.compute(_cfg(), reports_root=tmp_path, data_root=tmp_path / "data", previous=previous, now=NOW, workflows=tmp_path)
    assert [(a.key, a.since) for a in found if a.key != "revenue-data"] == [("stale-data", "2026-11-20")]  # nothing imported: revenue-data stands too


def test_alerts_public_safe_body_has_no_secrets_or_amazon_content():
    env = {"WP_AUTH_EXAMPLE_COM": "editor:abcd efgh ijkl mnop", "GITHUB_TOKEN": "ghs_" + "x" * 36, "HOME": "/home/runner"}
    text = ("see https://example.com/a/ and https://www.amazon.com/dp/B000000001?tag=papalex-20 and https://amzn.to/3abc "
            "login editor:abcd efgh ijkl mnop token ghs_" + "x" * 36 + " key amzn1.application-oa2-client.0123456789abcdef "
            "and AbCdEf0123456789AbCdEf0123456789AbCdEf01 at https://example.com/review/best-shoes-for-heavy-runners-with-flat-feet/")
    safe = alerts.public_safe(text, {"example.com", "github.com"}, env)
    for leaked in ("amazon.com", "amzn.to", "abcd efgh", "ghs_", "amzn1.", "AbCdEf0123"):
        assert leaked not in safe
    assert "https://example.com/a/" in safe and "https://example.com/review/best-shoes-for-heavy-runners-with-flat-feet/" in safe
    alert = alerts.safe_alert(alerts.Alert("k", "loud", "t https://amazon.com/x", "b",
                                           urls=["https://amazon.com/dp/X", "https://example.com/b/"]), {"example.com"}, env)
    assert alert.severity == "warning" and alert.urls == ["https://example.com/b/"] and "amazon" not in alert.title


# ---------- alerts: GitHub Issues ----------

class Resp:
    def __init__(self, status, body):
        self.status_code, self._body = status, body
        self.text = json.dumps(body)

    def json(self):
        return self._body


class FakeGitHub:
    """Enough of the issues REST API: list (paginated), create, update, comment."""

    def __init__(self, issues=()):
        self.issues = {i["number"]: {"state": "open", "labels": [{"name": "ace-alert"}], **i} for i in issues}
        self.calls, self.comments = [], []

    def request(self, method, url, headers=None, timeout=None, params=None, json=None):
        assert headers["Authorization"] == "Bearer t0k3n" and url.startswith("https://api.github.com/repos/o/r/")
        path = url.split("/repos/o/r")[1]
        self.calls.append((method, path))
        if method == "GET" and path == "/issues":
            assert params["labels"] == "ace-alert" and params["state"] == "open"
            items = sorted((i for i in self.issues.values() if i["state"] == "open"), key=lambda i: i["number"])
            start = (params["page"] - 1) * params["per_page"]
            return Resp(200, items[start:start + params["per_page"]])
        if method == "POST" and path == "/issues":
            n = max(self.issues, default=0) + 1
            self.issues[n] = {"number": n, "state": "open", "title": json["title"], "body": json["body"], "labels": json["labels"]}
            return Resp(201, self.issues[n])
        if method == "PATCH":
            n = int(path.split("/")[2])
            self.issues[n].update(json)
            return Resp(200, self.issues[n])
        if method == "POST" and path.endswith("/comments"):
            self.comments.append((int(path.split("/")[2]), json["body"]))
            return Resp(201, {})
        return Resp(404, {})


def _gh(fake):
    return alerts.GitHub("o/r", "t0k3n", session=fake)


def test_alerts_publish_dedups_updates_and_auto_closes():
    fake = FakeGitHub()
    a1 = alerts.Alert("stale-data", "warning", "Stale data: gsc", "gsc skipped", since="2026-11-30")
    a2 = alerts.Alert("link-loss:example.com", "critical", "example.com lost 20%", "body",
                      urls=["https://example.com/a/"], since="2026-11-30")
    hosts = {"example.com"}
    first = alerts.publish([a1, a2], ["stale-data", "link-loss"], _gh(fake), hosts, today="2026-11-30", log=lambda m: None)
    assert first["opened"] == ["stale-data", "link-loss:example.com"] and len(fake.issues) == 2
    assert all(i["labels"] == ["ace-alert"] for i in fake.issues.values())
    assert "<!-- ace-alert-key: stale-data -->" in fake.issues[1]["body"]
    # the same alerts again: nothing opened, nothing rewritten
    again = alerts.publish([a1, a2], ["stale-data", "link-loss"], _gh(fake), hosts, today="2026-11-30", log=lambda m: None)
    assert again["unchanged"] == ["stale-data", "link-loss:example.com"] and len(fake.issues) == 2
    assert not [c for c in fake.calls if c[0] == "PATCH"]
    # the body changed: the same issue is updated, not a second one opened
    a1b = alerts.Alert("stale-data", "warning", "Stale data: gsc, bing", "gsc and bing skipped", since="2026-11-30")
    third = alerts.publish([a1b, a2], ["stale-data", "link-loss"], _gh(fake), hosts, today="2026-12-01", log=lambda m: None)
    assert third["updated"] == ["stale-data"] and len(fake.issues) == 2 and fake.issues[1]["title"] == "Stale data: gsc, bing"
    # cleared: stale data closes; link loss was not checked this time (one report only), so it stays open
    fourth = alerts.publish([], ["stale-data"], _gh(fake), hosts, today="2026-12-02", log=lambda m: None)
    assert fourth["closed"] == ["stale-data"] and fake.issues[1]["state"] == "closed" and fake.issues[2]["state"] == "open"
    assert fake.issues[1]["state_reason"] == "completed" and "cleared on 2026-12-02" in fake.comments[-1][1]
    # a duplicate issue for the same key is closed in favour of the older one
    fake.issues[7] = {"number": 7, "state": "open", "title": "dup", "body": fake.issues[2]["body"], "labels": [{"name": "ace-alert"}]}
    alerts.publish([a2], ["link-loss"], _gh(fake), hosts, today="2026-12-02", log=lambda m: None)
    assert fake.issues[7]["state"] == "closed" and fake.issues[2]["state"] == "open"
    # it opens a fresh issue if the condition comes back after its issue was closed
    alerts.publish([a1], ["stale-data"], _gh(fake), hosts, today="2026-12-03", log=lambda m: None)
    assert fake.issues[8]["state"] == "open" and "stale-data" in fake.issues[8]["body"]


def test_alerts_publish_ignores_issues_without_a_key_and_pull_requests():
    fake = FakeGitHub([{"number": 1, "title": "hand-written", "body": "no marker"},
                       {"number": 2, "title": "pr", "body": "<!-- ace-alert-key: stale-data -->", "pull_request": {}}])
    result = alerts.publish([], ["stale-data"], _gh(fake), {"example.com"}, today="2026-11-30", log=lambda m: None)
    assert result["closed"] == [] and fake.issues[1]["state"] == "open" and fake.issues[2]["state"] == "open"


def test_alerts_publish_bodies_are_public_safe_and_webhook_gets_changes():
    fake = FakeGitHub()
    posted = []

    class Hook:
        def post(self, url, json=None, timeout=None):
            posted.append((url, json))
            return Resp(200, {})
    env = {"WP_AUTH_EXAMPLE_COM": "editor:abcd efgh ijkl mnop"}
    leaky = alerts.Alert("run-failed:weekly", "critical", "fix failed",
                         "error editor:abcd efgh ijkl mnop at https://www.amazon.com/dp/B000000001 on https://example.com/a/",
                         since="2026-11-30")
    kw = dict(today="2026-11-30", webhook="https://hooks.example.net/secret-path", session=Hook(), env=env, log=lambda m: None)
    alerts.publish([leaky], ["run-failed:weekly"], _gh(fake), {"example.com"}, **kw)
    body = fake.issues[1]["body"]
    assert "abcd efgh" not in body and "amazon.com" not in body and "https://example.com/a/" in body
    assert posted and posted[0][1]["changes"][0]["action"] == "opened" and "fix failed" in posted[0][1]["text"]
    posted.clear()
    alerts.publish([leaky], ["run-failed:weekly"], _gh(fake), {"example.com"}, **kw)
    assert posted == []  # nothing changed: no webhook call


def test_alerts_publish_error_does_not_reveal_the_token():
    class Down:
        def request(self, *a, **kw):
            return Resp(403, {"message": "Resource not accessible by integration"})
    with pytest.raises(alerts.GitHubError) as err:
        alerts.publish([], [], alerts.GitHub("o/r", "t0k3n", session=Down()), {"example.com"})
    assert "t0k3n" not in str(err.value) and "403" in str(err.value)


def test_alerts_and_health_cli(tmp_path, monkeypatch, capsys):
    from ace import cli
    monkeypatch.chdir(tmp_path)
    (tmp_path / "sites.yaml").write_text("sites:\n  - domain: example.com\n    noindex_ok: '^/tag/'\n")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    cli.main(["health", "--step", "refresh=success:no Creators API secrets", "--workflow", "Daily product box refresh",
              "--event", "schedule", "--record", "data/last-refresh.json"])
    h = json.loads((tmp_path / "data" / "health.json").read_text())
    assert h["did_work"] is False and h["run"]["steps"]["refresh"] == "skipped: no Creators API secrets"
    rec = json.loads((tmp_path / "data" / "last-refresh.json").read_text())
    assert rec["refresh"] == "skipped: no Creators API secrets" and rec["last_scheduled"]
    cli.main(["alerts", "--publish"])
    payload = json.loads((tmp_path / "data" / "alerts.json").read_text())
    assert set(payload) >= {"generated", "alerts"}
    assert [a["key"] for a in payload["alerts"] if a["key"] != "revenue-data"] == ["run-idle:daily-product-box-refresh"]
    assert "not published" in capsys.readouterr().out


# ---------- workflow lint ----------

WORKFLOWS = ROOT / ".github" / "workflows"
WRITERS = ["weekly-audit.yml", "daily-boxes.yml"]


def _wf(name):
    return yaml.safe_load((WORKFLOWS / name).read_text())


def _steps(wf):
    return [s for job in wf["jobs"].values() for s in job.get("steps", [])]


def test_workflows_pin_every_action_by_full_sha():
    import re
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for step in _steps(yaml.safe_load(path.read_text())):
            if "uses" in step:
                assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", step["uses"]), f"{path.name}: {step['uses']} is not pinned by SHA"


def test_workflows_permissions():
    for name in WRITERS:
        # the daily job may start an overdue weekly run (actions: write); the weekly job only reads runs
        actions = "write" if name == "daily-boxes.yml" else "read"
        assert _wf(name)["permissions"] == {"contents": "write", "issues": "write", "actions": actions}, name
    assert _wf("tests.yml")["permissions"] == {"contents": "read"}


def test_write_workflows_share_one_concurrency_group():
    groups = [_wf(name)["concurrency"] for name in WRITERS]
    assert all(g == {"group": "wordpress-writes", "cancel-in-progress": False} for g in groups)


def test_write_workflows_push_through_the_helper_and_keep_their_work():
    for name in WRITERS:
        steps = _steps(_wf(name))
        runs = "\n".join(s.get("run", "") for s in steps)
        assert "tools/push.sh" in runs and "git push" not in runs, name
        assert "merge.ace-registry.driver" in runs, name  # the registry merge driver is registered
        push = next(s for s in steps if "tools/push.sh" in s.get("run", ""))
        assert push.get("if") == "${{ always() }}" and not push.get("continue-on-error"), name
        upload = next(s for s in steps if str(s.get("uses", "")).startswith("actions/upload-artifact@"))
        assert "failure()" in upload["if"] and "backups" in upload["with"]["path"] and "data/products/boxes.json" in upload["with"]["path"]
        health_step = next(s for s in steps if "ace health" in s.get("run", ""))
        alerts_step = next(s for s in steps if "ace alerts --publish" in s.get("run", ""))
        assert health_step.get("if") == "${{ always() }}"
        assert alerts_step.get("continue-on-error") is True and alerts_step["env"]["GITHUB_TOKEN"] == "${{ github.token }}"
        order = [steps.index(s) for s in (health_step, alerts_step, push)]
        assert order == sorted(order), name
        wordpress = [i for i, s in enumerate(steps) if any(k.startswith("WP_AUTH_") for k in (s.get("env") or {}))]
        assert wordpress and max(wordpress) < steps.index(alerts_step), name  # alerts run after the WordPress steps
    assert "--record data/last-run.json" in "\n".join(s.get("run", "") for s in _steps(_wf("weekly-audit.yml")))
    assert "--record data/last-refresh.json" in "\n".join(s.get("run", "") for s in _steps(_wf("daily-boxes.yml")))


def test_workflows_never_echo_secrets():
    import re
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for step in _steps(yaml.safe_load(path.read_text())):
            script = step.get("run", "")
            assert "secrets." not in script, f"{path.name}: secrets go through env, not into the script"
            assert not re.search(r"\bset -x\b|\bprintenv\b|^\s*env\s*(\||$)", script, re.M), path.name
            secret_vars = [k for k, v in (step.get("env") or {}).items() if "secrets." in str(v) or k == "GITHUB_TOKEN"]
            commands = [c.strip() for line in script.splitlines() for c in re.split(r";|&&|\|\||\bthen\b|\bdo\b|\belse\b", line)]
            for var in secret_vars:
                for command in commands:
                    if re.match(r"(echo|printf|cat)\b", command):
                        assert not re.search(rf"\${{?{var}\b", command), f"{path.name}: `{command}` prints {var}"


def test_tests_workflow_runs_the_node_tests():
    steps = _steps(_wf("tests.yml"))
    assert any(s.get("uses") == "actions/setup-node@39370e3970a6d050c480ffad4ff0ed4d3fdee5af" for s in steps)
    runs = "\n".join(s.get("run", "") for s in steps)
    assert "node tests/middleware.test.mjs" in runs and "node infra/gateway/worker.test.mjs" in runs
