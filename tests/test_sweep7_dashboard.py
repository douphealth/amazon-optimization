"""Regression tests for sweep 7 dashboard findings: a run that only took the engine's box down is not
"fixed by the engine"; same-day runs are ordered by the edit ledger, not by their schedule. JS tests
lift the shipped code out of app.js and run it in Node with small stubs."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from ace import site

JS = (site.ASSETS / "app.js").read_text()
URL = "https://example.com/a/"


def _log(folder: Path, rows: list[tuple[str, str]], url: str = URL) -> None:
    folder.mkdir(parents=True)
    lines = ["site,url,fixes,status,changes"] + [f'example.com,{url},box,{st},"{ch}"' for st, ch in rows]
    (folder / "fix-log.csv").write_text("\n".join(lines) + "\n")


# ---------- bug 1: a box the engine took down is not an engine fix ----------

@pytest.mark.parametrize("changes", ["box_removed_no_product=1", "box_withdrawn_by_plan=1, disclosure_added=1",
                                     "box_withdrawn_by_plan=1, box_added=0"])
def test_box_taken_down_is_not_a_fix(tmp_path, changes):
    _log(tmp_path / "2026-11-23", [("fixed", "box_added=1")])
    _log(tmp_path / "refresh-2026-11-30", [("fixed", changes)])
    rows = site.all_fixes([tmp_path / "2026-11-23"], [tmp_path / "refresh-2026-11-30"])
    assert len(rows) == 1  # the older box_added row is not shown either
    assert rows[0]["status"] == "box_taken_down" and rows[0]["saved_status"] == "fixed"
    assert rows[0]["report"] == "refresh-2026-11-30"


@pytest.mark.parametrize("changes", ["box_removed_no_product=1, rel_added=2", "box_added=1", "rel_added=1",
                                     "box_updated=1 | B000000001 (search)"])
def test_real_fixes_stay_fixed(tmp_path, changes):
    _log(tmp_path / "2026-11-30", [("fixed", changes)])
    assert site.all_fixes([tmp_path / "2026-11-30"])[0]["status"] == "fixed"


def _js(tmp_path, script: str):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is not installed")
    path = tmp_path / "t.js"
    path.write_text(script)
    res = subprocess.run([node, str(path)], capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_dashboard_does_not_count_a_taken_down_box_as_fixed(tmp_path):
    taken = re.search(r'^const TAKEN_DOWN = .*?;$', JS, re.M)
    fixed = re.search(r'^const engineFixed = .*?;$', JS, re.M)
    step = re.search(r'^const nextStep = p => \{.*?^\};$', JS, re.M | re.S)
    assert fixed and step
    script = f"""
