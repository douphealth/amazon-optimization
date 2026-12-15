"""Matched controls in lift, site circuit breakers and bounded expansion (ace/guard.py)."""
import csv
import json
from datetime import date, datetime, timedelta, timezone

import pytest

from ace import config, fixer, guard, health, lift
from ace.config import Config, Site
from ace.page import Page
from ace.score import Row

from test_lift import ISO_AFTER, ISO_BEFORE, edit, weeks, write_series

SITE = "c.com"


def _fresh(sites, **extra):
    """A guard.json `ace lift` wrote just now from a successful lift run."""
    return {"generated": datetime.now(timezone.utc).isoformat(), "lift_generated": "2026-12-09T00:00:00Z", "sites": sites, **extra}


def _cfg(*sites):
    return Config("papalex", "www.amazon.com", list(sites) or [Site(domain=SITE, name=SITE)])


def _clicks(root, treated: dict, controls: dict, after_factor_controls=0.7, column="clicks"):
    """Search Console clicks (or impressions): treated pages {path: (before, after)} in the last before
    week and the first after week; control pages {path: before} moving by after_factor_controls."""
    other = "impressions" if column == "clicks" else "clicks"
    rows = []
    for path, (b, a) in treated.items():
        rows += weeks(f"https://{SITE}{path}", {ISO_BEFORE[-1]: b, ISO_AFTER[0]: a}, column, **{other: 0})
    for path, b in controls.items():
        rows += weeks(f"https://{SITE}{path}", {ISO_BEFORE[-1]: b, ISO_AFTER[0]: round(b * after_factor_controls)}, column, **{other: 0})
    write_series(root, "gsc", SITE, rows, "2026-09-07", "2026-12-27")


def _build(tmp_path, root, edits):
    return lift.build(_cfg(), edits, today=date(2026, 12, 30), data_root=root, reports_root=tmp_path / "none")


# ---------- lift: matched controls ----------

def test_cohort_regression_that_the_whole_site_shares_is_no_change_against_matched_controls(tmp_path):
    root = tmp_path / "data"
    # 400 before: enough to detect a 25% move (mde 0.219), so "no change" is a finding, not a guess
    treated = {f"/p{i}/": (40, 28) for i in range(10)}               # 400 -> 280: -30%
    _clicks(root, treated, {f"/u{i}/": 40 for i in range(12)})       # unedited pages: 480 -> 336, -30% too
    result = _build(tmp_path, root, [edit(p, domain=SITE) for p in treated])
    [c] = result["cohorts"]
    w = c["windows"]["7"]
    assert (w["before"], w["after"], w["raw_status"]) == (400, 280, "regression")
    assert (w["control"], w["control_pages"], w["control_ratio"], w["adjusted_ratio"], w["coverage"]) == ("matched", 12, 0.7, 1.0, 1.0)
    assert (w["control_before"], w["control_after"]) == (400, 280)
    assert w["status"] == "no_change" and c["status"] == "no_change" and c["control"] == "matched"
    assert "12 unedited control pages -30%, adjusted +0%" in c["detail"]
    # each edit is tested against its controls too: 40 -> 28 where 28 was expected
    e = result["edits"][0]["windows"]["7"]
    assert (e["control_pages"], e["control_ratio"], e["adjusted_ratio"], e["status"], e["raw_status"]) == (12, 0.7, 1.0, "inconclusive", "inconclusive")  # 40 -> 28: too few to show equivalence


def test_cohort_without_enough_controls_keeps_the_raw_verdict_and_says_control_none(tmp_path):
    root = tmp_path / "data"
    treated = {f"/p{i}/": (20, 14) for i in range(10)}
    # 9 unedited pages at the right level, others far off it (half to twice 20 clicks: 10-40)
    _clicks(root, treated, {**{f"/u{i}/": 20 for i in range(9)}, **{f"/big{i}/": 200 for i in range(5)}, "/small/": 9})
    result = _build(tmp_path, root, [edit(p, domain=SITE) for p in treated])
    [c] = result["cohorts"]
    w = c["windows"]["7"]
    assert c["status"] == "regression" and c["control"] == "none" and w["control"] == "none"
    assert "control_pages" not in w and "raw_status" not in w and "unedited" not in c["detail"]
    assert "control_pages" not in result["edits"][0]["windows"]["7"]


