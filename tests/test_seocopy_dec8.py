"""ace seo-copy: reviewed titles/descriptions go live on Yoast sites with a backup, a ledger row,
a purge entry and a rollback; bad copy and non-Yoast sites are never saved (2026-12-08)."""
import csv
import json
from pathlib import Path

from ace import seocopy
from ace.config import Config, Site

URL = "https://example.com/post/"


class FakeWP:
    def __init__(self, meta, stored=None, found=True, yoast_title=None):
        self.meta, self.stored, self.found, self.saved, self.yoast_title = dict(meta), stored, found, [], yoast_title
        self.base, self.session = "https://example.com/wp-json/wp/v2", self

    def find(self, url, title=""):
        return {"kind": "posts", "id": 7, "link": URL, "modified": "", "raw": ""} if self.found else None

    def find_by_id(self, post_id, url):
        return {"kind": "posts", "id": post_id, "link": URL, "modified": "", "raw": ""}

    def _check(self, resp):
        return resp

    def get(self, url, params=None, timeout=None):
        return self

    def save_meta(self, kind, post_id, values):
        return self.post(f"{self.base}/{kind}/{post_id}", json={"meta": values}).json()["meta"]

    def post(self, url, params=None, json=None, timeout=None):
        self.saved.append(json["meta"])
        if self.stored is None:
            self.meta.update(json["meta"])
        return self

    def json(self):
        out = {"id": 7, "meta": self.stored if self.stored is not None and self.saved else self.meta}
        if self.yoast_title is not None:
            out["yoast_head_json"] = {"title": self.yoast_title}
        return out


def cfg():
    return Config(account_tag_prefix="x", marketplace="www.amazon.com", sites=[Site(domain="example.com", name="Ex")])


ROW = {"url": URL, "new_title": "A Clear New Title That Matches The Query", "new_meta_description":
       "A clear description of what this page answers, written from the real search queries, long enough to pass.",
       "reviewed_by": "tester"}


def rows(path):
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def go(tmp_path, wp, row=ROW, apply=True, live=None, yoast=True):
    head = live if live is not None else f"<title>{row['new_title']}</title><meta name=\"description\" content=\"{row['new_meta_description']}\">"
    return seocopy.run(cfg(), [row], "2026-12-08", apply=apply, fetch=lambda u: head, wp_factory=lambda d: wp,
                       yoast=lambda d: yoast, backups=tmp_path / "b", ledger_path=tmp_path / "edits.csv",
                       queue_path=tmp_path / "q.json", log=lambda *a: None)


def test_applies_with_backup_ledger_and_queue(tmp_path):
    wp = FakeWP({seocopy.TITLE_KEY: "Old", seocopy.DESC_KEY: "Old desc"})
    [r] = go(tmp_path, wp)
    assert r.status == "live" and wp.meta[seocopy.TITLE_KEY] == ROW["new_title"]
    backup = json.loads((tmp_path / "b/example.com/7-seo-2026-12-08.json").read_text())
    assert backup["meta"] == {seocopy.TITLE_KEY: "Old", seocopy.DESC_KEY: "Old desc"}
    [row] = rows(tmp_path / "edits.csv")
    assert row["change"] == "seo_copy" and "'Old' -> " in row["detail"]
    q = json.loads((tmp_path / "q.json").read_text())["entries"]
    assert q[0]["url"] == URL and q[0]["expect"] in ROW["new_title"]


def test_dry_run_and_already_save_nothing(tmp_path):
    wp = FakeWP({seocopy.TITLE_KEY: "Old", seocopy.DESC_KEY: "Old desc"})
    assert go(tmp_path, wp, apply=False)[0].status == "dry_run" and not wp.saved
    wp = FakeWP({seocopy.TITLE_KEY: ROW["new_title"], seocopy.DESC_KEY: ROW["new_meta_description"]})
    assert go(tmp_path, wp)[0].status == "already" and not wp.saved
    assert not (tmp_path / "edits.csv").exists()


def test_bad_copy_and_non_yoast_are_never_saved(tmp_path):
    wp = FakeWP({seocopy.TITLE_KEY: "Old"})
    for bad in ({"new_title": "Short"}, {"new_title": "Cold limits near 55u201360u00b0F for philodendrons"},
                {"new_title": "%%title%% %%sep%% %%sitename%% and more words"}):
        assert go(tmp_path, wp, {**ROW, **bad})[0].status == "skipped"
    assert go(tmp_path, wp, yoast=False)[0].status == "manual"
    assert not wp.saved


