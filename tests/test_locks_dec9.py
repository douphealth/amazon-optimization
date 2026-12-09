"""Shared URL + scope locks (ace/locks.py) and their use before every fixer save. Offline: a file
store, and a GitHub contents API stub with real compare-and-swap semantics."""
import base64
import json
import threading
from datetime import datetime, timedelta, timezone

from ace import locks
from tests.test_transform import URL, WP, boxed_post, live, run_fix

T0 = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)


def _locker(tmp_path, engine="ace", at=T0):
    clock = {"now": at}
    lk = locks.Locker(locks.FileCAS(tmp_path / "locks"), engine=engine, now=lambda: clock["now"], sleep=lambda s: None)
    return lk, clock


def test_one_holder_per_url_and_scope_fencing_token_only_grows(tmp_path):
    ace, clock = _locker(tmp_path)
    aeo, _ = _locker(tmp_path, "aeo")
    aeo.now = ace.now
    a = ace.acquire("https://a.com/x/", ["content"], revision="r1", key="run:1")
    assert a.ok and a.token == 1
    denied = aeo.acquire("http://www.a.com/x", ["content", "meta"])   # same page, any spelling
    assert not denied.ok and "locked by ace" in denied.detail
    meta = aeo.acquire("https://a.com/x/", ["meta"])                   # a different scope is free
    assert meta.ok and ace.check(a)                                    # and does not evict the content holder
    assert ace.release(a) and not ace.check(a) and aeo.check(meta)
    b = aeo.acquire("https://a.com/x/", ["content"])
    assert b.ok and b.token > a.token
    assert not ace.release(a)                                          # a stale token releases nothing
    clock["now"] = T0 + timedelta(minutes=locks.TTL_MINUTES + 1)       # the holder crashed: its lock expires
    c = ace.acquire("https://a.com/x/", ["content"])
    assert c.ok and c.token > b.token and not aeo.check(b)


def test_same_idempotency_key_gets_the_same_token(tmp_path):
    ace, _ = _locker(tmp_path)
    first = ace.acquire("https://a.com/x/", ["content"], key="2026-12-09:7")
    again = ace.acquire("https://a.com/x/", ["content"], key="2026-12-09:7")
    assert again.ok and again.token == first.token
    assert not ace.acquire("https://a.com/x/", ["content"], key="2026-12-09:8").ok


def test_concurrent_acquires_have_exactly_one_winner(tmp_path):
    results = []

    def go(engine):
        lk = locks.Locker(locks.FileCAS(tmp_path / "locks"), engine=engine, sleep=lambda s: None)
        results.append(lk.acquire("https://a.com/x/", ["content"]))
    threads = [threading.Thread(target=go, args=(f"e{i}",)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(r.ok for r in results) == 1


class FakeGitHub:
    """The contents API's create/update rules: PUT with a stale sha -> 409; create of an existing file -> 422."""
    def __init__(self):
        self.files, self.headers, self.n = {}, {}, 0

    def get(self, url, params=None, timeout=None):
        if url not in self.files:
            return type("R", (), {"status_code": 404})()
        body, sha = self.files[url]
        return type("R", (), {"status_code": 200, "raise_for_status": lambda s: None,
                              "json": lambda s: {"content": base64.b64encode(body).decode(), "sha": sha}})()

    def put(self, url, json=None, timeout=None):
        current = self.files.get(url)
        if (current and json.get("sha") != current[1]) or (not current and json.get("sha")):
            return type("R", (), {"status_code": 409})()
        if current is None and "sha" not in json and url in self.files:
            return type("R", (), {"status_code": 422})()
        self.n += 1
        self.files[url] = (base64.b64decode(json["content"]), f"sha{self.n}")
        return type("R", (), {"status_code": 201, "raise_for_status": lambda s: None})()


def test_github_store_compare_and_swap(tmp_path):
    gh = FakeGitHub()
    store = locks.GitHubCAS("o/r", "locks", token="x", session=gh)
    k = locks.key_for("https://a.com/x/")
    assert store.read(k) == (None, None)
    assert store.write(k, {"fence": 1}, None)
    rec, v1 = store.read(k)
    assert rec == {"fence": 1}
    assert store.write(k, {"fence": 2}, v1) and not store.write(k, {"fence": 3}, v1)   # the loser of a race
    lk = locks.Locker(store, sleep=lambda s: None)
    assert lk.acquire("https://a.com/x/", ["content"]).token == 3


def test_an_unreachable_store_means_no_lock_and_no_write(tmp_path):
    class Down:
        def read(self, key):
            raise ConnectionError("down")
    got = locks.Locker(Down()).acquire("https://a.com/x/", ["content"])
    assert not got.ok and "unreachable" in got.detail


# ---------- the fixer takes the lock before it writes ----------

def _verify():
    return live({"visitor": lambda: WP.store[URL], "busted": None})


def test_fixer_saves_under_the_lock_and_releases_it(tmp_path):
    lk, _ = _locker(tmp_path)
    lk.now = lambda: datetime.now(timezone.utc)
    action, _ = run_fix(tmp_path, boxed_post(), _verify(), locker=lk)
    assert action.status == "fixed" and WP.saves == [7] and "lock token 1" in action.detail
    rec, _ = lk.store.read(locks.key_for(URL))
    assert rec["holders"] == [] and rec["fence"] == 1


def test_fixer_holds_a_page_another_engine_has_locked(tmp_path):
    other = locks.Locker(locks.FileCAS(tmp_path / "locks"), engine="aeo")
    assert other.acquire(URL, ["content"]).ok
    mine = locks.Locker(locks.FileCAS(tmp_path / "locks"), engine="ace")
    action, _ = run_fix(tmp_path, boxed_post(), _verify(), locker=mine)
    assert action.status == "held_locked_by_another_engine" and WP.saves == [] and "locked by aeo" in action.detail


def test_fixer_never_overwrites_a_post_that_changed_after_it_was_read(tmp_path):
    mine = locks.Locker(locks.FileCAS(tmp_path / "locks"), engine="ace")
    real_find = WP.find

    def find(self, url, title=""):
        post = real_find(self, url, title)
        WP.store[URL] = WP.store[URL] + "<p>an editor's paragraph</p>"   # someone saves between our read and our write
        return post
    WP.find = find
    try:
        action, _ = run_fix(tmp_path, boxed_post(), _verify(), locker=mine)
    finally:
        WP.find = real_find
    assert action.status == "skipped_post_changed_during_run" and WP.saves == []
    rec, _ = mine.store.read(locks.key_for(URL))
    assert rec["holders"] == []   # released for the next run
