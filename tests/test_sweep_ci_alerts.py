"""Regression tests for the CI and alerts sweep: a same-day second run's saves reach the purge queue,
a failed Analytics pull is recorded as failed (not as a fresh pull with no visits), link-loss and
noindex alerts stay open while the condition holds, and the push-failed artifact keeps the purge
queue. Everything here is offline."""
import importlib
import json
from dataclasses import asdict
from datetime import date, datetime, timezone
from pathlib import Path

import yaml

from ace import alerts, ga4, health, purgequeue
from ace.config import Site
from tests.test_engine import _Resp

ci = importlib.import_module("tests.test_ci-alerts")
ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"


def _steps(name):
    wf = yaml.safe_load((WORKFLOWS / name).read_text())
    return [s for job in wf["jobs"].values() for s in job["steps"]]


# ---------- the purge queue's run id ----------

def test_scheduled_runs_queue_their_saves_under_a_run_id_unique_to_the_workflow_run():
    for name in ("daily-boxes.yml", "weekly-audit.yml"):
        queue = next(s for s in _steps(name) if s.get("id") == "queue")
        assert '--run "$(basename "$RUN_REPORT")-$GITHUB_RUN_ID"' in queue["run"], name
        assert queue["run"].startswith('python -m ace purge-queue --from-log "$RUN_REPORT/fix-log.csv"'), name
    # Two runs on the same day share the report folder; with their own run ids the second save is queued.
    first = purgequeue.entry(None, "https://example.com/p/", "data-ace-box", "refresh-2026-12-01-101", "2026-12-01T04:00:00Z")
    second = purgequeue.entry(None, "https://example.com/p/", "data-ace-box", "refresh-2026-12-01-202", "2026-12-01T15:00:00Z")
    assert purgequeue.combine([first], [second]) == [second]


# ---------- a failed push keeps the purge queue ----------

def test_the_push_failed_artifact_and_alert_keep_the_purge_queue():
    for name in ("daily-boxes.yml", "weekly-audit.yml"):
        upload = next(s for s in _steps(name) if str(s.get("uses", "")).startswith("actions/upload-artifact@"))
        assert "data/purge-queue.json" in [p.strip() for p in upload["with"]["path"].splitlines()], name
    body = alerts.push_failed_alert("Daily product box refresh", "unpushed-work-1").body
    assert "data/purge-queue.json" in body and "tools/push.sh" in body


# ---------- a failed Analytics pull ----------

class _Failing:
    def get(self, url, params=None, timeout=None):
        return _Resp({"accountSummaries": []})

    def post(self, url, json, timeout):
        return _Resp({"error": "backend"}, status=500)


def _site():
    return Site(domain="example.com", name="Example", ga4_properties=["123"])


def _page(url, **kw):
    return type("P", (), {"text": "gtag('config', 'G-ABCDEF12');"})()


def test_a_ga4_pull_where_every_property_raised_is_logged_as_failed_and_keeps_the_last_meta(tmp_path):
    folder = tmp_path / "ga4" / "example.com"
    folder.mkdir(parents=True)
    old = {"property": "123", "pulled": "2026-11-20", "sessions": 50, "organic_sessions": 9, "page_weekly": {"/a/": 1}}
    (folder / "meta.json").write_text(json.dumps(old))
    (folder / "sessions.csv").write_text("page,sessions,engaged_sessions\n/a/,5,3\n")
    logged = []
    out = ga4.pull([_site()], root=tmp_path / "ga4", session=_Failing(), today=date(2026, 12, 1), log=logged.append, get=_page)
    assert out["example.com"]["failed"] is True
    assert len(logged) == 1 and " failed" in logged[0] and "property 123" in logged[0]  # cli.cmd_pull records it as a problem
    assert json.loads((folder / "meta.json").read_text()) == old  # not rewritten as a fresh pull with no visits
    assert (folder / "sessions.csv").exists()
    stale = health.stale_details({"pulled": "2026-12-01", "sources": {"ga4": "ok"}}, data_root=tmp_path, today=date(2026, 12, 1))
    assert "ga4" in stale  # the old CSVs are not taken for a fresh pull


def test_a_first_ga4_pull_that_failed_still_writes_the_diagnosis(tmp_path):
    logged = []
    out = ga4.pull([_site()], root=tmp_path, session=_Failing(), today=date(2026, 12, 1), log=logged.append, get=_page)
    meta = json.loads((tmp_path / "example.com" / "meta.json").read_text())
    assert out["example.com"]["failed"] is True and " failed" in logged[0]
    assert meta["property"] is None and any("property 123" in n for n in meta["notes"])


