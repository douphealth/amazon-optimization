"""Follow-up to the keep-modified change (2026-12-17). No network.

1. Compliance fixes (rel, disclosure, blocked, affiliate_rel, affiliate_retired) and the owner's `ace withdraw`
   are never held by an AEO lease or by unknown coordination; only non-deadline work waits. Without the
   helper they go out with a moving date, counted and reported.
2. ACE's update list has the December 2026 core update; an entry with no end holds at most 30 days after
   its start, unless the AEO engine's list says it is still rolling out.
3. After a moved date, saves that must go out still ask the helper to keep the date; seo-copy checks the
   date its meta save left; every box save the ledger counts as a refresh is counted in the run too."""
from collections import Counter
from datetime import date, timedelta

import pytest

from ace import fixer, quiet, seocopy
from ace.config import Config
from tests.test_keep_modified_dec17 import DOMAIN, KMWP, SITE, STORED, MetaWP, _Picker, _row, _run, _seo, _state

LEASE = {"engine": "aeo", "until": "2026-12-19", "scope": ["content", "links"], "reason": "aeo saved it on 2026-12-16"}
ISSUES = {"rel": "missing_rel_sponsored", "disclosure": "missing_disclosure"}


def _plan(rows, picker=None, auto_fix=("rel", "disclosure", "box"), **kw):
    cfg = Config("papalex", "www.amazon.com", [SITE], auto_fix=list(auto_fix), box_min_clicks=0)
    return {a.row.page.url.rsplit("/", 2)[-2]: a for a in fixer.plan(cfg, rows, picker=picker, programs=[], no_product={}, **kw)}


# ---------- 1. compliance and `ace withdraw` never wait for a lease or unknown coordination ----------

@pytest.mark.parametrize("hold", ["lease", "coordination"])
def test_compliance_fixes_pass_a_lease_and_unknown_coordination(hold):
    rel = _row("/rel/", (ISSUES["rel"],))
    both = _row("/both/", (ISSUES["rel"],), has_box=True)          # a compliance fix and a box refresh
    kw = ({"leases": {f"{DOMAIN}/rel": LEASE, f"{DOMAIN}/both": LEASE}} if hold == "lease"
          else {"leases": {}, "coordination": {DOMAIN: "coord file unreachable"}})
    acts = _plan([rel, both], picker=_Picker(), **kw)
    status = fixer.HELD_LEASED if hold == "lease" else fixer.HELD_COORDINATION
    assert acts["rel"].fixes == ["rel"], acts["rel"].status
    assert acts["both"].fixes == ["rel"] and f"box:{status}" in acts["both"].held   # only non-deadline work waits


@pytest.mark.parametrize("hold", ["lease", "coordination"])
def test_the_owners_withdraw_passes_a_lease_and_unknown_coordination(hold):
    class Withdrawn(_Picker):
        def withdrawn(self, url):
            return True
    row = _row("/gone/", (), has_box=True)
    pk = Withdrawn()
    pk.registered = {row.page.url}
    kw = ({"leases": {f"{DOMAIN}/gone": LEASE}} if hold == "lease"
          else {"leases": {}, "coordination": {DOMAIN: "coord file unreachable"}})
    acts = _plan([row], picker=pk, auto_fix=("box",), **kw)
    assert acts["gone"].fixes == ["box"], acts["gone"].status


def test_compliance_saves_go_out_without_the_helper_counted_and_reported(tmp_path):
    wp = KMWP(keeps=False)
    acts = _run(tmp_path, wp, [_row("/rel/")])
    assert len(wp.saved) == 1 and wp.flags == [False], [a.status for a in acts]
    st = _state(tmp_path)
    assert st["state"] == "unavailable" and st["moved"] == 1 and st["deferred"] == 0


# ---------- 2. Google update holds ----------

