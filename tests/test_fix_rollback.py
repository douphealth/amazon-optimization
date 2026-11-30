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


# ---------- one backup per save, and the chain of saves ----------

def test_a_repeated_run_keeps_its_own_backup_and_rollback_keeps_the_editors_edit(tmp_path):
    raw, cfg, registry = _saved(tmp_path)
    edited = WP.store[URL] + EDITOR  # an editor adds a section after the engine's save
    action, _ = run_fix(tmp_path, edited, _verify())  # the same run name again (same day, default --out)
    assert action.status == "fixed" and WP.store[URL] != edited
    folder = tmp_path / "backups" / "example.com"
    assert sorted(p.name for p in folder.iterdir()) == ["7-2026-11-30-2.html", "7-2026-11-30.html"]
    assert "Editor words" in (folder / "7-2026-11-30-2.html").read_text()
    assert "Editor words" not in (folder / "7-2026-11-30.html").read_text()  # the oldest copy is kept
    record = saves.latest(tmp_path / "data" / "products" / "saved-fingerprints.json", URL)
    assert record["saves"][-1]["backup"].endswith("7-2026-11-30-2.html")
    assert record["saves"][-1]["before"] == saves.fingerprint(edited)

    done = rollback.rollback(cfg, URL, apply=True, **_kw(tmp_path, registry))
    assert done.status == "restored" and "Editor words" in WP.store[URL]  # only the second save is undone
    assert done.backup.endswith("7-2026-11-30-2.html")


def test_rollback_refuses_when_someone_edited_between_two_engine_saves(tmp_path):
    raw, cfg, registry = _saved(tmp_path)
    edited = WP.store[URL] + EDITOR
    run_fix(tmp_path, edited, _verify(), run="2026-12-07")  # a later run saves over the editor's edit
    kw = _kw(tmp_path, registry)
    result = rollback.rollback(cfg, URL, run=RUN, apply=True, **kw)
    assert result.status == "refused_edited_between_saves" and result.refused and "2026-12-07" in result.detail
    assert "Editor words" in WP.store[URL] and WP.saves == [7]
    # The same refusal for a repeated run name: undoing the run's first save would drop the edit.
    raw, cfg, registry = _saved(tmp_path / "again")
    run_fix(tmp_path / "again", WP.store[URL] + EDITOR, _verify())
    result = rollback.rollback(cfg, URL, run=RUN, apply=True, **_kw(tmp_path / "again", registry))
    assert result.status == "refused_edited_between_saves" and "Editor words" in WP.store[URL]


def test_rollback_over_an_unbroken_chain_of_engine_saves_still_works(tmp_path):
    raw, cfg, registry = _saved(tmp_path)
    run_fix(tmp_path, WP.store[URL] + EDITOR, _verify(), run="2026-12-07")
    record_path = tmp_path / "data" / "products" / "saved-fingerprints.json"
    data = json.loads(record_path.read_text())
    entry = data["example.com/soil-guide"]
    entry["saves"][-1]["before"] = entry["saves"][0]["sha"]  # as if the engine saved over its own body
    record_path.write_text(json.dumps(data))
    result = rollback.rollback(cfg, URL, run=RUN, **_kw(tmp_path, registry))
    assert result.status == "would_restore" and "2026-12-07" in result.detail
    del entry["saves"][-1]["before"]  # a save recorded before `before` existed proves nothing
    record_path.write_text(json.dumps(data))
    assert rollback.rollback(cfg, URL, run=RUN, **_kw(tmp_path, registry)).status == "refused_edited_between_saves"


def test_an_identical_repeat_backup_is_not_duplicated(tmp_path):
    raw, cfg, registry = _saved(tmp_path)
    run_fix(tmp_path, raw, _verify())  # the same run, the same body found again
    assert [p.name for p in (tmp_path / "backups" / "example.com").iterdir()] == ["7-2026-11-30.html"]


# ---------- the editor's removed box ----------

def test_rollback_keeps_a_box_an_editor_removed_out_of_the_box_plan(tmp_path):
    raw, cfg, registry = _saved(tmp_path)  # the backup holds the engine's box marker
    reg = products.load_registry(registry)
    reg[URL]["removed_by_editor"] = "2026-12-07"
    products.save_registry(reg, registry)
    result = rollback.rollback(cfg, URL, apply=True, **_kw(tmp_path, registry))
    assert result.status == "restored" and "an editor removed it" in result.detail
    assert products.load_registry(registry) == reg  # the flag survives: the engine never re-inserts it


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
