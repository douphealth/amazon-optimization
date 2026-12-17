"""Item 5: resource-specific cache lifetimes (Creators API caching table, Associates Program Policies)
and the fallback box for product content that can no longer be confirmed. Offline: fake API, fake
WordPress, temporary registry."""
import argparse
import dataclasses
import json
import re
import types

import pytest

from ace import amazon, cli, fixer, ledger, products, purgequeue, registry_merge, transform
from ace.amazon import Creators, Item
from ace.config import Config, Site
from ace.page import Page
from ace.score import Row
from tests.test_products import RAW, Clock, FakeHTTP, Resp, client

HOUR, DAY = 3600, 24 * 3600


# ---------- the documented lifetimes ----------

def test_lifetimes_match_the_documented_rules():
    assert amazon.ASIN_TTL is None                      # "store individual ASINs for an indefinite period"
    assert amazon.OFFERS_TTL == amazon.BROWSE_NODE_INFO_TTL == HOUR   # Creators API: Offers / BrowseNodeInfo 1 hour
    assert amazon.ITEM_INFO_TTL == amazon.IMAGES_TTL == amazon.DETAIL_PAGE_URL_TTL == DAY  # all other resources 1 day
    assert amazon.PRODUCT_CONTENT_MAX_AGE == DAY        # image links and other content: 24 hours
    assert amazon.SEARCH_TTL == amazon.MISSING_TTL == HOUR
    assert "creatorsapi/docs/en-us/concepts/best-programming-practices" in amazon.DOCS_CREATORS_CACHING
    assert amazon.DOCS_ASSOCIATES_POLICIES.endswith("/help/operating/policies")
    # every resource asked for belongs to exactly one part with a lifetime
    owned = [r for _, res, _ in amazon.PARTS.values() for r in res]
    assert sorted(owned) == sorted(amazon.RESOURCES) and len(set(owned)) == len(owned)
    fields = [f for _, _, fs in amazon.PARTS.values() for f in fs]
    assert sorted(fields) == sorted(set(Item.__dataclass_fields__) - {"asin", "fetched_at"})


def test_offers_expire_after_an_hour_and_only_they_are_asked_again(tmp_path):
    clock = Clock()
    http = FakeHTTP([Resp(200, {"itemsResult": {"items": [RAW]}})])
    c = client(http, clock, tmp_path)
    first = c.get_items(["B014MJ8J2U"], "t-20")["B014MJ8J2U"]
    assert first.fetched_at == clock.t and first.available
    clock.t += 30 * 60
    assert c.get_items(["B014MJ8J2U"], "t-20") and len(http.calls) == 1        # within the hour: cached
    clock.t += 31 * 60
    out_of_stock = {**RAW, "offersV2": {"listings": [{"availability": {"type": "OUT_OF_STOCK"}}]}}
    http.api = [Resp(200, {"itemsResult": {"items": [{k: v for k, v in out_of_stock.items() if k not in ("itemInfo", "images")}]}})]
    again = c.get_items(["B014MJ8J2U"], "t-20")["B014MJ8J2U"]
    asked = http.calls[-1][1]["resources"]
    assert set(asked) == set(amazon.PARTS["offersV2"][1]) | set(amazon.PARTS["browseNodeInfo"][1])  # only the stale parts
    assert not again.available                                                 # the fresh offer counts
    assert again.title.startswith("XLUX") and again.image.endswith("_SL160_.jpg")  # name and image from the cache
    assert again.fetched_at == first.fetched_at                                # the shown content is still the first fetch


def test_names_images_and_links_expire_after_a_day(tmp_path):
    clock = Clock()
    http = FakeHTTP([Resp(200, {"itemsResult": {"items": [RAW]}})])
    c = client(http, clock, tmp_path)
    c.get_items(["B014MJ8J2U"], "t-20")
    clock.t += DAY
    http.api = [Resp(200, {"itemsResult": {"items": [{**RAW, "itemInfo": {"title": {"displayValue": "XLUX Meter v2"}}}]}})]
    item = c.get_items(["B014MJ8J2U"], "t-20")["B014MJ8J2U"]
    assert set(http.calls[-1][1]["resources"]) == set(amazon.RESOURCES)
    assert item.title == "XLUX Meter v2" and item.fetched_at == clock.t


