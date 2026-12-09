"""Monetization intelligence, Dec 3: calibrated CTR, SEO exclusions, coverage, freshness,
confidence, GA4 coverage, affiliate-click ranking, Associates EPC and lift links."""
import json
from datetime import date

from ace import dashdata, intelligence


def row(**over):
    return {"site": "example.com", "url": "https://example.com/a/", "status": "200",
            "commercial_intent": "1", "amazon_links": "0", **over}


def gsc(url, impressions, clicks, position, **over):
    return row(url=url, gsc_impressions=str(impressions), gsc_clicks=str(clicks), gsc_position=str(position), **over)


GA_OK = {"domain": "example.com", "has_ga": True, "expected_tags": ["ex-20"],
         "ga": {"property": "1", "sessions": 1000, "amazon_clicks": 20, "start": "2026-11-03", "end": "2026-11-30"}}


# ---------- 1. calibration ----------

def test_calibration_pools_observed_ctr_and_caps_target():
    rows = [gsc(f"https://example.com/{k}/", 1000, 20, 4.2) for k in range(5)]
    table = intelligence.calibrate(rows)
    cell = next(c for c in table if c["source"] == "Google" and c["bucket"] == "4-4.9")
    assert cell["impressions"] == 5000 and cell["clicks"] == 100 and cell["observed"] == 0.02 and not cell["thin"]
    upper = intelligence.wilson_upper(100, 5000)
    # shrinkage toward the 8% default curve is capped by the evidence: never above the 95% upper bound
    assert cell["used"] <= round(upper, 4) + 1e-9 and cell["used"] < cell["prior"]
    empty = next(c for c in table if c["source"] == "Bing" and c["bucket"] == "4-4.9")
    assert empty["used"] is None and empty["observed"] is None and empty["impressions"] == 0


def test_thin_bucket_is_shrunk_toward_curve_but_bounded():
    table = intelligence.calibrate([gsc("https://example.com/x/", 120, 1, 3.5)])
    cell = next(c for c in table if c["source"] == "Google" and c["bucket"] == "3-3.9")
    assert cell["thin"] and cell["observed"] < cell["used"] <= round(intelligence.wilson_upper(1, 120), 4) + 1e-9


def test_targets_use_calibration_not_fixed_curve():
    rows = [gsc(f"https://example.com/{k}/", 1000, 10, 4) for k in range(4)] + [gsc("https://example.com/low/", 1000, 0, 4)]
    out = intelligence.build(rows, [{"domain": "example.com"}])
    used = next(c for c in out["calibration"]["table"] if c["source"] == "Google" and c["bucket"] == "4-4.9")["used"]
    low = next(e for e in out["leaders"]["ctr"] if e["url"].endswith("/low/"))
    assert low["sources"][0]["target_ctr"] == used and low["incremental_search_clicks"] == round(1000 * used, 1)
    assert used < 0.08  # the fixed curve would have asked for 80 clicks at position 4
    # no evidence in a bucket: no target at all rather than the default curve
    assert intelligence.ctr_opportunities(gsc("https://example.com/z/", 500, 0, 2), out["calibration"]["table"]) == []


# ---------- 2. exclusions ----------

def test_intentionally_nonindexable_pages_are_not_seo_recovery():
    demand = dict(issues="demand_page_not_in_google", google_verdict="NEUTRAL", bing_clicks="30", bing_impressions="400")
    rows = [gsc("https://example.com/ok/", 1000, 0, 4, **demand),
            gsc("https://example.com/tag/x/", 1000, 0, 4, **demand),
            gsc("https://example.com/app/tool/", 1000, 0, 4, **demand),
            gsc("https://example.com/canon/", 1000, 0, 4, **{**demand, "issues": "canonical_elsewhere demand_page_not_in_google"}),
            gsc("https://example.com/gone/", 1000, 0, 4, **{**demand, "issues": "http_410 demand_page_not_in_google"})]
    noindexed = gsc("https://example.com/tag/y/", 1000, 0, 4, **{**demand, "issues": "noindex demand_page_not_in_google"})
    settings = intelligence.site_settings(None, {"example.com": {"noindex_ok": "^/tag/", "skip_fix": "^/app/"}})
    out = intelligence.build(rows + [noindexed], [{"domain": "example.com"}], settings=settings)
    # Only a non-indexable code excludes a page. noindex_ok says noindex is acceptable there (the noindex
    # code already covers it), so an indexable /tag/ page stays SEO work; skip_fix is not "never indexed".
    assert {e["url"].split("/")[3] for e in out["leaders"]["indexation"]} == {"ok", "tag", "app"}
    assert {e["url"].split("/")[3] for e in out["leaders"]["ctr"]} == {"ok", "tag", "app"}
    assert all("/y/" not in e["url"] for k in ("ctr", "indexation") for e in out["leaders"][k])
    app = [e for k in ("ctr", "indexation") for e in out["leaders"][k] if "/app/" in e["url"]]
    assert len(app) == 2 and all("edit outside WordPress" in e["detail"] for e in app)
    bad = intelligence.site_settings(None, {"example.com": {"noindex_ok": "(["}})  # broken regex never crashes
    assert intelligence.build(rows[:1], [{"domain": "example.com"}], settings=bad)["portfolio"]["counts"]["indexation"] == 1


