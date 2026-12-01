"""Regression tests for the dashboard fixes in ace/dashboard/app.js: a purge error on the Live runs
card, worst-first sorting of the Pages table, the dated window on Today's click totals, the daily
refresh label, and dates read from report folder names. Each test lifts the code it covers out of
app.js and runs it in Node with small stubs, so it fails if the shipped code regresses."""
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


ESC = grab(r"^const esc = .*?$")
NUM = grab(r"^const nf = .*?$") + "\n" + grab(r"^const num = .*?$")
DAY = grab(r"^const day = \(iso, short\) => \{.*?^\};$")
SUM = grab(r"^const sum = .*?$")


def run(tmp_path, script: str):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is not installed")
    path = tmp_path / "t.js"
    path.write_text(script)
    res = subprocess.run([node, str(path)], capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


# ---------- day(): a date inside a report folder name ----------

def test_day_reads_the_date_inside_a_report_folder_name(tmp_path):
    out = run(tmp_path, f"{ESC}\n{DAY}\nconsole.log(JSON.stringify([day('refresh-2026-11-30'), day('control-2026-11-29-123', 1),"
                        f" day('2026-11-28T10:00:00Z'), day('no date here'), day('')]));")
    assert out == ["30 Nov 2026", "29 Nov", "28 Nov 2026", "no date here", "–"]


# ---------- the daily refresh label: only run=refresh-<date> ----------

def test_only_the_daily_box_refresh_run_is_labelled_daily(tmp_path):
    assert "/refresh/.test(" not in JS  # both call sites use the exact matcher
    daily = grab(r"^const dailyRun = .*?$")
    runs = ["refresh-2026-11-30", "refresh-content-2026-11-30", "2026-11-28", "", None]
    out = run(tmp_path, f"{daily}\nconsole.log(JSON.stringify({json.dumps(runs)}.map(dailyRun)));")
    assert out == [True, False, False, False, False]


# ---------- Pages table: the first (descending) click puts the worst rows on top ----------

def test_pages_table_descending_sort_is_worst_first(tmp_path):
    keys = {k: grab(r'\{ key: "%s",[^\n]*?sort: (p => [^\n]*?) \},?$' % k) for k in ("sev", "gidx", "depth")}
    lambdas = {k: re.search(r"sort: (p => .*?) \},?$", v).group(1) for k, v in keys.items()}
    pages = [
        {"url": "clean", "sev": 4, "codes": [], "gidx": "Submitted and indexed", "indexed": True, "depth": None},
        {"url": "warn2", "sev": 2, "codes": ["a", "b"], "gidx": "", "indexed": False, "depth": 0.2},
        {"url": "crit1", "sev": 0, "codes": ["c"], "gidx": "Crawled - currently not indexed", "indexed": False, "depth": 0.9},
        {"url": "crit3", "sev": 0, "codes": ["c", "d", "e"], "gidx": "Submitted and indexed", "indexed": True, "depth": 0.5},
    ]
    script = (f"const P = {json.dumps(pages)};\nconst cols = {{{', '.join(f'{k}: {v}' for k, v in lambdas.items())}}};\n"
              "const desc = f => P.slice().sort((a, b) => { const x = f(a), y = f(b); return (x < y ? -1 : x > y ? 1 : 0) * -1; }).map(p => p.url);\n"
              "console.log(JSON.stringify(Object.fromEntries(Object.entries(cols).map(([k, f]) => [k, desc(f)]))));")
    out = run(tmp_path, script)
    assert out["sev"] == ["crit3", "crit1", "warn2", "clean"]  # critical first, more findings first, clean last
    assert out["gidx"][0] == "crit1" and out["gidx"][1] == "warn2"  # not indexed, then not inspected, indexed last
    assert out["depth"] == ["crit1", "crit3", "warn2", "clean"]  # latest first link first, no link last


# ---------- Live runs card: a purge error is not "No old copies left" ----------

PURGE = grab(r"^  const pu = API\.purge;\n.*?(?=^  return card\(\"Live runs\")")
PURGE_STUBS = (f"{ESC}\n{NUM}\nconst plural = (n, one) => `${{n}} ${{one}}`;\nconst status = (sev, text) => `[${{sev}}:${{esc(text)}}]`;\n"
               "const ago = () => 'just now', slot = () => '', shortUrl = u => u;\n")


def test_purge_error_is_shown_instead_of_no_old_copies(tmp_path):
    cases = [{"checked": "2026-11-30T10:00:00Z", "purged": 0, "fresh": 0, "stale": [], "error": "The gateway's token is missing."},
             {"checked": "2026-11-30T10:00:00Z", "purged": 3, "fresh": 1, "stale": []}]
    script = PURGE_STUBS + f"console.log(JSON.stringify({json.dumps(cases)}.map(p => {{ const API = {{ purge: p }};\n{PURGE}\nreturn purge; }})));"
    failed, fine = run(tmp_path, script)
    assert "[serious:Cache clearing failed: The gateway&#39;s token is missing.]" in failed and "No old copies left" not in failed
    assert "[good:No old copies left]" in fine


# ---------- Today > Progress: the click total names the window it sums ----------

def test_progress_clicks_label_names_the_weekly_window(tmp_path):
    fns = grab(r"^const ENGINES = .*?$") + "\n" + grab(r"^function weekly\(tr, key\) \{.*?^\}$") + "\n" + grab(r"^function progressCard\(\) \{.*?^\}$")
    dates = [f"2026-10-{d:02d}" for d in range(4, 32)] + [f"2026-11-{d:02d}" for d in range(1, 30)]  # 57 days: 8 full weeks + 1
    trend = {"dates": dates, "bing": [1] * len(dates), "google": [2] * (len(dates) - 1) + [None]}
    script = (f"{ESC}\n{NUM}\n{DAY}\n{SUM}\n"
              f"const D = {{ sites: [{{ bing_clicks_28: 999, google_clicks_28: 999 }}], trend: {json.dumps(trend)} }};\n"
              "const liveBoxes = () => ({}), boxPlan = () => ({}), spark = () => '', card = (t, b) => b, safe = f => f();\n"
              f"{fns}\nconsole.log(JSON.stringify(progressCard()));")
    html = run(tmp_path, script)
    # every engine reported through 28 Nov, so the 4 weekly sums cover 1 to 28 Nov
    assert "<span>Bing clicks · 1 Nov to 28 Nov</span><b>28</b>" in html
    assert "<span>Google clicks · 1 Nov to 28 Nov</span><b>56</b>" in html
    assert "clicks · 4 weeks" not in html


def test_progress_clicks_label_falls_back_when_the_weeks_have_a_gap(tmp_path):
    fns = grab(r"^const ENGINES = .*?$") + "\n" + grab(r"^function weekly\(tr, key\) \{.*?^\}$") + "\n" + grab(r"^function progressCard\(\) \{.*?^\}$")
    dates = [f"2026-10-{d:02d}" for d in range(4, 32)] + [f"2026-11-{d:02d}" for d in range(1, 29)]  # 8 full weeks
    bing = [1] * len(dates)
    bing[-10] = None  # one missing day drops the week of 15 to 21 Nov, so the last four weekly sums are not back to back
    trend = {"dates": dates, "bing": bing, "google": [2] * len(dates)}
    script = (f"{ESC}\n{NUM}\n{DAY}\n{SUM}\n"
              f"const D = {{ sites: [{{ bing_clicks_28: 999, google_clicks_28: 999 }}], trend: {json.dumps(trend)} }};\n"
              "const liveBoxes = () => ({}), boxPlan = () => ({}), spark = () => '', card = (t, b) => b, safe = f => f();\n"
              f"{fns}\nconsole.log(JSON.stringify(progressCard()));")
    html = run(tmp_path, script)
    assert "<span>Bing clicks · 4 weeks</span><b>28</b>" in html
    assert "<span>Google clicks · 1 Nov to 28 Nov</span><b>56</b>" in html
