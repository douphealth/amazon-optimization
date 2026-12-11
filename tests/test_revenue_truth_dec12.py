"""Revenue truth (Dec 12 audit): each test pins one defect in the Associates -> EPC -> ranking path.

A missing figure stays unknown, a refund stays negative, a foreign or non-US export is never summed as
USD, a shared tracking ID's EPC is never labelled as one site's measurement, and a tracking ID that only
a file name gives is not taken as registered."""
import shutil
from datetime import date
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from ace import associates as A, intelligence as I, reconcile as R, score as S, value as V
from ace.data import TagStats

TODAY = date(2026, 12, 11)
H = "Tracking ID,Clicks,Items Ordered,Items Shipped,Revenue($),Ad Fees($)\n"
E = "Name,ASIN,Tracking ID,Date Shipped,Price($),Items Shipped,Returns,Revenue($),Ad Fees($)\n"


def summary(title, rows, header=H):
    return f"{title}\n{header}" + "".join(rows)


@pytest.mark.parametrize("raw", ["-$1.20", "$-1.20", "−$1.20", "($1.20)", "$(1.20)", "1.20-"])
def test_every_refund_notation_reads_negative(raw):
    assert A.number(raw) == -1.2


@pytest.mark.parametrize("raw,want", [("1,234.56", 1234.56), ("$0.00", 0.0), ("-", 0.0), ("", 0.0)])
def test_ordinary_amounts_keep_their_value(raw, want):
    assert A.number(raw) == want


def test_a_non_us_tracking_id_is_never_summed_as_usd():
    p = A.parse_text(summary("Fee-Tracking report from 2026-12-01 to 2026-12-07",
                             ["papalex-21,100,2,2,40.00,2.00\n"]), "uk.csv")
    assert p.rows == []
    assert p.skipped.get("non-US tracking ID") == 1


def test_a_lowercase_currency_in_a_money_header_refuses_the_export():
    text = summary("Fee-Tracking report from 2026-12-01 to 2026-12-07", ["papalex-20,100,2,2,40.00,2.00\n"])
    p = A.parse_text(text.replace("Ad Fees($)", "Ad Fees (gbp)"), "x.csv")
    assert p.report_type is None and p.currency == "GBP"


def test_report_words_in_a_file_name_are_not_read_as_the_tracking_id():
    p = A.parse_text("Fee-DailyTrends report from 2026-12-01 to 2026-12-02\nDate,Clicks,Total Items Ordered\n"
                     "2026-12-01,5,0\n", "Fee-DailyTrends-papalex-amfs-20.csv")
    assert p.rows[0]["tag"] == "papalex-amfs-20"


def test_an_export_without_an_earnings_column_leaves_earnings_unknown(tmp_path):
    (tmp_path / "t.csv").write_text("Tracking report from 2026-12-01 to 2026-12-07\nTracking ID,Clicks,Items Ordered\n"
                                    "papalex-ff-20,100,2\nTotal,100,2\n")
    t = A.ingest(tmp_path, write=False)["tags"]["papalex-ff-20"]
    assert "earnings" not in t["sources"]
    assert A.tag_state(t, TODAY)["state"] == "missing"  # unknown, never a measured $0


def test_a_newer_earnings_report_beats_an_older_summary(tmp_path):
    (tmp_path / "a.csv").write_text(summary("Fee-Tracking report from 2026-08-01 to 2026-08-31",
                                            ["papalex-md-20,100,1,1,30.00,1.20\n"]))
    (tmp_path / "e.csv").write_text("Fee-Earnings report from 2026-12-01 to 2026-12-09\n" + E
                                    + "X,B000000001,papalex-md-20,2026-12-05,50.00,2,0,100.00,4.00\n")
    t = A.ingest(tmp_path, write=False)["tags"]["papalex-md-20"]
    assert t["sources"]["earnings"] == "earnings" and t["earnings"] == 4.0
    assert A.tag_state(t, TODAY)["state"] == "measured"


def test_an_old_good_month_does_not_hide_a_current_zero(tmp_path):
    (tmp_path / "a.csv").write_text(summary("Fee-Tracking report from 2026-09-01 to 2026-09-30",
                                            ["papalex-ff-20,500,10,10,300.00,12.00\n"]))
    (tmp_path / "b.csv").write_text(summary("Fee-Tracking report from 2026-12-01 to 2026-12-07",
                                            ["papalex-ff-20,80,0,0,0.00,0.00\n"]))
    st = A.tag_state(A.ingest(tmp_path, write=False)["tags"]["papalex-ff-20"], TODAY)
    assert st["state"] == "measured_zero"
    assert st["earnings_recent"] == 0.0


