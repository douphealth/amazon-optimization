"""Sweep 7 regressions in the write path: a checked-date-only change no longer wins a registry merge
over the other side's box rebuild, a second save of a page into the same report replaces its fix-log
row, and rolling back a save that upgraded the engine's old text box no longer flags the page as
editor-removed while that text box stays live. Offline."""
import csv

from ace import fixer, products, registry_merge, rollback, saves, verification
from ace import transform as t
from ace.config import Config, Site
from ace.page import Page
from ace.score import Row
from tests.test_sweep5_writes import _row
from tests.test_transform import SITE, URL, WP, boxed_post

from ace import fixes

U = "https://example.com/soil-guide/"


# ---------- 1: registry merge keeps the box rebuild over a checked-date-only change ----------

def _records():
    base = {"site": "example.com", "asins": ["A"], "name_fp": "n1", "image_fp": "i1", "run": "2026-11-28", "checked": "2026-11-29"}
    rebuilt = {**base, "asins": ["B"], "name_fp": "n2", "image_fp": "i2", "run": "refresh-2026-11-30", "checked": "2026-11-30"}
    checked = {**base, "checked": "2026-12-01"}
    return base, rebuilt, checked


def test_a_checked_only_side_does_not_undo_the_other_sides_rebuild():
    base, rebuilt, checked = _records()
    for ours, theirs in ((rebuilt, checked), (checked, rebuilt)):
        out = registry_merge.merge({U: base}, {U: ours}, {U: theirs})[U]
        assert out["asins"] == ["B"] and out["name_fp"] == "n2" and out["run"] == "refresh-2026-11-30"
        assert out["checked"] == rebuilt["checked"]  # a later check on A cannot certify B


def test_a_same_day_checked_only_change_on_the_incoming_side_loses_to_the_rebuild():
    base, rebuilt, _ = _records()
    checked = {**base, "checked": "2026-11-30"}
    assert registry_merge.merge({U: base}, {U: rebuilt}, {U: checked})[U]["asins"] == ["B"]


def test_both_sides_rebuilding_still_goes_to_the_newer_record():
    base, rebuilt, _ = _records()
    later = {**base, "asins": ["C"], "run": "refresh-2026-12-01", "checked": "2026-12-01"}
    assert registry_merge.merge({U: base}, {U: rebuilt}, {U: later})[U]["asins"] == ["C"]
    assert registry_merge.merge({U: base}, {U: later}, {U: rebuilt})[U]["asins"] == ["C"]


# ---------- 2: a second save of the same page into one report replaces its fix-log row ----------

def _action(status, detail):
    row = Row(site=Site(domain="example.com", name="Example", tags=["papalex-ex-20"]), page=Page(url=U, status=200), gsc=None)
    return fixer.Action(row=row, fixes=["box"], status=status, detail=detail, post_id=7)


def _log(out):
    with (out / "fix-log.csv").open() as f:
        return {r["url"]: r for r in csv.DictReader(f)}


def test_a_later_save_replaces_an_earlier_saves_row(tmp_path):
    out = tmp_path / "reports" / "refresh-2026-12-01"
    fixer.write_log(out, [_action(verification.FIXED, "box_updated=1 | A")])
    second = _action(verification.UNVERIFIED, "box_updated=1 | B")
    logged = fixer.write_log(out, [second])  # the immediate write after run 2's save
    assert logged == {U} and _log(out)[U]["changes"] == "box_updated=1 | B"
    second.status = verification.STALE
    fixer.write_log(out, [second], overwrite=logged)
    assert _log(out)[U]["status"] == verification.STALE and _log(out)[U]["changes"] == "box_updated=1 | B"


def test_a_run_with_nothing_to_do_still_keeps_the_earlier_saves_row(tmp_path):
    out = tmp_path / "reports" / "2026-12-01"
    fixer.write_log(out, [_action(verification.FIXED, "box_updated=1 | A")])
    fixer.write_log(out, [_action("nothing_to_change_in_post_body", "")])
    assert _log(out)[U]["status"] == verification.FIXED and _log(out)[U]["changes"] == "box_updated=1 | A"


# ---------- 3: rolling back a text-box upgrade forgets the entry instead of flagging it ----------

def test_rolling_back_an_upgrade_of_the_old_text_box_does_not_flag_the_page_removed(tmp_path):
    text_box = fixes.box(_row("papalex-ex-20"), prefix="papalex")
    assert t.find_box(text_box) and 'data-ace-box' not in text_box
    before = boxed_post(text_box)  # the engine's old text box
    placed = boxed_post()          # the save upgraded it to a product box
    backups, run = tmp_path / "backups", "2026-12-01"
    backup = fixer._backup_file(backups / "example.com", 7, run, t.backup_copy(before))
    fingerprints = tmp_path / "data" / "products" / "saved-fingerprints.json"
    saves.record(fingerprints, URL, "example.com", 7, run, placed, str(backup), before=before)
    registry = tmp_path / "data" / "products" / "boxes.json"
    products.save_registry({URL: {"site": "example.com", "asins": ["B0AAAA0001", "B0BBBB0001"], "run": run}}, registry)
    WP.store, WP.ids, WP.saves = {URL: placed}, {}, []
    cfg = Config("papalex", "www.amazon.com", [SITE])
    kw = dict(backups=backups, registry=registry, wp_factory=WP, fingerprints=fingerprints, today=run)
    dry = rollback.rollback(cfg, URL, **kw)
    assert dry.status == "would_restore" and "will not put it back" not in dry.detail and "text box" in dry.detail
    done = rollback.rollback(cfg, URL, apply=True, **kw)
    assert done.status == "restored" and t.find_box(WP.store[URL]) == t.find_box(text_box)
    assert URL not in products.load_registry(registry)  # not editor-removed: the engine may upgrade it again


def test_rolling_back_a_save_that_left_the_text_box_as_it_was_leaves_the_registry_alone(tmp_path):
    text_box = fixes.box(_row("papalex-ex-20"), prefix="papalex")
    before = boxed_post(text_box)
    after = before.replace("</p>", " Updated.</p>", 1)  # the save changed the article, not the box
    assert after != before and t.find_box(after) == t.find_box(before)
    backups, run = tmp_path / "backups", "2026-12-01"
    backup = fixer._backup_file(backups / "example.com", 7, run, t.backup_copy(before))
    fingerprints = tmp_path / "data" / "products" / "saved-fingerprints.json"
    saves.record(fingerprints, URL, "example.com", 7, run, after, str(backup), before=before)
    registry = tmp_path / "data" / "products" / "boxes.json"
    entry = {"site": "example.com", "asins": ["B0AAAA0001"], "run": "2026-11-20"}
    products.save_registry({URL: entry}, registry)
    WP.store, WP.ids, WP.saves = {URL: after}, {}, []
    cfg = Config("papalex", "www.amazon.com", [SITE])
    done = rollback.rollback(cfg, URL, apply=True, backups=backups, registry=registry, wp_factory=WP,
                             fingerprints=fingerprints, today=run)
    assert done.status == "restored" and "text box" not in done.detail and "will not put it back" not in done.detail
    assert products.load_registry(registry)[URL] == entry
