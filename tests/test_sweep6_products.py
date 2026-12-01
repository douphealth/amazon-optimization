"""Regression tests for sweep 6 product-path fixes: short-link cache on errors, brand flags in
programs.yaml, plan-new without --site, and the shipped-items column of Associates exports."""
import json

import pytest
import requests

from ace import affiliates, associates, planner, shortlinks
from ace.config import Config, Site
from ace.page import Page

TODAY = "2026-12-30"


# ---------------------------------------------------------------- shortlinks.refresh keeps a good entry on an error

class _Session:
    def __init__(self, answer):
        self.answer = answer

    def _go(self, *a, **kw):
        if isinstance(self.answer, Exception):
            raise self.answer
        status, location = self.answer
        return type("R", (), {"status_code": status, "headers": {"Location": location} if location else {}, "close": lambda s: None})()

    head = get = _go


@pytest.mark.parametrize("answer", [requests.exceptions.Timeout("slow"), requests.exceptions.ConnectionError("reset"), (502, "")])
def test_refresh_error_keeps_the_last_resolved_entry(tmp_path, answer):
    path = tmp_path / "shortlinks.json"
    good = {"status": "resolved", "asin": "B000000001", "tag": "x-20", "final_host": "www.amazon.com", "checked": "2026-11-30"}
    shortlinks.save({"https://amzn.to/abc": good}, path)
    counts = shortlinks.refresh(["https://amzn.to/abc"], path, session=_Session(answer), today=TODAY,
                                log=lambda *a: None, sleep=lambda s: None)
    assert counts == {"error": 1}
    assert json.loads(path.read_text())["https://amzn.to/abc"] == good


@pytest.mark.parametrize("answer", [(404, ""), (410, "")])
def test_refresh_a_deleted_short_link_replaces_the_resolved_entry(tmp_path, answer):
    path = tmp_path / "shortlinks.json"
    good = {"status": "resolved", "asin": "B000000001", "tag": "x-20", "final_host": "www.amazon.com", "checked": "2026-11-30"}
    shortlinks.save({"https://amzn.to/abc": good}, path)
    shortlinks.refresh(["https://amzn.to/abc"], path, session=_Session(answer), today=TODAY,
                       log=lambda *a: None, sleep=lambda s: None)
    assert json.loads(path.read_text())["https://amzn.to/abc"]["status"] == "error"  # a 4xx is an answer, not a hiccup


def test_refresh_a_redirect_loop_replaces_the_resolved_entry(tmp_path):
    path = tmp_path / "shortlinks.json"
    good = {"status": "resolved", "asin": "B000000001", "tag": "x-20", "final_host": "www.amazon.com", "checked": "2026-11-30"}
    shortlinks.save({"https://amzn.to/abc": good}, path)
    shortlinks.refresh(["https://amzn.to/abc"], path, session=_Session((301, "https://amzn.to/abc")), today=TODAY,
                       log=lambda *a: None, sleep=lambda s: None)
    entry = json.loads(path.read_text())["https://amzn.to/abc"]
    assert entry["status"] == "error" and "loop" in entry["detail"]


def test_refresh_error_is_still_recorded_for_a_new_link(tmp_path):
    path = tmp_path / "shortlinks.json"
    shortlinks.refresh(["https://amzn.to/new"], path, session=_Session(requests.exceptions.Timeout("slow")), today=TODAY,
                       log=lambda *a: None, sleep=lambda s: None)
    assert json.loads(path.read_text())["https://amzn.to/new"]["status"] == "error"


# ---------------------------------------------------------------- affiliates: a global inline flag in brand

ENTRY = {"name": "Writesonic", "domain": "writesonic.com", "id_param": "via", "link": "https://writesonic.com/?via=me",
         "brand": "(?i)writesonic", "sites": ["example.com"]}


