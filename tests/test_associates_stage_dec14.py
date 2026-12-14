"""ace associates --from: stage the owner's downloaded exports (file, folder or zip) into the git-ignored
folder, then ingest; nothing outside data/associates is written."""
import zipfile
from datetime import datetime, timezone

import pytest

from ace import associates

TITLE = "Tracking ID Summary report from 2026-11-01 to 2026-11-30\n"
HEADER = "Tracking ID,Clicks,Items Ordered,Items Shipped,Returns,Revenue($),Ad Fees($)\n"
ROWS = "papalex-20,400,14,12,1,\"$1,800.40\",$72.02\n"


def test_files_folders_and_zips_are_staged_by_base_name_only(tmp_path):
    src = tmp_path / "downloads"
    (src / "folder").mkdir(parents=True)
    (src / "a.csv").write_text(TITLE + HEADER + ROWS)
    (src / "folder" / "b.tsv").write_text("x")
    (src / "folder" / "notes.pdf").write_text("x")                     # not an export: left out
    with zipfile.ZipFile(src / "export.zip", "w") as z:
        z.writestr("../../evil.csv", "x")                              # a path in the archive never escapes
        z.writestr("reports/c.xlsx", "x")
        z.writestr("readme.html", "x")
    root = tmp_path / "data" / "associates"
    (root).mkdir(parents=True)
    (root / "a.csv").write_text("older")                               # an older download keeps its name
    staged = associates.stage([src / "a.csv", src / "folder", src / "export.zip"], root)
    assert staged == ["a-1.csv", "b.tsv", "evil.csv", "c.xlsx"]
    assert sorted(p.name for p in root.iterdir()) == ["a-1.csv", "a.csv", "b.tsv", "c.xlsx", "evil.csv"]
    assert not (tmp_path / "evil.csv").exists() and not (tmp_path / "data" / "evil.csv").exists()
    with pytest.raises(FileNotFoundError):
        associates.stage([src / "missing.csv"], root)


def test_a_staged_summary_export_is_ingested(tmp_path):
    src = tmp_path / "dl.csv"
    src.write_text(TITLE + HEADER + ROWS + 'Total,400,14,12,1,"$1,800.40",$72.02\n')
    root = tmp_path / "associates"
    associates.stage([src], root)
    s = associates.ingest(root, now=datetime(2026, 12, 1, tzinfo=timezone.utc))
    assert "papalex-20" in (s.get("tags") or {})
