"""Regression coverage for revenue provenance and incident reconciliation."""
import csv
import json
from datetime import date

import pytest

from ace import associates, dashdata, incident_audit, intelligence, value
from ace.data import TagStats


def test_partial_epc_preserves_diagnostics_but_not_profit_decisions():
    stats = {"exclusive": TagStats(clicks=100, earnings=2),
             "shared": TagStats(clicks=400, earnings=40)}
    tags = {"a.com": ["exclusive", "shared"], "b.com": ["shared"]}
    assert value.smoothed_epc(stats, tags)["a.com"] == pytest.approx((2 + 100 * 42 / 500) / 200)
    assert value.smoothed_epc(stats, tags, require_complete=True) == {"a.com": None, "b.com": None}


def test_dashboard_keeps_same_report_and_recent_earnings(tmp_path):
    p = tmp_path / "summary.json"
    p.write_text(json.dumps({"tags": {"t-20": {"clicks": 100, "earnings": 100,
                 "earnings_recent": 0, "earnings_recent_start": "2026-12-01",
                 "period_end": "2026-12-13", "same_report": False,
                 "sources": {"clicks": "tracking_summary", "earnings": "tracking_summary"}}}}))
    doc = dashdata.load_associates_summary(p)
    entry = doc["tags"]["t-20"]
    assert entry["same_report"] is False
    assert entry["earnings_recent"] == 0
    assert associates.tag_state(entry, date(2026, 12, 14))["state"] == "measured_zero"
    assert intelligence.associates_epc(doc, ["t-20"], "2026-12-14")[0] is None


def test_stale_subset_is_labelled_partial_and_invalid_figure_not_zero(tmp_path):
    p = tmp_path / "summary.json"
    def entry(end, earnings=10):
        return {"clicks": 100, "earnings": earnings, "period_end": end,
                "sources": {"clicks": "tracking_summary", "earnings": "tracking_summary"}}
    p.write_text(json.dumps({"tags": {"current": entry("2026-12-13"),
                                      "old": entry("2026-10-10"),
                                      "invalid": entry("2026-12-13", "bad")}}))
    doc = dashdata.load_associates_summary(p)
    assert intelligence.associates_epc(doc, ["current", "old"], "2026-12-14")[1].startswith("Partial")
    assert doc["tags"]["invalid"]["earnings"] is None
    assert associates.tag_state(doc["tags"]["invalid"], date(2026, 12, 14))["state"] == "missing"


def test_private_associates_root_is_external_and_all_readers_use_it(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / ".git").mkdir()
    private = tmp_path / "private"
    private.mkdir()
    monkeypatch.chdir(checkout)
    monkeypatch.setenv("ACE_ASSOCIATES_DIR", str(private))
    (private / "summary.json").write_text(json.dumps({"tags": {"t": {"clicks": 3, "earnings": 1}}}))
    assert associates.root_for() == private
    assert associates.load_summary()["tags"]["t"]["clicks"] == 3
    assert dashdata.load_associates_summary()["tags"]["t"]["earnings"] == 1
    monkeypatch.setenv("ACE_ASSOCIATES_DIR", str(checkout / "data" / "associates"))
    with pytest.raises(ValueError, match="outside"):
        associates.root_for()


def write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def test_incident_reconciliation_separates_losses_from_missing_and_unreadable(tmp_path):
    site = "example.com"
    def row(slug, links, words=100, status=200):
        return {"site": site, "url": f"https://{site}/{slug}/", "amazon_links": links,
                "words": words, "status": status, "issues": ""}
    reports = tmp_path / "reports"
    before, after = "2026-10-01", "2026-10-02"
    write(reports / before / "pages.csv", [row("external", 5), row("removed", 3),
                                         row("missing", 2), row("bad", 4), row("gain", 1)])
    write(reports / after / "pages.csv", [row("external", 2), row("removed", 0),
                                        row("bad", 0, words=0), row("gain", 3)])
    ledger = tmp_path / "edits.csv"
    write(ledger, [{"site": site, "url": f"https://{site}/removed/", "date": after, "change": "box_removed"}])
    report = incident_audit.build([site], before, after, reports, ledger)["sites"][site]
    assert report["comparable_pages"] == 3
    assert report["gross_links_lost"] == 6 and report["gross_links_gained"] == 2
    assert report["dropped_linked_pages"] == report["unreadable_linked_pages"] == 1
    assert report["loss_classes"] == {"no_ace_edit_in_window": {"pages": 1, "links": 3},
                                      "recorded_removal": {"pages": 1, "links": 3}}


def test_private_revenue_outputs_not_published():
    from tools import publication_guard
    for path in ("data/associates/summary.json", "data/associates/reconcile.json",
                 "data/associates/private-export.json", "data/associates/report.csv"):
        assert not publication_guard.allowed(path)
