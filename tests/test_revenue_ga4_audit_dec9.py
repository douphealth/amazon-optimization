"""Revenue state (missing / stale / measured_zero / measured) through every consumer, and the GA4
attribution audit. The Associates exports in tests/fixtures/associates/ are synthetic (made-up tags'
figures in the column layout ace/associates.py documents): they are not real earnings and are never
copied into data/associates/."""
from __future__ import annotations

import base64
import io
import json
import shutil
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from ace import alerts, associates, dashdata, ga4, ga4audit, health, intelligence, report, score
from ace.config import Config, Site
from ace.data import TagStats

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures" / "associates"
TODAY = date(2026, 12, 9)
SITES = [Site(domain="gearuptofit.com", name="GUTF", tags=["papalex-gutf-20"]),
         Site(domain="plantastichaven.com", name="PH", tags=["papalex-ph-20"]),
         Site(domain="micegoneguide.com", name="MGG", tags=["papalex-mgg-20"]),
         Site(domain="gearuptogrow.com", name="GUTG", tags=["papalex-gutg-20"]),
         Site(domain="affiliatemarketingforsuccess.com", name="AMFS", tags=["papalex-amfs-20"]),
         Site(domain="frenchyfab.com", name="FF", tags=["papalex-ff-20"]),
         Site(domain="mysticaldigits.com", name="MD", tags=["papalex-md-20"]),
         Site(domain="outdoormisting.com", name="OM", tags=[])]
CFG = Config("papalex", "www.amazon.com", SITES, default_tag="papalex-20")


def _xlsx(rows: list[list[str]]) -> bytes:
    """A minimal .xlsx: shared strings for text, numbers as numbers (what Excel writes)."""
    strings: list[str] = []
    cells = []
    for r, row in enumerate(rows, 1):
        out = []
        for c, value in enumerate(row):
            ref = f"{chr(65 + c)}{r}"
            if isinstance(value, (int, float)):
                out.append(f'<c r="{ref}"><v>{value}</v></c>')
            else:
                strings.append(value)
                out.append(f'<c r="{ref}" t="s"><v>{len(strings) - 1}</v></c>')
        cells.append(f'<row r="{r}">{"".join(out)}</row>')
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/sharedStrings.xml", f'<sst {ns}>' + "".join(f"<si><t>{s}</t></si>" for s in strings) + "</sst>")
        z.writestr("xl/worksheets/sheet1.xml", f'<worksheet {ns}><sheetData>{"".join(cells)}</sheetData></worksheet>')
    return buf.getvalue()


MD_XLSX = [["Fee-Tracking ID Summary Report from 2026-11-09 to 2026-12-06"], [],
           ["Tracking Id", "Clicks", "Total Items Ordered", "Total Items Shipped", "Total Revenue($)", "Total Ad Fees($)"],
           ["papalex-md-20", 300, 4, 4, 160.0, 6.4], ["Total", 300, 4, 4, 160.0, 6.4]]


@pytest.fixture
def imported(tmp_path):
    folder = tmp_path / "data" / "associates"
    folder.mkdir(parents=True)
    for f in FIXTURES.iterdir():
        shutil.copy(f, folder / f.name)
    (folder / "Fee-Tracking-md.xlsx").write_bytes(_xlsx(MD_XLSX))
    summary = associates.ingest(folder, now=datetime(2026, 12, 9, tzinfo=timezone.utc))
    return tmp_path, summary


# ---------- ingestion end to end ----------

