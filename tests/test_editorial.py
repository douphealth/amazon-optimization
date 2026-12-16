"""Offline regression coverage for the read-only editorial shortlist."""
from datetime import datetime, timezone
from pathlib import Path

import pytest

from ace import config, editorial, products

URL = "https://example.com/boots/"
NOW = datetime(2026, 12, 16, 8, tzinfo=timezone.utc)

@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("sites.yaml").write_text("account_tag_prefix: test\nmarketplace: www.amazon.com\n"
                                  "sites:\n  - domain: example.com\n    name: Example\n    tags: [test-20]\n")
    return config.load()


def evidence(now=NOW):
    return {"generated": now.isoformat(), "lift_generated": now.isoformat(),
            "sites": {"example.com": {"state": "closed", "evidence": {"gsc": "fresh", "ga4": "measured"}}}}


def test_shortlist_has_real_demand_one_per_site_no_stale_or_repeated_edits(project):
    page = {"site": "example.com", "url": URL, "issues": "low_serp_ctr", "status": "200",
            "gsc_impressions": "60", "gsc_clicks": "3", "gsc_position": "11"}
    rows = [page, {**page, "url": URL+"other", "gsc_clicks": "6"}, {**page, "url": URL+"no", "issues": "noindex"},
            {**page, "url": URL+"unknown", "gsc_clicks": ""}, page, {**page, "url": URL+"recent"}]
    logs = [{"url": URL+"recent", "date": "2026-12-15", "change": c} for c in ("box_updated", "box_fallback")]
    report = editorial.build(project, "2026-12-14", rows, logs, doc=evidence(), now=NOW)
    assert [r["gsc_clicks"] for r in report["proposals"]] == [6]
    assert report["latest_edits"]["fallback_and_update"] == 1
    assert report["holds"]["28-day observation"] == 1
    assert report["holds"]["insufficient measured demand"] == 1
    assert not editorial.build(project, "2025-01-01", rows, [], doc=evidence(), now=NOW)["proposals"]
    assert not editorial.build(project, "2026-12-16", rows, [], doc={}, now=NOW)["proposals"]
    project.sites[0].edits_paused = True
    assert not editorial.build(project, "2026-12-16", rows, [], doc=evidence(), now=NOW)["proposals"]


def test_product_fit_respects_the_reviewed_no_box_decision(project):
    rec = {"site": "example.com", "url": URL, "status": "200", "issues": "no_amazon_links",
           "ga_sessions": "12", "commercial_intent": "1"}
    entry = products.entry_from_dict("example.com/boots", {"url": URL, "box": False})
    report = editorial.build(project, "2026-12-14", [rec], [], doc=evidence(), now=NOW, plan={"example.com/boots": entry})
    assert not report["proposals"] and report["holds"] == {"no reviewed product fit": 1}
