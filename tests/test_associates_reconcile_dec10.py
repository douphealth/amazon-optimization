"""Associates exports: reconciled against their own Total row, refused in a foreign currency, returns
counted, and revenue never read as $0 when it is missing or stale (ace/associates.py)."""
import json
from datetime import date, datetime, timezone

from ace import associates

TITLE = "Tracking ID Summary report from 2026-11-01 to 2026-11-30\n"
HEADER = "Tracking ID,Clicks,Items Ordered,Items Shipped,Returns,Revenue($),Ad Fees($)\n"
ROWS = 'papalex-20,120,6,5,1,"$1,210.40",$48.42\npapalex-gutf-20,300,9,8,0,$640.00,$25.60\n'


def test_rows_that_add_up_to_the_total_row_are_ingested_with_returns():
    p = associates.parse_text(TITLE + HEADER + ROWS + 'Total,420,15,13,1,"$1,850.40",$74.02\n', "summary.csv")
    assert p.report_type == "tracking_summary" and p.reconciled == "yes" and p.currency == "USD" and not p.note
    assert [r["items_returned"] for r in p.rows] == [1.0, 0.0] and round(sum(r["earnings"] for r in p.rows), 2) == 74.02


def test_rows_that_do_not_add_up_to_the_total_row_are_refused(tmp_path):
    text = TITLE + HEADER + ROWS + 'Total,420,15,13,1,"$1,850.40",$99.99\n'   # one earnings row lost or mis-read
    p = associates.parse_text(text, "summary.csv")
    assert p.report_type is None and p.rows == [] and p.reconciled == "mismatch"
    assert "earnings 74.02 vs Total 99.99" in p.note
    (tmp_path / "summary.csv").write_text(text)
    s = associates.ingest(tmp_path, now=datetime(2026, 12, 1, tzinfo=timezone.utc))
    assert s["records"] == [] and s["tags"] == {}  # nothing stored: the tag stays missing, never a wrong figure
    [f] = s["validation"]["files"]
    assert f["reconciled"] == "mismatch" and "refused" in f["note"]
    assert "refused: rows do not add up" in associates.validation_report(s)


def test_no_total_row_is_kept_and_says_so():
    p = associates.parse_text(TITLE + HEADER + ROWS, "summary.csv")
    assert p.report_type == "tracking_summary" and p.reconciled == "no_total_row" and len(p.rows) == 2


def test_amounts_in_another_currency_are_refused_not_converted():
    for header, rows in (("Tracking ID,Clicks,Items Ordered,Items Shipped,Revenue(£),Ad Fees(£)\n", "papalex-21,10,1,1,£20.00,£1.00\n"),
                         ("Tracking ID,Clicks,Items Ordered,Items Shipped,Revenue,Ad Fees\n", "papalex-21,10,1,1,EUR 20.00,EUR 1.00\n"),
                         ("Tracking ID,Clicks,Items Ordered,Items Shipped,Revenue,Ad Fees\n", "papalex-20,10,1,1,CA$20.00,CA$1.00\n")):
        p = associates.parse_text(TITLE + header + rows, "summary.csv")
        assert p.report_type is None and p.rows == [] and "refused: amounts in" in p.note, (header, rows)
    usd = associates.parse_text(TITLE + "Tracking ID,Clicks,Items Ordered,Items Shipped,Revenue,Ad Fees\npapalex-20,10,1,1,$20.00,$1.00\n", "s.csv")
    assert usd.report_type == "tracking_summary" and usd.rows[0]["earnings"] == 1.0


def test_missing_stale_zero_and_measured_are_never_confused():
    summary = {"tags": {
        "papalex-20": {"earnings": 48.42, "sources": {"earnings": "tracking_summary"}, "earnings_period_end": "2026-11-30"},
        "papalex-gutf-20": {"earnings": 0.0, "sources": {"earnings": "tracking_summary"}, "earnings_period_end": "2026-11-30"},
        "papalex-old-20": {"earnings": 12.0, "sources": {"earnings": "tracking_summary"}, "earnings_period_end": "2026-10-01"},
    }}
    sites = {"a.com": ["papalex-20"], "gutf.com": ["papalex-gutf-20"], "old.com": ["papalex-old-20"], "none.com": ["papalex-none-20"],
             "untagged.com": []}
    r = associates.revenue_states(summary, sites, today=date(2026, 12, 5))
    states = {d: s["state"] for d, s in r["sites"].items()}
    assert states == {"a.com": "measured", "gutf.com": "measured_zero", "old.com": "stale", "none.com": "missing",
                      "untagged.com": "missing"}
    # with no export at all, every site is missing, never $0
    empty = associates.revenue_states({}, sites, today=date(2026, 12, 5))
    assert {s["state"] for s in empty["sites"].values()} == {"missing"}


def test_the_same_day_in_two_exports_counts_once(tmp_path):
    daily = "Date,Tracking ID,Clicks,Items Ordered\n"
    (tmp_path / "a.csv").write_text("Daily trends from 2026-11-01 to 2026-11-02\n" + daily + "2026-11-01,papalex-20,10,1\n2026-11-02,papalex-20,5,0\n")
    (tmp_path / "b.csv").write_text("Daily trends from 2026-11-02 to 2026-11-03\n" + daily + "2026-11-02,papalex-20,5,0\n2026-11-03,papalex-20,7,2\n")
    s = associates.ingest(tmp_path, now=datetime(2026, 12, 1, tzinfo=timezone.utc))
    assert s["tags"]["papalex-20"]["clicks"] == 22 and s["validation"]["duplicate_days_dropped"] == 1
    json.dumps(s)  # summary.json stays plain JSON
