"""Lift's quasi-Poisson correction (ace/lift.py Dispersion): week-to-week noise read off unedited
pages, so a noisy metric stops calling ordinary swings regressions. Offline, synthetic series."""
import random
from datetime import date, timedelta

from ace import lift
from ace.config import norm_url

START, END = date(2026, 1, 5), date(2026, 12, 6)   # Monday weeks
EDIT = date(2026, 9, 9)


def _series(noisy: bool, edited_after=None, pages=60, seed=7):
    rng = random.Random(seed)
    s = lift.Series("gsc", START, END, START)
    for n in range(pages):
        url = norm_url(f"https://a.com/p{n}/")
        weeks, w = {}, START
        while w <= END:
            level = 60 * (rng.choice((0.3, 1, 3)) if noisy else 1)          # clustered impressions vs steady ones
            weeks[w] = {"impressions": float(rng.gauss(level, level ** 0.5) if not noisy else level), "clicks": 0.0}
            w += timedelta(days=7)
        s.pages[url] = weeks
    if edited_after is not None:
        url = norm_url("https://a.com/edited/")
        s.pages[url] = {w: {"impressions": 60.0 if w < EDIT else 60.0 * edited_after, "clicks": 0.0}
                        for w in (START + timedelta(days=7 * i) for i in range(48))}
    return {"gsc": s}


def _phi(series, edited=()):
    controls = lift.Controls({"a.com": series}, {norm_url(u): ["2026-09-09"] for u in edited})
    return lift.Dispersion({"a.com": series}, controls).for_site("a.com")


def test_noisy_impressions_get_a_large_dispersion_steady_ones_about_one():
    assert _phi(_series(noisy=True))("impressions", 7, False) > 20
    assert 1.0 <= _phi(_series(noisy=False))("impressions", 7, False) < 2.0


def test_an_ordinary_swing_on_a_noisy_site_is_no_longer_a_regression():
    series = _series(noisy=True, edited_after=0.5)
    key, phi = norm_url("https://a.com/edited/"), _phi(series, ["https://a.com/edited/"])
    plain = lift.evaluate_window(series, key, EDIT, 7)
    calibrated = lift.evaluate_window(series, key, EDIT, 7, phi=phi)
    assert plain["status"] == "regression" and calibrated["status"] == "inconclusive" and calibrated["dispersion"] > 20


def test_a_real_drop_on_steady_data_is_still_a_regression():
    steady = _series(noisy=False, edited_after=0.5)
    key = norm_url("https://a.com/edited/")
    w = lift.evaluate_window(steady, key, EDIT, 28, phi=_phi(steady, [key]))
    assert w["status"] == "regression" and w["dispersion"] < 2


def test_a_fall_to_zero_on_a_noisy_site_is_left_to_the_hard_rules():
    # On the 2026-12-09 data, 8.6-12% of unedited pages with 30+ impressions had none in the next
    # window: a zero alone is not evidence. A page Google dropped is caught by the lost_index rule.
    gone = _series(noisy=True, edited_after=0.0)
    key = norm_url("https://a.com/edited/")
    assert lift.evaluate_window(gone, key, EDIT, 28, phi=_phi(gone, [key]))["status"] == "inconclusive"


def test_too_little_history_falls_back_to_the_plain_test():
    s = lift.Series("gsc", EDIT - timedelta(days=21), EDIT + timedelta(days=13), EDIT - timedelta(days=21))
    key = norm_url("https://a.com/edited/")
    s.pages[key] = {s.start + timedelta(days=7 * i): {"impressions": 60.0, "clicks": 0.0} for i in range(5)}
    assert _phi({"gsc": s}, [key])("impressions", 7, False) is None
