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
                         "windows": {"28": {"status": "regression", "ratio": 0.7}}}],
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
    cfg = NS(sites=[NS(domain="a.com", tags=["a-20"])], default_tag="a-20")
    act = NS(row=row(visits=100, clicks=5), fixes=["box"], value=None)
    fixer.annotate([act], [act.row], lift_path="/nonexistent", cfg=cfg)
    assert act.value.profit is not None and act.value.profit > 0