def test_fixture_exports_ingest_with_every_format(imported):
    _, summary = imported
    tags = summary["tags"]
    gutf = tags["papalex-gutf-20"]
    assert (gutf["clicks"], gutf["earnings"], gutf["items_shipped"], gutf["revenue"]) == (1040, 47.6, 33, 1390.4)  # Total Ad Fees wins
    assert (gutf["earnings_period_start"], gutf["earnings_period_end"]) == ("2026-11-09", "2026-12-06")
    assert tags["papalex-md-20"]["clicks"] == 300 and tags["papalex-md-20"]["earnings"] == 6.4  # the .xlsx export
    assert tags["papalex-amfs-20"]["sources"] == {"clicks": "daily_trends", "items_ordered": "daily_trends"}
    files = {f["file"]: f for f in summary["validation"]["files"]}
    assert files["Fee-Tracking-md.xlsx"]["report_type"] == "tracking_summary"
    assert all(f["rows_skipped"] in ({}, {"total row": 1}) for f in files.values())


def test_revenue_state_per_tracking_id_and_site(imported):
    _, summary = imported
    states = associates.revenue_states(summary, associates.expected_tags(CFG), TODAY)
    t = {k: v["state"] for k, v in states["tags"].items()}
    assert t == {"papalex-gutf-20": "measured", "papalex-ph-20": "measured_zero", "papalex-mgg-20": "measured_zero",
                 "papalex-gutg-20": "missing", "papalex-amfs-20": "missing", "papalex-ff-20": "stale",
                 "papalex-md-20": "measured", "papalex-20": "missing"}
    assert states["tags"]["papalex-ff-20"]["last"] == "measured" and states["tags"]["papalex-ff-20"]["age_days"] == 39
    assert "clicks or orders only" in states["tags"]["papalex-amfs-20"]["reason"]
    s = {d: v["state"] for d, v in states["sites"].items()}
    assert s == {"gearuptofit.com": "measured", "plantastichaven.com": "measured_zero", "micegoneguide.com": "measured_zero",
                 "gearuptogrow.com": "missing", "affiliatemarketingforsuccess.com": "missing", "frenchyfab.com": "stale",
                 "mysticaldigits.com": "measured", "outdoormisting.com": "missing"}  # default_tag papalex-20: no export
    # the same export ten days later: everything it covers is stale, nothing turns into $0
    later = associates.revenue_states(summary, associates.expected_tags(CFG), date(2026, 12, 17))
    assert later["sites"]["gearuptofit.com"]["state"] == "stale" and later["sites"]["plantastichaven.com"]["state"] == "stale"


def test_site_with_some_tags_missing_is_incomplete():
    states = {"a-20": {"state": "measured"}, "b-20": {"state": "missing"}}
    out = associates.site_state(["a-20", "b-20"], states)
    assert out["state"] == "measured" and out["complete"] is False and out["missing_tags"] == ["b-20"]
    assert associates.site_state([], {})["state"] == "missing"


def test_xlsx_date_serials_and_tsv_text(tmp_path):
    rows = [["Fee-DailyTrends report for papalex-md-20"], ["Date", "Clicks", "Total Items Ordered"],
            [46356, 12, 1], [46357, 8, 0]]  # Excel serials for 2026-11-30 and 2026-12-01
    parsed = associates.parse_text(associates.xlsx_text(_xlsx(rows)), "daily.xlsx")
    assert parsed.report_type == "daily_trends" and [r["day"] for r in parsed.rows] == [date(2026, 11, 30), date(2026, 12, 1)]
    assert associates.parse_date("46356") == date(2026, 11, 30) and associates.parse_date("12345") is None


# ---------- defect: a clicks-only tag read as $0 in the value weights ----------

def test_value_weights_never_read_a_missing_earnings_figure_as_zero(imported):
    tmp, _ = imported
    stats = associates.load_tag_stats(tmp / "data" / "associates", write=False, today=TODAY)
    amfs = stats["papalex-amfs-20"]
    assert amfs.clicks == 100 and amfs.state == "missing" and not amfs.current
    w = score.value_weights(CFG, stats)
    # before: TagStats(100 clicks, $0) for a tag with no earnings export gave AMFS a weight of 0
    assert w["affiliatemarketingforsuccess.com"] == 1.0
    assert w["frenchyfab.com"] == 1.0                  # stale: unknown now, not its October EPC
    assert w["plantastichaven.com"] == 0.0             # measured $0 from 120 clicks: a real zero
    assert w["micegoneguide.com"] == 0.0
    assert w["gearuptofit.com"] > 1.0 and w["gearuptogrow.com"] == 1.0


