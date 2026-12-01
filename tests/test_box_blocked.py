"""Planned boxes the fixer cannot place are shown as such, and only reports/refresh-<date> is the daily refresh."""
import csv
from pathlib import Path

from ace import fixer, site

ROOT = Path(__file__).resolve().parents[1]


def _log(folder: Path, rows):
    folder.mkdir(parents=True)
    with (folder / "fix-log.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["url", "status"])
        w.writeheader()
        w.writerows({"url": u, "status": s} for u, s in rows)


def test_the_newest_row_decides_whether_a_box_is_blocked(tmp_path):
    a, b, c = "https://x.com/a/", "https://x.com/b/", "https://x.com/c/"
    _log(tmp_path / "2026-11-30", [(a, fixer.NOT_PLACED["hand_box_present"]), (b, fixer.NOT_PLACED["box_no_safe_place"]),
                                   (c, fixer.NOT_PLACED["box_no_safe_place"])])
    _log(tmp_path / "refresh-2026-12-01", [(c, "fixed")])                 # placed later (by hand, then refreshed)
    out = site.box_blocked([tmp_path / "2026-11-30", tmp_path / "refresh-2026-12-01"])
    assert out == {a: "box_not_placed_hand_box_present", b: "box_not_placed_no_safe_place"}


def test_only_dated_refresh_folders_are_the_daily_refresh(tmp_path):
    _log(tmp_path / "refresh-2026-12-01", [])
    _log(tmp_path / "refresh-content-2026-12-01", [])
    assert [d.name for d in site.refresh_dirs(tmp_path)] == ["refresh-2026-12-01"]


def test_the_dashboard_shows_a_blocked_plan_and_accepts_the_data():
    js = (ROOT / "ace" / "dashboard" / "app.js").read_text()
    assert "box_blocked: {}" in js and "Product box planned - cannot be placed automatically" in js
    from ace import dashdata
    assert dashdata.OPTIONAL["box_blocked"] is dict
