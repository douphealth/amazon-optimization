"""Regression tests for sweep 5 dashboard findings: an undone regression edit no longer flags its
page; the all-sites click trend does not sum a partial set of sites; the recorded-run fallback
counts every recorded step; and a box an editor removed gets no 'Add box now' button. JS tests lift
the shipped code out of app.js and run it in Node with small stubs, so they fail if it regresses."""
from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

from ace import site

JS = (site.ASSETS / "app.js").read_text()


def grab(pattern: str) -> str:
    m = re.search(pattern, JS, re.S | re.M)
    assert m, f"not found in app.js: {pattern}"
    return m.group(0)


def run(tmp_path, script: str):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is not installed")
    path = tmp_path / "t.js"
    path.write_text(script)
    res = subprocess.run([node, str(path)], capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


PREPARE = "\n".join([
    grab(r"^const SEVS = .*?$"), grab(r"^const RANK = .*?$"),
    "let D, P, QUEUE, FIXED, BY, REGRESS = new Map(); let DONE = {};",
    grab(r"^const DEFAULTS = \{.*?^\};$"), grab(r"^const SITE_DEFAULTS = \{.*?^\};$"),
    grab(r"^function withDefaults\(obj, defs\) \{.*?^\}$"), grab(r"^function prepare\(data\) \{.*?^\}$"),
    grab(r"^const issue = .*?$"), grab(r"^const FIX_CHANGES = .*?$"), grab(r"^const normUrl = .*?$"),
    grab(r"^function buildFixed\(fixes, edits\) \{.*?^\}$"), grab(r"^const engineFixed = .*?$"),
])
U = "https://x.com/post/"


def _prepare(tmp_path, edits, lift_edits):
    data = {"cols": ["url", "site", "score", "issues"], "pages": [[U, 0, 0, ""]], "sites": [{"domain": "x.com"}],
            "edits": edits, "lift": {"edits": lift_edits}}
    return run(tmp_path, PREPARE + f"""
prepare({json.dumps(data)});
const p = BY.get({json.dumps(U)});
console.log(JSON.stringify({{flagged: REGRESS.has({json.dumps(U)}), queued: QUEUE.length, fixed: engineFixed(p)}}));""")


def test_a_regression_the_owner_rolled_back_no_longer_flags_the_page(tmp_path):
    edits = [{"url": U, "date": "2026-11-20", "change": "rollback"}, {"url": U, "date": "2026-11-01", "change": "box_added"}]
    out = _prepare(tmp_path, edits, [{"url": U, "date": "2026-11-01", "change": "box_added", "status": "regression"}])
    assert out == {"flagged": False, "queued": 0, "fixed": False}


def test_a_regression_is_still_flagged_when_no_undo_followed_it(tmp_path):
    edits = [{"url": U, "date": "2026-11-01", "change": "box_added"}]
    out = _prepare(tmp_path, edits, [{"url": U, "date": "2026-11-01", "change": "box_added", "status": "regression"}])
    assert out["flagged"] and out["queued"] == 1


def test_an_undo_older_than_the_regression_edit_does_not_clear_it(tmp_path):
    edits = [{"url": U, "date": "2026-11-05", "change": "box_updated"}, {"url": U, "date": "2026-11-01", "change": "rollback"}]
    out = _prepare(tmp_path, edits, [{"url": U, "date": "2026-11-05", "change": "box_updated", "status": "regression"}])
    assert out["flagged"]


def test_a_regression_scored_on_a_removal_or_rollback_row_is_not_flagged(tmp_path):
    out = _prepare(tmp_path, [], [{"url": U, "date": "2026-11-05", "change": "box_removed", "status": "regression"}])
    assert not out["flagged"]


def test_a_rolled_back_regression_stays_cleared_after_a_later_edit(tmp_path):
    # Newest first, as load_edits sorts it: the rollback undid the 11-01 box; a later unrelated edit
    # must not bring the old regression back.
    edits = [{"url": U, "date": "2026-11-17", "change": "rel_added"}, {"url": U, "date": "2026-11-10", "change": "rollback"},
             {"url": U, "date": "2026-11-01", "change": "box_added"}]
    out = _prepare(tmp_path, edits, [{"url": U, "date": "2026-11-01", "change": "box_added", "status": "regression"}])
    assert not out["flagged"]


def test_a_same_day_undo_only_clears_the_edit_it_followed(tmp_path):
    # Same day: the ledger order decides. Rollback then a new box: the box regression stands.
    edits = [{"url": U, "date": "2026-11-05", "change": "rollback"}, {"url": U, "date": "2026-11-05", "change": "box_added"}]
    out = _prepare(tmp_path, edits, [{"url": U, "date": "2026-11-05", "change": "box_added", "status": "regression"}])
    assert out["flagged"]
    edits.reverse()
    out = _prepare(tmp_path, edits, [{"url": U, "date": "2026-11-05", "change": "box_added", "status": "regression"}])
    assert not out["flagged"]


# ---------- the all-sites trend ----------

def test_portfolio_trend_does_not_sum_a_site_that_stopped_reporting():
    a = {"dates": ["2026-11-01", "2026-11-02", "2026-11-03"], "google": [10, 10, 10], "bing": [1, None, None]}
    b = {"dates": ["2026-11-01", "2026-11-02"], "google": [5, 5], "bing": [2, 2]}
    dates = ["2026-11-01", "2026-11-02", "2026-11-03"]
    assert site._trend_total([a, b], dates, "google") == [15, 15, None]
    assert site._trend_total([a, b], dates, "bing") == [3, None, None]
    # A site that never reported a source does not hold the others back.
    c = {"dates": dates, "google": [1, 1, 1], "bing": [None, None, None]}
    assert site._trend_total([a, c], dates, "google") == [11, 11, 11]
    assert site._trend_total([a, c], dates, "bing") == [1, None, None]


def test_portfolio_trend_leaves_out_a_site_that_stopped_long_ago():
    # A site whose data ended weeks before the others' must not blank the whole chart (nor show as a cliff).
    dates = [f"2026-10-{d:02d}" for d in range(1, 32)]
    a = {"dates": dates, "google": [4] * 31, "bing": [1] * 31}
    dead = {"dates": dates, "google": [9] * 5 + [None] * 26, "bing": [None] * 31}
    assert site._trend_total([a, dead], dates, "google") == [4] * 31
    late = {"dates": dates, "google": [9] * 29 + [None] * 2, "bing": [None] * 31}
    assert site._trend_total([a, late], dates, "google") == [13] * 29 + [None, None]


# ---------- the recorded run ----------

def test_recorded_run_counts_a_failed_plan_step(tmp_path):
    rr = grab(r"^function recordedRun\(\) \{.*?^\}$") + "\n" + grab(r"^function runState\(r\) \{.*?^\}$")
    steps = dict.fromkeys(["audit", "shortlinks", "affiliates", "pull", "rank", "fix", "submit"], "ran")
    rec = {"run_number": 9, "url": "u", "finished": "f", "event": "schedule",
           **dict.fromkeys(steps, "success"), "plan": "failure", "steps": {**steps, "plan": "failed: boom"}}
    ok = {**rec, "plan": "success", "steps": {**steps, "plan": "ran"}}
    out = run(tmp_path, rr + f"""
let D = {{last_run: {json.dumps(rec)}}};
const bad = recordedRun();
D = {{last_run: {json.dumps(ok)}}};
console.log(JSON.stringify({{bad: runState(bad), failed: bad.failed, ok: runState(recordedRun())}}));""")
    assert out["failed"] == ["plan"]
    assert out["bad"] == ["warning", "Finished; plan failed"]
    assert out["ok"] == ["good", "Succeeded"]


# ---------- a box an editor removed ----------

STUBS = """
const esc = s => String(s); const plural = (n, w) => n + " " + w; const status = (s, t) => t;
const card = (t, b) => b; const slot = (a, u, l = "") => `[${a}:${l}]`; const issue = c => ({label: c});
const num = String; const handled = () => false; let REGRESS = new Map(); let D;
"""


def test_no_add_box_button_for_a_page_whose_box_an_editor_removed(tmp_path):
    fns = "\n".join([grab(r"^const liveBoxes = .*?$"), grab(r"^const whyOf = .*?;$"), grab(r"^const GAP_TEXT = \{.*?\};$"),
                     grab(r"^function opportunities\(.*?\) \{.*?^\}$")])
    drawer = grab(r'\$\{!s\.wordpress \? "" : liveBoxes\(\)\[p\.url\].*?: ""\}')
    pages = [{"url": u, "path": u, "codes": [], "s": {"name": "X", "wordpress": True}} for u in ("a", "b")]
    out = run(tmp_path, STUBS + fns + f"""
const QUEUE = {json.dumps(pages)};
D = {{product_boxes: {{}}, box_plan: {{a: 1, b: 1}}, removed_boxes: {{b: {{}}}}}};
const opp = opportunities();
const act = p => {{ const s = p.s; return `{drawer}`; }};
console.log(JSON.stringify({{opp, a: act(QUEUE[0]), b: act(QUEUE[1])}}));""")
    assert out["a"] == "[rebuild-box:Add product box now]"
    assert out["b"] == ""
    assert out["opp"].count("Add box now") == 1
