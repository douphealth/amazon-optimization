"""Regression tests for sweep 8 dashboard findings: the top-bar run chip skips a late scheduled run the
gateway marked skipped_work, as the status card does. JS tests lift the shipped code out of app.js and
run it in Node with small stubs."""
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


CHIP = "\n".join([
    "const esc = s => String(s); const icon = () => '';",
    grab(r"^const API = .*?$"), "const ACTIONS = {}; const WORKFLOW_NAME = { weekly: 'Full engine run' };",
    "const status = (s, t) => `[${s}] ${t}`; const ago = x => `@${x}`;",
    "const runState = r => [r.conclusion === 'success' ? 'good' : 'bad', r.conclusion === 'success' ? 'Succeeded' : 'Failed'];",
    grab(r"^function liveChip\(\) \{.*?^\}$"),
])


def test_live_chip_skips_a_late_scheduled_run_that_did_no_work(tmp_path):
    runs = [
        {"workflow": "weekly", "status": "completed", "conclusion": "success", "skipped_work": True,
         "updated_at": "late"},
        {"workflow": "weekly", "status": "completed", "conclusion": "failure", "updated_at": "real"},
    ]
    out = run(tmp_path, CHIP + f"""
API.state = "on"; API.runs = {json.dumps(runs)};
const chip = liveChip();
API.runs = [API.runs[0]];
console.log(JSON.stringify({{ chip, onlySkipped: liveChip() }}));""")
    assert "@real" in out["chip"] and "@late" not in out["chip"] and "failed" in out["chip"]
    assert "@late" not in out["onlySkipped"] and "No runs yet" in out["onlySkipped"]
