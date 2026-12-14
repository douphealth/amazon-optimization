"""Site-level search health (ace/searchhealth.py). The shapes are the real ones measured on 2026-12-14:
plantastichaven fell from ~74 Google clicks a week to ~14 from the week of 2026-11-16 (position 12 -> 32),
inside the November 2026 core update (Nov 10-24); gearuptofit last had demand in April 2026;
affiliatemarketingforsuccess never had any."""
from datetime import date, timedelta

from ace import alerts, searchhealth as sh

NOV = {"name": "November 2026 core update", "start": "2026-11-10", "end": "2026-11-24"}


def _rows(weekly_clicks, weekly_impr, first="2026-08-31", pos=None):
    rows, d = [], date.fromisoformat(first)
    for i, (c, m) in enumerate(zip(weekly_clicks, weekly_impr)):
        for k in range(7):
            rows.append({"keys": [(d + timedelta(days=7 * i + k)).isoformat()], "clicks": c / 7, "impressions": m / 7,
                         "position": (pos[i] if pos else 10.0)})
    return rows


PLANT_CLICKS = [40, 47, 61, 66, 53, 79, 94, 89, 72, 74, 46, 14, 18, 9, 11]
PLANT_IMPR = [3591, 4557, 4330, 5532, 5066, 5687, 6904, 6642, 7631, 6190, 5605, 3645, 3697, 4885, 4499]
PLANT_POS = [17.4, 19.4, 15.9, 11.4, 11.3, 11.5, 10.6, 12.7, 10.2, 12.3, 15.7, 23.8, 32.0, 37.9, 33.4]


def test_plantastichaven_is_dropping_since_the_core_update():
    weeks = sh.weekly(_rows(PLANT_CLICKS, PLANT_IMPR, pos=PLANT_POS), last_day=date(2026, 12, 13))
    assert len(weeks) == 15 and weeks[-1].start == "2026-12-07"
    v = sh.verdict(weeks, [NOV])
    assert v["state"] == "dropping" and v["drop_week"] == "2026-11-16"
    assert v["coincides_with"] == ["November 2026 core update"]
    assert v["recent_position"] > v["baseline_position"] + 15


def test_an_incomplete_last_week_is_left_out():
    weeks = sh.weekly(_rows(PLANT_CLICKS, PLANT_IMPR), last_day=date(2026, 12, 12))
    assert weeks[-1].start == "2026-11-30"


def test_no_demand_sites_are_never_ranked_or_lost_earlier():
    never = sh.weekly(_rows([0, 1, 0] * 6, [30, 40, 20] * 6), last_day=date(2027, 1, 10))
    assert sh.verdict(never, [NOV])["state"] == "never_ranked"
    lost = sh.weekly(_rows([5] * 6 + [0] * 14, [1500] * 6 + [40] * 14), last_day=date(2027, 1, 20))
    v = sh.verdict(lost, [NOV])
    assert v["state"] == "lost_earlier" and v["last_week_with_demand"] == "2026-10-05" and v["drop_week"] == "2026-10-12"


def test_stable_and_too_short():
    weeks = sh.weekly(_rows([50] * 15, [5000] * 15), last_day=date(2026, 12, 13))
    assert sh.verdict(weeks, [NOV])["state"] == "stable"
    assert sh.verdict(weeks[:4], [NOV])["state"] == "unknown"


def test_robots():
    assert sh.robots_blocks_all("User-agent: *\nDisallow: /\n")
    assert sh.robots_blocks_all("User-agent: Googlebot\nDisallow: /\n\nUser-agent: *\nDisallow:\n")
    assert not sh.robots_blocks_all("User-agent: *\nDisallow: /wp-admin/\nSitemap: https://x/s.xml\n")
    assert not sh.robots_blocks_all("User-agent: GPTBot\nDisallow: /\n\nUser-agent: *\nAllow: /\n")


class _Resp:
    def __init__(self, status=200, body=None, text=""):
        self.status_code, self._body, self.text = status, body, text
        self.ok = status == 200

    def json(self):
        return self._body


class _Session:
    def __init__(self, maps):
        self.maps = maps

    def post(self, url, json=None, timeout=None):
        return _Resp(body={"inspectionResult": {"indexStatusResult": {"verdict": "PASS", "googleCanonical": "https://ex.com/",
                                                                      "userCanonical": "https://ex.com/"}}})

    def get(self, url, timeout=None):
        return _Resp(body={"sitemap": self.maps})


