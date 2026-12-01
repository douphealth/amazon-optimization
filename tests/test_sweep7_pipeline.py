"""Regression tests for the seventh sweep of the data pipeline. Everything here is offline."""
import pytest

from ace import score
from ace.page import parse
from tests.test_engine import CFG


# ---------- Google blocks the crawler cannot see are not an out-of-date verdict ----------

def _rows(coverage):
    body = "<p>" + " ".join(["word"] * 400) + "</p>"
    page = parse("https://example.com/c/", f"<html><head><title>C</title></head><body>{body}</body></html>")
    page.status = 200
    return score.build_rows(CFG, {"example.com": [page]}, {}, {}, {},
                            index_by_site={"example.com": {"example.com/c": {"verdict": "NEUTRAL", "coverage": coverage}}})


@pytest.mark.parametrize("coverage", ["Blocked by robots.txt", "Blocked due to access forbidden (403)",
                                      "Blocked due to other 4xx issue", "Soft 404"])
def test_blocks_the_crawl_cannot_recheck_stay_not_in_google(coverage):
    issues = _rows(coverage)[0].issues
    assert "google_verdict_outdated" not in issues
    assert "not_in_google" in issues


@pytest.mark.parametrize("coverage", ["Excluded by ‘noindex’ tag", "Not found (404)",
                                      "Page with redirect", "Server error (5xx)"])
def test_states_the_crawl_rechecks_are_still_outdated(coverage):
    issues = _rows(coverage)[0].issues
    assert issues.count("google_verdict_outdated") == 1 and "not_in_google" not in issues
