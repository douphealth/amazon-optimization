"""Production closure: prevent visibility leakage, low-coverage adjustment and crawl starvation."""
from datetime import date
import json

import pytest

from ace import coord, crawl, value
from ace.config import Site, norm_url


def cohort(metric="amazon_clicks", **window):
    w = {"metric": metric, "status": "improved", "ratio": 1.4, "ci95_low": 1.1, **window}
    return {"site": "ex.com", "change": "box_added", "metric": metric, "status": "improved",
            "windows": {"28": w}}


@pytest.mark.parametrize("metric", ["impressions", "search_clicks", None])
def test_visibility_or_unknown_metric_does_not_train_conversion(metric):
    assert value.evidence({"cohorts": [cohort(metric)]})[0] == {}


def test_only_qualified_controls_can_change_the_uplift():
    c = cohort(adjusted_ratio=4.0, adjusted_ci95_low=3.0, coverage=0.1, control="none")
    assert value.evidence({"cohorts": [c]})[0][("ex.com", "box_added")] == pytest.approx(0.1)
    c["windows"]["28"]["control"] = "matched"
    assert value.evidence({"cohorts": [c]})[0] == {}
    c["windows"]["28"]["coverage"] = 0.9
    assert value.evidence({"cohorts": [c]})[0][("ex.com", "box_added")] == pytest.approx(2)


@pytest.mark.parametrize("low", [None, float("nan"), -1, float("inf")])
def test_bad_intervals_do_not_train_conversion(low):
    assert value.evidence({"cohorts": [cohort(ci95_low=low)]})[0] == {}


def test_coord_rejects_future_dates_and_malformed_edits():
    today = date(2026, 12, 13)
    for updated, claims in [("2026-12-14", []), ("2026-12-13", [None]),
                            ("2026-12-13", [{"kind": "edit", "url": "https://ex.com/a", "day": "2026-12-14"}])]:
        doc = {"schema": coord.SCHEMA, "domain": "ex.com", "updated": updated, "claims": claims}
        assert coord.state("ex.com", lambda _: (200, json.dumps(doc)), today=today).status == "invalid"


def test_crawl_reserves_space_for_earning_and_unseen_pages():
    urls = ["https://ex.com/" + c for c in "abcdef"]
    cache = {"pages": {u: {"fetched": "2026-12-12"} for u in urls[:3]}}
    priority = {norm_url(urls[-1]): (10, 100, 50, 1000)}
    selected = crawl.select_urls(urls, 2, priority, cache)
    assert selected == [urls[-1], urls[3]]
    assert len(set(selected)) == 2


def test_budget_omissions_keep_cached_inventory(monkeypatch):
    site = Site(domain="ex.com", name="Ex", max_urls=2)
    urls = ["https://ex.com/" + c for c in "abc"]
    monkeypatch.setattr(crawl, "discover", lambda *a, **k: {u: [] for u in urls})
    monkeypatch.setattr(crawl, "fetch_adaptive", lambda urls, *a: {u: crawl.Page(url=u, status=200) for u in urls})
    cache = {"pages": {u: {"fetched": "2026-12-12"} for u in urls}, "runs": 0}
    crawl.crawl(site, cache=cache, full=True, log=lambda *_: None)
    assert set(cache["pages"]) == set(urls)
    assert len(crawl.COVERAGE[site.domain]["skipped"]) == 1