def test_value_weights_skip_stale_and_mixed_report_tags():
    sites = [Site(domain="a.com", name="A", tags=["papalex-a-20"]), Site(domain="b.com", name="B", tags=["papalex-b-20"])]
    cfg = Config("papalex", "www.amazon.com", sites)
    fresh = TagStats(100, 1, 10.0, state="measured")
    assert score.value_weights(cfg, {"papalex-a-20": TagStats(100, 1, 1.0, state="stale"), "papalex-b-20": fresh}) == {"a.com": 1.0, "b.com": 1.0}
    assert score.value_weights(cfg, {"papalex-a-20": TagStats(100, 1, 1.0, state="measured", same_report=False),
                                     "papalex-b-20": fresh})["a.com"] == 1.0


def test_summary_report_shows_missing_earnings_as_not_measured(imported, tmp_path):
    tmp, _ = imported
    stats = associates.load_tag_stats(tmp / "data" / "associates", write=False, today=TODAY)
    out = tmp_path / "rep"
    out.mkdir()
    report.write_summary(out, CFG, [], {}, {}, stats)
    text = (out / "summary.md").read_text()
    line = next(l for l in text.splitlines() if "papalex-amfs-20" in l)
    assert "| missing |" in line and "not measured" in line and "$0.00" not in line
    assert "| measured zero |" in next(l for l in text.splitlines() if "papalex-ph-20" in l)


# ---------- intelligence, dashboard, health, alerts ----------

def test_intelligence_epc_uses_states(imported):
    tmp, _ = imported
    loaded = dashdata.load_associates_summary(tmp / "data" / "associates" / "summary.json")
    assert loaded["tags"]["papalex-ff-20"]["earnings_period_end"] == "2026-10-31"
    epc, reason = intelligence.associates_epc(loaded, ["papalex-ff-20"], TODAY)
    assert epc is None and "stale" in reason  # before: its October EPC counted as current
    assert intelligence.associates_epc(loaded, ["papalex-ff-20"])[0] == round(3.84 / 210, 4)  # no date: not judged
    assert intelligence.associates_epc(loaded, ["papalex-ph-20"], TODAY) == (0.0, "Measured Associates earnings per click")
    assert intelligence.associates_epc(loaded, ["papalex-amfs-20"], TODAY)[0] is None
    sites = [{"domain": s.domain, "expected_tags": s.tags, "revenue_tags": s.tags or ["papalex-20"]} for s in SITES]
    rows = [{"site": s.domain, "url": f"https://{s.domain}/a/", "status": "200"} for s in SITES]
    out = intelligence.build(rows, sites, associates=loaded, today=TODAY)
    by = out["revenue"]["epc_by_site"]
    assert by["frenchyfab.com"]["state"] == "stale" and by["frenchyfab.com"]["epc"] is None
    assert by["plantastichaven.com"]["state"] == "measured_zero" and by["plantastichaven.com"]["epc"] == 0.0
    assert by["gearuptogrow.com"]["state"] == "missing" and by["gearuptogrow.com"]["epc"] is None
    assert out["revenue"]["states"]["counts"] == {"measured": 2, "measured_zero": 2, "missing": 3, "stale": 1}


