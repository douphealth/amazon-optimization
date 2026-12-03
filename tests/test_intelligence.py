from ace import intelligence


def row(**over):
    return {"site": "example.com", "url": "https://example.com/a/", "status": "200",
            "commercial_intent": "1", **over}


def test_ctr_missing_and_invalid_values_not_zero():
    assert intelligence.ctr_opportunities(row(gsc_impressions="1000", gsc_position="4")) == []
    assert intelligence.ctr_opportunities(row(gsc_impressions="100", gsc_position="4", gsc_clicks="101")) == []
    assert intelligence.numeric("nan") is None
    out = intelligence.ctr_opportunities(row(gsc_impressions="1000", gsc_position="4", gsc_clicks="0"))
    assert out[0]["missed"] == 80


def test_portfolio_counts_and_unknowns():
    data = intelligence.build([
        row(issues="native_ads_foreign_tag", native_ads="1", amazon_links="2",
            first_link_depth="0.1", gsc_impressions="1000", gsc_position="4", gsc_clicks="10",
            google_verdict="PASS"),
        row(url="https://example.com/b/", issues="demand_page_not_in_google", google_verdict="FAIL",
            bing_clicks="20", bing_impressions="100", bing_position="3"),
        row(url="https://example.com/c/", issues="noindex demand_page_not_in_google",
            google_verdict="FAIL", bing_clicks="50"),
    ], [{"domain": "example.com"}])
    p = data["portfolio"]
    assert p["widget_pages"] == 1 and p["counts"]["tracking"] == 1
    assert p["counts"]["indexation"] == 1 and p["bing_clicks"] == 20
    assert p["counts"]["commercial"] == 1 and p["ctr_clicks"] == 70
    assert p["pillars"]["indexation"]["score"] == 50
    assert data["leaders"]["indexation"][0]["url"].endswith("/b/")
    assert intelligence.build([], [])["portfolio"]["score"] is None


def test_outbound_requires_healthy_analytics_and_eligible_page():
    rows = [row(ga_sessions="30", amazon_links="2")]
    assert intelligence.build(rows, [{"domain": "example.com"}])["portfolio"]["counts"]["outbound"] == 0
    healthy = [{"domain": "example.com", "has_ga": True}]
    out = intelligence.build(rows, healthy)
    assert out["portfolio"]["counts"]["outbound"] == 1
    assert out["leaders"]["outbound"][0]["events"] is None
    assert intelligence.build(rows, [{"domain": "example.com", "has_ga": True, "ga_health": {"title": "bad"}}])["portfolio"]["counts"]["outbound"] == 0


def test_leaderboard_bounded_and_product_content_safe():
    from ace import dashdata
    rows = [row(url="https://example.com/"+str(k), issues="native_ads_foreign_tag",
                bing_clicks=str(k)) for k in range(50)]
    out = intelligence.build(rows, [{"domain": "example.com"}])
    assert len(out["leaders"]["tracking"]) == 25
    assert out["leaders"]["tracking"][0]["value"] == 49
    assert not dashdata.forbidden_content(out)
