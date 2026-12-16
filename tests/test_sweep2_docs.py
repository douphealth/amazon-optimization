"""Docs contracts from the second sweep: the README and the owner checklist say what the code does
(gateway token scope, purge cron interval, which audit fix/submit read, WP_AUTH secret names, and
that the 'Run it' block installs what its last line needs)."""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import yaml

from ace import wp

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("deploy_gateway", ROOT / "infra" / "deploy_gateway.py")
deploy_gateway = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(deploy_gateway)
README = (ROOT / "README.md").read_text()
OWNER = (ROOT / "docs" / "owner-actions.md").read_text()
WORKFLOWS = ROOT / ".github" / "workflows"


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def test_gateway_token_scope_includes_workers_kv():
    assert "Workers KV" in deploy_gateway.__doc__
    readme = _flat(README)
    assert "Access, Workers Scripts and Workers KV Storage edit on the account" in readme
    assert "Access and Workers edit" not in readme
    assert "Workers KV Storage edit" in _flat(OWNER)


def test_purge_cron_interval_matches_deploy_script():
    assert deploy_gateway.CRON == "*/10 * * * *"
    readme = _flat(README)
    assert "10-minute cron" in readme
    assert not re.search(r"30[- ]minute|30 minutes of the commit", readme)


def test_fix_docs_name_todays_audit_folder():
    readme = _flat(README)
    assert "from the latest audit and shows what it would change" not in readme
    assert "`reports/<today>/audit.json`" in readme
    assert "pass `--out reports/<date>`" in readme
    assert "`ace submit` without `--url` reads the same file" in readme


def test_owner_secret_names_are_the_ones_workflows_and_wp_read():
    sites = yaml.safe_load((ROOT / "sites.yaml").read_text())["sites"]
    wordpress = [s["domain"] for s in sites if s.get("wordpress", True)]
    owner = _flat(OWNER)
    assert "WP_AUTH_<SITE>" not in owner
    assert "username:xxxx xxxx xxxx xxxx xxxx xxxx" in owner
    for domain in wordpress:
        name = "WP_AUTH_" + re.sub(r"[^A-Za-z0-9]", "_", domain).upper()
        assert f"`{name}`" in owner, name
        assert f"secrets.{name}" in (WORKFLOWS / "control.yml").read_text()
        for wf in ("expiry-guard.yml", "daily-boxes.yml", "weekly-audit.yml"):
            assert f"secrets.{name}" not in (WORKFLOWS / wf).read_text(), (wf, name)


def test_wp_auth_name_format(monkeypatch):
    monkeypatch.setenv("WP_AUTH_PLANTASTICHAVEN_COM", "user:abcd efgh")
    assert wp.auth_for("plantastichaven.com") == ("user", "abcd efgh")


def test_run_it_block_installs_pytest():
    block = README.split("## Run it", 1)[1].split("```bash", 1)[1].split("```", 1)[0]
    lines = [ln.split("#", 1)[0].strip() for ln in block.strip().splitlines()]
    if "python -m pytest -q" in lines:
        assert any(ln.startswith("pip install") and "pytest" in ln.split() for ln in lines)