def test_controls_leave_out_pages_edited_around_the_window_but_not_daily_box_refreshes(tmp_path):
    root = tmp_path / "data"
    treated = {f"/p{i}/": (20, 14) for i in range(10)}
    _clicks(root, treated, {f"/u{i}/": 20 for i in range(11)})
    edits = [edit(p, domain=SITE) for p in treated]
    edits.append(edit("/u0/", day="2026-11-10", change="rel_added", domain=SITE))        # inside the after window
    edits.append({**edit("/u1/", day="2026-11-10", change="box_updated", domain=SITE), "run": "refresh-2026-11-10"})  # upkeep
    w = next(c for c in _build(tmp_path, root, edits)["cohorts"] if c["change"] == "box_added")["windows"]["7"]
    assert w["control_pages"] == 10 and w["control"] == "matched"  # /u0/ out, /u1/ (a refresh) still a control
    edits.append(edit("/u2/", day="2026-10-28", change="rel_added", domain=SITE))        # inside the before window
    w = next(c for c in _build(tmp_path, root, edits)["cohorts"] if c["change"] == "box_added")["windows"]["7"]
    assert "control_pages" not in w and w["control"] == "none" and w["status"] == "regression"


def test_cohort_regression_against_controls_and_partial_coverage(tmp_path):
    root = tmp_path / "data"
    treated = {**{f"/p{i}/": (20, 10) for i in range(8)}, "/top/": (100, 50)}  # 260 -> 130
    _clicks(root, treated, {f"/u{i}/": 20 for i in range(10)}, after_factor_controls=1.0)  # flat site; nothing at 100
    [c] = _build(tmp_path, root, [edit(p, domain=SITE) for p in treated])["cohorts"]
    w = c["windows"]["7"]
    assert w["coverage"] == pytest.approx(160 / 260, abs=1e-3) and w["control"] == "none"  # under 80%: not decided on controls
    assert w["adjusted_ratio"] == 0.5 and w["status"] == "regression" and c["control"] == "none"
    _clicks(root, {f"/p{i}/": (20, 10) for i in range(10)}, {f"/u{i}/": 20 for i in range(10)}, after_factor_controls=1.0)
    [c] = _build(tmp_path, root, [edit(f"/p{i}/", domain=SITE) for i in range(10)])["cohorts"]
    assert c["status"] == "regression" and c["control"] == "matched" and c["windows"]["7"]["raw_status"] == "regression"


def test_pending_cohort_windows_report_the_controls_their_before_windows_have(tmp_path):
    root = tmp_path / "data"
    treated = {f"/p{i}/": (200, 140) for i in range(10)}  # a pending cohort is read on the last metric tried: impressions
    _clicks(root, treated, {f"/u{i}/": 200 for i in range(12)}, column="impressions")
    result = lift.build(_cfg(), [edit(p, domain=SITE) for p in treated], today=date(2026, 11, 12), data_root=root,
                        reports_root=tmp_path / "none")
    w = result["cohorts"][0]["windows"]["7"]
    assert w["status"] == "pending" and (w["control_pages"], w["coverage"], w["control"]) == (12, 1.0, "none")
    assert result["cohorts"][0]["control"] == "none"


