"""Sibling coordination (ace/coord.py): the AEO engine's newer inspections replace a second call,
its recent saves lease the post to it, and an unreadable file is "no claims". Offline."""
import csv
import json
from datetime import date
from pathlib import Path

from ace import coord, gsc
from ace.config import Site, norm_url as N

TODAY = date(2026, 12, 9)
HEAD = "url,inspected,verdict,coverage,indexing_state,robots_txt,page_fetch,google_canonical,user_canonical,last_crawl,crawled_as\n"


def _fetch(files):
    def fetch(url):
        for path, body in files.items():
            if url.endswith(path):
                return 200, body
        return 404, "Not Found"
    return fetch


def test_newer_sibling_inspections_replace_ours_older_ones_do_not():
    known = {N("https://a.com/x/"): {"url": "https://a.com/x/", "inspected": "2026-12-01", "verdict": "PASS"},
             N("https://a.com/y/"): {"url": "https://a.com/y/", "inspected": "2026-12-08", "verdict": "PASS"}}
    rows = [{"url": "https://a.com/x/", "inspected": "2026-12-07", "verdict": "NEUTRAL", "coverage": "Crawled - currently not indexed"},
            {"url": "https://a.com/y/", "inspected": "2026-12-02", "verdict": "NEUTRAL"},
            {"url": "https://a.com/z/", "inspected": "2026-12-06", "verdict": "PASS"}]
    assert coord.merge_index(known, rows, gsc.INDEX_FIELDS) == 2
    assert known[N("https://a.com/x/")]["verdict"] == "NEUTRAL" and known[N("https://a.com/y/")]["verdict"] == "PASS"
    assert set(known[N("https://a.com/z/")]) == set(gsc.INDEX_FIELDS)


def test_sibling_index_skips_errors_and_unreadable_files():
    body = HEAD + "https://a.com/x/,2026-12-07,ERROR,,,,,,,,\nhttps://a.com/y/,2026-12-07,PASS,Submitted and indexed,,,,,,,\n"
    rows = coord.sibling_index("a.com", _fetch({"data/search/a.com/gsc_index.csv": body}))
    assert [r["url"] for r in rows] == ["https://a.com/y/"]
    assert coord.sibling_index("a.com", lambda u: (0, "timeout")) == []


def test_recent_sibling_saves_become_content_leases():
    doc = {"claims": [{"kind": "edit", "url": "https://a.com/x/", "day": "2026-12-08", "detail": "faq_schema"},
                      {"kind": "edit", "url": "https://a.com/old/", "day": "2026-12-01"},
                      {"kind": "inspect", "url": "https://a.com/y/", "day": "2026-12-09"}]}
    leases = coord.sibling_leases("a.com", _fetch({"data/coord/a.com.json": json.dumps(doc)}), today=TODAY)
    assert list(leases) == [N("https://a.com/x/")]
    assert leases[N("https://a.com/x/")]["until"] == "2026-12-11" and leases[N("https://a.com/x/")]["scope"] == ["content", "links"]
    assert coord.sibling_leases("a.com", _fetch({"data/coord/a.com.json": "not json"}), today=TODAY) == {}


def test_inspection_skips_urls_the_sibling_inspected_this_week(tmp_path, monkeypatch):
    site = Site(domain="a.com", name="a", gsc_property="sc-domain:a.com")
    (tmp_path / "a.com").mkdir()
    with (tmp_path / "a.com" / "index.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, gsc.INDEX_FIELDS)
        w.writeheader()
        for u in ("x", "y"):
            w.writerow({"url": f"https://a.com/{u}/", "inspected": "2026-11-27", "verdict": "PASS"})
    sibling = [{"url": "https://a.com/x/", "inspected": "2026-12-07", "verdict": "PASS", "coverage": "Submitted and indexed"}]
    asked = []

    class Session:
        def post(self, url, json=None, timeout=None):
            asked.append(json["inspectionUrl"])
            return type("R", (), {"status_code": 200, "ok": True, "json": lambda self: {"inspectionResult": {"indexStatusResult": {"verdict": "PASS"}}}, "text": ""})()

    class Pool:
        def get(self):
            return Session()
    gsc._inspect_site(site, ["https://a.com/x/", "https://a.com/y/"], ["sc-domain:a.com"], tmp_path, Pool(), TODAY, 7, 100, 1,
                      lambda m: None, sibling_rows=lambda d: sibling)
    assert asked == ["https://a.com/y/"]   # x was inspected by the sibling on 12-07: no second call
    assert gsc.load_index("a.com", tmp_path)[N("https://a.com/x/")]["inspected"] == "2026-12-07"
