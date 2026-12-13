"""Work is ranked by what the evidence supports at worst: a measured cohort uplift enters the value
model at its lower 95% bound, not its point estimate; an inconclusive cohort leaves the prior."""
from ace import lift, value


def _cohort(status, ratio, low, adjusted=None, adj_low=None):
    w = {"status": status, "ratio": ratio, "ci95_low": low}
    if adjusted is not None:
        w.update(adjusted_ratio=adjusted, adjusted_ci95_low=adj_low, control="matched", coverage=0.9)
    return {"site": "ex.com", "change": "box_added", "metric": "amazon_clicks", "status": status, "windows": {"28": w}}


def test_measured_uplift_is_the_lower_bound():
    uplift, _ = value.evidence({"cohorts": [_cohort("improved", 1.40, 1.10)]})
    assert round(uplift[("ex.com", "box_added")], 3) == 0.10
    uplift, _ = value.evidence({"cohorts": [_cohort("improved", 1.40, 1.10, adjusted=1.30, adj_low=1.05)]})
    assert round(uplift[("ex.com", "box_added")], 3) == 0.05   # the control-adjusted bound when adjusted


def test_a_window_without_an_interval_and_inconclusive_are_not_measured():
    uplift, _ = value.evidence({"cohorts": [_cohort("regression", 0.0, None)]})
    assert uplift == {}
    uplift, _ = value.evidence({"cohorts": [_cohort("inconclusive", 1.9, 0.6)]})
    assert uplift == {}


def test_cohort_windows_carry_the_interval():
    ci = lift._interval_fields(400, 520)
    assert ci["ci95_low"] < 1.3 < ci["ci95_high"]
