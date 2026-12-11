"""P0-E (Dec 11): the repository is public. Every commit a run makes goes through tools/push.sh, which
runs tools/publication_guard.py: a credential in an added line stops the commit, a path outside what runs
publish (or on the denylist) is unstaged, and ordinary run output is committed as before."""
import shutil
import sys

import pytest

from tests.test_affiliates_fixes import ROOT, _git, _push

sys.path.insert(0, str(ROOT / "tools"))
import publication_guard as guard

# Built at runtime so this file itself never holds a credential-shaped string.
FAKE_OPENAI = "sk-" + "proj-" + "A1b2C3d4" * 5
FAKE_GH = "ghp_" + "Z9y8X7w6" * 5


@pytest.mark.parametrize("path,ok", [
    ("data/products/boxes.json", True), ("reports/2026-12-11/pages.csv", True), ("backups/a.com/1-r.html", True),
    ("data/write-journal.jsonl", True),
    (".env", False), ("data/.env", False), ("data/associates/raw/2026-12.csv", False), ("data/vault/objects/ab12", False),
    ("backups/a.com/Website-Credentials.txt", False), ("data/x-sa.json", False), ("ace/cli.py", False),
    ("data/my-secrets.json", False), ("tools/push.sh", False),
])
def test_allowlist_and_denylist(path, ok):
    assert guard.allowed(path) is ok


def test_secret_kinds_are_named_never_echoed():
    text = f"OPENAI_API_KEY={FAKE_OPENAI}\ntoken: {FAKE_GH}\n-----BEGIN PRIVATE KEY-----"
    assert guard.secrets_in(text) == ["OpenAI key", "GitHub token", "private key"]
    assert guard.secrets_in("risk-factors-for-arthritis desk-treadmill-tr1200-dt3-glowup-xxxxxxxxxxxxxxxxxxxxxxx") == []


def _repo(tmp_path):
    if not shutil.which("git") or not shutil.which("bash"):
        pytest.skip("git or bash is not installed")
    remote = tmp_path / "remote.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    seed = tmp_path / "seed"
    _git(tmp_path, "clone", "-q", str(remote), str(seed))
    _git(seed, "checkout", "-q", "-b", "main")
    (seed / "data").mkdir()
    (seed / "data" / "seed.json").write_text("{}\n")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-q", "-m", "seed")
    _git(seed, "push", "-q", "origin", "main")
    return remote, seed


def test_a_credential_in_run_output_stops_the_commit(tmp_path):
    _remote, seed = _repo(tmp_path)
    (seed / "data" / "health.json").write_text('{"ok": true}\n')
    (seed / "data" / "debug.log").write_text(f"request failed with key {FAKE_OPENAI}\n")
    r = _push(seed, "data")
    assert r.returncode == 3 and "OpenAI key" in r.stdout + r.stderr and FAKE_OPENAI not in r.stdout + r.stderr
    log = _git(seed, "log", "--oneline").stdout.splitlines()
    assert len(log) == 1                                                   # nothing was committed


def test_a_denied_path_is_unstaged_and_the_rest_is_committed(tmp_path):
    _remote, seed = _repo(tmp_path)
    (seed / "data" / "health.json").write_text('{"ok": true}\n')
    (seed / "data" / "associates" / "raw").mkdir(parents=True)
    (seed / "data" / "associates" / "raw" / "orders.csv").write_text("asin,earnings\nB0,1.00\n")
    r = _push(seed, "data")
    assert r.returncode == 0, r.stderr
    files = _git(seed, "show", "--name-only", "--format=", "HEAD").stdout.split()
    assert "data/health.json" in files and "data/associates/raw/orders.csv" not in files
    assert "not published from an engine run" in r.stdout
