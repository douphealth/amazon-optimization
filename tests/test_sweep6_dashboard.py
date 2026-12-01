"""Regression tests for sweep 6 dashboard findings: "Run engine now" / "Check boxes now" follow the
weekly or daily run the control run started (and say when it skipped one already going); a gateway
runs_error is shown instead of reading as "no runs"; and the SEO-copy query list merges #section
jump links. JS tests lift the shipped code out of app.js and run it in Node with small stubs."""
from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

from ace import actionpack, site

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


STUBS = """
const esc = s => String(s); const BY = null; const pathOf = u => u;
const store = { get: (k, d) => d, set() {} };
const NOTE_LOG = [];
function note(html, opt) { const t = { html, kind: opt.kind, set(h, k) { t.html = h; t.kind = k; } }; NOTE_LOG.push(t); return t; }
"""
TRACK = "\n".join([
    STUBS, grab(r"^const API = .*?$"), grab(r"^const ACTIONS = \{.*?^\};$"), grab(r"^const WORKFLOW_NAME = .*?$"),
    grab(r"^let PENDING = .*?$"), grab(r"^const NOTES = .*?$"), grab(r"^const savePending = .*?$"),
    grab(r"^const shortUrl = .*?$"), grab(r"^const runAge = .*?$"),
    grab(r"^/\* Follows each action.*?^function trackPending\(\) \{.*?^\}$"),
])
T0 = 1_800_000_000_000  # the click


def iso(ms: int) -> str:
    import datetime as dt
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).isoformat().replace("+00:00", "Z")


def ctrl(action, status="completed", conclusion="success", at=T0 + 20_000, end=T0 + 60_000):
    return {"workflow": "control", "action": action, "target": None, "status": status, "conclusion": conclusion,
            "created_at": iso(at), "updated_at": iso(end), "url": "https://gh/ctrl"}


def wf(name, status, conclusion=None, at=T0 + 50_000, end=None):
    return {"workflow": name, "action": None, "target": None, "status": status, "conclusion": conclusion,
            "created_at": iso(at), "updated_at": iso(end or at), "url": f"https://gh/{name}"}


def _track(tmp_path, action, polls, now=T0 + 90_000, runs_error=""):
    """polls: a list of run lists, one per loadApi; returns the toast after each."""
    return run(tmp_path, TRACK + f"""
Date.now = () => {now};
API.state = "on"; API.runsError = {json.dumps(runs_error)};
PENDING = [{{ id: "x", action: {json.dumps(action)}, url: "", at: {T0}, runs_url: "" }}];
const out = [];
for (const runs of {json.dumps(polls)}) {{
  API.runs = runs.sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at));
  trackPending();
  const t = NOTE_LOG[NOTE_LOG.length - 1];
  out.push({{ html: t.html, kind: t.kind, pending: PENDING.length }});
}}
console.log(JSON.stringify(out));""")


def test_run_engine_is_not_done_when_only_the_control_run_finished(tmp_path):
    out = _track(tmp_path, "run-weekly", [[ctrl("run-weekly")]])
    assert out[0]["pending"] == 1 and out[0]["kind"] == "busy"
    assert "Done" not in out[0]["html"]


def test_run_engine_follows_the_weekly_run_to_its_conclusion(tmp_path):
    c = ctrl("run-weekly")
    out = _track(tmp_path, "run-weekly", [
        [c, wf("weekly", "queued", at=T0 + 55_000)],
        [c, wf("weekly", "in_progress", at=T0 + 55_000)],
        [wf("weekly", "completed", "failure", at=T0 + 55_000, end=T0 + 2_400_000)],  # control run fell off the list
    ], now=T0 + 2_500_000)
    assert [o["kind"] for o in out] == ["busy", "busy", "bad"]
    assert out[2]["pending"] == 0 and "did not finish (failure)" in out[2]["html"] and "https://gh/weekly" in out[2]["html"]


def test_run_engine_done_comes_from_the_weekly_run(tmp_path):
    out = _track(tmp_path, "run-weekly", [[ctrl("run-weekly"), wf("weekly", "completed", "success", at=T0 + 55_000, end=T0 + 900_000)]])
    assert out[0]["kind"] == "good" and out[0]["pending"] == 0 and out[0]["html"].startswith("<b>Done:</b>")


def test_check_boxes_says_when_a_daily_run_was_already_going(tmp_path):
    busy = wf("daily", "in_progress", at=T0 - 600_000)
    out = _track(tmp_path, "refresh-boxes", [[ctrl("refresh-boxes"), busy],
                                             [ctrl("refresh-boxes"), {**busy, "status": "completed", "conclusion": "success", "updated_at": iso(T0 + 300_000)}]])
    assert out[0]["kind"] == "busy" and "already running" in out[0]["html"]
    assert out[1]["kind"] == "good" and "already running" in out[1]["html"] and out[1]["pending"] == 0


def test_an_older_finished_daily_run_is_not_taken_for_the_new_one(tmp_path):
    old = wf("daily", "completed", "success", at=T0 - 3_600_000, end=T0 - 3_000_000)
    out = _track(tmp_path, "refresh-boxes", [[ctrl("refresh-boxes"), old]])
    assert out[0]["kind"] == "busy" and out[0]["pending"] == 1


