"""ace heal: engine edits a hard rule marks as regressions are undone, a few per run, never twice."""
import json

import pytest
from types import SimpleNamespace as NS

from ace import heal
from ace.config import Config, Site

CFG = Config("papalex", "www.amazon.com", [Site(domain="a.com", name="A", wordpress=True)])


def lift(*edits):
    return {"edits": [{"url": u, "site": "a.com", "date": d, "change": c, "status": st, "hard_rules": rules}
                      for u, d, c, st, rules in edits]}


def go(tmp_path, data, apply=True, limit=3, withdrawn=frozenset(), ledger="", outcome="fixed"):
    (tmp_path / "lift.json").write_text(json.dumps(data))
    (tmp_path / "edits.csv").write_text("date,site,url,post_id,change,asins,run,detail\n" + ledger)
    pulled, undone = [], []

    def withdraw(urls):  # the fixer's per-page outcome, as cmd_withdraw returns it
        pulled.extend(urls)
        return {u: (outcome if apply else "would_change") for u in urls}
    out = heal.run(CFG, apply=apply, limit=limit, lift_path=tmp_path / "lift.json", ledger_path=tmp_path / "edits.csv",
                   withdraw=withdraw, undo=lambda u: undone.append(u) or NS(status="restored", detail=""),
                   withdrawn=set(withdrawn), log=lambda *a: None, queue_path=tmp_path / "q.json")
    return out, pulled, undone


def test_boxes_are_withdrawn_links_rolled_back_others_left(tmp_path):
    data = lift(("https://a.com/box/", "2026-11-28", "box_added", "regression", ["lost_index"]),
                ("https://a.com/link/", "2026-11-29", "affiliate_link_added", "regression", ["lost_index"]),
                ("https://a.com/pruned/", "2026-11-29", "box_added", "regression", ["noindex"]),            # someone else's noindex: never
                ("https://a.com/disc/", "2026-11-29", "disclosure_added", "regression", ["lost_index"]),   # compliance: never
                ("https://a.com/stat/", "2026-11-29", "box_added", "regression", []),                       # statistics only
                ("https://a.com/ok/", "2026-11-29", "box_added", "pending", ["lost_index"]))
    out, pulled, undone = go(tmp_path, data)
    assert pulled == ["https://a.com/box/"] and undone == ["https://a.com/link/"]
    assert sorted(s for _, s, _ in out) == ["box_withdrawn", "saved_pending_public"]   # a rollback awaits the purge
    from ace import purgequeue
    assert [e["url"] for e in purgequeue.load(tmp_path / "q.json")] == ["https://a.com/link/"]


def test_limit_and_pages_already_undone(tmp_path):
    data = lift(*[(f"https://a.com/p{i}/", f"2026-11-2{i}", "box_added", "regression", ["lost_index"]) for i in range(5)])
    out, pulled, _ = go(tmp_path, data, limit=2, withdrawn={"a.com/p4"},
                        ledger="2026-11-30,a.com,https://a.com/p3/,1,box_removed,,r,\n")
    assert pulled == ["https://a.com/p2/", "https://a.com/p1/"]                       # newest first, two per run
    assert [u for u, s, _ in out if s == "waiting"] == ["https://a.com/p0/"]


def test_dry_run_says_what_it_would_do(tmp_path):
    out, pulled, _ = go(tmp_path, lift(("https://a.com/b/", "2026-11-28", "box_updated", "regression", ["lost_index"])), apply=False)
    assert out[0][1] == "would_withdraw_box" and pulled == ["https://a.com/b/"]   # withdraw() itself is a dry run then


def test_demand_means_indexed_visited_or_seen_on_bing():
    from ace.data import GscRow
    from ace.score import has_demand
    row = lambda **kw: NS(**{"index": None, "visits": 0, "amazon_clicks": 0, "bing": None, **kw})
    assert not has_demand(row()) and not has_demand(row(bing=GscRow(0, 5, 9)))
    assert has_demand(row(index={"verdict": "PASS"})) and has_demand(row(visits=1)) and has_demand(row(bing=GscRow(0, 20, 9)))


def test_bing_skips_query_calls_for_pages_with_almost_no_impressions(tmp_path):
    from datetime import date
    from ace import bing
    asked = []

    class Client:
        def get(self, method, patient=True, **kw):
            if method == "GetPageQueryStats":
                asked.append(kw["page"]); return []
            if method == "GetPageStats":
                return [{"Date": "/Date(1764460800000)/", "Query": u, "Clicks": c, "Impressions": i, "AvgImpressionPosition": 5}
                        for u, c, i in (("https://a.com/busy/", 0, 50), ("https://a.com/clicked/", 1, 3), ("https://a.com/quiet/", 0, 4))]
            return []
    bing.pull_site(Client(), NS(domain="a.com"), "https://a.com/", tmp_path, today=date(2026, 12, 9), log=lambda *a: None)
    assert sorted(asked) == ["https://a.com/busy/", "https://a.com/clicked/"]


def test_a_daily_box_refresh_is_upkeep_not_a_later_edit():
    from ace.lift import upkeep
    assert upkeep({"change": "box_updated", "run": "refresh-2026-12-08"})
    assert not upkeep({"change": "box_updated", "run": "2026-11-28"}) and not upkeep({"change": "box_added", "run": "refresh-x"})


@pytest.mark.parametrize("outcome,want", [("fixed", "box_withdrawn"), ("live_stale_cache", "saved_pending_public"),
                                         ("live_unverified", "saved_pending_public"), ("no_access", "error"),
                                         ("nothing_to_change", "not_done")])
def test_a_withdrawal_is_done_only_when_the_public_page_shows_it(tmp_path, outcome, want):
    # Defect 2026-12-09: heal said box_withdrawn while the fix log said live_stale_cache.
    out, _, _ = go(tmp_path, lift(("https://a.com/b/", "2026-11-28", "box_added", "regression", ["lost_index"])), outcome=outcome)
    assert out[0][1] == want
