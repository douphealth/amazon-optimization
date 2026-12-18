"""2026-12-17 audit: engine saves moved WordPress's modified date (58% of gearuptofit.com's posts in 30 days),
refreshed boxes in bulk, put query-led titles on YMYL pages and let compliance fixes past the shared lease.

1. keep_modified on every non-substantive save, deferred and reported where the AEO helper cannot keep it;
2. a per-site daily cap on box refresh saves, tightened during Google core/spam updates;
3. no query-led seo-copy title on YMYL or product pages, and a read-only audit of the existing ones;
4. the daily box refresh takes the shared lease; compliance fixes and Amazon deadlines do not. No network anywhere."""
import argparse
import csv
import json
import types
from collections import Counter
from datetime import date

import pytest

from ace import alerts, cli, fixer, quiet, seocopy
from ace.config import Config, Site
from ace.page import Page
from ace.score import Row
from ace.wp import KeepModifiedUnavailable, WordPress

DOMAIN = "example.com"
SITE = Site(domain=DOMAIN, name="Ex")
BODY = '<p>See <a href="https://www.amazon.com/dp/B0TEST0001?tag=papalex-20">this</a>.</p>' + "<p>" + "w " * 60 + "</p>"
STORED = "2026-01-02T03:04:05"


# ---------- 1. the WordPress client ----------

class _Resp:
    def __init__(self, status, data):
        self.status_code, self._data, self.url, self.headers = status, data, "https://example.com/x", {}

    def json(self):
        return self._data

    def raise_for_status(self):
        pass


class _Session:
    """requests.Session stand-in: the helper's ping and the REST save, recorded."""
    def __init__(self, ping):
        self.ping, self.gets, self.posts, self.headers = ping, [], [], {}

    def get(self, url, params=None, timeout=None):
        self.gets.append(url)
        return _Resp(*self.ping)

    def post(self, url, params=None, json=None, timeout=None):
        self.posts.append(json)
        return _Resp(200, {"id": 7, "content": {"raw": json["content"]}, "modified": STORED})


def test_save_sends_keep_modified_through_the_helper_and_reports_the_date():
    s = _Session((200, {"version": 4, "features": ["keep_modified", "seo_meta", "robots", "redirects"]}))
    wp = WordPress(DOMAIN, "ua", session=s)
    assert wp.save("posts", 7, "<p>x</p>", keep_modified=True) == "<p>x</p>"
    assert s.posts == [{"content": "<p>x</p>", "aeo_keep_modified": True}] and wp.last_modified == STORED
    assert s.gets == ["https://example.com/wp-json/aeo/v1/ping"]
    wp.save("posts", 7, "<p>y</p>", keep_modified=True)
    assert len(s.gets) == 1                                       # asked once per client
    wp.save("posts", 7, "<p>z</p>")
    assert s.posts[-1] == {"content": "<p>z</p>"}                 # a content change: no flag


@pytest.mark.parametrize("ping", [(404, {"code": "rest_no_route"}), (200, {"version": 4, "features": ["seo_meta"]}),
                                  (200, "not json"), (401, {})])
def test_without_the_helper_a_keep_modified_save_sends_nothing(ping):
    s = _Session(ping)
    wp = WordPress(DOMAIN, "ua", session=s)
    assert not wp.keeps_modified()
    with pytest.raises(KeepModifiedUnavailable):
        wp.save("posts", 7, "<p>x</p>", keep_modified=True)
    assert s.posts == []


# ---------- 1. the fixer ----------

class KMWP:
    """A site's WordPress: whether its helper keeps the modified date, and whether it really does."""
    def __init__(self, keeps=True, moves=False):
        self.keeps, self.moves, self.saved, self.flags, self.last_modified = keeps, moves, [], [], None

    def keeps_modified(self):
        return self.keeps

    def find(self, url, title=""):
        return {"kind": "posts", "id": len(url), "link": url, "modified": STORED, "raw": BODY}

    def save(self, kind, post_id, content, keep_modified=False):
        if keep_modified and not self.keeps:
            raise KeepModifiedUnavailable("no helper")
        self.saved.append(content)
        self.flags.append(keep_modified)
        self.last_modified = "2026-12-17T09:00:00" if self.moves or not keep_modified else STORED
        return content


