"""Regression tests for the third sweep's live-write fixes: the fix log is written as each save goes
live (a killed run still queues its saves for the cache purge), a save answered with a timeout but
applied by WordPress is recorded as saved, and the registry is replaced atomically. Offline."""
import csv

import pytest
import requests

from ace import fixer, ledger, products, purgequeue, saves
from ace.config import Config
from tests.test_sweep_write_path import URL2, _fingerprints, _rows, _run
from tests.test_transform import SITE, URL, WP, boxed_post, live

LOG = ("reports", "2026-11-30", "fix-log.csv")


def _log(tmp_path):
    with tmp_path.joinpath(*LOG).open() as f:
        return {r["url"]: r["status"] for r in csv.DictReader(f)}


# ---------- 5: a killed run still leaves a fix log of the saves it made ----------

def test_a_run_killed_during_verification_has_already_logged_its_live_save(tmp_path):
    WP.store, WP.ids, WP.saves = {URL: boxed_post(), URL2: boxed_post()}, {URL2: 8}, []
    cfg = Config("papalex", "www.amazon.com", [SITE], auto_fix=["rel"])

    def killed(url, site):
        raise KeyboardInterrupt  # the runner cancels the job (SIGINT) while the first page is verified

    with pytest.raises(KeyboardInterrupt):
        fixer.run(cfg, _rows(cfg, dict(WP.store)), tmp_path / "reports" / "2026-11-30", apply=True,
                  backups=tmp_path / "backups", pause=0, wp_factory=WP, verify=killed, log=lambda *_: None)
    assert WP.saves == [7]
    logged = _log(tmp_path)
    assert logged == {URL: "live_unverified"}  # the saved page, and only it
    assert logged[URL] in purgequeue.PURGE_STATUSES


def _unchanged(monkeypatch):
    monkeypatch.setattr(fixer.verification, "verify", lambda *a: (fixer.verification.UNCHANGED, ["still there"]))


def test_the_final_status_replaces_the_row_written_when_the_save_went_live(tmp_path, monkeypatch):
    _unchanged(monkeypatch)  # a saved status other than "fixed", which the merge alone would not let replace the row
    acts = _run(tmp_path, {URL: boxed_post()})
    assert acts[0].status == "saved_but_live_page_unchanged"
    assert _log(tmp_path) == {URL: "saved_but_live_page_unchanged"}


def test_an_earlier_fixed_row_in_the_same_report_gives_way_to_a_later_save(tmp_path, monkeypatch):
    # Sweep 7: a later save of the page must replace the earlier row (its changes are what is live now).
    _unchanged(monkeypatch)
    path = tmp_path.joinpath(*LOG)
    path.parent.mkdir(parents=True)
    path.write_text(",".join(fixer.LOG_FIELDS) + f"\nexample.com,{URL},7,rel,fixed,,\n")
    acts = _run(tmp_path, {URL: boxed_post()})
    assert acts[0].status != "fixed" and ledger.saved(acts[0].status)
    assert _log(tmp_path) == {URL: "saved_but_live_page_unchanged"}
    assert not list(path.parent.glob(".fix-log.csv.*.tmp"))


# ---------- 6: a save WordPress applied but answered with a timeout is recorded ----------

class TimesOut(WP):
    applies = True

    def save(self, kind, post_id, content):
        if TimesOut.applies:
            super().save(kind, post_id, content)  # WordPress finishes the update after the client gave up
        raise requests.ReadTimeout("read timed out")

    def find_by_id(self, post_id, url):
        return self.find(url)


def test_a_save_that_timed_out_but_applied_is_recorded_as_saved(tmp_path):
    TimesOut.applies = True
    acts = _run(tmp_path, {URL: boxed_post()}, wp_factory=TimesOut)
    assert ledger.saved(acts[0].status), acts[0].status
    assert saves.fingerprint(WP.store[URL]) in _fingerprints(tmp_path).read_text()  # recorded for rollback
    assert _log(tmp_path)[URL] in purgequeue.PURGE_STATUSES


def test_a_save_that_timed_out_and_did_not_apply_is_an_error(tmp_path):
    TimesOut.applies = False
    acts = _run(tmp_path, {URL: boxed_post()}, wp_factory=TimesOut)
    assert acts[0].status == "error" and "ReadTimeout" in acts[0].detail
    assert not _fingerprints(tmp_path).exists()


def test_a_save_error_whose_reread_fails_stays_an_error(tmp_path):
    class Down(TimesOut):
        saves_tried = 0

        def save(self, kind, post_id, content):
            Down.saves_tried += 1
            return super().save(kind, post_id, content)

        def find_by_id(self, post_id, url):
            if not Down.saves_tried:  # the check before the save (fixer: never overwrite a concurrent edit)
                return super().find_by_id(post_id, url)
            raise requests.ConnectionError("down")

    TimesOut.applies = True
    acts = _run(tmp_path, {URL: boxed_post()}, wp_factory=Down)
    assert acts[0].status == "error" and "ReadTimeout" in acts[0].detail


def test_a_failed_reread_before_the_save_saves_nothing(tmp_path):
    class Unreadable(TimesOut):
        def find_by_id(self, post_id, url):
            raise requests.ConnectionError("down")

        def save(self, kind, post_id, content):
            raise AssertionError("no save without confirming the post is unchanged")

    acts = _run(tmp_path, {URL: boxed_post()}, wp_factory=Unreadable)
    assert acts[0].status == "error" and "ConnectionError" in acts[0].detail


# ---------- 9: the registry is replaced atomically ----------

def test_save_registry_never_leaves_a_truncated_file(tmp_path, monkeypatch):
    path = tmp_path / "boxes.json"
    products.save_registry({URL: {"asins": ["B0AAAA0001"]}}, path)
    before = path.read_text()

    def killed(src, dst):
        raise KeyboardInterrupt  # killed after the temp file was written, before the rename

    monkeypatch.setattr(products.os, "replace", killed)
    with pytest.raises(KeyboardInterrupt):
        products.save_registry({}, path)
    assert path.read_text() == before
    assert products.load_registry(path) == {URL: {"asins": ["B0AAAA0001"]}}
    assert [p.name for p in tmp_path.iterdir()] == ["boxes.json"]  # no temp file left behind
