"""Expected incremental value: smoothed rates, measured uplift over priors, risk, no invented money."""
from types import SimpleNamespace as NS

from ace import fixer, value


def row(domain="a.com", visits=0.0, clicks=0.0):
    return NS(site=NS(domain=domain), visits=visits, amazon_clicks=clicks, score=0, page=NS(url="u"))


def test_a_tiny_page_does_not_outrank_a_busy_one_on_luck():
    rate = 0.05
    tiny, busy = row(visits=3, clicks=1), row(visits=300, clicks=15)
    v = lambda r: value.estimate(r, ["box"], rate, None, {}, {})
    assert v(busy).expected_clicks > v(tiny).expected_clicks
    assert value.smoothed_rate(tiny, rate) < 1 / 3   # pulled toward the site's 5%


def test_measured_uplift_replaces_the_prior_and_risk_costs_clicks():
    lift = {"cohorts": [{"site": "a.com", "change": "box_added", "status": "regression",
                         "metric": "amazon_clicks", "windows": {"28": {"status": "regression", "ratio": 0.7, "ci95_low": 0.7}}}],
            "edits": [{"change": "box_added", "status": "regression", "hard_rules": ["lost_index"]}] * 5
                     + [{"change": "box_added", "status": "no_change"}] * 5}
    uplift, risk = value.evidence(lift)
    assert round(uplift[("a.com", "box_added")], 2) == -0.3 and risk["box_added"] > value.RISK_PRIOR
    v = value.estimate(row(visits=100, clicks=5), ["box"], 0.05, None, uplift, risk)
    assert v.confidence == "measured" and v.expected_clicks < 0 and v.profit is None   # no EPC: no dollars


def test_epc_is_shrunk_and_missing_revenue_stays_none():
    S = lambda c, e: NS(clicks=c, earnings=e)
    epc = value.smoothed_epc({"t1": S(10, 50.0), "t2": S(1000, 100.0)}, {"a.com": ["t1"], "b.com": ["t2"], "c.com": ["t9"]})
    assert epc["c.com"] is None                                  # no report: unknown, not zero
    assert 0.1 < epc["a.com"] < 5.0                              # 10 lucky clicks do not make a $5 EPC


def test_fixer_orders_compliance_then_value_per_minute():
    a = lambda fixes, v: NS(fixes=fixes, value=v, row=NS(score=0, visits=0))
    V = lambda c: value.Value(c, None, "prior", 0.0, 1.0)
    low, high, comp = a(["box"], V(0.1)), a(["box"], V(2.0)), a(["rel"], V(0.0))
    assert sorted([low, high, comp], key=fixer.priority) == [comp, high, low]


def test_stale_or_missing_earnings_give_no_dollars():
    S = lambda c, e, cur: NS(clicks=c, earnings=e, current=cur)
    epc = value.smoothed_epc({"t1": S(500, 200.0, False), "t2": S(800, 300.0, True)}, {"a.com": ["t1"], "b.com": ["t2"]})
    assert epc["a.com"] is None and epc["b.com"] is not None


def test_plan_ranks_in_dollars_once_earnings_are_measured(monkeypatch):
    from ace import data
    S = lambda c, e: NS(clicks=c, earnings=e, current=True)
    monkeypatch.setattr(data, "load_associates", lambda *a, **k: {"a-20": S(1000, 400.0)})
    monkeypatch.setattr(data, "amazon_click_telemetry", lambda d, *a, **k: "measured")
    cfg = NS(sites=[NS(domain="a.com", tags=["a-20"])], default_tag="a-20")
    act = NS(row=row(visits=100, clicks=5), fixes=["box"], value=None)
    fixer.annotate([act], [act.row], lift_path="/nonexistent", cfg=cfg)
    assert act.value.profit is not None and act.value.profit > 0


# ---------- 2026-12-09 P0: one unit, zero ratios, risk, composition, confidence, telemetry ----------

def V(clicks, profit=None, weight=1.0):
    return value.Value(clicks, profit, "prior", 0.0, 1.0, weight)