def _row(path, issues=("missing_rel_sponsored",), has_box=False):
    return Row(site=SITE, page=Page(url=f"https://{DOMAIN}{path}", status=200, h1="T", has_box=has_box), gsc=None,
               issues=list(issues))


def _run(tmp_path, wp, rows, name="r", **kw):
    cfg = Config("papalex", "www.amazon.com", [SITE], auto_fix=kw.pop("auto_fix", ["rel"]), box_min_clicks=0)
    return fixer.run(cfg, rows, tmp_path / name, apply=True, programs=[], wp_factory=lambda d, ua: wp, leases={},
                     locker=None, verify=lambda u, s: Page(url=u, status=200), log=lambda *a: None,
                     backups=tmp_path / "bk", pause=0, **kw)


def _state(tmp_path, name="r"):
    return json.loads((tmp_path / name / quiet.STATE).read_text())["sites"][DOMAIN]


def test_every_fixer_save_keeps_the_modified_date(tmp_path):
    wp = KMWP()
    [a] = _run(tmp_path, wp, [_row("/rel/")])
    assert wp.flags == [True] and 'rel="sponsored' in wp.saved[0] and a.status != quiet.HELD_KEEP_MODIFIED
    assert _state(tmp_path) == {"state": "ok", "helper": True, "deferred": 0, "kept": 1, "moved": 0, "reason": ""}


def _refresh_only(monkeypatch):
    """A box refresh nothing forces: optional work, which waits for the helper."""
    monkeypatch.setattr(fixer, "transform_post",
                        lambda cfg, action, raw, picker=None, programs=None: (raw + "<p>box</p>", Counter(box_updated=1)))
    return dict(auto_fix=["box"], picker=_Picker())


def test_without_the_helper_the_save_waits_and_the_run_reports_it(tmp_path, monkeypatch):
    wp = KMWP(keeps=False)
    acts = _run(tmp_path, wp, [_row("/b1/", (), has_box=True), _row("/b2/", (), has_box=True)], **_refresh_only(monkeypatch))
    assert [a.status for a in acts] == [quiet.HELD_KEEP_MODIFIED] * 2 and wp.saved == []
    st = _state(tmp_path)
    assert st["state"] == "unavailable" and st["deferred"] == 2 and "keep_modified" in st["reason"]
    [alert] = alerts.keep_modified_alerts(tmp_path)[0]
    assert alert.key == f"keep-modified:{DOMAIN}" and "2 save(s) deferred" in alert.body


def test_a_date_that_moves_anyway_stops_the_sites_saves(tmp_path, monkeypatch):
    wp = KMWP(moves=True)
    acts = _run(tmp_path, wp, [_row("/b1/", (), has_box=True), _row("/b2/", (), has_box=True)], **_refresh_only(monkeypatch))
    assert len(wp.saved) == 1 and acts[1].status == quiet.HELD_KEEP_MODIFIED
    st = _state(tmp_path)
    assert st["state"] == "date_moved" and st["moved"] == 1 and st["deferred"] == 1 and STORED in st["reason"]


