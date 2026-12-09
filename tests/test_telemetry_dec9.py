"""A zero Amazon click count is a measurement only when the site's Analytics records outbound clicks."""
import json
from datetime import date

from ace import data

TODAY = date(2026, 12, 9)


def meta(tmp_path, domain="a.com", **m):
    (tmp_path / domain).mkdir(parents=True, exist_ok=True)
    (tmp_path / domain / "meta.json").write_text(json.dumps({"property": "1", "sessions": 500, "pulled": "2026-12-09", **m}))


def test_states(tmp_path):
    assert data.amazon_click_telemetry("a.com", tmp_path, TODAY) == "missing"
    meta(tmp_path, amazon_clicks=0, click_events=0)
    assert data.amazon_click_telemetry("a.com", tmp_path, TODAY) == "unmeasured"     # not a measured zero
    meta(tmp_path, amazon_clicks=0, click_events=12)
    assert data.amazon_click_telemetry("a.com", tmp_path, TODAY) == "measured"       # clicks arrive, none to Amazon
    meta(tmp_path, amazon_clicks=3)
    assert data.amazon_click_telemetry("a.com", tmp_path, TODAY) == "measured"
    meta(tmp_path, amazon_clicks=3, pulled="2026-11-20")
    assert data.amazon_click_telemetry("a.com", tmp_path, TODAY) == "stale"


def test_a_failed_or_empty_pull_is_missing(tmp_path):
    meta(tmp_path, property=None, sessions=0)
    assert data.amazon_click_telemetry("a.com", tmp_path, TODAY) == "missing"
    (tmp_path / "a.com" / "meta.json").write_text("{broken")
    assert data.amazon_click_telemetry("a.com", tmp_path, TODAY) == "missing"


def test_old_meta_falls_back_to_the_ga4_audit(tmp_path):
    meta(tmp_path, amazon_clicks=0)                    # pulled before click_events existed
    assert data.amazon_click_telemetry("a.com", tmp_path, TODAY) == "unmeasured"
    (tmp_path / "audit.json").write_text(json.dumps({"sites": {"a.com": {"events": {"events": {"click": 40}}}}}))
    assert data.amazon_click_telemetry("a.com", tmp_path, TODAY) == "measured"
