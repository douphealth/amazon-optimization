"""Nonsignificant is inconclusive, not "no change" (Dec 13). No change needs an equivalence result (TOST:
the 90% interval inside +/-25%); thousands of edit tests are FDR-controlled; experiments report intervals."""
from datetime import date, timedelta

from ace import experiment, lift
from ace.config import norm_url
from ace.lift import Series

from tests.test_experiment_dec9 import DAY, EXP, _units


def test_a_small_nonsignificant_move_is_inconclusive():
    assert lift._verdict(40, 38)[1] == "inconclusive"          # interval ~0.70..1.37: could be anything
    assert lift._verdict(2000, 1990)[1] == "no_change"         # interval ~0.95..1.05: equivalent
    assert lift._verdict(100, 40)[1] == "regression"


def test_ratio_interval_is_finite_at_zero_and_narrows_with_volume():
    assert lift.ratio_interval(0, 5) is None
    lo, hi = lift.ratio_interval(10, 0)
    assert 0 < lo < hi < 1
    wide, narrow = lift.ratio_interval(50, 50), lift.ratio_interval(5000, 5000)
    assert wide[1] - wide[0] > narrow[1] - narrow[0]


def test_an_edit_window_carries_its_95_percent_interval(tmp_path):
    from tests.test_guard_controls_dec9 import SITE, _build, _clicks
    from tests.test_lift import edit
    root = tmp_path / "data"
    _clicks(root, {"/p0/": (40, 38)}, {})
    [e] = _build(tmp_path, root, [edit("/p0/", domain=SITE)])["edits"]
    w = e["windows"]["7"]
    assert w["status"] == "inconclusive" and w["ci95_low"] < 1 < w["ci95_high"]
    assert e["status"] == "inconclusive"


def test_many_marginal_wins_do_not_survive_the_false_discovery_rate():
    # 50 marginal "wins" among 1,000 tested edits: about what chance alone gives at p < .05
    entries = [{"status": "improved", "windows": {"28": {"status": "improved", "p": 0.04}}} for _ in range(50)]
    entries.append({"status": "improved", "windows": {"28": {"status": "improved", "p": 0.00001}}})
    entries += [{"status": "inconclusive", "windows": {"28": {"status": "inconclusive", "p": 0.5}}} for _ in range(949)]
    lift.fdr(entries + [])
    entries.append({"status": "regression", "hard_rules": ["lost_index"], "windows": {"28": {"status": "pending"}}})
    lift.fdr(entries)
    assert sum(e.get("raw_status") == "improved" and e["status"] == "inconclusive" for e in entries) == 50
    assert entries[50]["status"] == "improved" and entries[-1]["status"] == "regression"  # hard rules stand
    assert entries[0]["raw_status"] == "improved" and entries[0]["fdr_q"] >= 0.05


def _noisy(units, start=date(2026, 6, 1), end=date(2026, 12, 6)):
    s = Series("ga4", start, end, date(2026, 6, 1))
    for n, (url, _) in enumerate(units):
        weeks, w = {}, start
        while w <= end:
            weeks[w] = {"amazon_clicks": 30 if hash((n, w.toordinal() * 31)) % 5 == 0 else 0}  # rare bursts: no effect, very noisy
            w += timedelta(days=7)
        s.pages[norm_url(url)] = weeks
    return s


def test_a_noisy_null_experiment_is_inconclusive_with_an_interval():
    units = _units()
    r = experiment.evaluate(EXP, units, _noisy([(u["url"], u["arm"]) for u in units.values()]),
                            "measured", [], {}, {}, epc=None, today=DAY)
    assert r["p"] >= 0.05 and r["status"] == "inconclusive"
    assert r["ci95_low_per_page"] < 0 < r["ci95_high_per_page"] and r["equivalence_margin_per_page"] > 0