def test_the_fallback_box_is_amazons_deadline_and_goes_out_without_the_helper(tmp_path):
    from tests.test_amazon_ttl import SITE as TSITE, URL, _NoAmazon, _WP
    from ace import products

    class NoHelper(_WP):
        flags = []

        def keeps_modified(self):
            return False

        def save(self, kind, post_id, content, keep_modified=False):
            self.flags.append(keep_modified)
            return super().save(kind, post_id, content)
    cfg = Config(account_tag_prefix="ex", marketplace="www.amazon.com", sites=[TSITE], auto_fix=["box"], default_tag="papalex-20")
    pk = products.Picker(_NoAmazon(), {}, auto_plan={}, image_check=lambda u: True, log=lambda *a: None)
    pk.fallback = {URL: products.render_fallback(["B014MJ8J2U"], "ex-20", "Example")}
    pk.registered = {URL}
    wp = {}
    row = Row(site=TSITE, page=Page(url=URL, status=200, has_box=True, h1="A"), gsc=None)
    [a] = fixer.run(cfg, [row], tmp_path / "refresh", apply=True, picker=pk, backups=tmp_path / "bk",
                    wp_factory=lambda d, ua: wp.setdefault(d, NoHelper(d, ua)), verify=lambda u, s: Page(url=u, status=200),
                    log=lambda *a: None, only=fixer.BOX_FIXES, pause=0)
    assert "box_fallback=1" in a.detail and NoHelper.flags == [False]
    st = json.loads((tmp_path / "refresh" / quiet.STATE).read_text())["sites"][TSITE.domain]
    assert st["state"] == "unavailable" and st["moved"] == 1


def test_the_newest_run_decides_the_alert(tmp_path):
    for run, checked, state in (("a", "2026-12-16T03:00:00Z", "unavailable"), ("b", "2026-12-17T03:00:00Z", "ok")):
        (tmp_path / run).mkdir()
        (tmp_path / run / quiet.STATE).write_text(json.dumps({"run": run, "checked": checked, "sites": {
            DOMAIN: {"state": state, "deferred": 3, "kept": 0, "moved": 0, "reason": "r"}}}))
    found, read = alerts.keep_modified_alerts(tmp_path)
    assert read and found == []


# ---------- 2. the daily refresh cap and Google update holds ----------

def test_the_cap_is_a_share_of_the_sites_pages_and_counts_the_days_ledger(tmp_path):
    ledger = tmp_path / "edits.csv"
    with ledger.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "site", "url", "post_id", "change", "asins", "run", "detail"])
        w.writerow(["2026-12-17", DOMAIN, "https://example.com/a/", "1", "box_updated", "", "r", ""])
        w.writerow(["2026-12-17", DOMAIN, "https://example.com/a/", "1", "box_fallback", "", "r", ""])   # one page
        w.writerow(["2026-12-17", DOMAIN, "https://example.com/b/", "2", "rel_added", "", "r", ""])      # not a refresh
        w.writerow(["2026-12-16", DOMAIN, "https://example.com/c/", "3", "box_updated", "", "r", ""])    # another day
    urls = tmp_path / "urls.csv"
    urls.write_text("url,site\n" + "".join(f"https://example.com/p{i}/,{DOMAIN}\n" for i in range(538)))
    p = quiet.refresh_policy("2026-12-17", fetch=lambda u: (404, ""), ledger_path=ledger, urls=urls,
                             local=tmp_path / "none.yaml", log=lambda *a: None)
    assert p.used[DOMAIN] == 1 and p.cap(DOMAIN) == 26 and p.cap("unknown.com") == 1 and not p.hold
    held = quiet.RefreshPolicy("2026-12-17", {DOMAIN: 538}, Counter(), hold="core update")
    assert held.cap(DOMAIN) == 5


AEO_DOC = {"updates": [
    {"name": "December 2026 core update", "kind": "core", "state": "rolling_out", "start": "2026-12-16", "end": None},
    {"name": "January 2027 core update", "kind": "core", "state": "preannounced", "start": None, "end": None},
    {"name": "December 2026 spam update", "kind": "spam", "state": "complete", "start": "2026-12-08", "end": "2026-12-09"},
    {"name": "November 2026 core update", "kind": "core", "state": "complete", "start": "2026-11-10", "end": "2026-11-24"}]}


