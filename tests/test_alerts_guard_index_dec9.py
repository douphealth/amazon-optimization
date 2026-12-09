"""Open site breakers and site-wide index suppression become alerts; unread files keep old alerts."""
import json
from types import SimpleNamespace as NS

from ace import alerts


def test_open_breaker_and_suppressed_index_raise_alerts(tmp_path):
    (tmp_path / "evidence").mkdir()
    (tmp_path / "guard.json").write_text(json.dumps({"sites": {
        "a.com": {"state": "open", "since": "2026-12-09", "reasons": ["2 pages lost the index"]},
        "b.com": {"state": "closed"}}}))
    (tmp_path / "evidence" / "sites.json").write_text(json.dumps({"sites": {
        "a.com": {"index_suppressed": True, "indexed": 1, "inspected": 564, "commercial_unindexed": 2,
                  "index_priority": [{"url": "https://a.com/x/", "tier": "commercial"}, {"url": "https://a.com/y/", "tier": "demand"}]},
        "b.com": {"index_suppressed": False}}}))
    g, read_g = alerts.guard_alerts(tmp_path)
    i, read_i = alerts.index_alerts(tmp_path)
    assert read_g and read_i
    assert [a.key for a in g] == ["site-guard:a.com"] and "2 pages lost the index" in g[0].body
    assert [a.key for a in i] == ["index-suppressed:a.com"] and i[0].urls == ["https://a.com/x/"]


def test_missing_files_check_nothing(tmp_path):
    assert alerts.guard_alerts(tmp_path) == ([], False) and alerts.index_alerts(tmp_path) == ([], False)


def test_compute_keeps_a_guard_alert_when_guard_json_is_unreadable(tmp_path):
    old = {"alerts": [{"key": "site-guard:a.com", "severity": "warning", "title": "t", "body": "b", "urls": [], "since": "2026-12-01"}]}
    cfg = NS(sites=[], default_tag="x-20")
    found, checked = alerts.compute(cfg, None, tmp_path / "reports", tmp_path, previous=old,
                                    workflows=tmp_path / "wf", runs=[])
    assert "site-guard" not in checked and any(a.key == "site-guard:a.com" for a in found)