def test_max_age_forces_a_fresh_confirmation(tmp_path):
    clock = Clock()
    http = FakeHTTP([Resp(200, {"itemsResult": {"items": [RAW]}})] * 2)
    c = client(http, clock, tmp_path)
    c.get_items(["B014MJ8J2U"], "t-20")
    clock.t += 2 * HOUR
    item = c.get_items(["B014MJ8J2U"], "t-20", max_age=amazon.OFFERS_TTL)["B014MJ8J2U"]
    assert len(http.calls) == 2 and item.fetched_at == clock.t


def test_an_asin_amazon_did_not_return_is_asked_again_after_an_hour(tmp_path):
    clock = Clock()
    http = FakeHTTP([Resp(200, {"itemsResult": {"items": []}})])
    c = client(http, clock, tmp_path)
    assert c.get_items(["B000000000"], "t-20") == {}
    clock.t += HOUR - 1
    assert c.get_items(["B000000000"], "t-20") == {} and len(http.calls) == 1
    clock.t += 1
    http.api = [Resp(200, {"itemsResult": {"items": [{**RAW, "asin": "B000000000"}]}})]
    assert "B000000000" in c.get_items(["B000000000"], "t-20")


def test_cache_files_from_before_per_part_times_still_work(tmp_path):
    clock = Clock()
    c = client(FakeHTTP([]), clock, tmp_path)
    c._write("item", "t-20:B014MJ8J2U", {"at": clock.t - 10 * 60, "value": amazon.cache_fields(amazon.parse_item(RAW))})
    item = c.get_items(["B014MJ8J2U"], "t-20")["B014MJ8J2U"]
    assert item.title.startswith("XLUX") and item.fetched_at == clock.t - 10 * 60


def test_search_answers_live_an_hour_and_never_store_fetch_times(tmp_path):
    clock = Clock()
    http = FakeHTTP([Resp(200, {"searchResult": {"items": [RAW]}})] * 2)
    c = client(http, clock, tmp_path)
    c.search("moisture meter", "t-20")
    stored = [json.loads(f.read_text()) for f in (tmp_path / "search").glob("*.json")]
    assert "fetched_at" not in stored[0]["value"][0]
    clock.t += HOUR - 1
    assert c.search("moisture meter", "t-20")[0].fetched_at == clock.t - (HOUR - 1) and len(http.calls) == 1
    clock.t += 1
    c.search("moisture meter", "t-20")
    assert len(http.calls) == 2


# ---------- what a box shows ----------

def _products():
    it = Item(asin="B014MJ8J2U", title="XLUX Plant Soil Moisture Meter", url="https://www.amazon.com/dp/B014MJ8J2U?tag=t-20",
              image="https://m.media-amazon.com/images/I/41m._SL160_.jpg", available=True, sales_rank=87)
    return [products.Product(it, "XLUX Plant Soil Moisture Meter", "Checks soil moisture", "search")]


def test_a_box_never_shows_price_availability_or_ratings():
    box = products.render(_products(), "monstera care", "Example")
    text = re.sub(r"<[^>]+>", " ", box)
    assert "$" not in text and not re.search(r"\b(in stock|out of stock|available|rating|stars?|reviews?)\b", text, re.I)
    assert "Check price on Amazon" in text  # the button names no price


def test_the_fallback_box_has_no_product_content():
    box = products.render_fallback(["B014MJ8J2U", "B0AAAA0001"], "ex-20", "Example", roles=["Checks soil moisture"])
    assert "<img" not in box and "XLUX" not in box and "m.media-amazon.com" not in box
    assert 'href="https://www.amazon.com/dp/B014MJ8J2U/?tag=ex-20"' in box  # built from the ASIN and the site's ID
    assert box.count('rel="sponsored nofollow noopener"') == 2
    assert box.index("As an Amazon Associate, Example earns from qualifying purchases.") < box.index("<a ")
    assert "Checks soil moisture: see it on Amazon" in box and "See pick 2 on Amazon" in box
    assert transform.find_box("<p>x</p>" + box) == box  # still the engine's box: replaceable and restorable
    assert products.box_asins(box) == ["B014MJ8J2U", "B0AAAA0001"] and products.is_fallback(box)
    assert "removed-from-backup" in transform.backup_copy(box)


