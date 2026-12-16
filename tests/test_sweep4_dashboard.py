"""Regression tests for sweep 4 dashboard findings 14-17: planned product boxes the engine keeps
skipping are not promised for "the next run" and the box counts treat every page once; the Activity
tile names why saved changes were not visible; the affiliate card counts dead links, not dead
programs; and the edit ledger records each save once. JS tests lift the shipped code out of app.js
and run it in Node with small stubs, so they fail if the shipped code regresses."""
from __future__ import annotations

import csv
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from ace import dashdata, fixer, ledger, site

ROOT = Path(__file__).resolve().parents[1]
JS = (site.ASSETS / "app.js").read_text()


def grab(pattern: str) -> str:
    m = re.search(pattern, JS, re.S | re.M)
    assert m, f"not found in app.js: {pattern}"
    return m.group(0)


BASE = "\n".join([grab(r"^const esc = .*?$"), grab(r"^const nf = .*?$"), grab(r"^const num = .*?$"),
                  grab(r"^const plural = .*?$"), grab(r"^const sum = .*?$"), grab(r"^const tile = .*?</div>`;$"),
                  "const status = (sev, text) => `[${sev}] ${esc(text)}`;", "const day = s => s;"])


def run(tmp_path, script: str):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is not installed")
    path = tmp_path / "t.js"
    path.write_text(BASE + "\n" + script)
    res = subprocess.run([node, str(path)], capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


# ---------- 14: planned boxes the engine keeps skipping, and the box counts ----------

def _log(folder: Path, rows):
    folder.mkdir(parents=True)
    with (folder / "fix-log.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["site", "url", "post_id", "fixes", "status", "changes", "still_failing_on_live_page"])
        w.writeheader()
        w.writerows({"url": u, "fixes": fx, "status": s, "changes": c} for u, fx, s, c in rows)


def test_box_runs_that_found_no_product_or_no_post_are_not_left_for_the_next_run(tmp_path):
    u = [f"https://x.com/{c}/" for c in "abcdefghij"]
    _log(tmp_path / "2026-11-30", [
        (u[0], "box", "nothing_to_change_in_post_body", ""),                       # the picker returned no box
        (u[1], "box", "nothing_to_change_in_post_body", "no_matching_product=1"),
        (u[2], "box", "nothing_to_change_in_post_body", "old_box_kept_no_product=1"),
        (u[3], "box", "not_in_wordpress", ""),
        (u[4], "box", fixer.NOT_PLACED["hand_box_present"], "hand_box_present=1"),
        (u[5], "box", "left_for_next_run_site_limit", ""),                         # really left for the next run
        (u[6], "disclosure", "nothing_to_change_in_post_body", ""),                # not a box run
        (u[7], "box", "nothing_to_change_in_post_body", "amazon_unavailable_left_as_is=1"),  # an outage: retried
        (u[8], "box", "nothing_to_change_in_post_body", ""),
        (u[9], "box", "nothing_to_change_in_post_body", " | B000000002 (search)"),  # products picked, box already current
    ])
    _log(tmp_path / "2026-12-01", [(u[8], "box", "fixed", "box_added=1 | B000000001 (search)")])  # placed later
    out = site.box_blocked([tmp_path / "2026-11-30", tmp_path / "2026-12-01"])
    assert out == {u[0]: site.NO_PRODUCT, u[1]: site.NO_PRODUCT, u[2]: site.NO_PRODUCT,
                   u[3]: "not_in_wordpress", u[4]: "box_not_placed_hand_box_present"}


BOXES = "\n".join([grab(r"^const liveBoxes = .*?$"), grab(r"^const boxCounts = \(\) => \{.*?^\};$"),
                   grab(r"^function boxTile\(\) \{.*?^\}$"), grab(r"^const boxLine = p => \{.*?^\};$")])


def test_box_counts_take_each_page_once_and_skipped_plans_say_why(tmp_path):
    plan = {"https://x.com/a/": "kettlebells", "https://x.com/b/": "", "https://x.com/c/": "", "https://x.com/d/": "",
            "https://x.com/e/": "running shoes"}
    live = {"https://x.com/a/": {"asins": ["B1"], "sources": ["search"], "run": "2026-11-30"},
            "https://x.com/z/": {"asins": ["B2"], "sources": ["page"], "run": "2026-11-30"}}  # live, no longer planned
    data = {"product_boxes": live, "box_plan": plan, "removed_boxes": {},
            "box_blocked": {"https://x.com/b/": "box_no_product", "https://x.com/c/": "not_in_wordpress",
                            "https://x.com/d/": "box_not_placed_no_safe_place"}}
    out = run(tmp_path, f"let D = {json.dumps(data)};\n{BOXES}\nconsole.log(JSON.stringify("
                        "{c: boxCounts(), tile: boxTile(), lines: ['b', 'c', 'd', 'e'].map(k => boxLine({url: `https://x.com/${k}/`}))}));")
    assert out["c"] == {"live": 2, "todo": 4, "total": 6}  # not planned - live = 3 of max(5, 2) = 5
    assert '2<span class="of"> of 6</span>' in out["tile"]
    b, c, d, e = out["lines"]
    assert "engine found no product" in b and "next run" not in b
    assert "not in WordPress" in c and "next run" not in c
    assert "cannot be placed automatically" in d
    assert "Proposal only, not scheduled for publication: picks for running shoes" in e  # never tried yet
    progress = grab(r"^function progressCard\(\) \{.*?^\}$")
    stubs = "const spark = () => '', card = (t, b) => b, safe = (f, d) => d;"
    html = run(tmp_path, f"let D = {json.dumps({**data, 'sites': []})};\n{BOXES}\n{stubs}\n{progress}\nconsole.log(JSON.stringify(progressCard()));")
    assert "<b>2<span class=\"of\"> of 6</span></b>" in html and "4 more planned" in html


# ---------- 15: why saved changes were not visible ----------

def test_saved_but_not_visible_names_each_cause(tmp_path):
    hidden = grab(r"^const HIDDEN_CAUSE = .*?^const hiddenNote = fixes => \{.*?^\};$")
    fixes = [{"status": s} for s in ["fixed"] * 3 + ["live_stale_cache"] * 4 + ["saved_but_live_page_unchanged"] * 2 + ["live_unverified"]]
    out = run(tmp_path, f"{hidden}\nconsole.log(JSON.stringify([hiddenNote({json.dumps(fixes)}), hiddenNote([{{status: 'fixed'}}]),"
                        " hiddenCause('live_stale_cache')]));")
    note, none, cause = out
    assert note == ("A cache still served the old copy: 4 · Another plugin rewrites the page at display time: 2 · "
                    "Could not be checked (the page did not load, or a same-product rebuild looks identical): 1 (checked when saved)")
    assert none == "" and cause == "A cache still served the old copy"
    assert "Another plugin rewrites these at display time" not in JS  # the old one-cause note is gone
    assert 'tile("Saved but not visible", num(D.fixes.length - live), hiddenNote(D.fixes))' in JS


# ---------- 16: the affiliate card counts dead links ----------

def test_affiliate_card_counts_the_links_of_dead_programs(tmp_path):
    card = "\n".join([grab(r"^const AFF_STATUS = .*?$"), grab(r"^function affiliatesCard\(\) \{.*?^\}$")])
    aff = {"programs": [{"name": "MarketMuse", "domain": "m.com", "status": "dead", "links": 7, "pages": 4, "sites": [], "missing_sponsored": 0, "mention_pages": 0},
                        {"name": "Other", "domain": "o.com", "status": "active", "links": 30, "pages": 9, "sites": [], "missing_sponsored": 0, "mention_pages": 0}],
           "networks": [], "removed_at_render": {}}
    stubs = ("const card = (t, body) => body; const gh = () => ''; const ext = () => ''; const tipAttr = () => '';"
             " const siteName = d => d;")
    out = run(tmp_path, f"let D = {{affiliates: {json.dumps(aff)}}};\n{stubs}\n{card}\nconsole.log(JSON.stringify(affiliatesCard()));")
    assert "2 programs, 7 dead links." in out and "1 dead link" not in out


# ---------- 17: the edit ledger records each save once ----------

CLEANED = "2026-12-01"  # the ledger as cleaned for this finding; later rows are new data, checked elsewhere


def _ledger():
    with (ROOT / "data" / "edits.csv").open(newline="") as f:
        return [r for r in csv.DictReader(f) if r["date"] <= CLEANED]


def test_the_edit_ledger_has_no_duplicate_rows():
    # One save writes one row per kind of change (ledger._saves), so the same (date, post, change, run)
    # twice must be a second save: matched by a second backup, or carrying other products
    # (time-blocking-for-adhd-adults was rebuilt with a new pick on 30 Nov).
    rows = _ledger()
    by_key: dict[tuple, list[str]] = {}
    for r in rows:
        by_key.setdefault((r["date"], r["site"], r["post_id"], r["change"], r["run"]), []).append(r["asins"])
    for (date, site_, post_id, _, run_), asins in by_key.items():
        if len(asins) > 1 and len(set(asins)) < len(asins):
            backups = list((ROOT / "backups" / site_).glob(f"{post_id}-{run_}*.html"))
            assert len(backups) >= len(asins), (date, site_, post_id, asins)


def test_no_generic_edited_row_shadows_a_specific_change():
    rows = _ledger()
    specific = {(r["date"], r["url"], r["run"]): r["detail"] for r in rows if r["change"] != "edited"}
    shadowed = [r for r in rows if r["change"] == "edited"
                and specific.get((r["date"], r["url"], r["run"]), "\0").startswith(r["detail"])]
    assert not shadowed
    assert sum(r["change"] == "edited" for r in rows) == 1  # the plantastichaven backup
    assert len(dashdata.load_edits(ROOT / "data" / "edits.csv")) >= len(rows)


def test_a_backfill_finds_every_save_already_in_the_ledger(tmp_path):
    # Dropping a row of a real save (philodendron's second box_updated of 30 Nov has its own backup)
    # would make `ace ledger --backfill` add it back as a generic "edited" row.
    copy = tmp_path / "edits.csv"
    shutil.copyfile(ROOT / "data" / "edits.csv", copy)
    added = ledger.backfill(copy, ROOT / "reports", ROOT / "backups")
    assert not [a for a in added if a["date"] <= CLEANED], added