def test_ranking_never_mixes_dollars_with_clicks():
    # Regression: per_minute used profit where EPC was known and clicks elsewhere; $0.50 sorted below 2 clicks.
    dollars, clicks = V(10.0, profit=0.5), V(2.0)
    assert dollars.per_minute == 10.0 and clicks.per_minute == 2.0


def test_a_measured_ratio_of_zero_is_not_lost():
    # Regression: `adjusted_ratio or ratio` dropped 0.0, so a cohort that lost every click kept the +20% prior.
    lift = {"cohorts": [{"site": "a.com", "change": "box_added", "status": "regression",
                         "metric": "amazon_clicks", "windows": {"28": {"status": "regression", "ratio": 0.0, "ci95_low": 0.0, "adjusted_ratio": 0.0, "adjusted_ci95_low": 0.0, "control": "matched", "coverage": 1.0}}}]}
    uplift, _ = value.evidence(lift)
    assert uplift[("a.com", "box_added")] == -1.0


def test_statistical_regressions_count_as_risk_and_undone_edits_do_not():
    edits = ([{"change": "box_added", "status": "regression"}] * 20                       # no hard rule
             + [{"change": "box_added", "status": "no_change"}] * 20
             + [{"change": "box_added", "status": "regression", "undone": "2026-12-09"}] * 50)
    _, risk = value.evidence({"edits": edits})
    assert risk["box_added"] > 0.2      # was 0.011: only hard-rule regressions counted


def test_uplifts_compose_and_risks_combine():
    r = row(visits=100, clicks=10)
    one = value.estimate(r, ["box"], 0.1, None, {("a.com", "box_added"): 0.5}, {"box_added": 0.1})
    two = value.estimate(r, ["box", "affiliate_links"], 0.1, None,
                         {("a.com", "box_added"): 0.5, ("a.com", "affiliate_link_added"): 0.5},
                         {"box_added": 0.1, "affiliate_link_added": 0.1})
    at_stake = 100 * value.smoothed_rate(r, 0.1)
    assert two.risk == round(1 - 0.9 * 0.9, 4)                                       # not max(0.1, 0.1)
    assert two.expected_clicks == round(at_stake * (1.5 * 1.5 - 1) * 0.81 - 0.19 * at_stake, 4)  # not 0.5 + 0.5
    assert one.expected_clicks < two.expected_clicks


def test_confidence_is_measured_only_when_every_fix_is():
    r = row(visits=100, clicks=10)
    up = {("a.com", "box_added"): 0.1}
    assert value.estimate(r, ["box"], 0.1, None, up, {}).confidence == "measured"
    assert value.estimate(r, ["box", "affiliate_links"], 0.1, None, up, {}).confidence == "mixed"
    assert value.estimate(r, ["affiliate_links"], 0.1, None, up, {}).confidence == "prior"
    assert value.estimate(r, ["box"], 0.1, None, up, {}, telemetry="unmeasured").confidence == "no_telemetry"


def test_unmeasured_telemetry_is_never_a_measured_zero():
    measured = row("m.com", visits=1000, clicks=50)
    dark = row("d.com", visits=1000, clicks=0)          # Analytics records no outbound clicks at all
    rates = value.site_rates([measured, dark], {"m.com": "measured", "d.com": "unmeasured"})
    assert rates["d.com"] == rates["m.com"] == 0.05
    v = value.estimate(dark, ["box"], rates["d.com"], None, {}, {}, telemetry="unmeasured")
    assert v.expected_clicks > 0 and v.confidence == "no_telemetry"


def test_a_shared_tracking_id_counts_once_in_the_portfolio_epc():
    S = lambda c, e: NS(clicks=c, earnings=e, current=True)
    stats = {"shared": S(1000, 100.0), "own": S(1000, 300.0)}
    epc = value.smoothed_epc(stats, {"a.com": ["shared"], "b.com": ["shared"], "c.com": ["own"]})
    # portfolio = 400/2000 = 0.20 (was 500/3000 with the shared tag counted twice)
    assert round(epc["c.com"], 4) == round((300 + 100 * 0.2) / 1100, 4)
