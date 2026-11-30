"""Regression tests for the rollback / saved-fingerprints defects: one backup per save, the chain
of saves after the one undone, the editor's removed box, a damaged or concurrently written
fingerprint file, and the dashboard after a rollback. Everything here is offline."""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from ace import products, rollback, saves, site
from ace import transform as t
from tests.test_transform import URL, WP, _saved, live, run_fix

ROOT = Path(__file__).resolve().parents[1]
EDITOR = '<h2>Added by an editor</h2><p>Editor words. <a href="https://www.amazon.com/dp/B000000009?tag=papalex-ex-20">pick</a></p>'
RUN = "2026-11-30"


def _kw(tmp_path, registry, **extra):
    return dict(backups=tmp_path / "backups", registry=registry, wp_factory=WP, today=RUN, **extra)


def _verify():
    return live({"visitor": lambda: WP.store[URL], "busted": None})


# ---------- the fingerprint file ----------

def test_record_refuses_to_overwrite_an_unreadable_file(tmp_path):
    path = tmp_path / "saved.json"
    saves.record(path, "https://a.com/x", "a.com", 1, RUN, "<p>a</p>", today=RUN)
    saves.record(path, "https://b.com/y", "b.com", 2, RUN, "<p>b</p>", today=RUN)
    damaged = path.read_text()[: len(path.read_text()) // 2]
    path.write_text(damaged)
    with pytest.raises(ValueError):
        saves.record(path, "https://c.com/z", "c.com", 3, RUN, "<p>c</p>", today=RUN)
    assert path.read_text() == damaged
    assert saves.load(path) == {}  # readers still fail safe (no record, so rollback refuses)


def test_record_replaces_the_file_in_one_step(tmp_path, monkeypatch):
    path = tmp_path / "saved.json"
    saves.record(path, "https://a.com/x", "a.com", 1, RUN, "<p>a</p>", today=RUN)
    before = path.read_text()

    def killed(*a, **k):
        raise KeyboardInterrupt("killed mid-write")

    monkeypatch.setattr(saves.os, "replace", killed)
    with pytest.raises(KeyboardInterrupt):
        saves.record(path, "https://b.com/y", "b.com", 2, RUN, "<p>b</p>", today=RUN)
    assert path.read_text() == before and sorted(p.name for p in tmp_path.iterdir()) == ["saved.json", "saved.json.lock"]


def _save(run, date, sha, before=None):
    s = {"run": run, "date": date, "sha": sha, "backup": f"backups/a.com/1-{run}.html"}
    if before:
        s["before"] = before
    return s


def test_merge_files_unions_both_sides(tmp_path):
    shared = _save("2026-11-23", "2026-11-23", "s0")
    base = {"a.com/x": {"site": "a.com", "post_id": 1, "saves": [shared]}}
    ours = {"a.com/x": {"site": "a.com", "post_id": 1, "saves": [shared, _save("2026-11-30", "2026-11-30", "s2", "s1")]},
            "a.com/new": {"site": "a.com", "post_id": 5, "saves": [_save("2026-11-30", "2026-11-30", "n1")]}}
    theirs = {"a.com/x": {"site": "a.com", "post_id": 1, "saves": [shared, _save("rollback-2026-11-23", "2026-11-25", "s1", "s0")]},
              "b.com/y": {"site": "b.com", "post_id": 2, "saves": [_save("2026-11-24", "2026-11-24", "y1")]}}
    files = {}
    for name, data in (("base", base), ("ours", ours), ("theirs", theirs)):
        files[name] = tmp_path / name
        files[name].write_text(json.dumps(data))
    assert saves.merge_files(files["base"], files["ours"], files["theirs"]) == 0
    merged = json.loads(files["ours"].read_text())
    assert sorted(merged) == ["a.com/new", "a.com/x", "b.com/y"]
    assert [s["sha"] for s in merged["a.com/x"]["saves"]] == ["s0", "s1", "s2"]  # no duplicate, date order
    assert merged["b.com/y"] == theirs["b.com/y"] and merged["a.com/new"] == ours["a.com/new"]


def test_merge_files_is_a_conflict_when_a_side_is_unreadable(tmp_path):
    ours, theirs, base = tmp_path / "ours", tmp_path / "theirs", tmp_path / "base"
    ours.write_text(json.dumps({"a.com/x": {"site": "a.com", "post_id": 1, "saves": []}}))
    theirs.write_text("{ broken")
    base.write_text("")
    before = ours.read_text()
    assert saves.merge_files(base, ours, theirs) == 1 and ours.read_text() == before


def test_merge_driver_command_line(tmp_path):
    ours, theirs, base = tmp_path / "ours", tmp_path / "theirs", tmp_path / "base"
    base.write_text("{}")
    ours.write_text(json.dumps({"a.com/x": {"site": "a.com", "post_id": 1, "saves": [_save("r1", "2026-11-30", "s1")]}}))
    theirs.write_text(json.dumps({"b.com/y": {"site": "b.com", "post_id": 2, "saves": [_save("r1", "2026-11-30", "y1")]}}))
    done = subprocess.run([sys.executable, "-m", "ace.saves", "merge", str(base), str(ours), str(theirs)], cwd=ROOT,
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert sorted(json.loads(ours.read_text())) == ["a.com/x", "b.com/y"]
