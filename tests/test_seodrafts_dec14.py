"""ace seo-drafts: briefs from the crawl's low-CTR findings with real queries; never reopens a decided page."""
import csv

from ace import seodrafts

COLS = ["site", "url", "status", "issues", "gsc_impressions", "gsc_clicks", "gsc_position", "bing_impressions", "bing_clicks", "bing_position"]


def _report(tmp_path, rows):
    rep = tmp_path / "reports" / "2026-12-14"
    rep.mkdir(parents=True)
    with (rep / "pages.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, COLS)
        w.writeheader()
        for r in rows:
            w.writerow({"site": "s.com", "status": "200", **r})
    return rep


def test_briefs_come_from_low_ctr_findings_with_each_engines_queries(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rep = _report(tmp_path, [
        {"url": "https://s.com/a/", "issues": "low_serp_ctr", "gsc_impressions": "481", "gsc_clicks": "0", "gsc_position": "10.3"},
        {"url": "https://s.com/b/", "issues": "low_bing_ctr", "bing_impressions": "900", "bing_clicks": "3", "bing_position": "5"},
        {"url": "https://s.com/c/", "issues": "low_serp_ctr noindex", "gsc_impressions": "999"},
        {"url": "https://s.com/d/", "issues": "low_serp_ctr", "gsc_impressions": "2000"},       # already in copy.csv
        {"url": "https://s.com/e/", "issues": "thin_content", "gsc_impressions": "5000"}])
    (tmp_path / "data" / "gsc" / "s.com").mkdir(parents=True)
    (tmp_path / "data" / "gsc" / "s.com" / "queries.csv").write_text(
        "page,query,clicks,impressions,position\nhttps://s.com/a/,fish tank vs houseplant,0,89,7.7\n"
        "https://s.com/a/,difference between fish tank and houseplant,0,155,7.9\nhttps://s.com/b/,google only,0,4,9\n")
    (tmp_path / "data" / "seo").mkdir(parents=True)
    (tmp_path / "data" / "seo" / "copy.csv").write_text("url,new_title,new_meta_description,reviewed_by\nhttps://s.com/d/,T,D,r\n")
    pages = {"https://s.com/a/": "<title>House Plants in Fish Tanks</title><meta name='description' content='Roots only.'>",
             "https://s.com/b/": None}
    rows = seodrafts.build(rep, pages.get, log=lambda *_: None)
    assert [r["url"] for r in rows] == ["https://s.com/b/", "https://s.com/a/"]
    b, a = rows
    assert a["current_title"] == "House Plants in Fish Tanks" and a["current_meta"] == "Roots only."
    assert a["top_queries"].startswith("difference between fish tank and houseplant (Google 155 impr, pos 7.9)")
    assert a["title_covers_top_query"] == "no" and a["new_title"] == "" and a["reviewed_by"] == ""
    assert b["source"] == "bing" and "(Google 4 impr" in b["top_queries"] and b["current_title"] == ""


def test_a_reviewers_columns_survive_the_refresh(tmp_path):
    path = tmp_path / "drafts.csv"
    seodrafts.write([{"url": "https://s.com/a/", "impressions": 1, "new_title": "Mine", "reviewed_by": "owner"}], path)
    merged = seodrafts.merge([{"url": "https://s.com/a/", "impressions": 9, "new_title": ""}], path)
    assert merged == [{"url": "https://s.com/a/", "impressions": 9, "new_title": "Mine", "reviewed_by": "owner"}]


def test_covers_folds_plurals_and_ignores_stop_words():
    assert seodrafts.covers("Spider Plant vs Dracaena: Differences", "spider plants vs dracaena")
    assert not seodrafts.covers("House Plants in Fish Tanks", "difference between fish tank and houseplant")