def test_update_holds_follow_the_aeo_engines_list_and_fall_back_to_aces_own(tmp_path):
    ups, note = quiet.load_updates(lambda u: (200, json.dumps(AEO_DOC)) if u.endswith(quiet.AEO_UPDATES) else (404, ""),
                                   local=tmp_path / "none.yaml")
    assert not note
    assert "December 2026 core update rolling out" in quiet.update_hold(date(2026, 12, 17), ups)
    assert "spam update" in quiet.update_hold(date(2026, 12, 15), ups)       # ended 12-09: held to 12-19
    assert quiet.update_hold(date(2026, 12, 5), ups) == ""                     # November ended 11-24: held to 12-04
    local = tmp_path / "updates.yaml"
    local.write_text("updates:\n  - name: December 2026 core update\n    start: 2026-12-16\n")
    ups, note = quiet.load_updates(lambda u: (0, "offline"), local=local)
    assert "unreadable" in note and quiet.update_hold(date(2026, 12, 20), ups)


class _Picker:
    known, registered, fallback = set(), set(), {}

    def __init__(self, deadline=()):
        self.deadline = set(deadline)

    def withdrawn(self, url):
        return False

    def wants_box(self, url, title):
        return True


def test_box_refreshes_stop_at_the_days_cap_unless_amazons_rule_forces_them(tmp_path, monkeypatch):
    monkeypatch.setattr(fixer, "transform_post",
                        lambda cfg, action, raw, picker=None, programs=None: (raw + "<p>box</p>", Counter(box_updated=1)))
    rows = [_row(f"/b{i}/", issues=(), has_box=True) for i in range(4)]
    policy = quiet.RefreshPolicy("2026-12-17", {DOMAIN: 40}, Counter())          # 5% of 40: 2 a day
    wp = KMWP()
    acts = _run(tmp_path, wp, rows, auto_fix=["box"], picker=_Picker(deadline={rows[3].page.url}), refresh=policy)
    status = {a.row.page.url.rsplit("/", 2)[-2]: a.status for a in acts}
    assert status["b2"] == quiet.HELD_REFRESH_CAP and "the cap is 2" in next(a.detail for a in acts if a.status == quiet.HELD_REFRESH_CAP)
    assert len(wp.saved) == 3 and status["b3"] != quiet.HELD_REFRESH_CAP      # forced: saved beyond the cap
    assert policy.used[DOMAIN] == 3
    policy = quiet.RefreshPolicy("2026-12-17", {DOMAIN: 40}, Counter({DOMAIN: 2}))   # earlier runs used the day
    wp = KMWP()
    acts = _run(tmp_path, wp, rows[:1], name="r2", auto_fix=["box"], picker=_Picker(), refresh=policy)
    assert acts[0].status == quiet.HELD_REFRESH_CAP and wp.saved == []


def test_a_restore_after_the_fallback_is_not_forced():
    assert not quiet.needs_refresh_now([quiet.RESTORE_REASON])
    assert quiet.needs_refresh_now(["B000000001 gone"]) and quiet.needs_refresh_now(["B000000001 changed"])


def test_the_daily_refresh_reads_the_lease_and_marks_forced_rebuilds(monkeypatch, tmp_path):
    gone, back = "https://example.com/gone/", "https://example.com/back/"
    registry = {gone: {"site": DOMAIN, "asins": ["B000000001"], "title": "G"},
                back: {"site": DOMAIN, "asins": ["B000000002"], "title": "R", "fallback": "refresh-2026-12-16"}}
    picker = types.SimpleNamespace(client=types.SimpleNamespace(get_items=lambda *a, **k: {}, calls=0),
                                   blocked=set(), known=set(registry), image_state=lambda u: True)
    seen = {}
    from ace import products
    monkeypatch.setattr(cli, "_picker", lambda cfg, need_client=True: picker)
    monkeypatch.setattr(products, "load_registry", lambda *a: registry)
    monkeypatch.setattr(cli, "_record_creators", lambda *a: None)
    monkeypatch.setattr(cli, "_check_box", lambda p, rec, tag: ("stale", ["B000000001 gone"] if rec["title"] == "G"
                                                               else [quiet.RESTORE_REASON], 0.0))
    monkeypatch.setattr(cli, "_coordination", lambda cfg, sites=None: ({"example.com/gone": {"engine": "aeo"}}, {"x.com": "stale"}))
    monkeypatch.setattr(quiet, "refresh_policy", lambda *a, **k: "POLICY")
    monkeypatch.setattr(cli.fixer, "run", lambda cfg, rows, *a, **k: seen.update(k) or [])
    monkeypatch.setattr(cli.fixer, "summarize", lambda actions: "")
    cfg = types.SimpleNamespace(site=lambda d: SITE, default_tag="papalex-20", marketplace="www.amazon.com")
    cli.cmd_refresh_boxes(cfg, argparse.Namespace(apply=False, out=tmp_path, only_with_login=False, max_minutes=0, site=None))
    assert picker.deadline == {gone} and seen["refresh"] == "POLICY"
    assert seen["leases"] == {"example.com/gone": {"engine": "aeo"}} and seen["coordination"] == {"x.com": "stale"}


