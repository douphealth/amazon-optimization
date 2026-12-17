"""Review of the keep-modified change (2026-12-17): Amazon deadlines beat holds, dates per save, title guard. No network."""
import argparse
import time
import types
from collections import Counter

import pytest
import requests

from ace import cli, fixer, ledger, products, quiet, seocopy
from ace.wp import WordPress
from tests.test_keep_modified_dec17 import BODY, DOMAIN, KMWP, SITE, STORED, _Picker, _Resp, _row, _run, _state

from ace.config import Config

LEASE = {"engine": "aeo", "until": "2026-12-19", "scope": ["content", "links"], "reason": "aeo saved it on 2026-12-16"}


# ---------- 1. Amazon's 24-hour rule: a forced rebuild (product gone/blocked/image broken) is held ----------

def _plan(rows, picker, **kw):
    cfg = Config("papalex", "www.amazon.com", [SITE], auto_fix=["box"], box_min_clicks=0)
    return {a.row.page.url: a for a in fixer.plan(cfg, rows, picker=picker, programs=[], no_product={}, **kw)}


def test_forced_rebuild_is_not_held_by_an_aeo_lease():
    gone = _row("/gone/", (), has_box=True)
    acts = _plan([gone], _Picker(deadline={gone.page.url}), leases={f"{DOMAIN}/gone": LEASE})
    assert acts[gone.page.url].fixes == ["box"], acts[gone.page.url].status   # held_leased_by_another_engine


def test_forced_rebuild_is_not_held_when_coordination_is_unknown():
    # AEO's public coord file unreachable (network failure) or stale: every site is "unknown".
    gone = _row("/gone/", (), has_box=True)
    acts = _plan([gone], _Picker(deadline={gone.page.url}), leases={}, coordination={DOMAIN: "HTTP error"})
    assert acts[gone.page.url].fixes == ["box"], acts[gone.page.url].status   # held_coordination_unknown


@pytest.mark.parametrize("change,deadline", [("box_removed_no_product", True), ("box_updated", True),
                                             ("box_withdrawn_by_plan", False)])   # last: `ace withdraw` (remove-box)
def test_product_takedowns_go_out_on_a_site_without_the_helper(tmp_path, monkeypatch, change, deadline):
    monkeypatch.setattr(fixer, "transform_post",
                        lambda cfg, action, raw, picker=None, programs=None: (raw + "<p>x</p>", Counter({change: 1})))
    row = _row("/gone/", (), has_box=True)
    wp = KMWP(keeps=False)
    [a] = _run(tmp_path, wp, [row], auto_fix=["box"], picker=_Picker(deadline={row.page.url} if deadline else ()))
    assert len(wp.saved) == 1, a.status                                        # held_keep_modified_unavailable


# ---------- 1b. ...and the held stale box is stamped "confirmed", so expire-boxes never takes it down ----------

def test_a_held_stale_box_is_not_stamped_confirmed(monkeypatch, tmp_path):
    gone = "https://example.com/gone/"
    shown_since = time.time() - 20 * 3600                                       # the live box shows 20 h old content
    registry = {gone: {"site": DOMAIN, "asins": ["B000000001"], "title": "G",
                       "confirmed_at": ledger.stamp(shown_since)}}
    reg_path = tmp_path / "registry.json"
    reg_path.write_text("{}")
    picker = types.SimpleNamespace(client=types.SimpleNamespace(get_items=lambda *a, **k: {}, calls=0),
                                   blocked=set(), known=set(registry), image_state=lambda u: True)
    monkeypatch.setattr(cli, "_picker", lambda cfg, need_client=True: picker)
    monkeypatch.setattr(products, "REGISTRY", reg_path)
    monkeypatch.setattr(products, "load_registry", lambda *a: registry)
    monkeypatch.setattr(products, "save_registry", lambda *a, **k: None)
    monkeypatch.setattr(cli, "_record_creators", lambda *a: None)
    monkeypatch.setattr(cli, "_check_box", lambda p, rec, tag: ("stale", ["B000000001 gone"], time.time()))
    monkeypatch.setattr(cli, "_coordination", lambda cfg, sites=None: ({}, {DOMAIN: "coord file unreachable"}))
    monkeypatch.setattr(quiet, "refresh_policy", lambda *a, **k: None)
    held = fixer.Action(row=None, fixes=[], status=fixer.HELD_COORDINATION)   # what plan() returns (tests above)
    monkeypatch.setattr(cli.fixer, "run", lambda *a, **k: [held])
    monkeypatch.setattr(cli.fixer, "summarize", lambda actions: "")
    monkeypatch.setattr(cli, "_fail_if_mostly_errors", lambda *a: None)
    cfg = types.SimpleNamespace(site=lambda d: SITE, default_tag="papalex-20", marketplace="www.amazon.com")
    cli.cmd_refresh_boxes(cfg, argparse.Namespace(apply=True, out=tmp_path, only_with_login=False, max_minutes=0, site=None))
    # The page still shows content fetched 20 h ago: the expiry guard (expire-boxes) must see it as due.
    assert products.deadline_due(registry[gone], time.time()), registry[gone]["confirmed_at"]


# ---------- 2. a save that raised but applied is judged against the previous post's date ----------

def test_wordpress_last_modified_is_not_left_from_the_previous_save():
    class S:
        headers, n = {}, 0

        def get(self, url, params=None, timeout=None):
            return _Resp(200, {"version": 4, "features": ["keep_modified"]})

        def post(self, url, params=None, json=None, timeout=None):
            S.n += 1
            if S.n == 2:
                raise requests.Timeout("applied, but no answer")
            return _Resp(200, {"id": 1, "content": {"raw": json["content"]}, "modified": STORED})
    wp = WordPress(DOMAIN, "ua", session=S())
    wp.save("posts", 1, "a", keep_modified=True)
    with pytest.raises(requests.Timeout):
        wp.save("posts", 2, "b", keep_modified=True)
    assert wp.last_modified is None                                              # still post 1's date


def test_an_applied_save_that_timed_out_does_not_stop_the_site(tmp_path):
    class WP(KMWP):
        """Real wp.save semantics: last_modified is set only when the save answers."""
        def __init__(self):
            super().__init__()
            self.store = {}

        def _mod(self, pid):
            return f"2026-0{pid % 9 + 1}-01T00:00:00"                           # each post its own date

        def find(self, url, title=""):
            pid = len(url)
            return {"kind": "posts", "id": pid, "link": url, "modified": self._mod(pid), "raw": self.store.get(pid, BODY)}

        def find_by_id(self, post_id, url, kind=None):
            return {"kind": "posts", "id": post_id, "link": url, "modified": self._mod(post_id),
                    "raw": self.store.get(post_id, BODY)}

        def save(self, kind, post_id, content, keep_modified=False):
            self.store[post_id] = content
            self.saved.append(content)
            if len(self.saved) == 2:
                raise requests.Timeout("applied, but no answer")
            self.last_modified = self._mod(post_id)                             # the helper kept it
            return content
    wp = WP()
    acts = _run(tmp_path, wp, [_row("/a/"), _row("/bb/"), _row("/ccc/")])
    assert len(wp.saved) == 3, [a.status for a in acts]
    assert _state(tmp_path)["state"] == "ok", _state(tmp_path)


# ---------- 4. title_guard false negatives (shared with the AEO regex) ----------

@pytest.mark.parametrize("title", ["Treadmill Buyer's Guide for Small Apartments", "Peloton Pros and Cons",
                                   "Top Ten Grow Lights"])
def test_title_guard_sees_product_pages(title):
    assert seocopy.title_guard("https://a.com/p/", title)
