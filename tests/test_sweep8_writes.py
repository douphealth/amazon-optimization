"""Sweep 8 regressions in the write path (rollback, verification)."""
import json

from ace import products, rollback, verification as v
from tests.test_fix_rollback import _kw
from tests.test_sweep6_writes import NEW_IMG, PAGE, _check, box, post
from tests.test_transform import URL, WP, _saved

NOTICE = "As an Amazon Associate, Example earns from qualifying purchases."


# ---------- rollback: the box carried the page's only disclosure ----------

def test_rollback_that_drops_the_box_adds_the_disclosure_it_carried(tmp_path):
    raw, cfg, registry = _saved(tmp_path)  # the article links Amazon; only the box says so
    assert NOTICE in raw
    dry = rollback.rollback(cfg, URL, **_kw(tmp_path, registry))
    assert dry.status == "would_restore" and "disclosure is added" in dry.detail
    done = rollback.rollback(cfg, URL, apply=True, **_kw(tmp_path, registry))
    assert done.status == "restored" and NOTICE in WP.store[URL] and "amazon.com" in WP.store[URL]
    assert WP.store[URL].count(NOTICE) == 1
    again = rollback.rollback(cfg, URL, run="2026-11-30", **_kw(tmp_path, registry))
    assert again.status == "nothing_to_restore" and "already matches the backup" in again.detail


# ---------- rollback after remove-box (the plan withdrew the box) ----------

def test_rollback_keeps_a_withdrawn_box_out_and_its_registry_record(tmp_path):
    raw, cfg, registry = _saved(tmp_path)
    reg = products.load_registry(registry)
    reg[URL]["withdrawn_by_plan"] = "2026-12-07"
    products.save_registry(reg, registry)
    result = rollback.rollback(cfg, URL, apply=True, **_kw(tmp_path, registry))
    assert result.status == "restored" and "re-places" not in result.detail
    assert "withdrew" in result.detail and "plan.json" in result.detail and "boxes.json" in result.detail
    assert products.load_registry(registry) == reg  # the decision to take the box down is kept


def test_rollback_reads_a_withdrawn_plan_entry(tmp_path):
    raw, cfg, registry = _saved(tmp_path)
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"example.com/soil-guide": {"url": URL, "box": False, "withdrawn": True}}))
    result = rollback.rollback(cfg, URL, plan=plan, **_kw(tmp_path, registry))
    assert "re-places" not in result.detail and "withdrew" in result.detail
    plan.write_text(json.dumps({"example.com/soil-guide": {"url": URL, "box": True}}))
    assert "re-places" in rollback.rollback(cfg, URL, plan=plan, **_kw(tmp_path, registry)).detail


def test_rollback_with_an_unreadable_plan_still_works(tmp_path):
    raw, cfg, registry = _saved(tmp_path)
    plan = tmp_path / "plan.json"
    plan.write_text("{not json")
    result = rollback.rollback(cfg, URL, plan=plan, **_kw(tmp_path, registry))
    assert result.status == "would_restore" and "re-places" in result.detail


# ---------- verification of a same-product box rebuild ----------

def test_rebuild_that_changes_only_the_design_is_never_reported_fixed_from_the_old_page():
    before = post(box())
    after = before.replace("border:1px solid #e5e7eb", "border:2px solid #e5e7eb")  # same ASINs, names, images
    assert before != after
    want, gone = v.box_expectations(before, after)
    assert v.UNTELLABLE in want
    status, problems = _check(before, after, before, before)  # the cache still serves the old box
    assert status == v.UNVERIFIED and problems == [v.UNTELLABLE]
    assert _check(before, after, after, after)[0] != v.FIXED


def test_rebuild_with_a_new_box_version_is_checked_by_the_version():
    before = post(box())
    after = before.replace(f'data-ace-box="{products.BOX_VERSION}"', 'data-ace-box="99"')
    assert _check(before, after, before, after)[0] == v.STALE
    assert _check(before, after, after, after) == (v.FIXED, [])


def test_rebuild_whose_new_name_has_an_ampersand_is_checked_by_its_alt_text():
    before, after = post(box(name="Zeta & Co Moisture Meter")), post(box(name="Zeta & Co Moisture Meter Pro"))
    assert _check(before, after, before, after)[0] == v.STALE
    assert _check(before, after, after, after) == (v.FIXED, [])


def test_markers_still_tell_an_image_change_without_the_fallback():
    before, after = post(box()), post(box(NEW_IMG))
    want, _ = v.box_expectations(before, after)
    assert v.UNTELLABLE not in want and v.box_problems(None, PAGE.format(after), want, []) == []