def test_site_settings_prefers_loaded_config():
    class Site:
        noindex_ok, skip_fix = "^/a/", ""
    out = intelligence.site_settings({"example.com": Site()}, {"example.com": {"noindex_ok": "^/b/", "skip_fix": "^/c/"}})
    assert out == {"example.com": {"noindex_ok": "^/a/", "skip_fix": "^/c/"}}


# ---------- 3. coverage ----------

def test_unknown_metrics_are_excluded_not_zero():
    rows = [row(url="https://example.com/a/", amazon_links="1"),  # no search, sessions or depth
            row(url="https://example.com/b/", amazon_links="1", first_link_depth="0.1", gsc_clicks="5",
                gsc_impressions="50", gsc_position="20")]
    out = intelligence.build(rows, [{"domain": "example.com"}])
    portfolio = out["portfolio"]
    assert portfolio["pillars"]["placement"]["coverage"] == {"measured": 1, "total": 2, "ratio": 0.5}
    assert portfolio["pillars"]["placement"]["score"] == 100
    assert portfolio["coverage"]["ctr"]["measured"] == 1 and portfolio["coverage"]["ctr"]["total"] == 2
    assert portfolio["coverage"]["commercial"]["measured"] == 1
    none = intelligence.build([row(amazon_links="1")], [{"domain": "example.com"}])["portfolio"]
    assert none["ctr_clicks"] is None and none["bing_clicks"] is None and none["pillars"]["ctr"]["score"] is None


# ---------- 4. freshness, GA4 coverage ----------

def test_freshness_reports_age_staleness_and_degraded_pulls():
    sites = [{"domain": "example.com", "gsc_window": {"end": "2026-11-29"}, "bing_window": {"end": "2026-11-10"},
              "ga": {"end": "2026-11-30"}, "inspected_at": "2026-12-01T05:00:00"}]
    pull = {"sources": {"gsc": "problems: [other.com] timed out", "bing": "ok", "ga4": "failed: auth"}}
    fresh = intelligence.freshness(sites, pull, "2026-12-02", None, date(2026, 12, 3))
    src = fresh["sources"]
    assert src["gsc"] == {"last_date": "2026-11-29", "age_days": 4, "stale": False, "pull": "problems: [other.com] timed out", "degraded": True}
    assert src["bing"]["stale"] is True and src["bing"]["age_days"] == 23
    assert src["associates"] == {"last_date": None, "age_days": None, "stale": None, "pull": None, "degraded": False}
    assert src["audit"]["age_days"] == 1 and src["inspect"]["last_date"] == "2026-12-01"
    assert not intelligence.stale_for(fresh, "gsc", "example.com") and intelligence.stale_for(fresh, "gsc", "other.com")
    assert intelligence.stale_for(fresh, "ga4", "example.com") and intelligence.stale_for(fresh, "bing", "example.com")


