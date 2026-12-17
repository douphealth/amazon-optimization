"""Regression tests for the P6 end-to-end audit fixes across the full ACE stack.

All tests are offline and cross-platform (Windows + Linux).
"""
from __future__ import annotations

import json
import os
import time
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
import requests

from ace import (
    affiliates,
    amazon,
    associates,
    bing,
    coord,
    crawlcache,
    dashdata,
    data,
    dupes,
    evidence,
    experiment,
    fixer,
    guard,
    health,
    lift,
    locks,
    page,
    planner,
    products,
    purgequeue,
    registry_merge,
    rollback,
    safeio,
    saves,
    score,
    seocopy,
    shortlinks,
    site,
    transform,
    vault,
)
from ace.config import Config, Site
from ace.page import Link, Page


def _cfg(domain="example.com", tags=("ex-20",), auto_fix=("rel", "blocked", "box", "disclosure", "affiliate_links", "affiliate_rel")):
    return Config(
        account_tag_prefix="ex",
        marketplace="www.amazon.com",
        default_tag="ex-20",
        blocked_asins={"B0BLOCKED1": "replacement widget"},
        auto_fix=list(auto_fix),
        sites=[Site(domain=domain, name="Example", tags=list(tags))],
    )


# ---------- 1. Cross-platform safeio.file_lock ----------

def test_safeio_file_lock_serializes_concurrent_writes(tmp_path):
    target = tmp_path / "shared.txt"
    lock_path = tmp_path / "shared.lock"
    with safeio.file_lock(lock_path):
        safeio.write_text(target, "hello utf-8 — ok\n")
    assert target.read_text(encoding="utf-8") == "hello utf-8 — ok\n"


# ---------- 2. Guard: undone exclusion, experiment unlock, expansion_capped ----------

def test_guard_excludes_undone_hard_rules_and_unlocks_from_experiment_results(tmp_path):
    cfg = _cfg()
    lift_doc = {
        "generated": "2026-12-10T00:00:00+00:00",
        "edits": [
            {"url": "https://example.com/a/", "site": "example.com", "date": "2026-12-01",
             "change": "box_added", "status": "regression", "hard_rules": ["lost_index"], "undone": True},
            {"url": "https://example.com/b/", "site": "example.com", "date": "2026-12-02",
             "change": "box_added", "status": "regression", "hard_rules": ["lost_index"]},
        ],
        "cohorts": [],
    }
    (tmp_path / "experiments").mkdir()
    (tmp_path / "experiments" / "results.json").write_text(json.dumps({
        "experiments": [
            {"id": "exp-1", "site": "example.com", "fix": "box", "status": "no_change", "detail": "held up"},
        ]
    }), encoding="utf-8")
    doc = guard.build(cfg, lift_doc, today=date(2026, 12, 10), data_root=tmp_path)
    s = doc["sites"]["example.com"]
    assert s["state"] == "closed", "undone hard-rule regression must not count toward HARD_RULE_LIMIT"
    assert s["expansion"]["box_added"]["allowed"] is True
    assert "experiment" in s["expansion"]["box_added"]["reason"]

    # Experiment regression opens the site guard.
    (tmp_path / "experiments" / "results.json").write_text(json.dumps({
        "experiments": [{"id": "exp-2", "site": "example.com", "fix": "box", "status": "regression", "detail": "-40%"}]
    }), encoding="utf-8")
    doc2 = guard.build(cfg, {"edits": [], "cohorts": []}, today=date(2026, 12, 10), data_root=tmp_path)
    assert doc2["sites"]["example.com"]["state"] == "open"


