import pytest


@pytest.fixture(autouse=True)
def _fresh_creators_gates():
    """The Creators API spacing/cooldown gate is shared per credential in a process: no test inherits another's."""
    from ace import amazon
    amazon._GATES.clear()
    yield
    amazon._GATES.clear()