def test_a_ga4_pull_with_nothing_configured_or_readable_is_not_a_failure(tmp_path):
    class Session(_Failing):
        def get(self, url, params=None, timeout=None):
            if url.endswith("accountSummaries"):
                return _Resp({"accountSummaries": [{"propertySummaries": [{"property": "properties/9"}]}]})
            return _Resp({"dataStreams": [{"webStreamData": {"measurementId": "G-OTHER999"}}]})

    logged = []
    out = ga4.pull([Site(domain="example.com", name="Example")], root=tmp_path, session=Session(), today=date(2026, 12, 1),
                   log=logged.append, get=_page)
    assert "failed" not in out["example.com"] and "nothing readable" in logged[0] and " failed" not in logged[0]
    assert json.loads((tmp_path / "example.com" / "meta.json").read_text())["unreadable_tags"] == ["G-ABCDEF12"]


# ---------- link-loss and noindex stay open while the condition holds ----------

def _compute(root, day, previous=None, cfg=None):
    now = datetime(2026, 12, day, 6, 0, tzinfo=timezone.utc) if day < 32 else ci.NOW
    found, checked = alerts.compute(cfg or ci._cfg(), reports_root=root, data_root=root / "data", now=now,
                                    workflows=root, previous=previous)
    return found, checked, {"alerts": [asdict(a) for a in found]}


def _keys(found, kind):
    return [a for a in found if a.key.startswith(kind + ":")]


def test_a_noindex_alert_stays_open_while_the_page_is_still_noindex(tmp_path):
    a, b = "https://example.com/review/a/", "https://example.com/review/b/"
    ci._report(tmp_path, "2026-11-23", [{"url": a, "amazon_links": "3"}, {"url": b, "amazon_links": "2"}])
    ci._report(tmp_path, "2026-11-30", [{"url": a, "amazon_links": "3", "issues": "noindex"}, {"url": b, "amazon_links": "2"}])
    found, _, previous = _compute(tmp_path, 99)
    assert [x.urls for x in _keys(found, "noindex")] == [[a]]
    ci._report(tmp_path, "2026-12-07", [{"url": a, "amazon_links": "3", "issues": "noindex"}, {"url": b, "amazon_links": "2"}])
    found, checked, previous = _compute(tmp_path, 7, previous)
    kept = _keys(found, "noindex")
    assert alerts.in_scope("noindex:example.com", checked)
    assert len(kept) == 1 and kept[0].urls == [a] and kept[0].since == "2026-11-30" and "2026-11-23" in kept[0].body
    # Another page turns noindex while the first still is: both are listed.
    ci._report(tmp_path, "2026-12-14", [{"url": a, "amazon_links": "3", "issues": "noindex"},
                                        {"url": b, "amazon_links": "2", "issues": "noindex"}])
    found, _, previous = _compute(tmp_path, 14, previous)
    kept = _keys(found, "noindex")
    assert len(kept) == 1 and kept[0].urls == [b, a] and kept[0].title.startswith("example.com: 2 page(s)")
    # Both indexable again: the alert clears.
    ci._report(tmp_path, "2026-12-21", [{"url": a, "amazon_links": "3"}, {"url": b, "amazon_links": "2"}])
    found, _, _ = _compute(tmp_path, 21, previous)
    assert not _keys(found, "noindex")


def test_a_link_loss_alert_stays_open_until_the_links_return(tmp_path):
    u = lambda n: f"https://example.com/p{n}/"
    ci._report(tmp_path, "2026-11-23", [{"url": u(i), "amazon_links": "5"} for i in range(4)])
    ci._report(tmp_path, "2026-11-30", [{"url": u(0), "amazon_links": "0"}] + [{"url": u(i), "amazon_links": "5"} for i in range(1, 4)])
    found, _, previous = _compute(tmp_path, 99)
    assert len(_keys(found, "link-loss")) == 1
    ci._report(tmp_path, "2026-12-07", [{"url": u(0), "amazon_links": "0"}] + [{"url": u(i), "amazon_links": "5"} for i in range(1, 4)])
    found, _, previous = _compute(tmp_path, 7, previous)
    kept = _keys(found, "link-loss")
    assert len(kept) == 1 and "had 20 Amazon links on 2026-11-23" in kept[0].body and kept[0].urls == [u(0)]
    ci._report(tmp_path, "2026-12-14", [{"url": u(i), "amazon_links": "5"} for i in range(4)])
    found, _, _ = _compute(tmp_path, 14, previous)
    assert not _keys(found, "link-loss")


def test_an_open_alert_whose_earlier_report_is_gone_is_kept_as_it_was(tmp_path):
    ci._report(tmp_path, "2026-12-07", [{"url": "https://example.com/a/", "amazon_links": "3", "issues": "noindex"}])
    ci._report(tmp_path, "2026-12-14", [{"url": "https://example.com/a/", "amazon_links": "3", "issues": "noindex"}])
    old = {"key": "noindex:example.com", "severity": "critical", "title": "t", "body": "b",
           "urls": ["https://example.com/a/"], "since": "2026-11-30"}
    found, _, _ = _compute(tmp_path, 14, {"alerts": [old]})
    assert [(a.key, a.body, a.since) for a in _keys(found, "noindex")] == [("noindex:example.com", "b", "2026-11-30")]