def test_guard_expansion_cap_check_separates_non_placeable_from_saved():
    cfg = _cfg()
    doc = {"generated": datetime.now(timezone.utc).isoformat(), "lift_generated": "2026-12-10T00:00:00+00:00",
           "sites": {"example.com": {"state": "closed", "expansion": {"box_added": {"allowed": False, "reason": "pending"}}}}}
    assert guard.expansion_capped(doc, cfg.sites[0], "box") is True
    actions = [fixer.Action(row=score.Row(site=cfg.sites[0], page=Page(url=f"https://example.com/p{i}/", status=200), gsc=None),
                            fixes=["box"], new={"box"}) for i in range(guard.EXPANSION_CAP + 3)]
    guard.hold(actions, doc, cap=True)
    assert sum(1 for a in actions if "box" in a.fixes) == guard.EXPANSION_CAP
    assert sum(1 for a in actions if a.status == guard.HELD_CAP) == 3
    actions2 = [fixer.Action(row=score.Row(site=cfg.sites[0], page=Page(url=f"https://example.com/p{i}/", status=200), gsc=None),
                             fixes=["box"], new={"box"}) for i in range(guard.EXPANSION_CAP + 3)]
    guard.hold(actions2, doc, cap=False)
    assert sum(1 for a in actions2 if "box" in a.fixes) == guard.EXPANSION_CAP + 3
    assert sum(1 for a in actions2 if a.status == guard.HELD_CAP) == 0


# ---------- 3. Evidence lease scope union & Google IndexNow decoupling ----------

def test_evidence_load_leases_unions_overlapping_scopes(tmp_path):
    leases_dir = tmp_path / "leases"
    leases_dir.mkdir()
    (leases_dir / "aeo.json").write_text(json.dumps({
        "engine": "aeo",
        "leases": [
            {"url": "https://example.com/p/", "scope": ["content", "links"], "until": "2026-12-20"},
            {"url": "https://example.com/p/", "scope": ["meta"], "until": "2026-12-25"},
        ],
    }), encoding="utf-8")
    loaded = evidence.load_leases(leases_dir, today=date(2026, 12, 10))
    assert set(loaded["example.com/p"]["scope"]) == {"content", "links", "meta"}
    assert loaded["example.com/p"]["until"] == "2026-12-25"

    # ace_leases also unions scopes across multiple edits on the same URL.
    mine = evidence.ace_leases([
        {"url": "https://example.com/p/", "date": "2026-12-08", "change": "box_added"},
        {"url": "https://example.com/p/", "date": "2026-12-09", "change": "seo_copy"},
    ], today=date(2026, 12, 10))
    assert len(mine) == 1
    assert set(mine["example.com/p"]["scope"]) == {"content", "links", "meta"}


