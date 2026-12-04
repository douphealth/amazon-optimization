"""lost_index blames an edit only when Google crawled the page on or after the edit day (2026-12-04:
two regression alerts named pages whose last crawl predated the engine's edit)."""
from ace import gsc, lift

URL = "https://example.com/post/"
HISTORY = {"example.com/post": [{"date": "2026-11-27", "verdict": "PASS"},
                                        {"date": "2026-12-04", "verdict": "NEUTRAL"}]}


def rules(crawl):
    return lift.hard_rules(URL, "2026-11-28", [], HISTORY, last_crawl=crawl)


def test_drop_before_google_saw_the_edit_is_not_the_edits_fault():
    assert "lost_index" not in rules({"example.com/post": "2026-11-08"})


def test_drop_after_google_crawled_the_edit_is_flagged():
    assert "lost_index" in rules({"example.com/post": "2026-11-30"})
    assert "lost_index" in rules({"example.com/post": "2026-11-28"})  # crawled on the edit day


def test_unknown_crawl_day_keeps_the_rule():
    assert "lost_index" in rules({})
    assert "lost_index" in rules(None)


def test_load_last_crawl_reads_index_csv(tmp_path):
    folder = tmp_path / "example.com"
    folder.mkdir()
    (folder / "index.csv").write_text(
        "url,inspected,verdict,coverage,last_crawl\n"
        "https://example.com/post/,2026-12-04,NEUTRAL,x,2026-11-08T10:00:00Z\n"
        "https://example.com/never/,2026-12-04,NEUTRAL,URL is unknown to Google,\n")
    got = gsc.load_last_crawl("example.com", tmp_path)
    assert got == {"example.com/post": "2026-11-08"}
    assert gsc.load_last_crawl("missing.com", tmp_path) == {}
