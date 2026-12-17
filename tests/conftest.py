import pytest


@pytest.fixture(autouse=True)
def _fresh_creators_gates():
    """The Creators API spacing/cooldown gate is shared per credential in a process: no test inherits another's."""
    from ace import amazon
    amazon._GATES.clear()
    yield
    amazon._GATES.clear()


@pytest.fixture(autouse=True)
def _single_operator_writes(monkeypatch):
    """Live writes fail closed without a lock store (ace/locks.py). Tests that exercise a write path with
    fakes run as the documented single-operator override; tests of the fail-closed rule delete it."""
    monkeypatch.setenv("ACE_ALLOW_UNLOCKED_WRITES", "1")
    monkeypatch.delenv("ACE_LOCKS_URL", raising=False)


@pytest.fixture(autouse=True)
def _no_state_file_writes(monkeypatch, tmp_path):
    """Run-state files a command writes as a side effect go to the test's own folder, never to the
    repository's data/ (a test once rewrote data/amazon-breaker.json with its own run)."""
    from ace import health
    monkeypatch.setattr(health, "BREAKER", tmp_path / "_state" / "amazon-breaker.json")


@pytest.fixture(autouse=True)
def _no_sibling_fetch(monkeypatch, request):
    """Tests never touch the network: the AEO engine's public files (coordination, Google updates) read as
    unreachable unless a test passes its own `fetch` (or, marked real_coord_fetch, fakes requests itself)."""
    from ace import coord
    if request.node.get_closest_marker("real_coord_fetch") is None:
        monkeypatch.setattr(coord, "_fetch", lambda url: (0, "tests: no network"))


def pytest_sessionfinish(session, exitstatus):
    """Fail the run when the tests changed a tracked engine state file (data/, reports/, backups/)."""
    import subprocess
    try:
        out = subprocess.run(["git", "status", "--porcelain", "--", "data", "reports", "backups"],
                             capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return
    changed = [line[3:] for line in out.splitlines() if line[:2].strip() and line[:2] != "??"]
    if changed and not getattr(session.config, "_ace_dirty_before", None):
        session.exitstatus = 1
        print("\nTests modified tracked engine state files: " + ", ".join(changed[:10]))


def pytest_sessionstart(session):
    import subprocess
    try:
        out = subprocess.run(["git", "status", "--porcelain", "--", "data", "reports", "backups"],
                             capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        out = ""
    session.config._ace_dirty_before = bool(out.strip())  # a dirty checkout before the run is not the tests' doing