def test_alerts_and_health_carry_states_without_amounts(imported):
    tmp, summary = imported
    found = alerts.revenue_alerts(CFG, tmp / "data", TODAY)
    [a] = found
    assert a.key == "revenue-data" and a.severity == "warning"  # frenchyfab is stale
    assert "frenchyfab.com: **stale**" in a.body and "gearuptogrow.com: **missing**" in a.body
    assert "gearuptofit.com" not in a.body and "$" not in a.body.replace("$0", "")  # no amounts
    # nothing imported: a standing blocker, never silence (Dec 13: it used to return nothing)
    [none] = alerts.revenue_alerts(CFG, tmp / "nothing", TODAY)
    assert none.key == "revenue-data" and none.severity == "warning" and "no Associates reports imported" in none.title
    (tmp / "broken" / "associates").mkdir(parents=True)
    (tmp / "broken" / "associates" / "summary.json").write_text("{not json")
    [broken] = alerts.revenue_alerts(CFG, tmp / "broken", TODAY)
    assert "cannot be read" in broken.body
    states = associates.revenue_states(summary, associates.expected_tags(CFG), TODAY)
    h = health.build({"pull": "success"}, "Weekly", "schedule", data_root=tmp / "data", revenue=states)
    assert h["revenue"]["sites"]["frenchyfab.com"] == "stale" and h["revenue"]["tags"]["papalex-amfs-20"] == "missing"
    assert "revenue state per site: 2 measured, 2 measured_zero, 3 missing, 1 stale" in health.summarize(h)


def test_alerts_compute_checks_revenue_scope(imported):
    tmp, _ = imported
    found, checked = alerts.compute(CFG, data_root=tmp / "data", reports_root=tmp / "reports",
                                    now=datetime(2026, 12, 9, 12, tzinfo=timezone.utc), workflows=tmp)
    assert "revenue-data" in checked and any(a.key == "revenue-data" for a in found)


# ---------- GA4: defect, a tag hidden in a base64 data: script ----------

def test_live_tags_read_a_gtag_config_inside_a_data_uri_script():
    inline = "window.dataLayer=window.dataLayer||[];gtag('config','G-00DTGKCX5E');var s='https://www.googletagmanager.com/gtag/js?id=G-00DTGKCX5E'"
    html = f'<html><script src="data:text/javascript;base64,{base64.b64encode(inline.encode()).decode()}" defer></script></html>'

    class Resp:
        status_code, text = 200, html
    tags = ga4.live_tags("example.com", get=lambda *a, **k: Resp())
    assert tags["ga"] == ["G-00DTGKCX5E"]  # before: [], and the pull noted "no Google Analytics tag"


# ---------- GA4 audit ----------

class FakeSession:
    """Answers the Admin and Data API calls the audit makes from canned tables."""

    def __init__(self, events, clicks, affiliate=None, minutes=None, click_minutes=None, custom=(), em=None):
        self.events, self.clicks, self.affiliate = events, clicks, affiliate or {}
        self.minutes, self.click_minutes, self.custom, self.em = minutes or [], click_minutes or [], custom, em

    def get(self, url, params=None, timeout=None):
        if url.endswith("/accountSummaries"):
            body = {"accountSummaries": [{"propertySummaries": [{"property": "properties/1", "displayName": "P"}]}]}
        elif url.endswith("/dataStreams"):
            body = {"dataStreams": [{"name": "properties/1/dataStreams/9", "webStreamData": {"measurementId": "G-AAAA1111", "defaultUri": "https://x"}}]}
        elif url.endswith("/enhancedMeasurementSettings"):
            body = self.em if self.em is not None else {"streamEnabled": True, "scrollsEnabled": True, "outboundClicksEnabled": True}
        elif url.endswith("/metadata"):
            body = {"dimensions": [{"apiName": c, "customDefinition": True} for c in self.custom]}
        else:
            raise AssertionError(url)
        return _Resp(body)

    def post(self, url, json=None, timeout=None):
        dims = [d["name"] for d in json.get("dimensions", [])]
        names = _event_names(json.get("dimensionFilter"))
        if not dims:
            rows = [["500"]]
        elif dims == ["eventName"]:
            rows = [[k, str(v)] for k, v in self.events.items()]
        elif dims == ["linkDomain"] and names == ["click"]:
            rows = [[k, str(v)] for k, v in self.clicks.items()]
        elif dims == ["pagePath", "dateHourMinute", "linkDomain"]:
            rows = [list(r) for r in self.click_minutes]
        elif dims == ["pagePath", "dateHourMinute"]:
            rows = [list(r) for r in self.minutes]
        elif dims == ["linkDomain", "linkUrl"]:
            rows = [["", "", str(self.events.get(names[0], 0))]]
        elif len(dims) == 1 and dims[0].startswith("customEvent:"):
            rows = [[v, str(n)] for v, n in self.affiliate.get(dims[0], {}).items()]
        else:
            raise AssertionError(dims)
        return _Resp({"rows": [{"dimensionValues": [{"value": v} for v in r[:len(dims)]], "metricValues": [{"value": r[-1]}]} for r in rows],
                      "rowCount": len(rows)})


