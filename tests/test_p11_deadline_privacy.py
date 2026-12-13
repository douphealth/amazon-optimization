from ace import products, vault
from datetime import datetime, timezone
from types import SimpleNamespace
import pytest


def test_deadline_is_conservative():
    now = datetime(2026, 12, 13, 12, tzinfo=timezone.utc).timestamp()
    assert not products.deadline_due({"confirmed_at": "2026-12-13T11:00:00Z"}, now)
    assert products.deadline_due({"confirmed_at": "2026-12-12T19:00:00Z"}, now)
    assert products.deadline_due({"confirmed_at": "2026-12-14T12:00:00Z"}, now)
    assert products.deadline_due({}, now)
    assert not products.deadline_due({"fallback": True}, now)
    assert not products.deadline_due({"removed_by_editor": True}, now)


@pytest.mark.parametrize("iam", [{}, {"publicAccessPrevention": "inherited", "uniformBucketLevelAccess": {"enabled": True}}])
def test_unproven_bucket_refuses_upload(iam):
    store = vault.GCSStore("example", session=object())
    calls = []
    def call(method, url, **kwargs):
        calls.append(method)
        return SimpleNamespace(status_code=200, json=lambda: {"iamConfiguration": iam})
    store._call = call
    with pytest.raises(vault.VaultError):
        store.put("key", b"private")
    assert calls == ["GET"]


def test_unsafe_restore_path_is_refused(tmp_path):
    with pytest.raises(vault.VaultError):
        vault.restore(None, "../outside", root=tmp_path)
