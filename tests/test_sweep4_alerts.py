"""Sweep 4: alerts reflect the current state, close when resolved and never flap on missing inputs."""
import csv
import json
from dataclasses import asdict
from datetime import datetime, timezone

from ace import alerts, cli
from ace.config import Config, Site

U = lambda n: f"https://example.com/p{n}/"


def _cfg():
    return Config(account_tag_prefix="papalex", marketplace="www.amazon.com", sites=[Site(domain="example.com", name="Example")])


def _report(root, name, rows):
    folder = root / "reports" / name
    folder.mkdir(parents=True)
    with (folder / "pages.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["site", "url", "status", "amazon_links", "ga_amazon_clicks", "issues"])
        w.writeheader()
        for r in rows:
            w.writerow({"site": "example.com", "status": "200", "ga_amazon_clicks": "", "issues": "", **r})


def _week(tmp_path, name, rows, previous):
    """Add a weekly report, compute as the run on that day would, and return (alerts, the next `previous`)."""
    _report(tmp_path, name, rows)
    now = datetime.fromisoformat(name).replace(hour=12, tzinfo=timezone.utc)
    found, checked = alerts.compute(_cfg(), reports_root=tmp_path / "reports", data_root=tmp_path / "data",
                                    previous=previous, now=now, workflows=tmp_path)
    return found, {"alerts": [asdict(a) for a in found], "checked": checked}


def _keyed(found, prefix):
    return [a for a in found if a.key.startswith(prefix)]


# 8: a failed fetch of the affected page does not close the alert, and the alert keeps tracking it

def test_noindex_alert_survives_a_crawl_that_could_not_load_the_page(tmp_path):
    _, prev = _week(tmp_path, "2026-11-02", [{"url": U(0), "amazon_links": "3"}], None)
    found, prev = _week(tmp_path, "2026-11-09", [{"url": U(0), "amazon_links": "3", "issues": "noindex"}], prev)
    assert [a.key for a in _keyed(found, "noindex:")] == ["noindex:example.com"]
    found, prev = _week(tmp_path, "2026-11-16", [{"url": U(0), "status": "503", "amazon_links": "0"}], prev)
    assert [a.severity for a in _keyed(found, "noindex:")] == ["critical"]  # unknown, not recovered
    found, prev = _week(tmp_path, "2026-11-23", [{"url": U(0), "amazon_links": "3", "issues": "noindex"}], prev)
    assert _keyed(found, "noindex:")[0].urls == [U(0)]  # still noindex: still open
    found, _ = _week(tmp_path, "2026-11-30", [{"url": U(0), "amazon_links": "3"}], prev)
    assert _keyed(found, "noindex:") == []  # indexable again: closes


def test_noindex_alert_for_a_page_gone_from_the_crawl_closes_once_listed_in_noindex_ok(tmp_path):
    # a noindex page leaves the sitemap (so the crawl), and the person then marks it as meant to be noindex
    _, prev = _week(tmp_path, "2026-11-02", [{"url": U(0), "amazon_links": "3"}, {"url": U(1), "amazon_links": "1"}], None)
    found, prev = _week(tmp_path, "2026-11-09", [{"url": U(0), "amazon_links": "3", "issues": "noindex"},
                                                 {"url": U(1), "amazon_links": "1"}], prev)
    found, prev = _week(tmp_path, "2026-11-16", [{"url": U(1), "amazon_links": "1"}], prev)
    assert [a.key for a in _keyed(found, "noindex:")] == ["noindex:example.com"]  # unknown: kept
    _report(tmp_path, "2026-11-23", [{"url": U(1), "amazon_links": "1"}])
    cfg = Config(account_tag_prefix="papalex", marketplace="www.amazon.com",
                 sites=[Site(domain="example.com", name="Example", noindex_ok="^/p0/")])
    found, _ = alerts.compute(cfg, reports_root=tmp_path / "reports", data_root=tmp_path / "data", previous=prev,
                              now=datetime(2026, 11, 23, 12, tzinfo=timezone.utc), workflows=tmp_path)
    assert _keyed(found, "noindex:") == []


def test_link_loss_alert_survives_a_crawl_that_could_not_load_the_pages(tmp_path):
    _, prev = _week(tmp_path, "2026-11-02", [{"url": U(i), "amazon_links": "10"} for i in range(5)], None)
    lost = [{"url": U(i), "amazon_links": "5"} for i in range(4)] + [{"url": U(4), "amazon_links": "10"}]
    found, prev = _week(tmp_path, "2026-11-09", lost, prev)
    assert [a.severity for a in _keyed(found, "link-loss:")] == ["critical"]
    failed = [{"url": U(i), "status": "503", "amazon_links": "0"} for i in range(4)] + [{"url": U(4), "amazon_links": "10"}]
    found, prev = _week(tmp_path, "2026-11-16", failed, prev)
    assert [a.severity for a in _keyed(found, "link-loss:")] == ["critical"]
    found, prev = _week(tmp_path, "2026-11-23", lost, prev)
    assert [a.severity for a in _keyed(found, "link-loss:")] == ["critical"]  # links still gone: still open
    found, _ = _week(tmp_path, "2026-11-30", [{"url": U(i), "amazon_links": "10"} for i in range(5)], prev)
    assert _keyed(found, "link-loss:") == []


# 9: deliberate removals are not a loss, and a person can accept a loss by closing its issue

def test_link_loss_leaves_out_pages_whose_box_was_removed_on_purpose(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "edits.csv").write_text(
        "date,site,url,post_id,change,asins,run,detail\n"
        f"2026-11-05,example.com,{U(0)},1,box_removed,,2026-11-05,\n"
        f"2026-11-05,example.com,{U(1).rstrip('/')},2,rollback,,2026-11-05,\n")
    _, prev = _week(tmp_path, "2026-11-02", [{"url": U(i), "amazon_links": "2"} for i in range(3)], None)
    found, _ = _week(tmp_path, "2026-11-09", [{"url": U(0), "amazon_links": "0"}, {"url": U(1), "amazon_links": "0"},
                                              {"url": U(2), "amazon_links": "2"}], prev)
    assert _keyed(found, "link-loss:") == []


def _issue(alert, number, state="open"):
    return {"number": number, "state": state, "title": alert.title, "body": alerts.render(alert)}


def test_a_link_loss_issue_closed_by_a_person_is_accepted():
    loss = alerts.Alert("link-loss:example.com", "critical", "example.com lost 33%", "had 6 on 2026-11-02 and has 4", since="2026-11-09")
    other = alerts.Alert("noindex:example.com", "critical", "noindex", "body", since="2026-11-09")
    again = alerts.Alert(loss.key, "critical", loss.title, loss.body, since="2026-11-10")  # re-found with a new since
    assert alerts.accepted_losses([again, other], [_issue(loss, 1, "closed"), _issue(other, 2, "closed")], []) == [other]
    # an open issue for the key (the closed one a duplicate), a changed loss, or unknown open issues: not accepted
    assert alerts.accepted_losses([again], [_issue(loss, 1, "closed")], [_issue(loss, 3)]) == [again]
    worse = alerts.Alert(loss.key, "critical", loss.title, "had 6 on 2026-11-02 and has 2", since="2026-11-10")
    assert alerts.accepted_losses([worse], [_issue(loss, 1, "closed")], []) == [worse]
    assert alerts.accepted_losses([again], [_issue(loss, 1, "closed")], None) == [again]


def test_github_reads_closed_alert_issues_since_a_day():
    class Resp:
        status_code, text = 200, "[]"

        def json(self):
            return []

    class Session:
        def request(self, method, url, **kw):
            self.params = kw["params"]
            return Resp()

    s = Session()
    assert alerts.GitHub("o/r", "t", session=s).closed_issues("2026-11-01") == []
    assert s.params["state"] == "closed" and s.params["since"] == "2026-11-01T00:00:00Z" and s.params["labels"] == alerts.LABEL


# 10: a further loss while the alert is open keeps the cumulative loss and the worse severity

def test_a_further_link_loss_does_not_downgrade_the_open_alert(tmp_path):
    _, prev = _week(tmp_path, "2026-11-02", [{"url": U(i), "amazon_links": "10"} for i in range(5)], None)
    rows = [{"url": U(i), "amazon_links": "5"} for i in range(4)] + [{"url": U(4), "amazon_links": "10"}]
    found, prev = _week(tmp_path, "2026-11-09", rows, prev)
    assert [a.severity for a in _keyed(found, "link-loss:")] == ["critical"]
    rows[4]["amazon_links"] = "5"  # 5 of 30 more: a 17% warning on its own
    found, _ = _week(tmp_path, "2026-11-16", rows, prev)
    [a] = _keyed(found, "link-loss:")
    assert a.severity == "critical" and "50 Amazon links on 2026-11-02" in a.body and "has 25" in a.body
    assert U(0) in a.urls and U(4) in a.urls


# 11: without the run list the "started late" alert is neither closed nor reopened

def test_started_late_is_kept_when_the_run_list_is_missing(tmp_path):
    now = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
    late = {"key": "schedule:weekly", "severity": "info", "title": "The weekly audit started late", "body": "b",
            "urls": [], "since": "2026-11-30"}
    found, checked = alerts.compute(_cfg(), reports_root=tmp_path, data_root=tmp_path, now=now, workflows=tmp_path,
                                    last_run={"last_scheduled": "2026-11-30T09:30:00Z"}, runs=None, previous={"alerts": [late]})
    assert [(a.key, a.severity, a.since) for a in _keyed(found, "schedule:")] == [("schedule:weekly", "info", "2026-11-30")]
    missed = {**late, "severity": "warning", "title": "The weekly audit did not run on its schedule"}
    found, _ = alerts.compute(_cfg(), reports_root=tmp_path, data_root=tmp_path, now=now, workflows=tmp_path,
                              last_run={"last_scheduled": "2026-11-30T09:30:00Z"}, runs=None, previous={"alerts": [missed]})
    assert _keyed(found, "schedule:") == []  # the run record shows it ran: that one clears


# 12: the Control push-failed run raises only the push-failed alert, never run-*:control

def test_control_push_failed_run_raises_no_run_alerts(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "sites.yaml").write_text("sites:\n  - domain: example.com\n")
    monkeypatch.setenv("GITHUB_WORKFLOW", "Control")
    for k in ("GITHUB_TOKEN", "ALERT_WEBHOOK_URL", "GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID"):
        monkeypatch.delenv(k, raising=False)
    cli.main(["health", "--health-out", "data/control-health.json", "--work-steps", "act",
              "--step", "check=success:", "--step", "act=failure:", "--workflow", "Control", "--event", "workflow_dispatch"])
    cli.main(["alerts", "--push-failed", "unpushed-work-7", "--health-in", "data/control-health.json"])
    keys = [a["key"] for a in json.loads((tmp_path / "data" / "alerts.json").read_text())["alerts"]]
    assert "push-failed:control" in keys and not [k for k in keys if k.startswith(("run-", "breaker:"))]


# 13: a GA tag no one can read raises an actionable alert; a missing input keeps the open one

def test_ga4_alert_for_a_tag_the_service_account_cannot_read(tmp_path):
    root = tmp_path / "data"
    (root / "ga4" / "example.com").mkdir(parents=True)
    (root / "gsc" / "example.com").mkdir(parents=True)
    (root / "gsc" / "example.com" / "pages.csv").write_text("page,clicks,impressions,position\nhttps://example.com/a/,40,100,3\n")
    (root / "ga4" / "example.com" / "meta.json").write_text(json.dumps(
        {"property": None, "unreadable_tags": ["G-ABC123"], "notes": ["n"], "sessions": 0}))
    unchecked = []
    [a] = alerts.ga4_alerts(["example.com"], root, unchecked)
    assert a.key == "ga4-organic:example.com" and "G-ABC123" in a.body and "ga4_properties" in a.body and unchecked == []
    (root / "gsc" / "example.com" / "pages.csv").write_text("page,clicks,impressions,position\nhttps://example.com/a/,5,100,3\n")
    assert alerts.ga4_alerts(["example.com"], root) == []  # too few clicks to say


def test_ga4_alert_is_kept_when_there_is_nothing_to_judge_by(tmp_path):
    root = tmp_path / "data"
    (root / "ga4" / "example.com").mkdir(parents=True)
    (root / "ga4" / "example.com" / "meta.json").write_text(json.dumps({"property": None, "failed": True, "sessions": 0}))
    old = {"key": "ga4-organic:example.com", "severity": "warning", "title": "t", "body": "b", "urls": [], "since": "2026-11-20"}
    found, checked = alerts.compute(_cfg(), reports_root=tmp_path, data_root=root, previous={"alerts": [old]},
                                    now=datetime(2026, 12, 1, tzinfo=timezone.utc), workflows=tmp_path)
    assert "ga4-organic" in checked and [(a.key, a.since) for a in _keyed(found, "ga4-organic:")] == [("ga4-organic:example.com", "2026-11-20")]