class _Resp:
    def __init__(self, body, status=200):
        self.body, self.status_code, self.ok = body, status, status == 200

    def json(self):
        return self.body

    def raise_for_status(self):
        pass


def _event_names(f):
    if not f:
        return []
    for e in (f.get("andGroup") or {}).get("expressions", [f]):
        flt = e.get("filter") or {}
        if flt.get("fieldName") == "eventName":
            return flt.get("inListFilter", {}).get("values") or [flt.get("stringFilter", {}).get("value")]
    return []


def _page(html):
    class Resp:
        status_code, text = 200, html

    class Blocked:  # googletagmanager.com is not reachable from the test (nor from this sandbox)
        status_code, text = 403, ""
    return lambda url, *a, **k: Blocked() if "googletagmanager.com" in url else Resp()


AFFILIATE_SCRIPT = ("<script>function p(a){return {affiliate_host:h, affiliate_url:a.href, event_label:a.href}}"
                    "window.gtag('event','affiliate_click', p(a));</script>")


def test_inventory_reads_enhanced_measurement_switches_off_as_false():
    props, complete = ga4audit.inventory(FakeSession({}, {}, em={"scrollsEnabled": True, "outboundClicksEnabled": True}))
    [stream] = props["1"]["streams"]
    assert complete and stream["enhanced"]["stream_enabled"] is False and stream["enhanced"]["outbound_clicks"] is True


def test_audit_micegoneguide_like_site(tmp_path):
    """Enhanced measurement off, no click/scroll events, 4 affiliate_click without any link: not attributable."""
    session = FakeSession({"page_view": 1326, "affiliate_click": 4}, {},
                          minutes=[("/mouse-proofing/", "202611190140", "1")], em={"scrollsEnabled": True, "outboundClicksEnabled": True})
    props, complete = ga4audit.inventory(session)
    site = Site(domain="example.com", name="E", ga4_properties=["1"])
    html = '<script src="https://www.googletagmanager.com/gtag/js?id=G-AAAA1111"></script>' + AFFILIATE_SCRIPT
    entry = ga4audit.audit_site(site, props, complete, session, date(2026, 11, 10), date(2026, 12, 7), _page(html), tmp_path)
    codes = {f["code"]: f for f in entry["findings"]}
    assert set(codes) == {"enhanced_measurement_off", "affiliate_not_attributable"}
    assert "0 click and 0 scroll events" in codes["enhanced_measurement_off"]["fact"]
    assert "affiliate_host" in codes["affiliate_not_attributable"]["fix"] and "Custom definitions" in codes["affiliate_not_attributable"]["fix"]
    assert entry["events"]["affiliate"]["affiliate_click"]["amazon"] is None
    assert all(f["fix"] or f["severity"] == "good" for f in entry["findings"] if f["severity"] != "info")