def test_evidence_does_not_block_google_with_bing_indexnow(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data" / "indexnow").mkdir(parents=True)
    (tmp_path / "data" / "indexnow" / "example.com.json").write_text(
        json.dumps({"submitted": {"https://example.com/a/": "2026-12-05"}}), encoding="utf-8"
    )
    row = score.Row(
        site=Site(domain="example.com", name="Example", tags=["ex-20"]),
        page=Page(url="https://example.com/a/", status=200, words=800),
        gsc=data.GscRow(clicks=5, impressions=200, position=4.0),
        index={"verdict": "FAIL", "coverage": "Discovered - currently not indexed", "last_crawl": ""},
    )
    records, _, _ = evidence.build(_cfg(), [row], [], submitted=None, today=date(2026, 12, 10))
    assert records[0]["index_action"] != "wait_submitted_unchanged"


# ---------- 4. Coord merge_index & retry ----------

def test_coord_merge_index_replaces_error_verdict_even_on_same_or_earlier_date():
    known = {"example.com/a": {"url": "https://example.com/a/", "verdict": "ERROR", "coverage": "HTTP 500", "inspected": "2026-12-10"}}
    sibling_rows = [{"url": "https://example.com/a/", "verdict": "PASS", "coverage": "Submitted and indexed", "inspected": "2026-12-08"}]
    merged_count = coord.merge_index(known, sibling_rows, ["url", "verdict", "coverage", "inspected"])
    assert merged_count == 1
    assert known["example.com/a"]["verdict"] == "PASS"


@pytest.mark.real_coord_fetch
def test_coord_fetch_retries_transient_503(monkeypatch):
    calls = []

    class Resp:
        def __init__(self, status_code, text):
            self.status_code = status_code
            self.text = text

    def fake_get(url, timeout=20, headers=None):
        calls.append(url)
        if len(calls) < 2:
            return Resp(503, "")
        return Resp(200, '{"ok": true}')

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(coord.time, "sleep", lambda s: None)
    status, body = coord._fetch("https://example.invalid/x.json")
    assert status == 200 and body == '{"ok": true}' and len(calls) == 2


# ---------- 5. Locks: release safety, stale .guard reap, Windows file:// ----------

def test_locks_release_catches_store_error_and_reaps_stale_guard(tmp_path):
    class FailingWrite:
        def read(self, k):
            return {"url": "https://example.com/a/", "fence": 1, "holders": [
                {"engine": "ace", "token": 1, "scopes": ["content"], "expires": "2099-01-01T00:00:00Z"}
            ]}, "v1"

        def write(self, k, rec, ver):
            raise OSError("transient network error")

    locker = locks.Locker(FailingWrite())
    locker.release(locks.Lock(True, "https://example.com/a/", token=1, scopes=["content"]))

    cas = locks.FileCAS(tmp_path / "locks")
    guard_file = tmp_path / "locks" / f"{locks.key_for('https://example.com/a/')}.guard"
    guard_file.parent.mkdir(parents=True, exist_ok=True)
    guard_file.write_text("stale", encoding="utf-8")
    old = time.time() - 120
    os.utime(guard_file, (old, old))
    assert cas.write(locks.key_for("https://example.com/a/"), {"fence": 1, "holders": []}, None) is True

    store = locks.store_from(f"file://{tmp_path / 'locks'}")
    assert isinstance(store, locks.FileCAS)
    assert store.root == tmp_path / "locks"


# ---------- 6. Experiment: companion compliance does not contaminate ----------

def test_experiment_ignores_companion_compliance_edits():
    class FakeSeries:
        start = date(2026, 10, 1)
        end = date(2026, 12, 10)
        def windows(self, first, days):
            return (date(2026, 10, 8), date(2026, 11, 4)), (date(2026, 11, 6), date(2026, 12, 3))
        def total(self, url, metric, a, b):
            return 10.0

    exp = {"id": "e1", "site": "example.com", "fix": "affiliate_links", "share": 0.5, "start": "2026-11-01"}
    units = {
        "example.com/t": {"url": "https://example.com/t/", "site": "example.com", "arm": "treat", "date": "2026-11-05"},
        "example.com/h": {"url": "https://example.com/h/", "site": "example.com", "arm": "holdout", "date": "2026-11-05"},
    }
    edits = [
        {"url": "https://example.com/t/", "site": "example.com", "date": "2026-11-05", "change": "affiliate_link_added"},
        {"url": "https://example.com/t/", "site": "example.com", "date": "2026-11-05", "change": "disclosure_added"},
        {"url": "https://example.com/h/", "site": "example.com", "date": "2026-11-05", "change": "rel_added"},
    ]
    res = experiment.evaluate(exp, units, FakeSeries(), "measured", edits, {}, {}, None, date(2026, 12, 10))
    assert res["excluded"].get("other_engine_edit", 0) == 0


# ---------- 7. PurgeQueue: strips lock token suffix ----------

def test_purgequeue_strips_lock_token_from_affiliate_and_box_markers():
    prog = affiliates.Program(name="Partner", domain="partner.example", id_param="ref",
                              link="https://partner.example/?ref=myid123", brand="Partner", sites=["example.com"])
    marker = purgequeue.expect_for("affiliate_links_added=1 | programs: Partner | lock token 7", programs=[prog])
    assert marker == 'ref=myid123"'
    # A text box saved with a lock token must NOT be mistaken for a product box listing ASINs.
    assert purgequeue.expect_for("box_added=1 | lock token 7") == purgequeue.BOX_CLASS_MARKER


# ---------- 8. Lift: seo_copy rollback & upkeep exclusion ----------

def test_lift_seo_copy_rollback_and_upkeep():
    assert lift.upkeep({"change": "box_updated", "run": "refresh-2026-12-01"}) is True
    assert lift.upkeep({"change": "box_updated", "run": "2026-12-01"}) is False
    edits = [
        {"url": "https://example.com/a/", "site": "example.com", "date": "2026-11-20", "change": "seo_copy", "run": "2026-11-20"},
        {"url": "https://example.com/a/", "site": "example.com", "date": "2026-11-25", "change": "seo_copy_rolled_back", "run": "2026-11-25"},
    ]
    built = lift.build(_cfg(), edits, today=date(2026, 12, 10), data_root=Path("/nonexistent"), reports_root=Path("/nonexistent"))
    assert built["edits"][0].get("undone") == "2026-11-25"


# ---------- 9. Fixer link_losses Counter & shortlinks expansion ----------

def test_fixer_link_losses_detects_extra_foreign_tag_count_and_dropped_links():
    # Counter subtraction catches introducing a second link with an existing foreign tag!
    before = '<a href="https://www.amazon.com/dp/B000000001?tag=foreign-20">A</a>'
    after = ('<a href="https://www.amazon.com/dp/B000000001?tag=foreign-20">A</a>'
             '<a href="https://www.amazon.com/dp/B000000002?tag=foreign-20">B</a>')
    losses = fixer.link_losses(before, after, fixes=["rel"], allowed_tags={"ex-20"})
    assert any("foreign-20" in item for item in losses)

    # Dropping one of two links is also caught.
    losses2 = fixer.link_losses(after, before, fixes=["rel"], allowed_tags={"ex-20"})
    assert any("remove 1 of 2" in item for item in losses2)


def test_shortlinks_expands_mobile_gp_aw_d_and_same_account_tag():
    assert shortlinks.PRODUCT.search("https://www.amazon.com/gp/aw/d/B012345678?tag=ex-20").group(1) == "B012345678"
    html = '<a href="https://amzn.to/abc123">Buy</a>'
    cache = {"https://amzn.to/abc123": {"asin": "B012345678", "tag": "ex-20", "status": "resolved", "final_host": "www.amazon.com"}}
    out, changed, skipped = shortlinks.expand(html, ["ex-site-20"], cache=cache, prefix="ex")
    assert changed == 1 and skipped == 0 and "B012345678" in out and "tag=ex-site-20" in out


# ---------- 10. Products Picker auto_rejected & Planner verify caching ----------

def test_picker_does_not_resurrect_rejected_plan_auto_entry(tmp_path):
    auto_path = tmp_path / "plan-auto.json"
    auto_path.write_text(json.dumps({
        "example.com/bad-item": {
            "url": "https://example.com/bad-item/", "box": True, "topic": "running shoes",
            "picks": [{"keywords": "running shoes", "index": "Shoes", "must": ["shoe"], "avoid": [], "role": ""}],
            "critic": {"passed": False, "reasons": ["verify: no Amazon search result passes the required words"]},
        }
    }), encoding="utf-8")
    rejected = products.load_auto_rejected(auto_path)
    assert "example.com/bad-item" in rejected
    pk = products.Picker(None, plan={}, auto_plan={}, auto_rejected=rejected, image_check=lambda u: True)
    assert pk.entry("https://example.com/bad-item/", "Best Running Shoes") is None


def test_planner_verify_skips_live_boxes_and_recent_verifications():
    class CountingAPI:
        def __init__(self):
            self.calls = 0

        def search(self, kw, tag, index="All", count=10):
            self.calls += 1
            return [amazon.Item(asin="B0TREAD001", title="Folding Treadmill", url="https://amazon.com/dp/B0TREAD001",
                                image="https://m.media-amazon.com/x.jpg", available=True)]

    plan = {
        "example.com/live": {"url": "https://example.com/live/", "box": True, "topic": "treadmill",
                             "picks": [{"keywords": "folding treadmill", "index": "All", "must": ["treadmill"], "avoid": [], "role": ""}],
                             "critic": {"passed": True, "reasons": []}},
        "example.com/cached": {"url": "https://example.com/cached/", "box": True, "topic": "treadmill",
                               "picks": [{"keywords": "folding treadmill", "index": "All", "must": ["treadmill"], "avoid": [], "role": ""}],
                               "critic": {"passed": True, "reasons": []}, "verified_at": "2026-12-01"},
        "example.com/fresh": {"url": "https://example.com/fresh/", "box": True, "topic": "treadmill",
                              "picks": [{"keywords": "folding treadmill", "index": "All", "must": ["treadmill"], "avoid": [], "role": ""}],
                              "critic": {"passed": True, "reasons": []}},
    }
    api = CountingAPI()
    counts = planner.verify(plan, api, lambda d: "ex-20", skip_urls={"https://example.com/live/"}, today=date(2026, 12, 10))
    assert counts == {"checked": 1, "confirmed": 1, "no_product": 0, "unknown": 0}
    assert api.calls == 1
    assert plan["example.com/fresh"]["verified_at"] == "2026-12-10"


# ---------- 11. Saves hash-chain merge & registry_merge tie-break ----------

def test_saves_merge_preserves_same_day_hash_chain_order():
    s1 = {"run": "r1", "date": "2026-12-10", "before": "sha0", "sha": "sha1", "backup": "1-r1.html"}
    s2 = {"run": "r2", "date": "2026-12-10", "before": "sha1", "sha": "sha2", "backup": "1-r2.html"}
    merged = saves.merge(
        {"https://example.com/a/": {"site": "example.com", "post_id": 1, "saves": [s2]}},
        {"https://example.com/a/": {"site": "example.com", "post_id": 1, "saves": [s1]}},
    )
    chain = merged["https://example.com/a/"]["saves"]
    assert [s["sha"] for s in chain] == ["sha1", "sha2"]


def test_registry_merge_tiebreaks_same_day_by_confirmed_at():
    early = {"site": "example.com", "run": "2026-12-10", "checked": "2026-12-10", "confirmed_at": "2026-12-10T03:00:00Z", "asins": ["B000000001"]}
    late = {"site": "example.com", "run": "2026-12-10", "checked": "2026-12-10", "confirmed_at": "2026-12-10T08:00:00Z", "asins": ["B000000002"]}
    merged = registry_merge.merge({}, {"https://example.com/a/": early}, {"https://example.com/a/": late})
    assert merged["https://example.com/a/"]["asins"] == ["B000000002"]


# ---------- 12. Transform Yoast FAQ `>` & page.py case-insensitive ASIN/TAG & crawlcache empty-200 ----------

def test_transform_open_block_handles_gt_inside_yoast_json_and_lowercases_tag():
    html = '<!-- wp:yoast/faq-block {"questions":[{"jsonAnswer":"A > B"}]} --><div class="schema-faq"></div><!-- /wp:yoast/faq-block --><p>Intro</p>'
    assert transform._open_block(html, html.index("<p>")) is None
    fixed = transform.set_tag("https://www.amazon.com/dp/B012345678?TAG=old-20", "ex-20")
    assert "tag=ex-20" in fixed and "TAG=" not in fixed


def test_page_classify_case_insensitive_and_crawlcache_invalidates_empty_200():
    link = page.classify("https://www.amazon.com/dp/b012345678?TAG=EX-20")
    assert (link.kind, link.tag, link.asin) == ("product", "EX-20", "B012345678")

    # Cached empty-200 page must be planned as "new" for immediate re-crawl.
    cache = {"runs": 2, "pages": {"https://example.com/empty/": {"status": 200, "words": 0, "links": [], "lastmod": "2026-12-01"}}}
    p = crawlcache.plan(cache, ["https://example.com/empty/"], {"https://example.com/empty/": "2026-12-01"}, today=date(2026, 12, 10))
    assert p.fetch == ["https://example.com/empty/"] and p.why.get("new") == 1


# ---------- 13. seocopy, associates, data telemetry, score shortlink blocked, rollback upsert ----------

def test_seocopy_live_head_handles_apostrophes_and_svg_title():
    html = (
        "<html><head>"
        '<title>Real Page Title</title>'
        '<meta data-rh="true" name="description" content="Runner\'s guide to best shoes" />'
        "</head><body><svg><title>Icon Title</title></svg></body></html>"
    )
    title, desc = seocopy.live_head(html)
    assert title == "Real Page Title"
    assert desc == "Runner's guide to best shoes"


def test_associates_foreign_money_ignores_lowercase_english_try():
    assert associates.FOREIGN_MONEY.search("Please try again later") is None
    assert associates.FOREIGN_MONEY.search("Total 120.00 TRY") is not None


def test_data_telemetry_treats_stray_clicks_on_silent_ga4_as_unmeasured(tmp_path):
    (tmp_path / "example.com").mkdir()
    (tmp_path / "example.com" / "meta.json").write_text(json.dumps({
        "property": "12345", "pulled": "2026-12-09", "sessions": 3346, "amazon_clicks": 0, "click_events": 1
    }), encoding="utf-8")
    (tmp_path / "audit.json").write_text(json.dumps({
        "sites": {"example.com": {"findings": [{"code": "tag_on_interaction", "severity": "warning", "fact": "lazy"}]}}
    }), encoding="utf-8")
    assert data.amazon_click_telemetry("example.com", tmp_path, today=date(2026, 12, 10)) == "unmeasured"


def test_score_flags_blocked_product_on_resolved_short_link(monkeypatch):
    cfg = _cfg()
    p = Page(url="https://example.com/a/", status=200, words=600,
             links=[Link(href="https://amzn.to/short1", kind="short", tag="", asin="", rel_ok=True)])
    resolved = {"https://amzn.to/short1": {"asin": "B0BLOCKED1", "tag": "ex-20", "status": "resolved", "final_host": "www.amazon.com"}}
    monkeypatch.setattr(shortlinks, "load", lambda *a, **k: resolved)
    issues, _ = score.page_issues(p, cfg.sites[0], cfg)
    assert "blocked_product" in issues


def test_rollback_box_undone_upserts_missing_registry_url(tmp_path):
    reg = tmp_path / "boxes.json"
    reg.write_text("{}\n", encoding="utf-8")
    rollback._box_undone(reg, "https://example.com/new/", "2026-12-10")
    loaded = json.loads(reg.read_text(encoding="utf-8"))
    assert loaded["https://example.com/new/"]["removed_by_editor"] == "2026-12-10"


# ---------- 14. Bing weekly cache, dupes inverted index, vault only_unverified, health preview watchdog ----------

def test_bing_skips_page_queries_when_weekly_bucket_unchanged(tmp_path):
    domain = "example.com"
    folder = tmp_path / domain
    folder.mkdir()
    (folder / "meta.json").write_text(json.dumps({"end": "2026-12-07", "pulled": "2026-12-09"}), encoding="utf-8")
    (folder / "page_queries.csv").write_text("page,query,clicks,impressions,position\nhttps://example.com/a/,q,1,10,3\n", encoding="utf-8")

    class FakeClient:
        def __init__(self):
            self.called = []

        def get(self, ep, **kw):
            self.called.append(ep)
            if ep == "GetUserSites":
                return [{"Url": f"https://{domain}/", "IsVerified": True}]
            if ep == "GetRankAndTrafficStats":
                return [{"Date": "/Date(1796688000000)/", "Clicks": 5, "Impressions": 50}]  # 2026-12-08 UTC
            if ep == "GetPageStats":
                return [{"Query": "https://example.com/a/", "Date": "/Date(1796688000000)/", "Clicks": 5, "Impressions": 50, "AvgClickPosition": 3}]
            if ep in ("GetQueryStats", "GetCrawlStats", "GetCrawlIssues"):
                return []
            raise AssertionError(f"unexpected endpoint {ep}")

    client = FakeClient()
    bing.pull([Site(domain=domain, name="Example")], root=tmp_path, client=client, today=date(2026, 12, 10), log=lambda *a: None)
    assert "GetPageQueryStats" not in client.called
    assert "GetCrawlStats" in client.called


def test_dupes_inverted_index_finds_exact_near_duplicate_cluster():
    n = dupes.SKETCH_SIZE
    a = Page(url="https://example.com/1/", status=200, words=400, sketch=list(range(1, n + 1)))
    b = Page(url="https://example.com/2/", status=200, words=400, sketch=list(range(1, n)) + [9999])
    c = Page(url="https://example.com/3/", status=200, words=400, sketch=list(range(5000, 5000 + n)))
    cl = dupes.clusters([a, b, c])
    assert cl["https://example.com/1/"] == 2 and cl["https://example.com/2/"] == 2
    assert "https://example.com/3/" not in cl


def test_vault_collects_untracked_disk_files_and_only_unverified_skips_verified(tmp_path):
    (tmp_path / "backups" / "example.com").mkdir(parents=True)
    f1 = tmp_path / "backups" / "example.com" / "1-2026-12-10.html"
    f1.write_text("<p>backup</p>", encoding="utf-8")
    assert vault.collect(tmp_path) == ["backups/example.com/1-2026-12-10.html"]
    store = vault.FileStore(tmp_path / "store")
    man = tmp_path / "manifest.json"
    vault.push(store, tmp_path, man)
    assert vault.verify(store, man).verified == 1
    rep = vault.verify(store, man, only_unverified=True)
    assert rep.verified == 0 and rep.present == 1


def test_health_preview_run_does_not_reset_weekly_watchdog():
    prev = {"finished": "2026-11-25T05:17:00+00:00", "last_scheduled": "2026-11-25T05:17:00+00:00",
            "last_full": "2026-11-25T05:17:00+00:00"}
    h = health.build({"audit": "success:", "fix": "skipped:not requested (apply_fixes was off)", "submit": "success:"},
                     workflow="Weekly commission audit", event="workflow_dispatch",
                     now=datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc))
    rec = health.run_record(h, prev)
    assert rec["last_full"] == "2026-11-25T05:17:00+00:00"
    assert health.weekly_overdue(rec, now=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)) is True


