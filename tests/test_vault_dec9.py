"""Access-controlled storage (ace/vault.py): copies are content-addressed and create-only, a restore
is hash-checked, nothing can leave the checkout before its copy is verified, and a rollback finds a
backup that only the vault still holds. Offline: a FileStore stands in for the bucket."""
from pathlib import Path

import pytest

from ace import rollback, vault
from tests.test_fix_rollback import _kw, _saved
from tests.test_transform import URL, WP


def _tree(root: Path) -> None:
    for rel, body in {"backups/a.com/1-2026-12-01.html": "<p>one</p>", "backups/a.com/2-2026-12-01.html": "<p>one</p>",
                      "data/gsc/a.com/pages.csv": "url,clicks\n", "data/products/plan.json": "{}"}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(body)


def test_push_is_idempotent_deduplicated_and_only_private(tmp_path):
    _tree(tmp_path)
    store, man = vault.FileStore(tmp_path / "store"), tmp_path / "m.json"
    rep = vault.push(store, tmp_path, man)
    assert (rep.uploaded, rep.present) == (2, 1)  # two identical backups share one object
    assert set(vault.load(man)["files"]) == {"backups/a.com/1-2026-12-01.html", "backups/a.com/2-2026-12-01.html",
                                             "data/gsc/a.com/pages.csv"}  # the product plan is not private
    again = vault.push(store, tmp_path, man)
    assert (again.uploaded, again.present) == (0, 3)
    (tmp_path / "data/gsc/a.com/pages.csv").write_text("url,clicks\nx,1\n")
    assert vault.push(store, tmp_path, man).uploaded == 1  # a changed file is a new object; the old one stays


def test_verify_catches_a_lost_or_corrupt_copy_and_restore_refuses_it(tmp_path):
    _tree(tmp_path)
    store, man = vault.FileStore(tmp_path / "store"), tmp_path / "m.json"
    vault.push(store, tmp_path, man)
    assert vault.verify(store, man).verified == 3
    entry = vault.load(man)["files"]["data/gsc/a.com/pages.csv"]
    (tmp_path / "store" / vault.object_key(entry["sha256"])).write_text("tampered")
    rep = vault.verify(store, man)
    assert rep.verified == 2 and rep.failed == ["data/gsc/a.com/pages.csv: hash differs"]
    assert vault.load(man)["files"]["data/gsc/a.com/pages.csv"]["verified"] is None
    with pytest.raises(vault.VaultError):
        vault.restore(store, "data/gsc/a.com/pages.csv", tmp_path / "out", man)
    assert vault.restore(store, "backups/a.com/1-2026-12-01.html", tmp_path / "out", man).read_text() == "<p>one</p>"


def test_only_verified_unchanged_files_may_leave_the_checkout(tmp_path):
    _tree(tmp_path)
    store, man = vault.FileStore(tmp_path / "store"), tmp_path / "m.json"
    vault.push(store, tmp_path, man)
    assert vault.untrack_plan(tmp_path, man)["ready"] == []  # uploaded is not enough
    vault.verify(store, man)
    (tmp_path / "backups/a.com/2-2026-12-01.html").write_text("<p>edited since</p>")
    plan = vault.untrack_plan(tmp_path, man)
    assert plan["blocked"] == ["backups/a.com/2-2026-12-01.html"] and len(plan["ready"]) == 2


def test_store_url_is_explicit():
    assert vault.store_from("") is None
    assert isinstance(vault.store_from("file:///tmp/x"), vault.FileStore)
    with pytest.raises(vault.VaultError):
        vault.store_from("s3://bucket")


def test_rollback_fetches_a_backup_that_only_the_vault_holds(tmp_path, monkeypatch):
    raw, cfg, registry = _saved(tmp_path)
    backup = next((tmp_path / "backups" / "example.com").iterdir())
    rel = backup.relative_to(tmp_path).as_posix()
    store = vault.FileStore(tmp_path / "store")
    vault.push(store, tmp_path, tmp_path / vault.MANIFEST, paths=[rel])
    vault.verify(store, tmp_path / vault.MANIFEST)
    backup.unlink()  # the file left the checkout after its copy was verified
    monkeypatch.setenv("ACE_VAULT_URL", f"file://{tmp_path / 'store'}")
    done = rollback.rollback(cfg, URL, apply=True, **_kw(tmp_path, registry))
    assert done.status == "restored" and backup.exists() and done.backup == str(backup)
    backup.unlink()
    monkeypatch.setenv("ACE_VAULT_URL", "")  # no store configured: the old refusal, unchanged
    assert rollback.rollback(cfg, URL, apply=True, **_kw(tmp_path, registry)).status == "refused_no_backup"