def test_fallback_due_follows_the_24_hour_limit_and_the_daily_check():
    now = 1_800_000_000.0
    fresh = {"confirmed_at": ledger.stamp(now - HOUR)}
    assert products.fallback_due(fresh, now)  # unconfirmed today: 24 hours old before tomorrow's check
    every_six_hours = products.BOX_CHECK_INTERVAL
    try:
        products.BOX_CHECK_INTERVAL = 6 * HOUR
        assert not products.fallback_due(fresh, now)  # a checker that runs more often leaves a grace period
        assert products.fallback_due({"confirmed_at": ledger.stamp(now - 19 * HOUR)}, now)
    finally:
        products.BOX_CHECK_INTERVAL = every_six_hours
    assert not products.fallback_due({**fresh, "fallback": "refresh-2026-12-09"}, now)  # nothing left to take down
    assert products.confirmed_at({"checked": "2026-12-09"}) == products.confirmed_at({"confirmed_at": "2026-12-09T00:00:00Z"})
    assert products.confirmed_at({}) == 0.0


def test_the_daily_schedule_matches_the_check_interval():
    from pathlib import Path
    wf = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "daily-boxes.yml").read_text()
    assert re.search(r'cron: "\d+ \d+ \* \* \*"', wf) and products.BOX_CHECK_INTERVAL == DAY


# ---------- refresh-boxes: confirm, degrade, restore ----------

SITE = Site(domain="example.com", name="Example", tags=["ex-20"])
URL = "https://example.com/a/"


class _Down:
    calls, failures, broken = 0, 0, False

    def __init__(self, recover_after=None):
        self.asked, self.recover_after = 0, recover_after

    def get_items(self, asins, tag, max_age=None):
        self.asked += 1
        if self.recover_after is not None and self.asked > self.recover_after:
            return {a: Item(asin=a, title="Thing", image="https://m.media-amazon.com/x.jpg", available=True, fetched_at=1.0) for a in asins}
        self.failures += 1
        self.broken = self.failures >= 3
        raise amazon.AmazonError("getItems: HTTP 503")


def _refresh(monkeypatch, tmp_path, api, rec=None):
    registry = {URL: rec or {"site": SITE.domain, "asins": ["B000000001", "B000000002"], "sources": ["search", "page"],
                             "roles": ["Checks soil", ""], "title": "A", "confirmed_at": "2026-12-08T03:45:00Z"}}
    picker = types.SimpleNamespace(client=api, blocked=set(), known={URL}, image_state=lambda url: True)
    ran, slept = [], []
    monkeypatch.setattr(cli, "_picker", lambda cfg, need_client=True: picker)
    monkeypatch.setattr(products, "load_registry", lambda *a: registry)
    monkeypatch.setattr(cli, "_record_creators", lambda *a: None)
    monkeypatch.setattr(cli, "_coordination", lambda cfg, sites=None: ({}, {}))  # the shared lease (2026-12-17)
    monkeypatch.setattr(cli.fixer, "run", lambda cfg, rows, *a, **k: ran.append(([r.page.url for r in rows], k["apply"])) or [])
    monkeypatch.setattr(cli.fixer, "summarize", lambda actions: "")
    monkeypatch.setattr(cli.ledger, "mark_checked", lambda *a, **k: pytest.fail("a dry run writes nothing"))
    import time
    monkeypatch.setattr(time, "sleep", slept.append)
    cfg = types.SimpleNamespace(site=lambda d: SITE, default_tag="papalex-20", marketplace="www.amazon.com")
    args = argparse.Namespace(apply=False, out=tmp_path, only_with_login=False, max_minutes=0, site=None)
    return cfg, args, picker, ran, slept


def test_an_unconfirmable_box_gets_the_fallback_after_one_retry(monkeypatch, tmp_path, capsys):
    cfg, args, picker, ran, slept = _refresh(monkeypatch, tmp_path, _Down())
    with pytest.raises(SystemExit, match="1 of 1 boxes could not be checked"):  # the run still shows as failed
        cli.cmd_refresh_boxes(cfg, args)
    assert slept == [products.FALLBACK_RETRY_WAIT]  # the grace period: one more try first
    assert ran == [([URL], False)]                  # dry run by default
    box = picker.fallback[URL]
    assert products.is_fallback(box) and "ex-20" in box and "Checks soil: see it on Amazon" in box
    assert "Featured in this guide" not in box      # not every product came from the page
    assert URL not in picker.known and "fallback box" in capsys.readouterr().out


