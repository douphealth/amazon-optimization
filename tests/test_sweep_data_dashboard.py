"""Regression tests for the data and dashboard fixes: Associates export parsing, the action pack's
copy.csv and index.json, page titles beside inline SVG icons, and the dashboard's Undo slot.
Everything is offline: no test reaches a website."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from ace import actionpack, associates, dashdata
from ace.config import Config, Site
from ace.page import parse

ROOT = Path(__file__).resolve().parents[1]

# ---------- associates: an item-level export without a date column ----------

UNDATED_EARNINGS = ("Fee-Earnings report from 2026-10-01 to 2026-10-31\n"
                    "Name,ASIN,Tracking ID,Items Shipped,Revenue,Ad Fees\n"
                    "Garden Hose,B0TESTAAAA,papalex-mdg-20,2,$50.00,$1.50\n"
                    "Watering Can,B0TESTBBBB,papalex-mdg-20,1,$20.00,$0.60\n")


def test_undated_item_export_becomes_one_period_record_per_tag():
    parsed = associates.parse_text(UNDATED_EARNINGS, "Fee-Earnings.csv")
    assert parsed.report_type == "earnings" and all(r["day"] is None for r in parsed.rows)
    notes: list[str] = []
    records, duplicates = associates.records_from([parsed], notes)  # used to raise TypeError comparing None with a date
    assert duplicates == 0
    [rec] = records
    assert (rec["tag"], rec["period_start"], rec["period_end"]) == ("papalex-mdg-20", "2026-10-01", "2026-10-31")
    assert (rec["items_shipped"], rec["revenue"], rec["earnings"]) == (3, 70.0, 2.1)


def test_undated_item_export_without_period_does_not_crash():
    parsed = associates.parse_text(UNDATED_EARNINGS.split("\n", 1)[1], "earnings.csv")
    notes: list[str] = []
    [rec], _ = associates.records_from([parsed], notes)
    assert rec["tag"] == "papalex-mdg-20" and rec["period_start"] == "" and any("no report period" in n for n in notes)


def test_undated_item_export_ingests_twice(tmp_path):
    (tmp_path / "Fee-Earnings.csv").write_text(UNDATED_EARNINGS)
    first = associates.ingest(tmp_path)
    assert (tmp_path / "raw" / "Fee-Earnings.csv").exists()
    again = associates.ingest(tmp_path)  # raw/ is read again on every run: it must not fail there either
    assert again["tags"]["papalex-mdg-20"] == first["tags"]["papalex-mdg-20"]
    assert first["tags"]["papalex-mdg-20"]["items_shipped"] == 3


# ---------- associates: report dates are not tracking IDs ----------

DAILY_HEADER = "Date,Clicks,Items Ordered\n"


def test_report_end_date_in_title_is_not_a_tracking_id():
    text = "Daily Trends report from 2026-10-01 to 2026-10-25\n" + DAILY_HEADER + "2026-10-24,10,1\n2026-10-25,5,0\n"
    parsed = associates.parse_text(text, "daily.csv")
    assert {r["tag"] for r in parsed.rows} == {"(all)"}
    assert (parsed.start, parsed.end) == (date(2026, 10, 1), date(2026, 10, 25))


@pytest.mark.parametrize("name", ["DailyTrends-10-24-2026.csv", "DailyTrends-2026-10-20.csv"])
def test_date_in_file_name_is_not_a_tracking_id(name):
    parsed = associates.parse_text(DAILY_HEADER + "2026-10-20,10,1\n", name)
    assert {r["tag"] for r in parsed.rows} == {"(all)"}


def test_real_tag_beside_dates_is_still_found():
    text = "Daily Trends report for papalex-ph-20 from 2026-10-01 to 2026-10-25\n" + DAILY_HEADER + "2026-10-24,10,1\n"
    assert {r["tag"] for r in associates.parse_text(text, "daily.csv").rows} == {"papalex-ph-20"}
    named = associates.parse_text(DAILY_HEADER + "2026-10-24,10,1\n", "papalex-ph-20-2026-10-25.csv")
    assert {r["tag"] for r in named.rows} == {"papalex-ph-20"}


def test_overlapping_untagged_daily_exports_count_days_once():
    a = associates.parse_text("Daily Trends report from 2026-10-01 to 2026-10-21\n" + DAILY_HEADER
                              + "2026-10-20,10,1\n2026-10-21,5,0\n", "a.csv")
    b = associates.parse_text("Daily Trends report from 2026-10-21 to 2026-10-22\n" + DAILY_HEADER
                              + "2026-10-21,5,0\n2026-10-22,7,1\n", "b.csv")
    records, duplicates = associates.records_from([a, b], [])
    assert duplicates == 1 and [(r["tag"], r["clicks"]) for r in records] == [("(all)", 22)]


# ---------- action pack: copy.csv saved by Excel ----------

def test_load_copy_reads_a_csv_with_a_bom(tmp_path):
    path = tmp_path / "copy.csv"
    path.write_text("url,new_title\nhttps://x.com/a/,T\n", encoding="utf-8-sig")
    assert actionpack.load_copy(path) == [{"url": "https://x.com/a/", "new_title": "T"}]


# ---------- action pack index: per-pack generated time reaches the dashboard ----------

def _build(tmp_path, when, only=None):
    cfg = Config(account_tag_prefix="papalex", marketplace="www.amazon.com", default_tag="papalex-20", blocked_asins={},
                 sites=[Site(domain="a.com", name="A", tags=[], wordpress=False), Site(domain="b.com", name="B", tags=[], wordpress=False)])
    out = tmp_path / "actionpacks"
    return out, actionpack.build(cfg, [], out=out, copy_csv=tmp_path / "copy.csv", gsc=tmp_path / "gsc",
                                 shortlinks_path=tmp_path / "links.json", now=when, only=only)


def test_action_pack_dates_are_per_pack(tmp_path):
    first, later = datetime(2026, 11, 1, 6, tzinfo=timezone.utc), datetime(2026, 11, 30, 6, tzinfo=timezone.utc)
    out, _ = _build(tmp_path, first)
    _, index = _build(tmp_path, later, only=["a.com"])
    assert {e["domain"]: e["generated"] for e in index["sites"]} == {"a.com": "2026-11-30T06:00:00+00:00", "b.com": "2026-11-01T06:00:00+00:00"}
    packs = {p["domain"]: p["generated"] for p in dashdata.action_packs(out)}
    assert packs == {"a.com": "2026-11-30T06:00:00+00:00", "b.com": "2026-11-01T06:00:00+00:00"}


def test_action_pack_kept_entry_from_an_older_index_keeps_that_index_date(tmp_path):
    out = tmp_path / "actionpacks"
    out.mkdir()
    (out / "b.com.md").write_text("# Action pack: B (b.com)\n")
    (out / "index.json").write_text(json.dumps({"generated": "2026-11-01T06:00:00+00:00", "sites": [{"domain": "b.com", "file": "b.com.md"}]}))
    _, index = _build(tmp_path, datetime(2026, 11, 30, 6, tzinfo=timezone.utc), only=["a.com"])
    assert {e["domain"]: e["generated"] for e in index["sites"]}["b.com"] == "2026-11-01T06:00:00+00:00"
    assert {p["domain"]: p["generated"] for p in dashdata.action_packs(out)}["b.com"] == "2026-11-01T06:00:00+00:00"


# ---------- page: an inline SVG icon's <title> is not the page title ----------

def test_svg_title_is_not_appended_to_the_page_title():
    html = ("<html><head><title>Best Drills 2026</title></head><body><header><a href='https://facebook.com/x'>"
            "<svg><title>Facebook</title><path d='M0'/></svg></a></header><h1>Best Drills</h1><p>Text.</p></body></html>")
    page = parse("https://x.com/a/", html)
    assert page.title == "Best Drills 2026" and page.h1 == "Best Drills"


# ---------- dashboard: the Undo slot goes on the newest row of a page ----------

def test_did_card_undo_goes_on_the_later_same_day_row(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is not installed")
    js = (ROOT / "ace" / "dashboard" / "app.js").read_text()
    m = re.search(r"const newest = new Map\(\);\n(?:\s*//[^\n]*\n)?(\s*E\.forEach\(\(e, i\) => \{.*?\}\);)\n", js)
    assert m, "didCard's newest-row loop not found"
    # load_edits: newest day first, ledger order within a day
    edits = [{"url": "https://x.com/a/", "date": "2026-11-30", "change": "box_added"},
             {"url": "https://x.com/a/", "date": "2026-11-30", "change": "rollback"},
             {"url": "https://x.com/b/", "date": "2026-11-30", "change": "box_added"},
             {"url": "https://x.com/a/", "date": "2026-11-29", "change": "rel_added"}]
    script = f"const E = {json.dumps(edits)}; const newest = new Map();\n{m.group(1)}\nconsole.log(JSON.stringify([...newest]));"
    path = tmp_path / "newest.js"
    path.write_text(script)
    res = subprocess.run([node, str(path)], capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    assert dict(json.loads(res.stdout)) == {"https://x.com/a/": 1, "https://x.com/b/": 2}


def test_empty_dated_export_adds_no_note():
    parsed = associates.parse_text(DAILY_HEADER + "Total,15,1\n", "daily.csv")  # only a total row: nothing to count
    notes: list[str] = []
    assert parsed.report_type == "daily_trends" and not parsed.rows
    assert associates.records_from([parsed], notes) == ([], 0) and notes == []
