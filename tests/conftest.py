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
