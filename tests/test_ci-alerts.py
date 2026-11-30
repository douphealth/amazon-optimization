"""Truthful run records, alerts, the registry merge and the push helper: offline, no real HTTP."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from ace import products, registry_merge

ROOT = Path(__file__).resolve().parent.parent


# ---------- registry merge ----------

def rec(run, asins=("B000000001",), **extra):
    return {"site": "example.com", "post_id": 1, "run": run, "title": "T", "asins": list(asins), "sources": ["search"],
            "name_fp": ["a"], "image_fp": ["b"], **extra}


def test_registry_merge_unions_additions_from_both_sides():
    base = {"https://example.com/a/": rec("2026-11-26")}
    ours = {**base, "https://example.com/b/": rec("2026-11-28")}
    theirs = {**base, "https://example.com/c/": rec("refresh-2026-11-29")}
    merged = registry_merge.merge(base, ours, theirs)
    assert list(merged) == ["https://example.com/a/", "https://example.com/b/", "https://example.com/c/"]


def test_registry_merge_prefers_the_newer_record_for_the_same_url():
    base = {"u": rec("2026-11-26")}
    ours = {"u": rec("refresh-2026-11-29", asins=["B000000002"])}
    theirs = {"u": rec("2026-11-28", asins=["B000000003"])}
    assert registry_merge.merge(base, ours, theirs)["u"]["asins"] == ["B000000002"]
    assert registry_merge.merge(base, theirs, ours)["u"]["asins"] == ["B000000002"]  # order does not matter
    # a `checked` date counts as well as the run
    newer_check = {"u": rec("2026-11-26", asins=["B000000004"], checked="2026-11-30")}
    assert registry_merge.merge(base, newer_check, theirs)["u"]["asins"] == ["B000000004"]
    # only one side changed it: that change wins whatever the dates say
    assert registry_merge.merge(base, base, {"u": rec("2026-11-20", asins=["B000000005"])})["u"]["asins"] == ["B000000005"]


def test_registry_merge_never_drops_removed_by_editor():
    base = {"u": rec("2026-11-26")}
    flagged = {"u": rec("2026-11-26", removed_by_editor="2026-11-27")}
    rebuilt = {"u": rec("refresh-2026-11-29", asins=["B000000009"])}  # newer, but lacks the flag
    merged = registry_merge.merge(base, flagged, rebuilt)
    assert merged["u"]["removed_by_editor"] == "2026-11-27"
    # a side deleting a flagged record does not delete it
    assert "u" in registry_merge.merge(flagged, {}, flagged)
    assert registry_merge.merge(base, {}, flagged)["u"]["removed_by_editor"] == "2026-11-27"


def test_registry_merge_respects_a_real_removal():
    base = {"u": rec("2026-11-26"), "v": rec("2026-11-26")}
    removed = {"v": rec("2026-11-26")}            # the box went: no product qualified
    untouched = dict(base)
    assert list(registry_merge.merge(base, removed, untouched)) == ["v"]
    changed = {"u": rec("refresh-2026-11-29"), "v": rec("2026-11-26")}  # the other side rebuilt it
    assert "u" in registry_merge.merge(base, removed, changed)


def test_registry_merge_writes_the_same_layout_as_save_registry(tmp_path):
    reg = {"https://example.com/b/": rec("2026-11-28"), "https://example.com/a/": rec("2026-11-26", title="Café")}
    products.save_registry(reg, tmp_path / "saved.json")
    assert registry_merge.dumps(reg) == (tmp_path / "saved.json").read_text()


def test_registry_merge_cli_writes_over_the_current_version_and_rejects_bad_json(tmp_path):
    base, ours, theirs = tmp_path / "o", tmp_path / "a", tmp_path / "b"
    base.write_text("{}")
    ours.write_text(json.dumps({"x": rec("2026-11-28")}))
    theirs.write_text(json.dumps({"y": rec("2026-11-29")}))
    assert registry_merge.main([str(base), str(ours), str(theirs)]) == 0
    assert set(json.loads(ours.read_text())) == {"x", "y"}
    theirs.write_text("<<<<<<< HEAD\n")
    assert registry_merge.main([str(base), str(ours), str(theirs)]) == 1


# ---------- tools/push.sh ----------

def _git(cwd, *args, check=True):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=check, env=env)


def _push(cwd, *paths, attempts=2):
    env = {**os.environ, "PUSH_ATTEMPTS": str(attempts), "PUSH_WAIT": "0", "PYTHON": shutil.which("python") or "python",
           "PYTHONPATH": str(ROOT), "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["bash", str(ROOT / "tools" / "push.sh"), "test run", *paths], cwd=cwd, capture_output=True,
                          text=True, env=env, timeout=120)


@pytest.fixture
def remote_and_clones(tmp_path):
    if not shutil.which("git"):
        pytest.skip("git is not installed")
    remote = tmp_path / "remote.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    seed = tmp_path / "seed"
    _git(tmp_path, "clone", "-q", str(remote), str(seed))
    _git(seed, "checkout", "-q", "-b", "main")
    (seed / "data" / "products").mkdir(parents=True)
    shutil.copy(ROOT / ".gitattributes", seed / ".gitattributes")
    (seed / "data" / "products" / "boxes.json").write_text(registry_merge.dumps({"https://example.com/a/": rec("2026-11-26")}))
    (seed / "data" / "health.json").write_text("{}\n")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-q", "-m", "seed")
    _git(seed, "push", "-q", "origin", "main")
    clones = []
    for name in ("one", "two"):
        clone = tmp_path / name
        _git(tmp_path, "clone", "-q", str(remote), str(clone))
        clones.append(clone)
    return remote, clones


def test_push_helper_merges_concurrent_registry_additions(remote_and_clones):
    remote, (one, two) = remote_and_clones
    for clone, url, run in ((one, "https://example.com/b/", "2026-11-28"), (two, "https://example.com/c/", "refresh-2026-11-29")):
        path = clone / "data" / "products" / "boxes.json"
        reg = json.loads(path.read_text())
        reg[url] = rec(run)
        path.write_text(registry_merge.dumps(reg))
        (clone / "data" / "health.json").write_text(json.dumps({"from": clone.name}) + "\n")
    first = _push(one, "data")
    assert first.returncode == 0, first.stderr
    second = _push(two, "data")  # behind the remote, and both edited the registry next to each other
    assert second.returncode == 0, second.stderr
    check = remote.parent / "check"
    _git(remote.parent, "clone", "-q", str(remote), str(check))
    merged = json.loads((check / "data" / "products" / "boxes.json").read_text())
    assert set(merged) == {"https://example.com/a/", "https://example.com/b/", "https://example.com/c/"}
    assert json.loads((check / "data" / "health.json").read_text()) == {"from": "two"}  # this run's copy wins
    assert _git(check, "log", "--format=%s").stdout.split("\n")[:2] == ["test run", "test run"]


def test_push_helper_fails_when_it_cannot_push(remote_and_clones, tmp_path):
    remote, (one, _) = remote_and_clones
    (one / "data" / "new.txt").write_text("x")
    _git(one, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    result = _push(one, "data")
    assert result.returncode != 0
    assert "could not push after 2 attempts" in result.stderr


def test_push_helper_fails_on_a_conflict_it_cannot_merge(remote_and_clones):
    remote, (one, two) = remote_and_clones
    for clone in (one, two):
        (clone / "data" / "notes.txt").write_text(f"written by {clone.name}\n")
    assert _push(one, "data").returncode == 0
    result = _push(two, "data")
    assert result.returncode != 0 and "cannot merge data/notes.txt" in result.stderr
    assert not (two / ".git" / "rebase-merge").exists()  # the rebase was cleaned up
