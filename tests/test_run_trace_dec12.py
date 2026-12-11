"""Every fix-log row names the run that wrote it (Dec 12 audit: mutations were not traceable to a run)."""
import csv

from ace import fixer, verification
from tests.test_sweep7_writes import U, _action


def _rows(out):
    with (out / "fix-log.csv").open() as f:
        return {r["url"]: r for r in csv.DictReader(f)}


def test_a_row_records_its_run_and_attempt(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID", "777")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    fixer.write_log(tmp_path, [_action(verification.FIXED, "box_updated=1 | A")])
    assert _rows(tmp_path)[U]["run"] == "777.2"


def test_a_local_run_says_local_and_older_rows_keep_reading(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    old = ["site", "url", "post_id", "fixes", "status", "changes", "still_failing_on_live_page"]
    with (tmp_path / "fix-log.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=old)
        w.writeheader()
        w.writerow({"site": "example.com", "url": "https://example.com/old/", "post_id": "1", "fixes": "box",
                    "status": verification.FIXED, "changes": "x", "still_failing_on_live_page": ""})
    fixer.write_log(tmp_path, [_action(verification.FIXED, "box_updated=1 | A")])
    rows = _rows(tmp_path)
    assert rows[U]["run"] == "local" and rows["https://example.com/old/"]["run"] == ""