def test_check_entry_rejects_a_brand_that_only_fails_inside_the_wrapper():
    problems = affiliates.check_entry(ENTRY)
    assert problems and "brand is not a valid regex" in problems[0]
    with pytest.raises(affiliates.ProgramError):
        affiliates.parse_programs({"programs": [ENTRY]})
    assert affiliates.check_entry({**ENTRY, "brand": "(?i:writesonic)"}) == []  # a scoped flag works


def test_program_raises_program_error_not_re_error(tmp_path):
    with pytest.raises(affiliates.ProgramError):
        affiliates.Program(name="W", domain="writesonic.com", id_param="via", link="https://writesonic.com/?via=me",
                           brand="(?i)writesonic")
    path = tmp_path / "programs.yaml"
    path.write_text("programs:\n  - name: Writesonic\n    domain: writesonic.com\n    id_param: via\n"
                    "    link: https://writesonic.com/?via=me\n    brand: '(?i)writesonic'\n    sites: [example.com]\n")
    assert "brand is not a valid regex" in affiliates.load_problem(path)
    assert affiliates.usable_programs(path) == []


# ---------------------------------------------------------------- planner.plan_new without --site

def test_plan_new_without_site_keeps_entries_of_unread_pages_and_uncrawled_sites(tmp_path):
    cfg = Config(account_tag_prefix="ex", marketplace="www.amazon.com",
                 sites=[Site(domain="gearuptofit.com", name="G"), Site(domain="plantastichaven.com", name="P")])
    lex = tmp_path / "lexicon.yaml"
    lex.write_text("")
    x = {"url": "https://gearuptofit.com/x/", "box": True, "picks": [{"keywords": "a"}], "critic": {"passed": True}}
    y = {"url": "https://plantastichaven.com/y/", "box": True, "picks": [{"keywords": "b"}], "critic": {"passed": True}}
    gone = {"url": "https://gearuptofit.com/gone/", "box": True, "picks": []}
    moved = {"url": "https://gearuptofit.com/moved/", "box": True, "picks": []}
    previous = {"gearuptofit.com/x": x, "plantastichaven.com/y": y, "gearuptofit.com/gone": gone, "gearuptofit.com/moved": moved}
    pages = {"gearuptofit.com": [Page(url="https://gearuptofit.com/x/", status=503),
                                 Page(url="https://gearuptofit.com/gone/", status=404),
                                 Page(url="https://gearuptofit.com/moved/", status=200, final_url="https://gearuptofit.com/new/"),
                                 Page(url="https://gearuptofit.com/live/", status=200, title="Live page")]}
    out = planner.plan_new(cfg, pages, {}, previous, lexicon_path=lex, query_roots=())
    assert out["gearuptofit.com/x"] is x  # a 5xx this week keeps the entry and its verify verdict
    assert out["plantastichaven.com/y"] is y  # a site the audit did not reach keeps its entries
    assert "gearuptofit.com/gone" not in out and "gearuptofit.com/moved" not in out
    assert "gearuptofit.com/live" in out
    # Only unreadable pages and no live one: nothing is dropped.
    out = planner.plan_new(cfg, {"gearuptofit.com": [Page(url="https://gearuptofit.com/x/", status=503)]}, {}, previous,
                           lexicon_path=lex, query_roots=())
    assert set(out) == set(previous)


# ---------------------------------------------------------------- associates: total shipped items win

def test_items_shipped_prefers_the_total_column():
    text = ("Tracking ID,Clicks,Items Ordered (Amazon),Items Ordered (3rd Party),Total Items Ordered,"
            "Items Shipped (Amazon),Items Shipped (3rd Party),Total Items Shipped,Total Revenue($),Total Earnings($)\n"
            "ex-20,40,4,1,5,3,1,4,120.00,6.00\n")
    parsed = associates.parse_text(text, "tracking-2026-11-01-2026-11-30.csv")
    assert parsed.rows, parsed.note
    row = parsed.rows[0]
    assert row["items_ordered"] == 5.0
    assert row["items_shipped"] == 4.0