def test_other_actions_still_finish_with_their_control_run(tmp_path):
    out = _track(tmp_path, "plan-new", [[ctrl("plan-new")]])
    assert out[0]["kind"] == "good" and out[0]["pending"] == 0


def test_runs_error_does_not_turn_into_has_not_started(tmp_path):
    late = T0 + 50 * 60_000
    out = _track(tmp_path, "plan-new", [[]], now=late, runs_error="GitHub refused the gateway's access token.")
    assert out[0]["kind"] == "busy" and out[0]["pending"] == 1
    out = _track(tmp_path, "plan-new", [[]], now=late)
    assert out[0]["kind"] == "bad" and "45 minutes" in out[0]["html"]


LOAD = "\n".join([
    STUBS, grab(r"^const API = .*?$"), "let PENDING = []; const parse = () => ({ name: 'x' }); const VIEWS = { x: 1 };",
    "const safe = f => f(); let painted = 0; const render = () => {}; const paintApi = () => { painted++; }; const trackPending = () => {};",
    "const document = { hidden: true };", grab(r"^const HTTP_TEXT = \{.*?^\};$"), grab(r"^const plainError = .*?$"),
    "let pollTimer;", grab(r"^async function loadApi\(\) \{.*?^\}$"),
])


def test_load_api_shows_the_gateways_runs_error(tmp_path):
    body = {"ok": True, "user": "u", "can_act": True, "runs": [], "runs_error": "GitHub refused the gateway's access token."}
    out = run(tmp_path, LOAD + f"""
async function apiFetch() {{ return {{ r: {{ ok: true, status: 200 }}, j: {json.dumps(body)} }}; }}
loadApi().then(() => console.log(JSON.stringify({{ state: API.state, error: API.error, runsError: API.runsError }})));""")
    assert out == {"state": "on", "error": body["runs_error"], "runsError": body["runs_error"]}


def test_live_chip_and_card_do_not_say_no_runs_when_runs_could_not_be_listed(tmp_path):
    out = run(tmp_path, STUBS + "\n".join([
        grab(r"^const API = .*?$"), "const ACTIONS = {}; const WORKFLOW_NAME = {}; const status = (s, t) => `[${s}] ${t}`;",
        "const card = (t, b) => b; const ext = () => ''; const D = {}; const ago = x => x; const num = x => x; const plural = x => x;",
        "const runState = () => ['good', 'x']; const shortUrl = u => u; const slot = () => '';",
        grab(r"^function liveChip\(\) \{.*?^\}$"), grab(r"^function liveRunsCard\(\) \{.*?^\}$"),
    ]) + """
API.state = "on"; API.runs = []; API.runsError = "GitHub refused the gateway's access token.";
const a = { chip: liveChip(), card: liveRunsCard() };
API.runsError = "";
console.log(JSON.stringify({ ...a, plainChip: liveChip(), plainCard: liveRunsCard() }));""")
    assert "No runs" not in out["chip"] and "No runs" not in out["card"] and "access token" in out["card"]
    assert "No runs yet" in out["plainChip"] and "No runs in the last few days" in out["plainCard"]


def test_top_queries_merges_section_links_of_one_page(tmp_path):
    d = tmp_path / "x.com"
    d.mkdir()
    rows = ["page,query,clicks,impressions",
            "https://x.com/post/#a,ai prompt templates,0,2", "https://x.com/post/#b,ai prompt templates,1,2",
            "https://x.com/post/,ai prompt templates,0,3"]
    rows += [f"https://x.com/post/,query {i},0,{5 - i}" for i in range(5)]
    (d / "queries.csv").write_text("\n".join(rows) + "\n")
    got = actionpack.top_queries("x.com", root=tmp_path)
    qs = got["x.com/post"] if "x.com/post" in got else next(iter(got.values()))
    assert [q[0] for q in qs].count("ai prompt templates") == 1
    assert qs[0] == ("ai prompt templates", 1.0, 7.0)
    assert len(qs) == 5 and [q[0] for q in qs[1:]] == ["query 0", "query 1", "query 2", "query 3"]


def test_a_long_wait_behind_another_run_is_not_has_not_started(tmp_path):
    # the control run waited 90 minutes behind a daily run; the weekly run is not listed yet on this poll
    late = T0 + 90 * 60_000
    c = ctrl("run-weekly", at=T0 + 20_000, end=late - 5_000)
    out = _track(tmp_path, "run-weekly", [[c]], now=late)
    assert out[0]["kind"] == "busy" and out[0]["pending"] == 1 and "45 minutes" not in out[0]["html"]


def test_a_weekly_run_that_drops_off_the_list_is_not_has_not_started(tmp_path):
    c = ctrl("run-weekly")
    out = _track(tmp_path, "run-weekly", [
        [c, wf("weekly", "in_progress", at=T0 + 55_000)],
        [ctrl("plan-new", at=T0 + 60 * 60_000)],  # 20 newer runs pushed both off the list
    ], now=T0 + 3 * 3_600_000)
    assert out[1]["pending"] == 0 and out[1]["kind"] != "bad" and "45 minutes" not in out[1]["html"]
    assert "https://gh/weekly" in out[1]["html"]
