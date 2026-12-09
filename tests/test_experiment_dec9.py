"""Randomized holdouts, immutable mutation IDs, contamination and the commission-based readout
(ace/experiment.py). Offline."""
import json
from datetime import date, timedelta

import pytest

from ace import experiment, rollback, saves
from ace.config import norm_url
from ace.lift import Series
from tests.test_fix_rollback import EDITOR, RUN, _kw, _verify
from tests.test_transform import URL, WP, _saved, run_fix

DAY = date(2026, 12, 9)
EXP = {"id": "x-a.com-box-2026-09-01", "site": "a.com", "fix": "box", "share": 0.5, "salt": "s3cret", "start": "2026-09-01", "stop": ""}


# ---------- mutation IDs and exact rollback ----------

def test_mutation_ids_are_stable_distinct_and_undo_exactly_one_save(tmp_path):
    raw, cfg, registry = _saved(tmp_path)
    run_fix(tmp_path, WP.store[URL] + EDITOR, _verify())          # a second save in the same run, over an editor's edit
    fp = tmp_path / "data" / "products" / "saved-fingerprints.json"
    ids = experiment.mutations(fp)
    assert len(ids) == 2 and ids == experiment.mutations(fp)        # one per save, the same on every read
    first, second = list(ids)                                      # in save order
    assert all(m.startswith("m-") and len(m) == 18 for m in ids)
    # The run names both saves; only the mutation id tells them apart.
    by_run = rollback.rollback(cfg, URL, run=RUN, apply=False, **_kw(tmp_path, registry))
    assert by_run.status == "refused_edited_between_saves"
    done = rollback.rollback(cfg, URL, mutation=second, apply=True, **_kw(tmp_path, registry))
    assert done.status == "restored" and done.backup.endswith("7-2026-11-30-2.html") and "Editor words" in WP.store[URL]
    gone = rollback.rollback(cfg, URL, mutation="m-0000000000000000", **_kw(tmp_path, registry))
    assert gone.status == "refused_no_such_mutation" and gone.refused


# ---------- assignment ----------

def test_assignment_is_random_fixed_and_withholds_only_new_content():
    urls = [f"https://a.com/p{n}/" for n in range(4000)]
    arms = [experiment.arm(EXP, u) for u in urls]
    assert 0.47 < arms.count("holdout") / len(arms) < 0.53
    assert arms == [experiment.arm(EXP, u) for u in urls]                                  # fixed for life
    assert experiment.arm(EXP, "http://www.a.com/p1") == experiment.arm(EXP, "https://a.com/p1/")
    other = {**EXP, "salt": "another"}
    assert sum(a != experiment.arm(other, u) for a, u in zip(arms, urls)) > 1500           # the salt decides, not the URL
    hold = next(u for u, a in zip(urls, arms) if a == "holdout")
    kept, seen = experiment.split([EXP], "a.com", hold, ["rel", "box"], new={"box"})
    assert kept == ["rel"] and seen == [(EXP["id"], hold, "holdout")]                     # compliance always goes ahead
    kept, seen = experiment.split([EXP], "a.com", hold, ["rel", "box"], new=set())         # an existing box's upkeep
    assert kept == ["rel", "box"] and seen == []
    assert experiment.split([EXP], "b.com", hold, ["box"], new={"box"}) == (["box"], [])


def test_start_and_stop_guard_the_registry(tmp_path):
    reg = tmp_path / "experiments.json"
    with pytest.raises(ValueError):
        experiment.start("a.com", "rel", 0.2, DAY, reg)                                   # compliance is never held out
    with pytest.raises(ValueError):
        experiment.start("a.com", "box", 0.9, DAY, reg)
    exp = experiment.start("a.com", "box", 0.2, DAY, reg)
    assert len(exp["salt"]) == 32 and experiment.running(experiment.load(reg), DAY) == [exp]
    with pytest.raises(ValueError):
        experiment.start("a.com", "box", 0.2, DAY, reg)
    experiment.stop(exp["id"], DAY + timedelta(days=30), reg)
    assert experiment.running(experiment.load(reg), DAY + timedelta(days=30)) == []


def test_first_exposure_wins_and_the_log_is_append_only(tmp_path):
    log = tmp_path / "exposures.csv"
    assert experiment.record([("x", "https://a.com/1/", "treat"), ("x", "https://a.com/1/", "treat")], DAY, "r1", log) == 1
    assert experiment.record([("x", "http://a.com/1", "treat"), ("x", "https://a.com/2/", "holdout")], DAY + timedelta(7), "r2", log) == 1
    got = experiment.load_exposures(log)["x"]
    assert got[norm_url("https://a.com/1/")]["date"] == DAY.isoformat() and len(log.read_text().splitlines()) == 3


def test_the_planner_is_unchanged_without_an_experiment(tmp_path):
    action, _ = run_fix(tmp_path, WP_raw(), _verify(), experiments=[], experiments_log=tmp_path / "exp.csv")
    assert action.status == "fixed" and not (tmp_path / "exp.csv").exists()


def WP_raw():
    from tests.test_transform import boxed_post
    return boxed_post()