def test_the_weekly_fix_caps_refreshes_and_a_named_page_does_not(monkeypatch, tmp_path):
    from ace import guard
    seen = []
    monkeypatch.setattr(cli, "_picker", lambda *a, **k: None)
    monkeypatch.setattr(cli, "_scored", lambda *a, **k: [])
    monkeypatch.setattr(cli, "_rows_for_urls", lambda *a, **k: [])
    monkeypatch.setattr(cli, "_single_urls", lambda cfg, urls: list(urls or []))
    monkeypatch.setattr(cli, "_fail_single", lambda *a, **k: None)
    monkeypatch.setattr(cli, "_coordination", lambda cfg, sites=None: ({}, {}))
    monkeypatch.setattr(guard, "load", lambda *a, **k: {"sites": {}})
    monkeypatch.setattr(quiet, "refresh_policy", lambda *a, **k: "POLICY")
    monkeypatch.setattr(fixer, "run", lambda *a, **k: seen.append(k.get("refresh")) or [])
    base = dict(apply=False, site=None, limit=None, only_with_login=False, max_minutes=None, pause=0.5, out=tmp_path,
                rebuild_boxes=False)
    cfg = Config("p", "www.amazon.com", [SITE])
    cli.cmd_fix(cfg, argparse.Namespace(url=None, **base))
    cli.cmd_fix(cfg, argparse.Namespace(url=["https://example.com/x/"], **base))
    assert seen == ["POLICY", None]


# ---------- 3. no query-led titles on YMYL or product pages ----------

def test_the_title_guard_follows_the_aeo_engines_ymyl_and_product_rule():
    assert "YMYL" in seocopy.title_guard("https://gearuptofit.com/weight-loss/how-to-lose-weight-in-2-weeks/", "x")
    assert "YMYL" in seocopy.title_guard("https://a.com/p/", "10 Health Benefits of a Fitness Tracker")
    assert "product" in seocopy.title_guard("https://a.com/review/best-running-shoes/", "")
    assert seocopy.title_guard("https://plantastichaven.com/how-to-start-a-philodendron/", "How to Grow Philodendron") == ""


class MetaWP(seocopy.WordPress):
    """Yoast fields over REST, recording what was sent; `keeps`: the helper's keep_modified."""
    def __init__(self, meta, keeps=None):
        self.meta, self.bodies, self.keeps = dict(meta), [], keeps
        self.base, self.session = "https://example.com/wp-json/wp/v2", self

    def __getattribute__(self, name):
        if name == "keeps_modified" and object.__getattribute__(self, "keeps") is None:
            raise AttributeError(name)
        return object.__getattribute__(self, name)

    def keeps_modified(self):
        return self.keeps

    def find(self, url, title=""):
        return {"kind": "posts", "id": 7, "link": url, "modified": STORED, "raw": ""}

    def _check(self, resp):
        return resp

    def get(self, url, params=None, timeout=None):
        return self

    def post(self, url, params=None, json=None, timeout=None):
        self.bodies.append(json)
        self.meta.update(json["meta"])
        return self

    def json(self):
        return {"id": 7, "meta": self.meta}