def test_a_box_amazon_confirms_on_the_retry_keeps_its_content(monkeypatch, tmp_path):
    cfg, args, picker, ran, slept = _refresh(monkeypatch, tmp_path, _Down(recover_after=2))
    cli.cmd_refresh_boxes(cfg, args)
    assert slept == [products.FALLBACK_RETRY_WAIT] and ran == [] and not getattr(picker, "fallback", {})


def test_without_credentials_expired_boxes_still_get_the_fallback(monkeypatch, tmp_path):
    cfg, args, picker, ran, slept = _refresh(monkeypatch, tmp_path, None)
    cli.cmd_refresh_boxes(cfg, args)  # the workflow reports the missing secrets itself (skip=...)
    assert slept == [] and ran == [([URL], False)] and URL in picker.fallback


def test_the_daily_workflow_still_runs_the_refresh_without_secrets():
    from pathlib import Path
    import yaml
    wf = yaml.safe_load((Path(__file__).resolve().parents[1] / ".github" / "workflows" / "daily-boxes.yml").read_text())
    step = next(s for s in wf["jobs"]["refresh"]["steps"] if s.get("id") == "refresh")["run"]
    assert "skip=no Creators API secrets" in step and "exit 0" not in step
    assert step.rstrip().endswith('python -m ace refresh-boxes --apply --only-with-login --max-minutes 90 --out "$RUN_REPORT"')


def test_a_box_already_in_fallback_is_left_while_amazon_is_down(monkeypatch, tmp_path):
    rec = {"site": SITE.domain, "asins": ["B000000001"], "title": "A", "fallback": "refresh-2026-12-08", "checked": "2026-12-07"}
    cfg, args, picker, ran, slept = _refresh(monkeypatch, tmp_path, _Down(), rec)
    with pytest.raises(SystemExit):
        cli.cmd_refresh_boxes(cfg, args)
    assert ran == [] and slept == []


def test_a_fallback_box_is_restored_on_the_next_successful_check(monkeypatch, tmp_path):
    rec = {"site": SITE.domain, "asins": ["B000000001"], "title": "A", "fallback": "refresh-2026-12-08", "checked": "2026-12-07"}
    cfg, args, picker, ran, slept = _refresh(monkeypatch, tmp_path, _Down(recover_after=0), rec)
    cli.cmd_refresh_boxes(cfg, args)
    assert ran == [([URL], False)] and picker.fallback == {}  # rebuilt by the normal rules, not degraded


# ---------- the fixer's fallback edit, its ledger row and registry entry ----------

class _WP:
    def __init__(self, domain, ua):
        self.saved = {}

    def find(self, url, title=""):
        box = products.render(_products(), "monstera care", "Example")
        return {"kind": "posts", "id": 7, "link": url, "modified": "", "raw": "<p>" + "w " * 40 + "</p>" + box + "<h2>x</h2>"}

    def save(self, kind, post_id, content):
        self.saved[post_id] = content
        return content


class _NoAmazon:
    def __getattr__(self, name):
        raise AssertionError("the fallback edit never asks Amazon")


def test_the_fixer_swaps_in_the_fallback_and_records_it(tmp_path):
    cfg = Config(account_tag_prefix="ex", marketplace="www.amazon.com", sites=[SITE], auto_fix=["box"], default_tag="papalex-20")
    pk = products.Picker(_NoAmazon(), {}, auto_plan={}, image_check=lambda u: True, log=lambda *a: None)
    pk.fallback = {URL: products.render_fallback(["B014MJ8J2U"], "ex-20", "Example")}
    pk.registered = {URL}
    reg = tmp_path / "boxes.json"
    reg.write_text(json.dumps({URL: {"site": SITE.domain, "asins": ["B014MJ8J2U"], "placed": "2026-12-01", "checked": "2026-12-07"}}))
    edits = tmp_path / "edits.csv"
    wp = {}
    row = Row(site=SITE, page=Page(url=URL, status=200, has_box=True, h1="A"), gsc=None)
    acts = fixer.run(cfg, [row], tmp_path / "refresh-2026-12-09", apply=True, picker=pk, registry=reg, backups=tmp_path / "bk",
                     wp_factory=lambda d, ua: wp.setdefault(d, _WP(d, ua)), verify=lambda u, s: Page(url=u, status=200),
                     log=lambda *a: None, edits=edits, only=fixer.BOX_FIXES, pause=0)
    saved = wp[SITE.domain].saved[7]
    assert "box_fallback=1" in acts[0].detail and "B014MJ8J2U (fallback)" in acts[0].detail
    assert "<img" not in saved and "XLUX" not in saved and "As an Amazon Associate" in saved  # disclosure intact
    entry = json.loads(reg.read_text())[URL]
    assert entry["fallback"] == "refresh-2026-12-09" and entry["placed"] == "2026-12-01" and entry["asins"] == ["B014MJ8J2U"]
    rows = ledger.load(edits)
    assert [(r["change"], r["asins"]) for r in rows] == [("box_fallback", "B014MJ8J2U")]