const esc = s => String(s), status = (tone, text) => `[${{tone}}] ${{text}}`, hiddenCause = () => "";
const REGRESS = new Map(), boxLine = () => "", liveBoxes = () => ({{}}), removedBoxes = () => ({{}});
const D = {{ boxes: {{}}, drafts: {{}} }}, issue = c => ({{ action: "Add links near the top: " + c }});
let FIXED;
{taken.group(0) if taken else ""}
{fixed.group(0)}
{step.group(0)}
const p = {{ url: "{URL}", codes: ["first_link_late"] }};
FIXED = new Map([[p.url, {{ url: p.url, status: "box_taken_down", changes: "box_removed_no_product=1" }}]]);
const down = {{ fixed: engineFixed(p), step: nextStep(p) }};
FIXED = new Map([[p.url, {{ url: p.url, status: "fixed", changes: "box_added=1" }}]]);
console.log(JSON.stringify({{ down, up: {{ fixed: engineFixed(p), step: nextStep(p) }} }}));
"""
    out = _js(tmp_path, script)
    assert out["down"]["fixed"] is False
    assert "Fixed by the engine" not in out["down"]["step"] and "first_link_late" in out["down"]["step"]
    assert out["up"]["fixed"] is True and "Fixed by the engine" in out["up"]["step"]


# ---------- bug 2: same-day order comes from the edit ledger ----------

def _edits(*runs: str, day: str = "2026-11-30") -> list[dict]:
    """Ledger rows as load_edits returns them (one day: ledger order)."""
    return [{"date": day, "url": URL, "change": "box_updated", "run": r} for r in runs]


def test_monday_weekly_after_daily_is_newest(tmp_path):
    # Monday: the daily refresh (03:41) rebuilt the box, the weekly run (05:17) then saved rel/disclosure.
    _log(tmp_path / "refresh-2026-11-30", [("live_stale_cache", "box_updated=1")])
    _log(tmp_path / "2026-11-30", [("fixed", "rel_added=1")])
    edits = _edits("refresh-2026-11-30", "2026-11-30")
    rows = site.all_fixes([tmp_path / "2026-11-30"], [tmp_path / "refresh-2026-11-30"], edits)
    assert rows[0]["report"] == "2026-11-30" and rows[0]["status"] == "fixed"
    # The reverse order in the ledger: the daily row is the newer one.
    rows = site.all_fixes([tmp_path / "2026-11-30"], [tmp_path / "refresh-2026-11-30"], _edits("2026-11-30", "refresh-2026-11-30"))
    assert rows[0]["report"] == "refresh-2026-11-30"
    # No ledger rows for these runs: the schedules decide (daily 03:41, then the Monday weekly 05:17).
    rows = site.all_fixes([tmp_path / "2026-11-30"], [tmp_path / "refresh-2026-11-30"], _edits("other-run"))
    assert rows[0]["report"] == "2026-11-30"
    rows = site.all_fixes([tmp_path / "2026-11-30"], [tmp_path / "refresh-2026-11-30"])
    assert rows[0]["report"] == "2026-11-30"


def test_box_blocked_without_ledger_follows_the_schedule(tmp_path):
    # Monday: the daily refresh (03:41) found no product and saved nothing (no ledger rows); the weekly
    # run (05:17) then placed the box. Neither has ledger rows to go by: the weekly outcome is newer.
    _log(tmp_path / "refresh-2026-11-30", [("nothing_to_change_in_post_body", "no_matching_product=1")])
    _log(tmp_path / "2026-11-30", [("fixed", "box_added=1")])
    assert URL not in site.box_blocked([tmp_path / "2026-11-30", tmp_path / "refresh-2026-11-30"])
    # A dashboard action is started by hand, after both scheduled runs.
    _log(tmp_path / "control-2026-11-30-5", [("nothing_to_change_in_post_body", "no_matching_product=1")])
    folders = [tmp_path / "2026-11-30", tmp_path / "refresh-2026-11-30", tmp_path / "control-2026-11-30-5"]
    assert site.box_blocked(folders)[URL] == "box_no_product"


def test_ledger_order_leaves_other_days_and_unledgered_runs_in_place(tmp_path):
    folders = [Path("2026-11-29"), Path("2026-11-30"), Path("refresh-2026-11-30"), Path("control-2026-11-30-7"), Path("2026-12-01")]
    edits = _edits("control-2026-11-30-7", "2026-11-30") + _edits("2026-11-29", day="2026-11-29")
    out = site._ledger_order(folders, lambda d: d, edits)
    # Only the two ledgered same-day runs swap; the unledgered daily keeps its slot.
    assert [d.name for d in out] == ["2026-11-29", "control-2026-11-30-7", "refresh-2026-11-30", "2026-11-30", "2026-12-01"]
    folders = [Path("2026-11-30"), Path("refresh-2026-11-30"), Path("control-2026-11-30-7")]
    out = site._ledger_order(folders, lambda d: d, _edits("control-2026-11-30-7", "2026-11-30"))
    assert [d.name for d in out] == ["control-2026-11-30-7", "refresh-2026-11-30", "2026-11-30"]


def test_box_blocked_uses_ledger_order(tmp_path):
    other = "https://example.com/b/"
    _log(tmp_path / "2026-11-30", [("box_not_placed_no_safe_place", "box_no_safe_place=1")])
    _log(tmp_path / "refresh-2026-11-30", [("fixed", "box_added=1")])
    for folder in ("2026-11-30", "refresh-2026-11-30"):  # both runs also saved another page
        with (tmp_path / folder / "fix-log.csv").open("a") as f:
            f.write(f"example.com,{other},rel,fixed,rel_added=1\n")
    folders = [tmp_path / "2026-11-30", tmp_path / "refresh-2026-11-30"]
    # Ledger says the daily refresh ran after the weekly one: its box placement is the newest outcome.
    edits = [{"date": "2026-11-30", "url": other, "change": "rel_added", "run": r} for r in ("2026-11-30", "refresh-2026-11-30")]
    assert URL not in site.box_blocked(folders, edits)
    # Ledger says the weekly run came after: the page is blocked.
    edits.reverse()
    assert site.box_blocked(folders, edits)[URL] == "box_not_placed_no_safe_place"


def test_taken_down_boxes_count_by_their_save_in_the_activity_tiles(tmp_path):
    # A taken-down box whose removal did not show yet is "saved but not visible" under its own cause;
    # one that showed is a live page change, not a hidden one.
    note = re.search(r"^const HIDDEN_CAUSE = .*?^const hiddenNote = fixes => \{.*?^\};$", JS, re.M | re.S)
    live = re.search(r"^  const live = D\.fixes\.filter\(.*?\)\.length", JS, re.M)
    assert note and live
    fixes = [{"status": "fixed"}, {"status": "box_taken_down", "saved_status": "live_stale_cache"},
             {"status": "box_taken_down", "saved_status": "fixed"}]
    script = (f"const num = n => String(n);\nconst D = {{ fixes: {json.dumps(fixes)} }};\n{note.group(0)}\n"
              f"{live.group(0).strip()};\nconsole.log(JSON.stringify([live, D.fixes.length - live, hiddenNote(D.fixes)]));")
    n_live, hidden, text = _js(tmp_path, script)
    assert (n_live, hidden) == (2, 1) and text.startswith("A cache still served the old copy: 1")
    assert 'tile("Saved but not visible", num(D.fixes.length - live), hiddenNote(D.fixes))' in JS