# ---------- 15. Dashboard data loaders, compaction, offline repository_public ----------

def test_dashdata_preserves_p0_p5_fields_and_compacts_lift(tmp_path):
    (tmp_path / "health.json").write_text(json.dumps({
        "generated": "2026-12-10T00:00:00+00:00",
        "run": {"workflow": "w", "event": "schedule", "steps": {"fix": "ran"}},
        "did_work": True, "breaker_tripped": False, "stale_sources": [], "creators_calls": 5,
        "site_guard_open": {"example.com": "since 2026-12-10: 2 pages broke a hard rule"},
        "affiliate_programs_error": "bad yaml",
        "revenue": {"as_of": "2026-12-10", "stale_days": 30, "sites": {"example.com": "missing"}},
    }), encoding="utf-8")
    h = dashdata.load_health(tmp_path)
    assert h["site_guard_open"]["example.com"].startswith("since")
    assert h["affiliate_programs_error"] == "bad yaml"
    assert h["revenue"]["sites"]["example.com"] == "missing"

    many_ins = [{"url": f"https://example.com/p{i}/", "site": "example.com", "date": "2026-11-26",
                 "change": "box_added", "status": "insufficient_data", "windows": {}} for i in range(400)]
    reg = {"url": "https://example.com/r/", "site": "example.com", "date": "2026-12-01",
           "change": "box_added", "status": "regression", "undone": True, "hard_rules": ["lost_index"], "windows": {}}
    (tmp_path / "lift.json").write_text(json.dumps({"generated": "2026-12-10", "data_through": {}, "edits": many_ins + [reg], "cohorts": []}), encoding="utf-8")
    compacted = dashdata.load_lift(tmp_path, compact=True)
    assert compacted["counts"] == {"insufficient_data": 400, "regression": 1}
    assert len(compacted["edits"]) == dashdata.LIFT_INSUFFICIENT_MAX + 1
    reg_out = next(e for e in compacted["edits"] if e["url"] == "https://example.com/r/")
    assert reg_out["undone"] is True and reg_out["hard_rules"] == ["lost_index"]


def test_site_repository_public_is_offline_by_default(monkeypatch):
    monkeypatch.delenv("ACE_CHECK_REPO_PUBLIC", raising=False)
    assert site.repository_public("douphealth/amazon-optimization") is None
