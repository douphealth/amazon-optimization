"""12-21: two gearuptofit.com articles merged into others (301) were read as edits that lost their Amazon
links, because the crawl counts the links of the page a redirect leads to. The guard opened and could
never close. A URL that redirects has no links to lose; every other hard rule holds as before."""
import csv
from datetime import date

import pytest

from ace import guard, lift
from ace.config import Config, Site

SITE = "example.com"
CFG = Config("papalex", "www.amazon.com", [Site(domain=SITE, name="Example")])
A, B = (f"https://{SITE}/{p}/" for p in ("a", "b"))
EDIT, TODAY = "2026-12-18", date(2026, 12, 21)


def crawl(tmp_path, when, links, issues="", words=900, urls=(A, B)):
    path = tmp_path / "reports" / when / "pages.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, ["site", "url", "status", "words", "issues", "amazon_links"])
        w.writeheader()
        w.writerows({"site": SITE, "url": u, "status": "200", "words": words, "issues": issues,
                     "amazon_links": links} for u in urls)


def rules(tmp_path):
    return lift.hard_rules(A, EDIT, lift.load_reports(tmp_path / "reports"), {}, change="box_updated")


def result(tmp_path, today=TODAY):
    """lift's own verdict on both pages, as `ace lift` hands it to the guard."""
    reports = lift.load_reports(tmp_path / "reports")
    edits = [{"site": SITE, "url": u, "date": EDIT, "change": "box_updated", "hard_rules": r,
              "status": "regression" if r else "pending"}
             for u in (A, B) for r in [lift.hard_rules(u, EDIT, reports, {})]]
    return {"generated": f"{today}T00:00:00Z", "edits": edits, "cohorts": []}


def opened(rule="amazon_links_gone", day="2026-12-21"):
    return {"sites": {SITE: {"state": "open", "since": day, "hard_incidents": [
        {"url": u, "rule": rule, "last_edit": EDIT, "first_seen": day} for u in (A, B)]}}}


def build(tmp_path, previous=None, today=TODAY):
    return guard.build(CFG, result(tmp_path, today), previous, today=today, data_root=tmp_path / "data")["sites"][SITE]


def test_a_merged_page_is_not_a_lost_link_and_opens_nothing(tmp_path):
    crawl(tmp_path, "2026-12-14", 4)
    crawl(tmp_path, "2026-12-21", 0, "canonical_elsewhere redirects no_amazon_links")
    assert rules(tmp_path) == []
    assert build(tmp_path)["state"] == "closed"


def test_a_page_that_lost_its_links_still_opens_the_guard(tmp_path):
    crawl(tmp_path, "2026-12-14", 4)
    crawl(tmp_path, "2026-12-21", 0, "canonical_elsewhere no_amazon_links")
    assert rules(tmp_path) == ["amazon_links_gone"]
    assert build(tmp_path)["state"] == "open"


def test_a_loss_seen_on_the_page_itself_is_not_hidden_by_a_later_redirect(tmp_path):
    crawl(tmp_path, "2026-12-14", 4)
    crawl(tmp_path, "2026-12-19", 0, "no_amazon_links")
    crawl(tmp_path, "2026-12-21", 7, "redirects")  # the target has links of its own
    assert rules(tmp_path) == ["amazon_links_gone"]
    assert len(build(tmp_path, opened(day="2026-12-19"))["hard_incidents"]) == 2


def test_the_links_of_a_redirect_target_are_not_the_baseline(tmp_path):
    crawl(tmp_path, "2026-12-14", 4, "redirects")
    crawl(tmp_path, "2026-12-21", 0, "no_amazon_links")  # the redirect was undone: the page never had links
    assert rules(tmp_path) == []


def test_incidents_already_open_on_redirected_pages_close(tmp_path):
    crawl(tmp_path, "2026-12-14", 4)
    crawl(tmp_path, "2026-12-21", 0, "redirects")
    site = build(tmp_path, opened())
    assert site["state"] == "closed" and site["hard_incidents"] == []


@pytest.mark.parametrize("rule", ["lost_index", "noindex"])
def test_a_redirect_settles_no_other_rule(tmp_path, rule):
    crawl(tmp_path, "2026-12-21", 0, "redirects")
    assert len(build(tmp_path, opened(rule))["hard_incidents"]) == 2


@pytest.mark.parametrize("when,today,words,issues", [
    ("2026-12-20", TODAY, 900, "redirects"),             # read before the incident opened
    ("2026-12-21", date(2027, 1, 15), 900, "redirects"),  # stale
    ("2026-12-21", TODAY, 0, "redirects"),               # a page that did not render
    ("2026-12-21", TODAY, 900, "no_amazon_links"),       # no redirect: same-day reads prove nothing
])
def test_weak_evidence_keeps_the_incident(tmp_path, when, today, words, issues):
    crawl(tmp_path, when, 0, issues, words=words)
    assert len(build(tmp_path, opened(), today)["hard_incidents"]) == 2