def test_controlled_lift_json_keeps_the_dashboard_contract(tmp_path):
    from ace import dashdata
    root = tmp_path / "data"
    treated = {f"/p{i}/": (40, 28) for i in range(10)}
    _clicks(root, treated, {f"/u{i}/": 40 for i in range(12)})
    lift.write(_build(tmp_path, root, [edit(p, domain=SITE) for p in treated]), tmp_path / "lift.json")
    raw = json.loads((tmp_path / "lift.json").read_text())
    for item in raw["edits"] + raw["cohorts"]:
        assert all(not isinstance(v, (dict, list)) for w in item["windows"].values() for v in w.values())
    assert all(s in dashdata.LIFT_STATUSES for s in [c["status"] for c in raw["cohorts"]])
    loaded = dashdata.load_lift(tmp_path)
    assert loaded["cohorts"][0]["status"] == "no_change" and loaded["edits"][0]["windows"]["7"]["control_pages"] == 12


# ---------- guard.json: circuit breaker and expansion ----------

def _lift_doc(edits=(), cohorts=()):
    return {"generated": "2026-12-09T00:00:00+00:00", "edits": list(edits), "cohorts": list(cohorts)}


def _hard(url, day="2026-12-01", change="box_added", site=SITE):
    return {"url": f"https://{site}{url}", "site": site, "date": day, "change": change, "status": "regression", "hard_rules": ["lost_index"]}


def _cohort(change, status, control, site=SITE):
    return {"site": site, "change": change, "status": status, "control": control, "detail": "28 days: 300 -> 150"}


TODAY = date(2026, 12, 9)


def test_two_hard_rule_regressions_in_28_days_open_the_site():
    one = guard.build(_cfg(), _lift_doc([_hard("/a/")]), today=TODAY)
    assert one["sites"][SITE]["state"] == "closed" and one["sites"][SITE]["reasons"] == []
    two = guard.build(_cfg(), _lift_doc([_hard("/a/"), _hard("/b/", change="affiliate_link_added")]), today=TODAY)
    s = two["sites"][SITE]
    assert s["state"] == "open" and s["since"] == "2026-12-09" and "2 pages broke a hard rule" in s["reasons"][0]
    not_counted = [_hard("/a/"), _hard("/a/", change="claims_rewritten"),   # the same page twice
                   _hard("/old/", day="2026-11-10"),                       # older than 28 days
                   _hard("/undo/", change="rollback")]                     # undoing an edit is never the cause
    assert guard.build(_cfg(), _lift_doc(not_counted), today=TODAY)["sites"][SITE]["state"] == "closed"


def test_only_a_control_adjusted_cohort_regression_opens_the_site():
    raw = guard.build(_cfg(), _lift_doc(cohorts=[_cohort("box_added", "regression", "none")]), today=TODAY)
    assert raw["sites"][SITE]["state"] == "closed"
    assert raw["sites"][SITE]["expansion"]["box_added"] == {"allowed": False, "reason": "regression without matched controls"}
    adjusted = guard.build(_cfg(), _lift_doc(cohorts=[_cohort("box_added", "regression", "matched")]), today=TODAY)
    assert adjusted["sites"][SITE]["state"] == "open" and "cohort box_added regressed" in adjusted["sites"][SITE]["reasons"][0]
    removal = guard.build(_cfg(), _lift_doc(cohorts=[_cohort("box_removed", "regression", "matched")]), today=TODAY)
    assert removal["sites"][SITE]["state"] == "closed"


def test_expansion_needs_a_control_adjusted_no_change_or_improvement():
    doc = guard.build(_cfg(), _lift_doc(cohorts=[_cohort("box_added", "no_change", "matched"),
                                                  _cohort("affiliate_link_added", "improved", "none")]), today=TODAY)
    exp = doc["sites"][SITE]["expansion"]
    assert exp["box_added"]["allowed"] is True and exp["affiliate_link_added"]["allowed"] is False
    pending = guard.build(_cfg(), _lift_doc(cohorts=[_cohort("box_added", "pending", "none")]), today=TODAY)
    assert pending["sites"][SITE]["expansion"]["box_added"] == {"allowed": False, "reason": "pending"}
    assert guard.build(_cfg(), None, today=TODAY)["sites"][SITE]["expansion"]["box_added"]["reason"] == "no measured edits yet"