class _Http:
    pages = {"https://ex.com/robots.txt": "User-agent: *\nDisallow: /wp-admin/\n",
             "https://ex.com/sitemap_index.xml": "<sitemapindex><sitemap><loc>https://ex.com/a.xml</loc></sitemap></sitemapindex>",
             "https://ex.com/a.xml": "<urlset>" + "<url><loc>https://ex.com/p</loc></url>" * 100 + "</urlset>"}

    def get(self, url, headers=None, timeout=None):
        return _Resp(200, text=self.pages[url]) if url in self.pages else _Resp(404)


def test_technical_counts_web_urls_only_and_rules_out_what_it_can():
    maps = [{"path": "https://ex.com/sitemap_index.xml", "lastDownloaded": "2026-12-13T00:00:00Z", "errors": 0,
             "contents": [{"type": "web", "submitted": 100}, {"type": "image", "submitted": 300}]}]
    t = sh.technical(_Session(maps), _Http(), "https://ex.com/", "sc-domain:ex.com", "inspect")
    assert t["robots"] == "allows" and t["sitemaps"][0]["google_urls"] == 100 and t["sitemaps"][0]["live_urls"] == 100
    assert "sitemap_mismatch" not in t
    assert sh.ruled_out(t) == ["robots.txt does not block Google", "the home page is indexed and fetched successfully",
                               "Google keeps the site's own canonical for the home page", "no sitemap errors in Search Console"]
    maps[0]["contents"][0]["submitted"] = 900
    assert "900 URLs; the site serves 100" in sh.technical(_Session(maps), _Http(), "https://ex.com/", "p", "i")["sitemap_mismatch"]


def test_a_broken_updates_file_is_reported_not_read_as_no_updates(tmp_path):
    bad = tmp_path / "u.yaml"
    bad.write_text("updates:\n  - name: x\n    start: 2026-11-10\n    checked: a (b: c)\n")
    problems = []
    assert sh.load_updates(bad, problems) == [] and problems and "unreadable" in problems[0]
    ok = tmp_path / "ok.yaml"
    ok.write_text("updates:\n  - name: x\n    start: 2026-11-10\n    end: 2026-11-24\n  - name: y\n")
    problems = []
    assert len(sh.load_updates(ok, problems)) == 1 and "entry 2" in problems[0]
    assert len(sh.load_updates()) >= 7   # the committed file parses


def test_alerts():
    doc = {"sites": {"plantastichaven.com": {"state": "dropping", "baseline_clicks_per_week": 73.5, "recent_clicks_per_week": 13.7,
                                             "baseline_position": 11.8, "recent_position": 31.9, "drop_week": "2026-11-16",
                                             "coincides_with": ["November 2026 core update"], "ruled_out": ["robots.txt does not block Google"],
                                             "baseline_weeks": "a", "recent_weeks": "b"},
                     "gearuptofit.com": {"state": "lost_earlier", "last_week_with_demand": "2026-04-20",
                                         "recent_clicks_per_week": 0, "recent_impressions_per_week": 3},
                     "affiliatemarketingforsuccess.com": {"state": "never_ranked", "recent_clicks_per_week": 1, "recent_impressions_per_week": 6}}}
    found = {a.key: a for a in alerts.search_alerts(doc)}
    drop = found["search-drop:plantastichaven.com"]
    assert drop.severity == "critical" and "81%" in drop.title and "November 2026 core update" in drop.body
    assert "Coinciding is not proof of cause" in drop.body
    demand = found["search-demand"]
    assert "2 site(s)" in demand.title and "since 2026-04-20" in demand.body and "never had" in demand.body
    assert alerts.search_alerts(None) == []


def test_drops_in_the_same_week_on_several_sites_are_flagged():
    sites = {"a.com": {"drop_week": "2026-04-27"}, "b.com": {"drop_week": "2026-04-27"}, "c.com": {"drop_week": "2026-11-16"},
             "d.com": {"state": "never_ranked"}}
    assert sh.shared_drops(sites) == {"2026-04-27": ["a.com", "b.com"]}
    doc = {"sites": {"a.com": {"state": "lost_earlier", "drop_week": "2026-04-27", "recent_clicks_per_week": 0,
                               "recent_impressions_per_week": 1}}, "shared_drop_weeks": {"2026-04-27": ["a.com", "b.com"]}}
    [a] = alerts.search_alerts(doc)
    assert "same week, 2026-04-27 (a.com, b.com)" in a.body