def test_a_restored_box_drops_the_fallback_flag_and_records_when_its_content_was_fetched(tmp_path):
    reg = tmp_path / "boxes.json"
    reg.write_text(json.dumps({URL: {"site": SITE.domain, "asins": ["B014MJ8J2U"], "fallback": "refresh-2026-12-08", "placed": "2026-12-01"}}))
    p = _products()
    p[0].item.fetched_at = 1_800_000_000.0
    act = fixer.Action(row=Row(site=SITE, page=Page(url=URL, status=200, h1="A"), gsc=None), fixes=["box"], products=p, post_id=7)
    fixer.record_box(reg, act, "refresh-2026-12-09")
    entry = json.loads(reg.read_text())[URL]
    assert "fallback" not in entry and entry["confirmed_at"] == ledger.stamp(1_800_000_000.0) and entry["roles"] == ["Checks soil moisture"]
    assert entry["placed"] == "2026-12-01"


def test_confirmation_times_merge_and_never_go_back(tmp_path):
    base = {URL: {"asins": ["A"], "checked": "2026-12-07", "confirmed_at": "2026-12-07T03:45:00Z"}}
    ours = {URL: {**base[URL], "checked": "2026-12-08", "confirmed_at": "2026-12-08T03:45:00Z"}}
    theirs = {URL: {**base[URL], "fallback": "refresh-2026-12-09", "checked": "2026-12-07"}}
    merged = registry_merge.merge(base, ours, theirs)[URL]
    assert merged["fallback"] and merged["confirmed_at"] == "2026-12-08T03:45:00Z" and merged["checked"] == "2026-12-08"
    reg = tmp_path / "boxes.json"
    reg.write_text(json.dumps(ours))
    ledger.mark_checked(reg, [], confirmed={URL: "2026-12-01T00:00:00Z"})
    assert json.loads(reg.read_text())[URL]["confirmed_at"] == "2026-12-08T03:45:00Z"
    ledger.mark_checked(reg, [URL], day="2026-12-09", confirmed={URL: "2026-12-09T03:50:00Z"})
    assert json.loads(reg.read_text())[URL]["confirmed_at"] == "2026-12-09T03:50:00Z"


def test_the_purge_check_expects_the_fallback_box():
    assert purgequeue.expect_for("box_fallback=1 | B014MJ8J2U (fallback)") == 'data-ace-fallback="1"'
    assert purgequeue.FALLBACK_MARKER == products.FALLBACK_MARK


def test_an_outage_degrades_every_due_box_soonest_deadline_first_and_says_so(monkeypatch, tmp_path, capsys):
    """P0-B3 (Dec 11): the old rule held every fallback when more than FALLBACK_MAX_PER_RUN were due, so an
    outage left product content live past Amazon's 24-hour limit. Now every due box is degraded, oldest
    confirmation first, ahead of ordinary rebuilds, and the run prints a FALLBACK BULK error."""
    n = products.FALLBACK_MAX_PER_RUN + 5
    registry = {f"https://example.com/p{i}/": {"site": SITE.domain, "asins": ["B000000001"], "title": "A",
                                                "confirmed_at": f"2026-12-08T{10 - i % 10:02d}:{i:02d}:00Z"} for i in range(n)}
    cfg, args, picker, ran, slept = _refresh(monkeypatch, tmp_path, None)
    monkeypatch.setattr(products, "load_registry", lambda *a: registry)
    picker.known = set(registry)
    cli.cmd_refresh_boxes(cfg, args)
    out = capsys.readouterr().out
    assert "FALLBACK BULK" in out and "FALLBACK HELD" not in out
    assert len(picker.fallback) == n and len(ran) == 1
    order = ran[0][0]
    assert sorted(order) == sorted(registry)
    times = [products.confirmed_at(registry[u]) for u in order]
    assert times == sorted(times)        # the soonest (oldest) deadline is written first