def test_since_is_carried_over_while_the_state_holds(tmp_path):
    bad = _lift_doc([_hard("/a/"), _hard("/b/")])
    first = guard.build(_cfg(), bad, today=date(2026, 12, 2))
    guard.write(first, tmp_path / "guard.json")
    again = guard.build(_cfg(), bad, guard.load(tmp_path / "guard.json"), today=TODAY)
    assert again["sites"][SITE]["since"] == "2026-12-02" and again["sites"][SITE]["state"] == "open"
    held = guard.build(_cfg(), _lift_doc(), again, today=TODAY, data_root=tmp_path / "data")
    assert held["sites"][SITE]["state"] == "open"
    assert held["sites"][SITE]["since"] == "2026-12-02"
    assert len(held["sites"][SITE]["hard_incidents"]) == 2
    assert guard.load(tmp_path / "missing.json") == {"sites": {}}
    (tmp_path / "broken.json").write_text("{")
    assert guard.load(tmp_path / "broken.json") == {"sites": {}}


def test_owner_turns_the_guard_off_per_site_in_sites_yaml(tmp_path):
    (tmp_path / "sites.yaml").write_text(f"account_tag_prefix: p\nsites:\n  - domain: {SITE}\n    guard: off\n  - domain: d.com\n"
                                         "  - domain: e.com\n    wordpress: false\n")
    cfg = config.load(tmp_path / "sites.yaml")
    assert cfg.site(SITE).guard is False and cfg.site("d.com").guard is True
    doc = guard.build(cfg, _lift_doc([_hard("/a/"), _hard("/b/")]), today=TODAY)
    assert doc["sites"][SITE]["state"] == "off" and all(e["allowed"] for e in doc["sites"][SITE]["expansion"].values())
    assert set(doc["sites"]) == {SITE, "d.com"}  # a site the fixer never edits has no guard
    assert not guard.enabled(Site(domain="x", name="x", guard="off")) and guard.enabled(Site(domain="x", name="x"))


# ---------- the fixer's plan ----------

class StubPicker:
    known, registered = set(), set()

    def withdrawn(self, url):
        return False

    def wants_box(self, url, title):
        return True


def _rows(site, n, issues=(), has_box=False, prefix="p"):
    return [Row(site=site, page=Page(url=f"https://{site.domain}/{prefix}{i}/", status=200, has_box=has_box), gsc=None,
                issues=list(issues), score=100 - i) for i in range(n)]


def _plan_cfg(*sites):
    return Config("papalex", "www.amazon.com", list(sites), auto_fix=["rel", "box", "affiliate_links"], box_min_clicks=0)


def test_open_site_gets_no_new_box_but_keeps_compliance_fixes_and_existing_boxes():
    site = Site(domain=SITE, name=SITE)
    cfg = _plan_cfg(site)
    rows = _rows(site, 2, issues=["missing_rel_sponsored"]) + _rows(site, 1, has_box=True, prefix="boxed")
    doc = _fresh({SITE: {"state": "open", "expansion": {}}})
    actions = fixer.plan(cfg, rows, picker=StubPicker(), programs=[], guard=doc)
    by = {a.row.page.url.rsplit("/", 2)[-2]: a for a in actions}
    assert by["p0"].fixes == ["rel"] and by["p0"].held == ["box:held_site_guard_open"] and by["p0"].status == "planned"
    assert by["boxed0"].fixes == ["box"] and by["boxed0"].held == []  # a live box is kept current, never paused
    only_box = fixer.plan(cfg, _rows(site, 1), picker=StubPicker(), programs=[], guard=doc)
    assert only_box[0].fixes == [] and only_box[0].status == guard.HELD_OPEN
    # no guard (single-page actions, older callers): unchanged
    assert [a.fixes for a in fixer.plan(cfg, _rows(site, 1), picker=StubPicker(), programs=[])] == [["box"]]


