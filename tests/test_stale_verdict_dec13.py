"""A verdict the engine has since corrected must not stay open for a week, and the regression alert
must not send a person straight to a destructive rollback (the Puma Deviate Elite 4 case, 2026-12-13:
two crawls read the page as empty, the 12-10 lift.json was built five minutes before the empty-read
guard landed, and the daily alerts kept "lost all Amazon links" open from it)."""
from pathlib import Path

import yaml

from ace import alerts, lift

WF = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "daily-boxes.yml"


def _row(words, links):
    return {"status": "200", "words": str(words), "amazon_links": str(links), "issues": []}


def test_empty_reads_after_the_box_are_not_a_lost_box():
    url = "https://gearuptofit.com/review/puma-deviate-elite-4/"
    key = lift.norm_url(url)
    reports = [("2026-11-28", {key: _row(218, 6)}), ("2026-12-07", {key: _row(251, 8)}),
               ("2026-12-09", {key: _row(0, 0)}), ("2026-12-10", {key: _row(0, 0)})]
    assert lift.hard_rules(url, "2026-11-28", reports, {}, change="box_added") == []


def test_daily_run_rejudges_edits_before_publishing_alerts_and_commits_the_result():
    jobs = yaml.safe_load(WF.read_text())["jobs"].values()
    steps = next(j["steps"] for j in jobs if any(s.get("name") == "Publish alerts" for s in j.get("steps", [])))
    names = [s.get("name", "") for s in steps]
    rejudge, publish = names.index("Re-judge edits"), names.index("Publish alerts")
    assert rejudge < publish
    step = steps[rejudge]
    assert step["run"].strip() == "python -m ace lift" and step["continue-on-error"] is True
    push = next(s for s in steps if s.get("name") == "Commit and push what changed")["run"]
    assert "data/lift.json" in push and "data/guard.json" in push


def test_regression_alert_asks_for_a_live_check_and_a_dry_run_first():
    doc = {"edits": [{"site": "gearuptofit.com", "url": "https://gearuptofit.com/review/x/", "date": "2026-11-28", "status": "regression",
                      "hard_rules": ["amazon_links_gone"], "change": "box_added"}], "cohorts": []}
    [alert] = [a for a in alerts.regression_alerts(doc) if a.key.startswith("regression:")]
    assert "confirm the loss is live" in alert.body and "dry run" in alert.body and "--apply only after" in alert.body
