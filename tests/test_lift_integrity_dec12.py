"""Lift integrity (Dec 12 audit): an underpowered or noisy cohort is never a verdict, and an edit another
editor (aeo) also changed inside its windows is never credited or blamed. Insufficient data is not success."""
from ace import lift

from test_guard_controls_dec9 import SITE, _build, _clicks
from test_lift import edit


def test_mde_shrinks_with_volume():
    assert lift.mde(0) is None
    assert lift.mde(200) > lift.COHORT_CHANGE >= lift.mde(400)


def test_a_small_move_on_too_few_events_is_not_no_change():
    # 200 events cannot detect a 25% move (mde 0.323): "no change" there would be a guess
    assert lift._rule(1.05, 200, "search_clicks", p=0.6) == "inconclusive"
    assert lift._rule(1.05, 100, "search_clicks", p=0.6) == "insufficient_data"  # under the cohort minimum
    assert lift._rule(1.05, 400, "search_clicks", p=0.6) == "no_change"


def test_a_large_move_that_is_not_significant_is_not_a_verdict():
    assert lift._rule(0.70, 200, "search_clicks", p=0.2) == "inconclusive"
    assert lift._rule(0.70, 200, "search_clicks", p=0.001) == "regression"
    assert lift._rule(1.40, 200, "search_clicks", p=0.001) == "improved"


def test_an_underpowered_cohort_window_reports_its_mde(tmp_path):
    root = tmp_path / "data"
    treated = {f"/p{i}/": (20, 21) for i in range(10)}               # 200 -> 210
    _clicks(root, treated, {}, column="clicks")
    [c] = _build(tmp_path, root, [edit(p, domain=SITE) for p in treated])["cohorts"]
    w = c["windows"]["7"]
    assert w["before"] == 200 and w["mde"] == lift.mde(200)
    assert w["status"] == "inconclusive" and c["status"] != "no_change"


def test_an_edit_the_other_editor_also_saved_is_confounded_not_credited(tmp_path):
    root = tmp_path / "data"
    treated = {f"/p{i}/": (40, 10) for i in range(10)}               # a big drop on every page
    _clicks(root, treated, {})
    edits = [edit(p, domain=SITE) for p in treated]
    plain = _build(tmp_path, root, edits)
    assert any(e["status"] == "regression" for e in plain["edits"])
    day = edits[0]["date"]
    sibling = {"edits": {SITE: {lift.norm_url(f"https://{SITE}/p0/"): [day]}}, "unknown": {}}
    result = lift.build(_cfg_for(), edits, today=_today(), data_root=root, reports_root=tmp_path / "none", sibling=sibling)
    e0 = next(e for e in result["edits"] if e["url"].endswith("/p0/"))
    assert e0["status"] == "insufficient_data"
    assert e0["confounded"] == {"by": "aeo", "days": [day], "metric_status": "regression"}
    assert result["contamination"] == {"checked": [SITE], "unknown": {}, "confounded": 1}
    [c] = result["cohorts"]
    assert c["n"] == len(treated) - 1                                # the confounded page is not in the cohort


def test_unread_claims_are_listed_as_unknown_never_as_no_other_edits(tmp_path):
    root = tmp_path / "data"
    _clicks(root, {"/p0/": (20, 20)}, {})
    result = _build(tmp_path, root, [edit("/p0/", domain=SITE)])
    assert result["contamination"]["unknown"] == {SITE: "not checked"}


def _cfg_for():
    from test_guard_controls_dec9 import _cfg
    return _cfg()


def _today():
    from datetime import date
    return date(2026, 12, 30)