def test_new_boxes_are_capped_per_site_until_the_cohort_holds_up_against_controls():
    a, b = Site(domain=SITE, name=SITE), Site(domain="d.com", name="d.com")
    cfg = _plan_cfg(a, b)
    rows = _rows(a, 12) + _rows(b, 12)
    doc = _fresh({SITE: {"state": "closed", "expansion": {"box_added": {"allowed": False}}},
                  "d.com": {"state": "closed", "expansion": {"box_added": {"allowed": True}}}})
    actions = fixer.plan(cfg, rows, picker=StubPicker(), programs=[], guard=doc)
    capped = [x for x in actions if x.row.site.domain == SITE]
    assert [x.fixes for x in capped].count(["box"]) == guard.EXPANSION_CAP
    held = [x for x in capped if not x.fixes]
    assert [x.row.page.url for x in held] == [f"https://{SITE}/p10/", f"https://{SITE}/p11/"]  # the lowest priority waits
    assert all(x.status == guard.HELD_CAP for x in held)
    assert all(x.fixes == ["box"] for x in actions if x.row.site.domain == "d.com")
    # no guard.json at all: no evidence, so fail closed (nothing new); `guard: off` lifts every hold
    none = fixer.plan(cfg, rows, picker=StubPicker(), programs=[], guard={"sites": {}})
    assert not any(x.fixes for x in none) and {x.status for x in none} == {guard.HELD_NO_EVIDENCE}
    off = _plan_cfg(Site(domain=SITE, name=SITE, guard=False))
    assert all(x.fixes for x in fixer.plan(off, _rows(off.sites[0], 12), picker=StubPicker(), programs=[], guard={"sites": {}}))


def test_run_skips_held_pages_without_opening_wordpress_and_logs_them(tmp_path):
    site = Site(domain=SITE, name=SITE)
    cfg = _plan_cfg(site)

    def no_wordpress(*_):
        raise AssertionError("a held page must not reach WordPress")
    actions = fixer.run(cfg, _rows(site, 2), tmp_path / "2026-12-09", picker=StubPicker(), programs=[], wp_factory=no_wordpress,
                        guard=_fresh({SITE: {"state": "open"}}), log=lambda *_: None)
    assert [a.status for a in actions] == [guard.HELD_OPEN] * 2
    fixer.write_log(tmp_path / "2026-12-09", actions)
    with (tmp_path / "2026-12-09" / "fix-log.csv").open() as f:
        assert {r["status"] for r in csv.DictReader(f)} == {guard.HELD_OPEN}
    assert f"held box:{guard.HELD_OPEN}" in fixer.summarize(actions)


# ---------- reporting ----------

def test_health_names_sites_whose_breaker_is_open(tmp_path):
    guard.write({"sites": {SITE: {"state": "open", "since": "2026-12-02", "reasons": ["2 pages broke a hard rule"]},
                           "d.com": {"state": "closed", "since": "2026-12-01", "reasons": []}}}, tmp_path / "guard.json")
    h = health.build({"fix": "success:"}, "weekly", "schedule", data_root=tmp_path)
    assert h["site_guard_open"] == {SITE: "since 2026-12-02: 2 pages broke a hard rule"}
    assert f"site guard OPEN on {SITE}" in health.summarize(h)
    assert "site_guard_open" not in health.build({"fix": "success:"}, "weekly", "schedule", data_root=tmp_path / "none")


def test_lift_cli_also_writes_guard_json(tmp_path, monkeypatch, capsys):
    from ace import cli
    monkeypatch.chdir(tmp_path)
    (tmp_path / "sites.yaml").write_text("account_tag_prefix: papalex\nsites:\n  - domain: example.com\n")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "edits.csv").write_text("date,site,url,post_id,change,asins,run,detail\n"
                                                 "2026-11-26,example.com,https://example.com/a/,1,box_added,,2026-11-26,fixed\n")
    cli.main(["lift"])
    doc = json.loads((tmp_path / "data" / "guard.json").read_text())
    assert doc["sites"]["example.com"]["state"] == "closed" and doc["expansion_cap"] == guard.EXPANSION_CAP
    assert doc["sites"]["example.com"]["expansion"]["box_added"] == {"allowed": False, "reason": "pending"}
    assert "guard example.com: closed" in capsys.readouterr().out