def test_stored_differs_and_pending_cache(tmp_path):
    wp = FakeWP({seocopy.TITLE_KEY: "Old", seocopy.DESC_KEY: "Old desc"}, stored={seocopy.TITLE_KEY: "Mangled"})
    assert go(tmp_path, wp)[0].status == "stored_differs"
    wp = FakeWP({seocopy.TITLE_KEY: "Old", seocopy.DESC_KEY: "Old desc"})
    assert go(tmp_path, wp, live="<title>Old</title>")[0].status == "saved_live_pending"


def test_custom_permalink_found_by_page_id(tmp_path):
    wp = FakeWP({seocopy.TITLE_KEY: "Old", seocopy.DESC_KEY: "Old desc"}, found=False)
    head = f'<body class="post-template-default single postid-3390"><title>{ROW["new_title"]}</title>' \
           f'<meta name="description" content="{ROW["new_meta_description"]}">'
    [r] = go(tmp_path, wp, live=head)
    assert r.status == "live" and r.post_id == 3390


def test_rollback_preserves_a_human_change(tmp_path):
    wp = FakeWP({seocopy.TITLE_KEY: "Old", seocopy.DESC_KEY: "Old desc"})
    go(tmp_path, wp)
    wp.meta[seocopy.TITLE_KEY] = "Newer human edit"
    result = seocopy.rollback(cfg(), URL, apply=True, wp_factory=lambda d: wp, backups=tmp_path / "b",
                               ledger_path=tmp_path / "edits.csv", queue_path=tmp_path / "q.json")
    assert result.status == "held_changed"
    assert len(wp.saved) == 1 and wp.meta[seocopy.TITLE_KEY] == "Newer human edit"


def test_rollback_restores_the_backup(tmp_path):
    wp = FakeWP({seocopy.TITLE_KEY: "Old", seocopy.DESC_KEY: "Old desc"})
    go(tmp_path, wp)
    r = seocopy.rollback(cfg(), URL, apply=True, wp_factory=lambda d: wp, backups=tmp_path / "b",
                         ledger_path=tmp_path / "edits.csv", today="2026-12-09", queue_path=tmp_path / "q.json")
    assert r.status == "rolled_back" and wp.meta[seocopy.TITLE_KEY] == "Old"
    assert [x["change"] for x in rows(tmp_path / "edits.csv")] == ["seo_copy", "seo_copy_rolled_back"]
    from ace import purgequeue
    assert purgequeue.load(tmp_path / "q.json")[-1]["run"] == "seo-rollback-2026-12-09"   # the old title gets purged
    [again] = go(tmp_path, wp)                                    # the weekly run leaves it rolled back
    assert again.status == "skipped" and "rolled back on 2026-12-09" in again.detail and wp.meta[seocopy.TITLE_KEY] == "Old"
    [named] = seocopy.run(cfg(), [ROW], "2026-12-10", apply=True, fetch=lambda u: "", wp_factory=lambda d: wp,
                          yoast=lambda d: True, backups=tmp_path / "b", ledger_path=tmp_path / "edits.csv",
                          queue_path=tmp_path / "q.json", log=lambda *a: None, named=True)
    assert wp.meta[seocopy.TITLE_KEY] == ROW["new_title"]       # naming the URL applies it again


def test_load_keeps_reviewed_rows_only(tmp_path):
    p = tmp_path / "copy.csv"
    with p.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(ROW))
        w.writeheader(); w.writerow(ROW); w.writerow({**ROW, "url": "https://example.com/other/", "reviewed_by": ""})
    assert [r["url"] for r in seocopy.load(p)] == [URL]


def test_live_head_reads_escaped_head():
    assert seocopy.live_head('<title>A &amp; B</title>\n<meta name="description" content="x &#8211; y">') == ("A & B", "x – y")
    assert Path(seocopy.__file__).exists()


def test_title_set_by_another_layer_is_left_alone(tmp_path):
    wp = FakeWP({seocopy.TITLE_KEY: "Old", seocopy.DESC_KEY: "Old desc"}, yoast_title="Old &amp; Yoast")
    [r] = go(tmp_path, wp, live="<title>Snippet Title</title>")
    assert r.status == "overridden" and not wp.saved
    wp = FakeWP({seocopy.TITLE_KEY: "Old", seocopy.DESC_KEY: "Old desc"}, yoast_title="Old &amp; Yoast")
    assert go(tmp_path, wp, live="<title>Old &amp; Yoast</title>", apply=False)[0].status == "dry_run"
    # a layer that only trims the title or adds the brand is not an override
    assert go(tmp_path, wp, live="<title>Old &amp; Yoast | | Brand</title>", apply=False)[0].status == "dry_run"