def test_ga_status_distinguishes_unmeasured_events_from_failure():
    rows = [row(ga_sessions="40")]
    no_events = intelligence.ga_status({"domain": "example.com", "ga": {"property": "1", "sessions": 900, "amazon_clicks": 0}}, rows)
    assert no_events["status"] == "events_not_measured" and no_events["rate"] is None
    assert "not a conversion failure" in no_events["reason"]
    assert no_events["pages_with_sessions"] == 1 and no_events["loaded_pages"] == 1
    measured = intelligence.ga_status(GA_OK, rows)
    assert measured["status"] == "measured" and measured["rate"] == 0.02
    assert intelligence.ga_status({"domain": "example.com"}, rows)["status"] == "not_configured"
    flagged = {**GA_OK, "ga": {**GA_OK["ga"], "flags": ["ga_unreliable"]}}
    assert intelligence.ga_status(flagged, rows)["status"] == "unreliable"
    alerted = intelligence.ga_status(GA_OK, rows, frozenset({"ga4-organic:example.com"}))
    assert alerted["status"] == "unreliable" and alerted["rate"] is None


def test_site_with_wrong_property_is_ga_unknown_via_alerts(tmp_path):
    (tmp_path / "alerts.json").write_text(json.dumps({"alerts": [{"key": "ga4-organic:example.com", "severity": "warning",
                                                                  "title": "Analytics records no organic visits"}]}))
    alerts = dashdata.load_alerts(tmp_path)
    out = intelligence.build([gsc("https://example.com/a/", 1000, 0, 4, ga_sessions="50")], [GA_OK], alerts=alerts)
    ga = out["ga"][0]
    assert ga["status"] == "unreliable" and ga["rate"] is None
    assert out["leaders"]["ctr"][0]["affiliate_clicks"] is None
    assert "GA4 unknown" in out["leaders"]["ctr"][0]["affiliate_clicks_reason"]


# ---------- 5. ranking, revenue, confidence ----------

def test_ranked_by_affiliate_clicks_and_revenue_null_without_associates():
    sites = [GA_OK, {"domain": "other.com", "ga": {"property": "2", "sessions": 500, "amazon_clicks": 0}}]
    rows = [gsc("https://example.com/a/", 3000, 0, 4), gsc("https://example.com/b/", 1000, 0, 4),
            {**gsc("https://other.com/c/", 9000, 0, 4), "site": "other.com"}]
    out = intelligence.build(rows, sites)
    leaders = out["leaders"]["ctr"]
    assert [e["url"] for e in leaders] == ["https://example.com/a/", "https://example.com/b/", "https://other.com/c/"]
    top = leaders[0]
    assert top["affiliate_clicks"] == round(top["incremental_search_clicks"] * 0.02, 2)
    assert top["affiliate_clicks_basis"] == "incremental (modeled)"
    assert top["revenue"] is None and top["revenue_reason"] == "No Associates earnings imported"
    assert top["effort"] == "small" and top["risk"] == "low" and top["attribution"]["basis"] == "modeled"
    assert top["value"] == top["incremental_search_clicks"]  # value stays backward compatible
    other = leaders[-1]
    assert other["affiliate_clicks"] is None and other["confidence"] != "high"
    assert "not measured: affiliate clicks" in other["confidence_reasons"]
    assert {k: out["revenue"][k] for k in ("measured", "reason")} == {"measured": False, "reason": "No Associates earnings imported"}
    assert {d: (v["epc"], v["reason"], v["state"]) for d, v in out["revenue"]["epc_by_site"].items()} == {
        "example.com": (None, "No Associates earnings imported", "missing"),
        "other.com": (None, "No Associates earnings imported", "missing")}
    assert out["revenue"]["states"]["counts"] == {"missing": 2}  # no tracking IDs, no exports: missing, never $0
    assert out["levers"]["ctr"]["revenue"] is None and out["levers"]["ctr"]["affiliate_clicks_measured"] == 2


