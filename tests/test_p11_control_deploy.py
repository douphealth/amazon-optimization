"""Deployment adds the SQLite class once, never deletes or recreates it."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("deploy_gateway_p11", ROOT / "infra/deploy_gateway.py")
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)


def test_control_migration_is_repeat_safe(monkeypatch):
    monkeypatch.setattr(deploy.sa, "list_all", lambda *a: [])
    assert deploy.control_migration(None, "commission-engine") == {
        "new_tag": deploy.CONTROL_TAG, "new_sqlite_classes": ["AceControl"]}
    monkeypatch.setattr(deploy.sa, "list_all", lambda *a: [{"script": "commission-engine", "class": "AceControl"}])
    assert deploy.control_migration(None, "commission-engine") is None
    monkeypatch.setattr(deploy.sa, "list_all", lambda *a: [{"script": "commission-engine", "class": "OtherClass"}])
    with pytest.raises(deploy.sa.CloudflareError):
        deploy.control_migration(None, "commission-engine")


def test_deploy_binds_control_without_legacy_fallback():
    bindings = deploy.build_bindings({}, "team", "aud", "https://dash.example", "pw", "kv", ["example.com"])
    assert {"type": "durable_object_namespace", "name": "ACE_CONTROL", "class_name": "AceControl"} in bindings
    assert not any(b["name"] == "ACE_CONTROL_LEGACY_FOR_TESTS" for b in bindings)
