"""Sweep 8, CI fixes.

- The push-failed restore (PUSH_REPLAY=1 tools/push.sh ...) no longer aborts once a later weekly run
  has pushed: every conflicted file without a merge of its own (data/gsc/..., data/lift.json, a
  same-day report) keeps main's newer copy, while the ledger still keeps both sides' rows.
- A fix-log merged under PUSH_REPLAY lets the branch's (newer) row win, and in both modes a newer
  saved status other than "fixed" (live_stale_cache, live_unverified) is not dropped.
- docs/START-HERE.md does not promise that the Monday run fixes tracking IDs (`tags` is off).
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import yaml

from test_sweep3_workflows import _from_remote, _git, _push, clones  # noqa: F401  (fixtures)

ROOT = Path(__file__).resolve().parents[1]
LOG = "reports/2026-12-01/fix-log.csv"
HEADER = "site,url,post_id,fixes,status,detail,remaining\n"


def _replay(cwd: Path):
    env = {**os.environ, "PUSH_ATTEMPTS": "2", "PUSH_WAIT": "0", "PUSH_REPLAY": "1", "PUSH_BRANCH": "main",
           "PYTHON": shutil.which("python") or "python", "PYTHONPATH": str(ROOT), "GIT_AUTHOR_NAME": "t",
           "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["bash", str(ROOT / "tools" / "push.sh"), "restore", "data", "reports", "backups"],
                          cwd=cwd, capture_output=True, text=True, env=env, timeout=120)


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)


def _failed_then_later(clones, failed_files: dict[str, str], later_files: dict[str, str]):
    """A common base on main; the failed run commits without pushing; a later run pushes."""
    remote, (failed, later) = clones
    base = {"data/edits.csv": "date,site,url,action\n", "data/gsc/x/meta.json": '{"week": "base"}\n',
            "data/lift.json": '{"week": "base"}\n'}
    _write(later, base)
    _git(later, "add", "-A")
    _git(later, "commit", "-q", "-m", "base")
    _git(later, "push", "-q", "origin", "HEAD:main")
    _git(failed, "pull", "-q", "--rebase", "origin", "main")
    _write(failed, failed_files)
    _git(failed, "add", "-A")
    _git(failed, "commit", "-q", "-m", "the failed run")
    _write(later, later_files)
    assert _push(later, "data", "reports").returncode == 0
    return remote, failed


def test_replay_after_a_later_weekly_run_keeps_mains_copies_and_both_ledger_rows(clones):
    remote, failed = _failed_then_later(
        clones,
        {"data/edits.csv": "date,site,url,action\n2026-12-01,example.com,https://example.com/a/,box\n",
         "data/gsc/x/meta.json": '{"week": "failed"}\n', "data/lift.json": '{"week": "failed"}\n',
         "reports/2026-12-01/pages.csv": "url\nfailed\n"},
        {"data/edits.csv": "date,site,url,action\n2026-12-08,example.com,https://example.com/b/,box\n",
         "data/gsc/x/meta.json": '{"week": "later"}\n', "data/lift.json": '{"week": "later"}\n',
         "reports/2026-12-01/pages.csv": "url\nlater\n"})
    done = _replay(failed)
    assert done.returncode == 0, done.stderr  # before: "cannot merge data/gsc/x/meta.json automatically"
    ledger = _from_remote(remote, "data/edits.csv")
    assert "https://example.com/a/" in ledger and "https://example.com/b/" in ledger
    check = remote.parent / "check"
    assert "later" in (check / "data" / "gsc" / "x" / "meta.json").read_text()
    assert "later" in (check / "data" / "lift.json").read_text()
    assert "later" in (check / "reports" / "2026-12-01" / "pages.csv").read_text()


def test_replay_fix_log_keeps_the_branchs_row_unless_only_the_replayed_run_saved(clones):
    remote, failed = _failed_then_later(
        clones,
        {LOG: HEADER + "example.com,https://example.com/a/,1,box,fixed,old,\n"
                       "example.com,https://example.com/b/,2,box,fixed,old,\n"
                       "example.com,https://example.com/c/,3,box,fixed,old,\n"},
        {LOG: HEADER + "example.com,https://example.com/a/,1,box,live_stale_cache,new,\n"
                       "example.com,https://example.com/b/,2,,nothing_to_change,new,\n"
                       "example.com,https://example.com/c/,3,box,fixed,new,\n"})
    done = _replay(failed)
    assert done.returncode == 0, done.stderr
    merged = _from_remote(remote, LOG)
    assert "https://example.com/a/,1,box,live_stale_cache,new" in merged  # newer saved row wins
    assert "https://example.com/b/,2,box,fixed,old" in merged  # a save is never replaced by "nothing to do"
    assert "https://example.com/c/,3,box,fixed,new" in merged
    assert ",old," not in merged.replace("https://example.com/b/,2,box,fixed,old", "")


def test_rerun_fix_log_keeps_this_runs_newer_unverified_save(clones):
    """No replay: the branch saved the page as "fixed", this attempt saved it again as
    live_unverified. This attempt's row wins (before: only "fixed" could replace a saved row)."""
    remote, (one, two) = clones
    for clone, row in ((one, "example.com,https://example.com/a/,1,box,fixed,first,\n"),
                       (two, "example.com,https://example.com/a/,1,box,live_unverified,second,\n")):
        _write(clone, {LOG: HEADER + row})
    assert _push(one, "reports").returncode == 0
    second = _push(two, "reports")
    assert second.returncode == 0, second.stderr
    assert "live_unverified,second" in _from_remote(remote, LOG)


def test_replay_still_stops_on_a_conflicted_saved_fingerprints_file():
    text = (ROOT / "tools" / "push.sh").read_text()
    assert '[ "$f" != "data/products/saved-fingerprints.json" ]' in text and '[ "$f" != "data/edits.csv" ]' in text


def test_owner_guide_does_not_promise_tracking_id_fixes():
    guide = (ROOT / "docs" / "START-HERE.md").read_text()
    cfg = yaml.safe_load((ROOT / "sites.yaml").read_text())
    assert "tags" not in cfg["auto_fix"]
    assert "fix tracking IDs" not in guide
    assert f"crawl all {len(cfg['sites'])} sites" in guide
