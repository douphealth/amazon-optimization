"""P12: replay, missing evidence, positive recovery, and attribution integrity."""
import csv
import json
from datetime import date, datetime, timezone

from ace import associates, data, guard, value
from ace.config import Config, Site

SITE = "example.com"
TODAY = date(2026, 12, 14)
CFG = Config("papalex", "www.amazon.com", [Site(domain=SITE, name="Example")])
A, B = (f"https://{SITE}/{p}/" for p in ("a", "b"))


def result(*entries):
    return {"generated": "2026-12-14T00:00:00Z", "edits": list(entries), "cohorts": []}


def hard(url, rule="lost_index", when="2026-12-13"):
    return {"site": SITE, "url": url, "date": when, "change": "box_added",
            "status": "regression", "hard_rules": [rule]}


def csv_file(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def crawl(root, when, links=2, words=100):
    csv_file(root / "reports" / when / "pages.csv", [
        {"site": SITE, "url": url, "status": "200", "words": words,
         "issues": "", "amazon_links": links} for url in (A, B)])


def inspect(root, when, last_crawl, verdict="PASS"):
    csv_file(root / "data" / "gsc" / SITE / "index.csv", [
        {"url": A, "inspected": when, "last_crawl": last_crawl, "verdict": verdict}])


def test_hard_incident_survives_aging_absent_rows_and_same_day_recovery(tmp_path):
    root = tmp_path / "data"
    first = guard.build(CFG, result(hard(A), hard(B, "amazon_links_gone")), today=TODAY, data_root=root)
    assert first["sites"][SITE]["state"] == "open"
    assert len(first["sites"][SITE]["hard_incidents"]) == 2
    crawl(tmp_path, "2026-12-14")
    inspect(tmp_path, "2026-12-14", "2026-12-14")
    later = guard.build(CFG, result(), first, today=date(2027, 1, 15), data_root=root)
    assert later["sites"][SITE]["state"] == "open"
    assert len(later["sites"][SITE]["hard_incidents"]) == 2
    assert not any(v["allowed"] for v in later["sites"][SITE]["expansion"].values())


def test_recovery_requires_fresh_nonempty_crawl_and_fresh_google_crawl(tmp_path):
    root = tmp_path / "data"
    first = guard.build(CFG, result(hard(A), hard(B, "amazon_links_gone")), today=TODAY, data_root=root)
    later = date(2026, 12, 16)
    crawl(tmp_path, "2026-12-16", words=0)
    inspect(tmp_path, "2026-12-16", "2026-12-16")
    second = guard.build(CFG, result(), first, today=later, data_root=root)
    assert len(second["sites"][SITE]["hard_incidents"]) == 2
    crawl(tmp_path, "2026-12-16")
    inspect(tmp_path, "2026-12-16", "2026-12-13")
    third = guard.build(CFG, result(), second, today=later, data_root=root)
    assert third["sites"][SITE]["state"] == "open"
    assert [i["url"] for i in third["sites"][SITE]["hard_incidents"]] == [A]
    inspect(tmp_path, "2026-12-16", "2026-12-16")
    fourth = guard.build(CFG, result(), third, today=later, data_root=root)
    assert fourth["sites"][SITE]["state"] == "closed"
    assert fourth["sites"][SITE]["hard_incidents"] == []


def test_future_guard_or_source_dates_are_not_fresh(tmp_path):
    now = datetime(2026, 12, 14, tzinfo=timezone.utc)
    assert "future" in guard.blocked({"generated": "2026-12-15T00:00:00Z",
                                     "lift_generated": "yes", "sites": {SITE: {}}}, SITE, now)
    for service in ("gsc", "ga4"):
        path = tmp_path / service / SITE / "meta.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"pulled": "2026-12-15", "property": "1",
                                    "sessions": 20, "amazon_clicks": 2}))
    assert guard.site_evidence(SITE, tmp_path, TODAY) == {"gsc": "stale", "ga4": "stale"}


def test_epc_requires_complete_exclusive_valid_click_evidence():
    stats = {"own": data.TagStats(clicks=100, earnings=10),
             "shared": data.TagStats(clicks=200, earnings=30),
             "no_clicks": data.TagStats(clicks=0, earnings=5),
             "invalid": data.TagStats(clicks=100, earnings=float("nan"))}
    epc = value.smoothed_epc(stats, {
        "complete": ["own"], "partial": ["shared", "missing"],
        "shared_other": ["shared"], "zero": ["no_clicks"], "invalid": ["invalid"]}, require_complete=True)
    assert epc["complete"] is not None
    assert all(epc[key] is None for key in ("partial", "shared_other", "zero", "invalid"))
    assert value.smoothed_epc(stats, {"partial": ["own", "missing"]}, require_complete=True)["partial"] is None
    assert value.smoothed_epc(stats, {"partial": ["own", "missing"]})["partial"] is not None


def test_tracking_verification_rejects_bad_dates_and_honors_real_owner_proof():
    summary = {"tags": {"file-only": {"sources": {"clicks": "tracking_summary"},
                                       "named_only_by_file": True},
                        "future-export": {"sources": {"clicks": "tracking_summary"},
                                          "period_end": "2026-12-15"}}}
    ids = ["file-only", "future-export", "future-check", "bad-date"]
    verified = {"file-only": "2026-12-13", "future-check": "2026-12-15", "bad-date": "yes"}
    states = associates.registration(summary, ids, verified, today=TODAY)
    assert states["file-only"]["status"] == "confirmed"
    assert all(states[x]["status"] == "unconfirmed" for x in ids[1:])
