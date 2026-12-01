"""Workflow contracts from the second sweep: the weekly run keeps one report folder from start to end
(a run that passes midnight UTC must not look for its audit in the next day's empty folder), and a
control run whose push fails raises the push-failed alert, as the other writers do."""
from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

from ace import alerts, cli

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
# ace commands whose report folder comes from --out (default: today's date when the process starts)
READS_REPORT = {"audit", "resolve-short", "rank", "plan-new", "fix", "submit"}


def _steps(name: str) -> list[dict]:
    wf = yaml.safe_load((WORKFLOWS / name).read_text())
    return [s for job in wf["jobs"].values() for s in job.get("steps", [])]


def test_weekly_ace_steps_all_use_the_run_report_folder():
    steps = _steps("weekly-audit.yml")
    setup = next(i for i, s in enumerate(steps) if "RUN_REPORT=reports/$(date -u +%F)" in s.get("run", ""))
    seen = set()
    for i, step in enumerate(steps):
        for line in step.get("run", "").splitlines():
            m = re.search(r"python -m ace ([a-z-]+)", line)
            if m and m.group(1) in READS_REPORT:
                assert i > setup, step.get("name")
                assert '--out "$RUN_REPORT"' in line, line
                seen.add(m.group(1))
    assert seen == READS_REPORT  # every such step was found (none renamed away from the check)
    queue = next(s for s in steps if s.get("id") == "queue")
    assert '"$RUN_REPORT/fix-log.csv"' in queue["run"]  # the folder fix wrote its log to


def test_control_alerts_when_its_push_fails():
    steps = _steps("control.yml")
    push = next(i for i, s in enumerate(steps) if s.get("id") == "push")
    after = steps[push + 1:]
    upload = next(s for s in after if str(s.get("uses", "")).startswith("actions/upload-artifact@"))
    alert = next(s for s in after if "ace alerts --publish --push-failed" in s.get("run", ""))
    assert after.index(upload) < after.index(alert)  # the artifact the issue names exists first
    assert alert["if"] == upload["if"] == "${{ failure() && steps.push.outcome == 'failure' }}"
    assert alert.get("continue-on-error") is True
    assert alert["env"]["GITHUB_TOKEN"] == "${{ github.token }}"
    assert alert["env"]["ALERT_WEBHOOK_URL"] == "${{ secrets.ALERT_WEBHOOK_URL }}"
    assert alert["env"]["ARTIFACT"] == upload["with"]["name"] == "unpushed-work-${{ github.run_id }}"
    assert '--push-failed "$ARTIFACT"' in alert["run"] and "--health-in data/control-health.json" in alert["run"]
    assert "git " not in alert["run"] and "push.sh" not in alert["run"]
    # the weekly runs, as the daily pass reads them: without them the schedule:weekly "started late"
    # issue the daily pass keeps open would be closed here (and reopened by the next daily run)
    assert alert["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert "actions/workflows/weekly-audit.yml/runs" in alert["run"]
    assert '--runs "$RUNNER_TEMP/runs.json"' in alert["run"]


def test_control_push_failed_alert_is_named_after_the_control_run(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "sites.yaml").write_text("sites:\n  - domain: example.com\n")
    monkeypatch.setenv("GITHUB_WORKFLOW", "Control")
    for k in ("GITHUB_TOKEN", "ALERT_WEBHOOK_URL", "GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID"):
        monkeypatch.delenv(k, raising=False)
    # the weekly run's health stays in data/health.json; control writes its own file
    cli.main(["health", "--step", "audit=success:", "--workflow", "Weekly commission audit", "--event", "schedule"])
    cli.main(["health", "--health-out", "data/control-health.json", "--work-steps", "act",
              "--step", "check=success:", "--step", "act=success:", "--workflow", "Control", "--event", "workflow_dispatch"])
    cli.main(["alerts", "--push-failed", "unpushed-work-7", "--health-in", "data/control-health.json"])
    found = json.loads((tmp_path / "data" / "alerts.json").read_text())["alerts"]
    [pf] = [a for a in found if a["key"].startswith("push-failed:")]
    assert pf["key"] == "push-failed:control" and pf["severity"] == "critical"
    assert "unpushed-work-7" in pf["body"]