def _seo(tmp_path, row, wp, apply=True):
    cfg = Config(account_tag_prefix="x", marketplace="www.amazon.com", sites=[SITE])
    head = f"<title>{row.get('new_title') or 'Old'}</title><meta name=\"description\" content=\"{row.get('new_meta_description', '')}\">"
    return seocopy.run(cfg, [row], "2026-12-17", apply=apply, fetch=lambda u: head, wp_factory=lambda d: wp,
                       yoast=lambda d: True, backups=tmp_path / "b", ledger_path=tmp_path / "edits.csv",
                       queue_path=tmp_path / "q.json", log=lambda *a: None, leases={}, coordination={})


DESC = "A realistic two-week result is two to four pounds of fat loss, from a moderate deficit and steady training."


def test_a_ymyl_page_keeps_its_title_and_gets_only_the_description(tmp_path):
    url = f"https://{DOMAIN}/weight-loss/how-to-lose-weight-in-2-weeks/"
    wp = MetaWP({seocopy.TITLE_KEY: "Old", seocopy.DESC_KEY: "Old desc"}, keeps=True)
    row = {"url": url, "new_title": "How to Lose Weight in 2 Weeks: A Safe 14-Day Plan", "new_meta_description": DESC,
           "reviewed_by": "t"}
    [r] = _seo(tmp_path, row, wp)
    assert wp.bodies == [{"meta": {seocopy.DESC_KEY: DESC}, "aeo_keep_modified": True}]
    assert wp.meta[seocopy.TITLE_KEY] == "Old" and "title left as it is: a YMYL page" in r.detail
    wp = MetaWP({seocopy.TITLE_KEY: "Old"}, keeps=True)
    [r] = _seo(tmp_path / "t", {**row, "new_meta_description": ""}, wp)
    assert r.status == "skipped" and "YMYL" in r.detail and wp.bodies == []


def test_the_current_title_can_make_a_page_ymyl(tmp_path):
    wp = MetaWP({seocopy.TITLE_KEY: "Crash Diets Explained", seocopy.DESC_KEY: "d"}, keeps=True)
    row = {"url": f"https://{DOMAIN}/plan/", "new_title": "A Fourteen Day Plan That Works For You", "new_meta_description": "",
           "reviewed_by": "t"}
    [r] = _seo(tmp_path, row, wp)
    assert r.status == "skipped" and "'diets'" in r.detail and wp.bodies == []


def test_seo_copy_waits_where_the_helper_cannot_keep_the_date(tmp_path):
    row = {"url": f"https://{DOMAIN}/philodendron/", "new_title": "How to Grow Philodendron: A Beginner Guide",
           "new_meta_description": "", "reviewed_by": "t"}
    wp = MetaWP({seocopy.TITLE_KEY: "Old"}, keeps=False)
    [r] = _seo(tmp_path, row, wp)
    assert r.status == seocopy.HELD_KEEP_MODIFIED and wp.bodies == []
    wp = MetaWP({seocopy.TITLE_KEY: "Old"}, keeps=True)
    [r] = _seo(tmp_path / "k", row, wp)
    assert wp.bodies[0]["aeo_keep_modified"] is True and r.status == "live"