# ---------- fail closed: no fresh evidence, no new monetization ----------

def test_guard_blocks_new_content_without_a_fresh_valid_guard_doc():
    now = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
    ok = {"generated": "2026-12-09T06:00:00Z", "lift_generated": "2026-12-09T05:00:00Z",
          "sites": {SITE: {"state": "closed", "evidence": {"gsc": "fresh", "ga4": "unmeasured"}}}}
    assert guard.blocked(ok, SITE, now) == ""
    assert "no guard.json" in guard.blocked(None, SITE, now)
    assert "no guard.json" in guard.blocked({"sites": {}}, SITE, now)            # load() of a missing file
    assert "no guard.json" in guard.blocked({"generated": "x", "sites": []}, SITE, now)
    assert "no valid generated" in guard.blocked({**ok, "generated": "yesterday"}, SITE, now)
    assert "days old" in guard.blocked({**ok, "generated": (now - timedelta(days=guard.MAX_AGE_DAYS + 1)).isoformat()}, SITE, now)
    assert "lift produced no result" in guard.blocked({**ok, "lift_generated": None}, SITE, now)
    assert "no guard entry" in guard.blocked(ok, "other.com", now)
    for ev in ({"gsc": "stale", "ga4": "measured"}, {"gsc": "missing", "ga4": "measured"},
               {"gsc": "fresh", "ga4": "stale"}, {"gsc": "fresh", "ga4": "missing"}, {}):
        doc = {**ok, "sites": {SITE: {"state": "closed", "evidence": ev}}}
        assert "evidence not fresh" in guard.blocked(doc, SITE, now), ev


def test_without_evidence_compliance_repairs_and_box_upkeep_still_run():
    site = Site(domain=SITE, name=SITE)
    cfg = _plan_cfg(site)
    rows = _rows(site, 2, issues=["missing_rel_sponsored"]) + _rows(site, 1, has_box=True, prefix="boxed")
    stale = _fresh({SITE: {"state": "closed", "evidence": {"gsc": "stale", "ga4": "measured"}}})
    for doc in ({"sites": {}}, stale):
        by = {a.row.page.url.rsplit("/", 2)[-2]: a for a in fixer.plan(cfg, rows, picker=StubPicker(), programs=[], guard=doc)}
        assert by["p0"].fixes == ["rel"] and by["p0"].held == [f"box:{guard.HELD_NO_EVIDENCE}"]
        assert by["boxed0"].fixes == ["box"] and by["boxed0"].held == []


def test_site_evidence_reads_search_console_age_and_click_telemetry(tmp_path):
    today = date(2026, 12, 9)
    (tmp_path / "gsc" / SITE).mkdir(parents=True)
    assert guard.site_evidence(SITE, tmp_path, today) == {"gsc": "missing", "ga4": "missing"}
    (tmp_path / "gsc" / SITE / "meta.json").write_text(json.dumps({"pulled": "2026-12-08T06:00:00Z"}))
    (tmp_path / "ga4" / SITE).mkdir(parents=True)
    (tmp_path / "ga4" / SITE / "meta.json").write_text(json.dumps(
        {"pulled": "2026-12-08", "property": "1", "sessions": 900, "amazon_clicks": 0, "click_events": 0}))
    assert guard.site_evidence(SITE, tmp_path, today) == {"gsc": "fresh", "ga4": "unmeasured"}
    assert guard.site_evidence(SITE, tmp_path, date(2027, 1, 9))["gsc"] == "stale"
