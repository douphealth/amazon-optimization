"""Provider cooldown and shared quota (P0-B2).

Amazon's Retry-After is honoured in full: a short wait is slept, a long one becomes a cooldown that every
caller (this process and later runs, through data/amazon/cooldown.json) respects without calling Amazon.
Spacing between calls is shared by every client of the same credential, and an optional daily budget is
reserved atomically before each call."""
import json
import types

import pytest

from ace import amazon


class Clock:
    def __init__(self):
        self.t = 1_000_000.0
        self.slept = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


def resp(status, body=None, headers=None):
    return types.SimpleNamespace(status_code=status, json=lambda: body or {}, text=json.dumps(body or {}),
                                 headers=headers or {})


def client(tmp_path, answers, clock, **kw):
    calls = []

    def post(url, json=None, timeout=None, headers=None):
        calls.append(url)
        return answers.pop(0)
    http = types.SimpleNamespace(post=post)
    c = amazon.Creators("id-" + tmp_path.name, "secret", cache_dir=tmp_path / "cache", session=http,
                        clock=clock.now, sleep=clock.sleep, log=lambda *a: None, **kw)
    c._token, c._token_until = "tok", clock.now() + 10 * 86400
    return c, calls


@pytest.fixture(autouse=True)
def fresh_gates():
    amazon._GATES.clear()
    yield
    amazon._GATES.clear()


def test_a_short_retry_after_is_slept_in_full(tmp_path):
    clock = Clock()
    c, calls = client(tmp_path, [resp(429, headers={"Retry-After": "90"}), resp(200, {"ok": 1})], clock)
    assert c._post("getItems", {}) == {"ok": 1}
    assert 90 in clock.slept and len(calls) == 2


def test_a_long_retry_after_is_not_cut_to_120_seconds_but_becomes_a_cooldown(tmp_path):
    clock = Clock()
    c, calls = client(tmp_path, [resp(429, headers={"Retry-After": "3600"})], clock)
    with pytest.raises(amazon.AmazonError, match="cool"):
        c._post("getItems", {})
    assert len(calls) == 1 and not any(s >= 120 for s in clock.slept)   # no early retry, no 2-hour sleep
    saved = json.loads((tmp_path / "cache" / "_state" / "cooldown.json").read_text())
    assert saved["until"] == pytest.approx(clock.now() + 3600, abs=1)


def test_every_caller_respects_the_cooldown_without_calling_amazon(tmp_path):
    clock = Clock()
    c, _ = client(tmp_path, [resp(429, headers={"Retry-After": "3600"})], clock)
    with pytest.raises(amazon.AmazonError):
        c._post("getItems", {})
    amazon._GATES.clear()                       # a later run: only the file remains
    c2, calls2 = client(tmp_path, [resp(200, {"ok": 1})], clock)
    with pytest.raises(amazon.AmazonError, match="cool"):
        c2._post("getItems", {})
    assert calls2 == []
    clock.t += 3601                              # once it is over, calls resume
    assert c2._post("getItems", {}) == {"ok": 1}


def test_retry_after_as_an_http_date(tmp_path):
    clock = Clock()
    from email.utils import formatdate
    when = formatdate(clock.now() + 45, usegmt=True)
    c, _ = client(tmp_path, [resp(503, headers={"Retry-After": when}), resp(200, {"ok": 1})], clock)
    assert c._post("getItems", {}) == {"ok": 1}
    assert any(40 <= s <= 46 for s in clock.slept)


def test_spacing_is_shared_by_two_clients_of_the_same_credential(tmp_path):
    clock = Clock()
    a, _ = client(tmp_path, [resp(200, {"ok": 1})], clock)
    b, _ = client(tmp_path, [resp(200, {"ok": 1})], clock)
    a._post("getItems", {})
    b._post("getItems", {})
    assert clock.slept and clock.slept[-1] == pytest.approx(a.min_interval, abs=0.01)


def test_a_daily_budget_is_reserved_before_each_call_and_shared(tmp_path):
    clock = Clock()
    a, calls = client(tmp_path, [resp(200, {"ok": 1}), resp(200, {"ok": 1})], clock, max_calls_per_day=2)
    a._post("getItems", {})
    amazon._GATES.clear()
    b, calls_b = client(tmp_path, [resp(200, {"ok": 1}), resp(200, {"ok": 1})], clock, max_calls_per_day=2)
    b._post("getItems", {})
    with pytest.raises(amazon.AmazonError, match="budget"):
        b._post("getItems", {})
    assert len(calls) + len(calls_b) == 2


def test_retries_stay_bounded(tmp_path):
    clock = Clock()
    c, calls = client(tmp_path, [resp(500) for _ in range(10)], clock)
    with pytest.raises(amazon.AmazonError):
        c._post_once("getItems", {}, attempts=4)
    assert len(calls) == 4


def test_the_engines_own_runs_keep_the_cooldown_in_a_committed_file():
    from pathlib import Path
    c = amazon.Creators("id", "secret", log=lambda *a: None)   # the default cache, data/amazon/cache, is not committed
    assert c._cooldown_file() == Path("data/amazon-cooldown.json")
    assert "data/amazon-cooldown.json" in Path(".github/workflows/daily-boxes.yml").read_text()