def test_returns_without_a_returns_column_are_unknown_not_zero(tmp_path):
    (tmp_path / "t.csv").write_text("Tracking report from 2026-12-01 to 2026-12-07\n"
                                    "Tracking ID,Clicks,Items Shipped,Ad Fees($)\npapalex-ff-20,100,2,2.00\n")
    s = A.ingest(tmp_path, write=False)
    assert "items_returned" not in s["tags"]["papalex-ff-20"]["sources"]
    r = R.reconcile(s, {"frenchyfab.com": {"papalex-ff-20"}}, tmp_path / "out")
    assert r["units"][0]["periods"][0]["items_returned"] is None


def test_reimport_keeps_what_each_export_could_say(tmp_path):
    (tmp_path / "t.csv").write_text("Tracking report from 2026-12-01 to 2026-12-07\nTracking ID,Clicks,Items Ordered\n"
                                    "papalex-ff-20,100,2\nTotal,100,2\n")
    first = A.ingest(tmp_path, write=True)["tags"]["papalex-ff-20"]
    again = A.ingest(tmp_path, write=True)["tags"]["papalex-ff-20"]  # the export now sits in raw/: records only
    assert first == again
    assert "earnings" not in again["sources"]


def test_a_tracking_id_only_a_file_name_gives_is_not_confirmed(tmp_path):
    (tmp_path / "DailyTrends-papalex-typo-20.csv").write_text(
        "Daily Trends report from 2026-12-01 to 2026-12-02\nDate,Clicks,Items Ordered\n2026-12-01,5,0\n2026-12-02,6,0\n")
    s = A.ingest(tmp_path, write=False)
    assert A.registration(s, ["papalex-typo-20"])["papalex-typo-20"]["status"] == "unconfirmed"


def test_a_tracking_id_the_report_lists_is_confirmed(tmp_path):
    (tmp_path / "t.csv").write_text(summary("Fee-Tracking report from 2026-12-01 to 2026-12-07",
                                            ["papalex-ff-20,100,2,2,40.00,2.00\n"]))
    s = A.ingest(tmp_path, write=False)
    assert A.registration(s, ["papalex-ff-20"])["papalex-ff-20"]["status"] == "confirmed"


def test_net_refunds_never_give_a_negative_ranking_weight():
    st = {"a-20": TagStats(clicks=200, earnings=20.0, state="measured"),
          "b-20": TagStats(clicks=200, earnings=-6.0, state="measured_zero")}
    w = V.epc_weights(V.smoothed_epc(st, {"a.com": ["a-20"], "b.com": ["b-20"]}))
    assert w["b.com"] >= 0 and w["a.com"] > w["b.com"]
    cfg = NS(sites=[NS(domain="a.com", tags=["a-20"]), NS(domain="b.com", tags=["b-20"])], default_tag="")
    sw = S.value_weights(cfg, st)
    assert sw["b.com"] >= 0 and sw["a.com"] > sw["b.com"]


SUMM = {"tags": {t: {"sources": {"clicks": "tracking_summary", "earnings": "tracking_summary"}, "clicks": c,
                     "earnings": e, "period_start": "2026-12-01", "period_end": "2026-12-07",
                     "earnings_period_end": "2026-12-07"}
                 for t, c, e in (("papalex-20", 400, 20.0), ("papalex-ff-20", 100, 1.0))}}


def test_a_shared_tracking_ids_epc_is_labelled_pooled_not_measured():
    epc, reason = I.associates_epc(SUMM, ["papalex-20"], "2026-12-11", shared={"papalex-20"})
    assert epc == 0.05 and reason.startswith("Pooled")


def test_an_epc_missing_some_of_the_sites_ids_is_labelled_partial():
    epc, reason = I.associates_epc(SUMM, ["papalex-ff-20", "papalex-ffx-20"], "2026-12-11")
    assert epc == 0.01 and reason.startswith("Partial") and "papalex-ffx-20" in reason


def test_a_sites_own_complete_epc_is_measured():
    assert I.associates_epc(SUMM, ["papalex-ff-20"], "2026-12-11") == (0.01, "Measured Associates earnings per click")