def test_fallback_goes_ahead_of_ordinary_rebuilds(monkeypatch, tmp_path):
    stale_url = "https://example.com/stale/"
    registry = {URL: {"site": SITE.domain, "asins": ["B000000001"], "title": "A", "confirmed_at": "2026-12-08T03:45:00Z"},
                stale_url: {"site": SITE.domain, "asins": ["B000000002"], "title": "B", "confirmed_at": "2026-12-08T03:45:00Z"}}
    cfg, args, picker, ran, slept = _refresh(monkeypatch, tmp_path, None)
    monkeypatch.setattr(products, "load_registry", lambda *a: registry)
    picker.known = set(registry)
    monkeypatch.setattr(cli, "_check_box", lambda p, rec, tag: ("stale", ["name changed"], 0.0) if rec["title"] == "B"
                        else ("unconfirmed", ["no answer"], 0.0))
    cli.cmd_refresh_boxes(cfg, args)
    assert ran[0][0] == [URL, stale_url]


def test_a_site_fix_cap_never_holds_a_fallback(tmp_path):
    """sites.yaml max_fixes_per_run spreads edits on a fragile server; a box at its 24-hour limit is not one of them."""
    from tests.test_write_safety_dec11 import RevWP
    capped = dataclasses.replace(SITE, max_fixes_per_run=1)
    urls = [f"https://{SITE.domain}/p{i}/" for i in range(3)]
    rows = [Row(site=capped, page=Page(url=u, status=200, h1="T"), gsc=None, issues=["missing_rel_sponsored"]) for u in urls + urls[:1]]
    cfg = Config("papalex", "www.amazon.com", [capped], auto_fix=["rel"])

    def run(fallback):
        picker = types.SimpleNamespace(fallback=fallback, known=set(), withdrawn=lambda u: False, wants_box=lambda u, t: False)
        acts = fixer.run(cfg, rows[:3], tmp_path / "r", apply=False, programs=[], wp_factory=lambda d, ua: RevWP(),
                         leases={}, picker=picker, verify=lambda u, s: Page(url=u, status=200), log=lambda *a: None,
                         backups=tmp_path / "bk")
        return {a.row.page.url: a.status for a in acts}
    assert list(run({}).values()) == ["would_change"] + ["left_for_next_run_site_limit"] * 2   # the cap, as before
    st = run({u: "<div></div>" for u in urls[1:]})
    assert [st[u] for u in urls] == ["would_change"] * 3                                        # deadline work passes it


def test_bulk_fallback_raises_a_critical_alert(tmp_path):
    from ace import alerts
    reg = {f"https://example.com/p{i}/": {"asins": ["A"], "fallback": "refresh-2026-12-11"} for i in range(products.FALLBACK_MAX_PER_RUN + 1)}
    reg["https://example.com/ok/"] = {"asins": ["A"]}
    (tmp_path / "products").mkdir()
    (tmp_path / "products" / "boxes.json").write_text(json.dumps(reg))
    found, read = alerts.fallback_alerts(tmp_path)
    assert read and [a.key for a in found] == ["fallback:bulk"] and found[0].severity == "critical"
    reg = {u: r for u, r in list(reg.items())[:3]}
    (tmp_path / "products" / "boxes.json").write_text(json.dumps(reg))
    assert alerts.fallback_alerts(tmp_path) == ([], True)
    assert alerts.fallback_alerts(tmp_path / "none") == ([], False)


def test_ambiguous_availability_is_not_featured():
    from ace import amazon
    def item(listings):
        return amazon.parse_item({"asin": "B0TEST0001", "offersV2": {"listings": listings}})
    assert item([{"availability": {"type": "IN_STOCK"}}]).available
    assert not item([{"availability": {"type": "UNKNOWN"}}]).available       # Amazon cannot say: not shown
    assert not item([{"availability": {"type": "OUT_OF_STOCK"}}]).available
    assert not item([]).available                                           # no offer at all
    # A listed offer with no availability type is not proof a reader can buy it (P0-B1, Dec 11):
    # it was counted as buyable before; it is "unknown" now and not featured.
    assert not item([{"isBuyBoxWinner": True}]).available