def test_aces_list_has_the_december_2026_core_update_and_holds_now():
    ups = quiet.parse_local()
    dec = [u for u in ups if u["name"] == "December 2026 core update"]
    assert dec and dec[0]["start"] == date(2026, 12, 16) and dec[0]["end"] is None
    assert "December 2026 core update" in quiet.update_hold(date(2026, 12, 17), ups)


def test_an_update_with_no_end_expires_30_days_after_its_start(tmp_path):
    local = tmp_path / "u.yaml"
    local.write_text("updates:\n  - name: December 2026 core update\n    start: 2026-12-16\n")
    ups, _ = quiet.load_updates(lambda u: (0, "offline"), local=local)
    start = date(2026, 12, 16)
    assert quiet.update_hold(start + timedelta(days=30), ups)
    assert quiet.update_hold(start + timedelta(days=31), ups) == ""             # a missing end never holds forever
    aeo = '{"updates": [{"name": "December 2026 core update", "kind": "core", "start": "2026-12-16", "end": null}]}'
    ups, _ = quiet.load_updates(lambda u: (200, aeo), local=local)
    assert "rolling out" in quiet.update_hold(start + timedelta(days=45), ups)   # the AEO engine says still rolling
    ended = '{"updates": [{"name": "December 2026 core update", "kind": "core", "start": "2026-12-16", "end": "2026-12-30"}]}'
    ups, _ = quiet.load_updates(lambda u: (200, ended), local=local)
    assert quiet.update_hold(date(2027, 1, 12), ups) == ""                      # its end + 10 days, not start + 30


# ---------- 3. nits ----------

def test_after_a_moved_date_forced_saves_still_ask_to_keep_it(tmp_path, monkeypatch):
    monkeypatch.setattr(fixer, "transform_post",
                        lambda cfg, action, raw, picker=None, programs=None: (raw + "<p>x</p>", Counter(box_updated=1)))
    rows = [_row("/a/", (), has_box=True), _row("/bb/", (), has_box=True)]
    wp = KMWP(moves=True)
    _run(tmp_path, wp, rows, auto_fix=["box"], picker=_Picker(deadline={r.page.url for r in rows}))
    assert wp.flags == [True, True] and _state(tmp_path)["state"] == "date_moved"


def test_seo_copy_checks_the_date_its_meta_save_left(tmp_path):
    class Moves(MetaWP):
        def json(self):
            return {"id": 7, "meta": self.meta, "modified": "2026-12-17T09:00:00"}
    row = {"url": f"https://{DOMAIN}/philodendron/", "new_title": "How to Grow Philodendron: A Beginner Guide",
           "new_meta_description": "", "reviewed_by": "t"}
    row2 = {**row, "url": f"https://{DOMAIN}/philodendron-2/", "new_title": "Philodendron Care: A Beginner Guide"}
    cfg = Config(account_tag_prefix="x", marketplace="www.amazon.com", sites=[SITE])
    wp = Moves({seocopy.TITLE_KEY: "Old"}, keeps=True)
    head = f"<title>{row['new_title']}</title>"
    r1, r2 = seocopy.run(cfg, [row, row2], "2026-12-17", apply=True, fetch=lambda u: head, wp_factory=lambda d: wp,
                         yoast=lambda d: True, backups=tmp_path / "b", ledger_path=tmp_path / "edits.csv",
                         queue_path=tmp_path / "q.json", log=lambda *a: None, leases={}, coordination={})
    assert "modified date" in r1.detail and STORED in r1.detail
    assert r2.status == seocopy.HELD_KEEP_MODIFIED and len(wp.bodies) == 1
    wp = MetaWP({seocopy.TITLE_KEY: "Old"}, keeps=True)                          # no date in the answer: not judged
    [r] = _seo(tmp_path / "k", row, wp)
    assert r.status == "live" and "modified date" not in r.detail


def test_box_saves_count_the_same_in_the_run_and_the_ledger():
    from ace import ledger
    in_run = {ledger.CHANGES[k] for k in fixer.BOX_CHANGE_KEYS}
    assert in_run == quiet.REFRESH_CHANGES and "box_added" in quiet.REFRESH_CHANGES