def test_revenue_only_from_measured_associates_epc(tmp_path):
    summary = {"tags": {"ex-20": {"clicks": 200, "earnings": 50, "items_shipped": 3,
                                  "sources": {"clicks": "tracking_summary", "earnings": "tracking_summary"},
                                  "period_start": "2026-11-01", "period_end": "2026-11-30"},
                        "no-earn-20": {"clicks": 10, "earnings": 0, "sources": {"clicks": "daily_trends"}}}}
    (tmp_path / "summary.json").write_text(json.dumps(summary))
    loaded = dashdata.load_associates_summary(tmp_path / "summary.json")
    assert set(loaded["tags"]["ex-20"]) == {"sources", "period_start", "period_end", "clicks", "earnings"}
    assert dashdata.load_associates_summary(tmp_path / "missing.json") is None
    assert intelligence.associates_epc(loaded, ["ex-20"]) == (0.25, "Measured Associates earnings per click")
    assert intelligence.associates_epc(loaded, ["no-earn-20"])[0] is None
    out = intelligence.build([gsc("https://example.com/a/", 3000, 0, 4)], [GA_OK], associates=loaded,
                             report_date="2026-12-02", today=date(2026, 12, 3))
    top = out["leaders"]["ctr"][0]
    assert top["revenue"] == round(top["affiliate_clicks"] * 0.25, 2) and out["revenue"]["measured"]
    assert out["freshness"]["sources"]["associates"]["last_date"] == "2026-11-30"


def test_confidence_drops_with_stale_source_and_thin_bucket():
    rows = [gsc(f"https://example.com/{k}/", 2000, 40, 4) for k in range(3)] + [gsc("https://example.com/z/", 2000, 0, 4)]
    fresh_out = intelligence.build(rows, [GA_OK], pull_status={"sources": {"gsc": "ok"}}, today=date(2026, 12, 3))
    assert fresh_out["leaders"]["ctr"][0]["confidence"] == "high"
    stale_site = {**GA_OK, "gsc_window": {"end": "2026-10-01"}}
    stale_out = intelligence.build(rows, [stale_site], today=date(2026, 12, 3))
    entry = stale_out["leaders"]["ctr"][0]
    assert entry["confidence"] == "medium" and any("stale" in r for r in entry["confidence_reasons"])


def test_tracking_clicks_at_stake_only_when_measured():
    rows = [row(url="https://example.com/a/", issues="foreign_tag", amazon_links="2", ga_amazon_clicks="7", gsc_clicks="3"),
            row(url="https://example.com/b/", issues="foreign_tag", amazon_links="2", gsc_clicks="90")]
    out = intelligence.build(rows, [GA_OK])
    first, second = out["leaders"]["tracking"]
    assert first["url"].endswith("/a/") and first["affiliate_clicks"] == 7 and first["affiliate_clicks_basis"] == "at stake (measured)"
    assert second["affiliate_clicks"] is None and second["revenue"] is None


# ---------- 6. lift links ----------

def test_opportunities_link_to_lift_engine_status():
    lift = {"edits": [{"url": "https://www.example.com/a", "date": "2026-11-20", "change": "box_added", "status": "no_change",
                       "windows": {"7": {"metric": "search_clicks", "before": 10, "after": 11, "ratio": 1.1, "status": "no_change"}}},
                      {"url": "https://example.com/a/", "date": "2026-11-01", "change": "link_fixed", "status": "improved", "windows": {}}]}
    out = intelligence.build([gsc("https://example.com/a/", 1000, 0, 4)], [GA_OK], lift=lift)
    entry = out["leaders"]["ctr"][0]
    assert entry["lift"]["edits"] == 2 and entry["lift"]["status"] == "no_change" and entry["lift"]["date"] == "2026-11-20"
    assert entry["lift"]["window"] == {"days": 7, "metric": "search_clicks", "before": 10, "after": 11, "ratio": 1.1, "status": "no_change"}
    measurement = out["levers"]["ctr"]["measurement"]
    assert measurement["metric"] == "search_clicks" and measurement["windows"] == [7, 14, 28]
    assert measurement["edited_pages"] == 1 and measurement["statuses"] == {"no_change": 1}
    assert intelligence.build([gsc("https://example.com/q/", 1000, 0, 4)], [GA_OK])["leaders"]["ctr"][0]["lift"] is None


def test_output_is_json_safe_and_product_free():
    rows = [gsc("https://example.com/a/", 1000, 0, 4, issues="other_site_tag", amazon_links="1"),
            row(url="https://example.com/b/", ga_sessions="", gsc_clicks="nan")]
    out = intelligence.build(rows, [GA_OK], report_date="2026-12-02", today=date(2026, 12, 3))
    raw = json.dumps(out, allow_nan=False)
    assert "NaN" not in raw and not dashdata.forbidden_content(out)
    assert out["version"] == 2 and {"calibration", "freshness", "ga", "revenue", "levers"} <= set(out)
