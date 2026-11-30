"""Regression tests for the CI and alert fixes: offline, no real HTTP, no credentials."""
import json
from datetime import datetime, timezone
from pathlib import Path

from ace import alerts, health
from ace.config import Config, Site

ROOT = Path(__file__).resolve().parent.parent


def _cfg():
    return Config(account_tag_prefix="papalex", marketplace="www.amazon.com",
                  sites=[Site(domain="example.com", name="Example")])


def _health(workflow, steps, did_work):
    return {"run": {"workflow": workflow, "event": "schedule", "steps": steps}, "did_work": did_work,
            "breaker_tripped": False, "creators_calls": 0}


# ---------- one alerts file, two workflows ----------

def _alerts_run(tmp_path, h, now):
    path = tmp_path / "alerts.json"
    previous = json.loads(path.read_text()) if path.exists() else None
    found, checked = alerts.compute(_cfg(), h=h, reports_root=tmp_path / "reports", data_root=tmp_path / "data",
                                    previous=previous, now=now, workflows=tmp_path)
    alerts.write(found, checked, path, now=now)
    return {a["key"]: a for a in json.loads(path.read_text())["alerts"]}


def test_alerts_of_the_other_workflow_survive_and_keep_since_and_body(tmp_path):
    weekly = _health("Weekly commission audit", {"audit": "ran", "rank": "failed: the step failed", "fix": "skipped: x"}, False)
    daily = _health("Daily product box refresh", {"refresh": "skipped: no Creators API secrets"}, False)
    first = _alerts_run(tmp_path, weekly, datetime(2026, 11, 30, 6, tzinfo=timezone.utc))
    assert {"run-failed:weekly-commission-audit", "run-idle:weekly-commission-audit"} <= set(first)
    after_daily = _alerts_run(tmp_path, daily, datetime(2026, 12, 1, 4, tzinfo=timezone.utc))
    # the daily run cannot check the weekly run: its critical alert stays on the record, unchanged
    assert after_daily["run-failed:weekly-commission-audit"] == first["run-failed:weekly-commission-audit"]
    assert after_daily["run-idle:weekly-commission-audit"] == first["run-idle:weekly-commission-audit"]
    assert after_daily["run-idle:daily-product-box-refresh"]["since"] == "2026-12-01"
    again = _alerts_run(tmp_path, weekly, datetime(2026, 12, 7, 6, tzinfo=timezone.utc))
    for key in ("run-failed:weekly-commission-audit", "run-idle:weekly-commission-audit"):
        assert again[key]["since"] == "2026-11-30" and again[key]["body"] == first[key]["body"], key
        assert alerts.render(alerts.Alert(**again[key])) == alerts.render(alerts.Alert(**first[key]))
    assert again["run-idle:daily-product-box-refresh"]["since"] == "2026-12-01"  # the daily's is kept too
    cleared = _alerts_run(tmp_path, _health("Weekly commission audit", {"audit": "ran", "pull": "ran"}, True),
                          datetime(2026, 12, 14, 6, tzinfo=timezone.utc))
    assert "run-failed:weekly-commission-audit" not in cleared  # its own workflow clears it
    assert "run-idle:daily-product-box-refresh" in cleared