# ---------- evaluation ----------

def _series(units, effect, start=date(2026, 6, 1), end=date(2026, 12, 6)):
    s = Series("ga4", start, end, date(2026, 6, 1))   # Monday weeks
    for n, (url, a) in enumerate(units):
        base = 4 + n % 5
        weeks = {}
        w = start
        while w <= end:
            after = w >= date(2026, 9, 14)
            weeks[w] = {"amazon_clicks": base + (effect if after and a == "treat" else 0) + (n % 3 if after else 0)}
            w += timedelta(days=7)
        s.pages[norm_url(url)] = weeks
    return s


def _units(n=50, day="2026-09-09"):
    units = {}
    for i in range(n):
        url = f"https://a.com/p{i}/"
        units[norm_url(url)] = {"date": day, "experiment": EXP["id"], "url": url, "arm": "treat" if i % 2 else "holdout", "run": "r"}
    return units


def test_a_real_effect_is_found_and_valued_only_with_an_epc():
    units = _units()
    s = _series([(u["url"], u["arm"]) for u in units.values()], effect=3)
    r = experiment.evaluate(EXP, units, s, "measured", [], {}, {}, epc=0.12, today=DAY)
    assert r["status"] == "improved" and r["p"] < 0.01 and abs(r["effect_per_page"] - 12) < 0.5   # 3 clicks x 4 weeks
    assert r["est_incremental_clicks"] == round(r["effect_per_page"] * 25, 1)                   # 25 treated pages
    assert r["est_commission"] == round(r["effect_per_page"] * 25 * 0.12, 2) and "est." in r["commission_basis"]
    again = experiment.evaluate(EXP, units, s, "measured", [], {}, {}, epc=None, today=DAY)
    assert again["p"] == r["p"] and again["est_commission"] is None and again["commission_basis"].startswith("unvalued")
    null = experiment.evaluate(EXP, units, _series([(u["url"], u["arm"]) for u in units.values()], effect=0),
                               "measured", [], {}, {}, epc=0.12, today=DAY)
    assert null["status"] == "no_change"


def test_contaminated_units_are_left_out_and_imbalance_voids_the_result():
    units = _units()
    s = _series([(u["url"], u["arm"]) for u in units.values()], effect=3)
    holdouts = [u["url"] for u in units.values() if u["arm"] == "holdout"]
    edits = [{"date": "2026-10-01", "url": holdouts[0], "change": "box_added", "run": "2026-10-01"},
             {"date": "2026-10-01", "url": holdouts[1], "change": "box_updated", "run": "refresh-2026-10-01"}]  # upkeep: fine
    sibling = {norm_url(holdouts[2]): ["2026-09-20"], norm_url(holdouts[3]): ["2026-01-01"]}  # the second is out of window
    history = {norm_url(holdouts[4]): {"saves": [{"date": "2026-08-01", "sha": "a"}, {"date": "2026-09-30", "sha": "b", "before": "x"}]}}
    r = experiment.evaluate(EXP, units, s, "measured", edits, history, sibling, epc=None, today=DAY)
    assert r["excluded"] == {"holdout_received_an_engine_edit": 1, "edited_by_another_engine": 1, "edited_outside_the_engine": 1}
    assert r["status"] == "contaminated" and r["contamination"]["holdout"] == 0.12
    small = {k: v for k, v in units.items() if v["url"] != holdouts[4] and v["url"] != holdouts[2]}
    ok = experiment.evaluate(EXP, small, s, "measured", edits[:1], {}, {}, epc=None, today=DAY)
    assert ok["excluded"] == {"holdout_received_an_engine_edit": 1} and ok["status"] == "improved"


def test_no_telemetry_and_pending_windows_are_never_a_verdict():
    units = _units()
    s = _series([(u["url"], u["arm"]) for u in units.values()], effect=3)
    assert experiment.evaluate(EXP, units, s, "unmeasured", [], {}, {}, None, DAY)["status"] == "no_telemetry"
    late = _units(day="2026-11-25")
    r = experiment.evaluate(EXP, late, s, "measured", [], {}, {}, None, DAY)
    assert r["status"] == "pending" and r["pending"] == 50


def test_build_reads_the_registry_and_exposure_log(tmp_path):
    reg, log = tmp_path / "experiments.json", tmp_path / "exposures.csv"
    reg.write_text(json.dumps({"experiments": [EXP]}))
    units = _units()
    for u in units.values():
        experiment.record([(EXP["id"], u["url"], u["arm"])], date.fromisoformat(u["date"]), "r", log)
    s = _series([(u["url"], u["arm"]) for u in units.values()], effect=3)
    import ace.lift as lift
    real = lift.load_series
    lift.load_series = lambda *a, **k: s
    try:
        out = experiment.build([], DAY, tmp_path, reg, log, tmp_path / "none.json", telemetry=lambda d: "measured")
    finally:
        lift.load_series = real
    assert out["experiments"][0]["status"] == "improved"
    assert "improved" in experiment.summarize(out) and "unvalued" in experiment.summarize(out)