def test_audit_counts_amazon_vs_other_and_flags_double_counting(tmp_path):
    session = FakeSession({"page_view": 15000, "click": 95, "scroll": 1600, "affiliate_click": 7},
                          {"amazon.com": 93, "linkz.ai": 1, "niddk.nih.gov": 1},
                          minutes=[("/a/", "202611181532", "1"), ("/b/", "202611180457", "1")],
                          click_minutes=[("/a/", "202611181532", "amazon.com", "3")],
                          custom=["customEvent:event_label"], affiliate={"customEvent:event_label": {"(not set)": 7}})
    props, complete = ga4audit.inventory(session)
    site = Site(domain="example.com", name="E", ga4_properties=["1"])
    html = '<script>(function(){var x="GTM-PFNB895"})()</script>' + AFFILIATE_SCRIPT
    entry = ga4audit.audit_site(site, props, complete, session, date(2026, 11, 10), date(2026, 12, 7), _page(html), tmp_path)
    assert entry["events"]["outbound"] == {"click_events": 95, "amazon": 93, "non_amazon": 2,
                                           "by_domain": {"amazon.com": 93, "linkz.ai": 1, "niddk.nih.gov": 1}}
    aff = entry["events"]["affiliate"]["affiliate_click"]
    assert (aff["same_minute_as_click"], aff["same_minute_as_amazon_click"]) == (1, 1)
    codes = {f["code"]: f for f in entry["findings"]}
    assert {"outbound_clicks", "affiliate_not_attributable", "possible_double_count", "gtm_not_verified"} <= set(codes)
    assert "Tag Manager" in codes["affiliate_not_attributable"]["fix"]  # registered but empty: GTM drops the params
    assert "never adds the two" in codes["possible_double_count"]["fact"]


def test_audit_duplicate_and_unreadable_tags_and_no_analytics(tmp_path):
    session = FakeSession({"page_view": 400, "click": 1, "scroll": 42}, {"vcahospitals.com": 1})
    props, complete = ga4audit.inventory(session)
    html = "<script>gtag('config','G-BBBB2222');gtag('config','G-AAAA1111')</script>"
    entry = ga4audit.audit_site(Site(domain="example.com", name="E"), props, complete, session,
                                date(2026, 11, 10), date(2026, 12, 7), _page(html), tmp_path)
    codes = [f["code"] for f in entry["findings"]]
    assert "duplicate_tags" in codes and "tag_unreadable" in codes and entry["property"]["id"] == "1"
    none = ga4audit.audit_site(Site(domain="example.com", name="E"), {}, True, session,
                               date(2026, 11, 10), date(2026, 12, 7), _page("<html></html>"), tmp_path)
    assert [f["code"] for f in none["findings"]] == ["no_analytics"] and none.get("events") is None


def test_inaccessible_property_is_named(tmp_path):
    class Denied(FakeSession):
        def post(self, url, json=None, timeout=None):
            if "/properties/2:" in url:
                return _Resp({}, 403)
            return super().post(url, json, timeout)
    session = Denied({"page_view": 10}, {})
    props, complete = ga4audit.inventory(session)
    entry = ga4audit.audit_site(Site(domain="example.com", name="E", ga4_properties=["1", "2"]), props, complete, session,
                                date(2026, 11, 10), date(2026, 12, 7), _page("<html></html>"), tmp_path)
    assert [(p["id"], p["accessible"]) for p in entry["properties_checked"]] == [("1", True), ("2", False)]
    assert any(f["code"] == "property_not_readable" and "2" in f["fact"] for f in entry["findings"])


def test_committed_audit_is_wired_into_dashboard_data():
    audit = json.loads((ROOT / "data" / "ga4" / "audit.json").read_text())
    assert set(audit["sites"]) == {s["domain"] for s in __import__("yaml").safe_load((ROOT / "sites.yaml").read_text())["sites"]}
    for domain, entry in audit["sites"].items():
        for f in entry["findings"]:
            assert f["code"] and f["fact"] and (f["fix"] or f["severity"] in ("good", "info")), (domain, f)
    loaded = dashdata.load_ga4_audit(ROOT / "data" / "ga4" / "audit.json")
    assert set(loaded) == set(audit["sites"]) and all("findings" in v for v in loaded.values())
    text = json.dumps(audit)
    assert "private_key" not in text and "client_email" not in text and "iam.gserviceaccount.com" not in text
