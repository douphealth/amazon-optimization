"""Leftovers of the third sweep: rollback re-reads after an ambiguous save, the registry merge driver
treats an emptied side as a conflict, and killed runs' temp files are never committed."""
import json
from pathlib import Path

import pytest

from ace import registry_merge, rollback
from tests.test_transform import URL, WP, _saved

ROOT = Path(__file__).resolve().parents[1]


def _kw(tmp_path, registry, factory):
    return dict(backups=tmp_path / "backups", registry=registry, wp_factory=factory, today="2026-11-30")


def test_a_rollback_save_that_applied_but_timed_out_is_recorded_as_restored(tmp_path):
    raw, cfg, registry = _saved(tmp_path)

    class AppliedThenTimedOut(WP):
        def save(self, kind, post_id, content):
            super().save(kind, post_id, content)
            raise TimeoutError("read timed out")

        def find_by_id(self, post_id, url):
            return self.find(url)

    result = rollback.rollback(cfg, URL, apply=True, **_kw(tmp_path, registry, AppliedThenTimedOut))
    assert result.status == "restored"


def test_a_rollback_save_that_did_not_apply_still_fails(tmp_path):
    raw, cfg, registry = _saved(tmp_path)

    class Refused(WP):
        def save(self, kind, post_id, content):
            raise TimeoutError("read timed out")

        def find_by_id(self, post_id, url):
            return self.find(url)

    with pytest.raises(TimeoutError):
        rollback.rollback(cfg, URL, apply=True, **_kw(tmp_path, registry, Refused))


def test_the_merge_driver_never_reads_an_emptied_side_as_every_box_removed(tmp_path):
    entry = {"https://x.com/a/": {"site": "x.com", "asins": ["B000000001"]}}
    base, ours, theirs = (tmp_path / n for n in ("base", "ours", "theirs"))
    base.write_text(json.dumps(entry))
    ours.write_text(json.dumps(entry))
    theirs.write_text("")
    assert registry_merge.main([str(base), str(ours), str(theirs)]) == 1
    assert json.loads(ours.read_text()) == entry                       # left untouched for git
    base.write_text("")                                                  # a new file on both sides merges as before
    theirs.write_text(json.dumps(entry))
    assert registry_merge.main([str(base), str(ours), str(theirs)]) == 0


def test_temp_files_are_ignored_and_the_gateway_never_sends_an_email():
    assert "*.tmp" in (ROOT / ".gitignore").read_text().split()
    worker = (ROOT / "infra" / "gateway" / "worker.js").read_text()
    assert 'requested_by: "dashboard"' in worker and "requested_by: identity.email" not in worker