def test_the_title_audit_lists_the_engines_rewrites_and_where_they_stand(tmp_path):
    ledger = tmp_path / "edits.csv"
    with ledger.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["date", "site", "url", "post_id", "change", "asins", "run", "detail"])
        w.writerow(["2026-12-08", "gearuptofit.com", "https://gearuptofit.com/weight-loss/how-to-lose-weight-in-2-weeks/", "51435",
                    "seo_copy", "", "2026-12-08", "saved_live_pending; title: 'Prevent Crash Diets' -> 'How to Lose Weight in 2 Weeks: "
                    "A Safe 14-Day Plan | GearUpToFit'; description: 'a' -> 'b'; reviewed by claude"])
        w.writerow(["2026-12-08", "mysticaldigits.com", "https://mysticaldigits.com/seven/", "251", "seo_copy", "", "2026-12-08",
                    "saved_live_pending; title: \"Number 7's Meaning\" -> 'Number 7 Meaning: Is 7 a Lucky Number?'; reviewed by claude"])
        w.writerow(["2026-12-08", "mysticaldigits.com", "https://mysticaldigits.com/seven/", "251", "seo_copy_rolled_back", "",
                    "seo-rollback-2026-12-08", "restored values from run 2026-12-08"])
        w.writerow(["2026-12-09", "a.com", "https://a.com/d/", "3", "seo_copy", "", "r", "live; description: 'a' -> 'b'"])
    rows = seocopy.title_audit(ledger)
    assert [r["url"].split("/")[2] for r in rows] == ["gearuptofit.com", "mysticaldigits.com"]   # description-only row left out
    assert rows[0]["new_title"].startswith("How to Lose Weight") and "YMYL" in rows[0]["guard"]
    assert rows[0]["now"].startswith("newest engine title") and rows[1]["now"] == "rolled back on 2026-12-08"
    assert rows[1]["old_title"] == "Number 7's Meaning"
    path = seocopy.write_title_audit(rows, tmp_path / "audit.csv")
    assert path.read_text(encoding="utf-8").startswith(",".join(seocopy.AUDIT_FIELDS))


# ---------- 4. the daily box refresh waits for the shared lease; deadline work does not ----------

def test_a_box_refresh_waits_for_the_lease_and_the_fallback_box_does_not():
    cfg = Config("papalex", "www.amazon.com", [SITE], auto_fix=["rel", "disclosure", "box"], box_min_clicks=0)
    leased, fallback = _row("/leased/", (), has_box=True), _row("/fb/", (), has_box=True)
    lease = {"engine": "aeo", "until": "2026-12-19", "scope": ["content", "links"], "reason": "aeo saved it on 2026-12-16"}
    pk = _Picker()
    pk.fallback = {fallback.page.url: "<div>fallback</div>"}
    acts = {a.row.page.url.rsplit("/", 2)[-2]: a for a in fixer.plan(
        cfg, [leased, fallback], picker=pk, programs=[], no_product={},
        leases={f"{DOMAIN}/leased": lease, f"{DOMAIN}/fb": lease})}
    assert acts["leased"].fixes == [] and acts["leased"].status == fixer.HELD_LEASED
    assert "box:" + fixer.HELD_LEASED in acts["leased"].held and "aeo until 2026-12-19" in acts["leased"].detail
    assert acts["fb"].fixes == ["box"]                                       # Amazon's 24-hour limit


def test_undoing_the_engines_own_recent_fallback_skips_the_cap_but_counts(tmp_path, monkeypatch):
    from datetime import date
    rec = {"fallback": "control-2026-12-17-50168925032"}
    assert quiet.undoes_recent_fallback(rec, [quiet.RESTORE_REASON], date(2026, 12, 18))
    assert not quiet.undoes_recent_fallback(rec, [quiet.RESTORE_REASON], date(2026, 12, 30))       # too old: capped
    assert not quiet.undoes_recent_fallback(rec, [quiet.RESTORE_REASON, "B1 changed"], date(2026, 12, 18))
    assert not quiet.undoes_recent_fallback({}, [quiet.RESTORE_REASON], date(2026, 12, 18))
    monkeypatch.setattr(fixer, "transform_post",
                        lambda cfg, action, raw, picker=None, programs=None: (raw + "<p>box</p>", Counter(box_updated=1)))
    rows = [_row(f"/u{i}/", issues=(), has_box=True) for i in range(4)]
    policy = quiet.RefreshPolicy("2026-12-18", {DOMAIN: 40}, Counter({DOMAIN: 2}))   # the day's cap is used up
    picker = _Picker()
    picker.undo = {r.page.url for r in rows[:3]}
    wp = KMWP()
    acts = _run(tmp_path, wp, rows, auto_fix=["box"], picker=picker, refresh=policy)
    status = {a.row.page.url.rsplit("/", 2)[-2]: a.status for a in acts}
    assert len(wp.saved) == 3 and status["u3"] == quiet.HELD_REFRESH_CAP
    assert policy.used[DOMAIN] == 5