def test_purge_queue_drops_saves_the_worker_would_skip(tmp_path, capsys):
    from datetime import datetime, timedelta, timezone
    from ace import purgequeue
    now = datetime.now(timezone.utc)
    old = {"url": "https://a.com/old/", "expect": "", "saved": (now - timedelta(days=4)).isoformat(), "run": "r1"}
    fresh = {"url": "https://a.com/new/", "expect": "", "saved": (now - timedelta(hours=1)).isoformat(), "run": "r2"}
    purgequeue.add([old, fresh], tmp_path / "q.json")
    assert [e["url"] for e in purgequeue.load(tmp_path / "q.json")] == ["https://a.com/new/"]
    assert "dropped" not in capsys.readouterr().err   # an expired save is not a capped one
    assert not purgequeue._expired({"saved": "not a date"})


def test_same_title_tells_a_trim_or_brand_from_a_rewrite():
    y = "10 Fitness Tracker Benefits: Activity, Sleep & Heart Rate"
    assert seocopy.same_title(y, y)
    assert seocopy.same_title(y + " | GearUpToFit", y)                       # brand appended
    assert seocopy.same_title("10 Fitness Tracker Benefits: Activity, Sleep | GearUpToFit", y)  # trimmed
    assert not seocopy.same_title("10 Fitness Tracker Benefits: Activity, Heart Rate, Sleep and Motivation | G", y)
    assert not seocopy.same_title("Fitness | GearUpToFit", y)               # too little left to judge
    assert seocopy.same_title("40-40-20 Diet: Macro Grams | GearUpToFit", "40-40-20 Diet: Macro Grams by Calories")


def test_low_ctr_ignores_a_one_week_impression_spike():
    from ace.data import GscRow
    from ace.score import spike_only
    spike = GscRow(2, 400, 6, ((0, 20, 6), (2, 30, 6), (0, 350, 6)))   # the shortfall is all in one week
    steady = GscRow(0, 400, 6, ((0, 100, 6), (0, 100, 6), (0, 200, 6)))  # low every week
    assert spike_only(spike) and not spike_only(steady)
    assert not spike_only(GscRow(0, 400, 6))                           # no weekly data: window verdict stands


def test_bing_rows_carry_their_window_weeks(tmp_path):
    from ace.data import load_bing
    d = tmp_path / "a.com"; d.mkdir()
    (d / "meta.json").write_text('{"start": "2026-11-06", "end": "2026-12-03"}')
    (d / "pages.csv").write_text("page,clicks,impressions,position\nhttps://a.com/x/,1,300,5\n")
    (d / "page_weekly.csv").write_text("page,week_start,clicks,impressions,position\n"
                                       "https://a.com/x/,2026-10-30,9,9,5\nhttps://a.com/x/,2026-11-06,1,100,5\n"
                                       "https://a.com/x/,2026-11-27,0,200,5\n")
    rows, _ = load_bing("a.com", tmp_path)
    assert rows["a.com/x"].weeks == ((1, 100, 5), (0, 200, 5))


def test_no_link_gap_depends_on_intent():
    from ace import page as pagemod, score
    from ace.config import Config, Site
    site = Site(domain="a.com", name="A")
    cfg = Config("papalex", "www.amazon.com", [site])
    body = '<html><head><title>{t}</title></head><body><div class="entry-content"><p>' + "word " * 400 + "</p></div></body></html>"
    gaps = {}
    for url, title in (("https://a.com/", "Home"), ("https://a.com/best-trimmers/", "Best Trimmers"),
                       ("https://a.com/how-to-prune/", "How to Prune")):
        page = pagemod.parse(url, body.format(t=title), [])
        page.status = 200
        gaps[url.split("/")[3] or "home"] = score.page_issues(page, site, cfg)[1]
    assert gaps == {"home": 0.0, "best-trimmers": score.GAP_NO_LINKS, "how-to-prune": score.GAP_LATE}


def test_fixer_spends_caps_on_compliance_then_value():
    from types import SimpleNamespace as NS
    from ace import fixer
    act = lambda fixes, score, visits: NS(fixes=fixes, row=NS(score=score, visits=visits))
    a, b, c, d = act(["box"], 0, 0), act(["box"], 9, 3), act(["rel"], 0, 0), act(["tags"], 0, 40)
    assert sorted([a, b, c, d], key=fixer.priority) == [c, b, d, a]


def test_a_real_run_without_the_login_skips_the_site(monkeypatch):
    from ace.config import Config, Site
    monkeypatch.setattr(seocopy, "auth_for", lambda d: None)
    cfg = Config("papalex", "www.amazon.com", [Site(domain="a.com", name="A", wordpress=True)])
    row = {"url": "https://a.com/x/", "new_title": "A Perfectly Fine Title For The Page", "new_meta_description": "", "reviewed_by": "t"}
    out = seocopy.run(cfg, [row], "r", fetch=lambda u: "", yoast=lambda d: True)
    assert [(r.status, r.detail) for r in out] == [("skipped", "no WP_AUTH for a.com")]
