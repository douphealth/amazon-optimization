"""Regression tests for the fifth sweep's product-picker fixes: an image check that could not get an
answer is an outage (the box is left as it is), not a broken image; real Amazon titles with a
registered mark or accented letters still match a named model; and a review of a bare brand
("INK Review", "Canva Review") plans no box. Offline."""
import pytest
import requests

from ace import fixer, planner, products
from ace.config import Config, Site
from ace.page import Page
from ace.score import Row
from tests.test_products import PLAN, FakeAPI, chosen_products, item


# ---------- an image check without an answer is an outage, not a broken image ----------

class Resp:
    def __init__(self, status, ctype="image/jpeg"):
        self.status_code, self.headers = status, {"Content-Type": ctype}

    def close(self):
        pass


@pytest.mark.parametrize("answer,want", [
    (Resp(200), True), (Resp(404), False), (Resp(410), False), (Resp(200, "text/html"), False),
    (Resp(429), None), (Resp(503), None), (Resp(500), None), (Resp(403), None),
    (requests.Timeout("slow"), None), (requests.ConnectionError("blip"), None),
])
def test_image_loads_tells_a_definite_answer_from_no_answer(monkeypatch, answer, want):
    def answer_with(url, **kw):
        if isinstance(answer, Exception):
            raise answer
        return answer
    class Session:
        head = get = staticmethod(answer_with)
    monkeypatch.setattr(products, "_IMAGE_SESSION", Session())
    assert products.image_loads("https://m.media-amazon.com/x.jpg") is want


def test_image_check_asks_for_the_image_when_head_is_refused(monkeypatch):
    asked = []

    class Session:
        def head(self, url, **kw):
            asked.append("HEAD"); return Resp(405, "text/html")

        def get(self, url, **kw):
            asked.append("GET"); return Resp(200)
    monkeypatch.setattr(products, "_IMAGE_SESSION", Session())
    assert products.image_loads("https://m.media-amazon.com/x.jpg") is True and asked == ["HEAD", "GET"]


def _picker(api, check):
    return products.Picker(api, PLAN, image_check=check, log=lambda *a: None)


def test_an_image_outage_marks_the_choice_failed_instead_of_dropping_every_product():
    api = FakeAPI(items={"B0OWN00001": item("B0OWN00001", "Brand Soil Moisture Meter 3-in-1")},
                  searches={("soil moisture meter", "GardenAndOutdoor"): [item("B0GOOD0001", "Soil Moisture Meter")]})
    pk = _picker(api, lambda url: None)
    assert pk.choose("https://example.com/monstera-yellow-leaves/", ["B0OWN00001"], "t") == []
    assert pk.failed and not pk.image_ok("https://m.media-amazon.com/B0OWN00001.jpg")


def test_a_definitely_broken_image_is_still_skipped_without_an_outage():
    api = FakeAPI(searches={("soil moisture meter", "GardenAndOutdoor"): [item("B0BAD00001", "Moisture Meter"),
                                                                          item("B0GOOD0001", "Moisture Meter 2")]})
    pk = _picker(api, lambda url: "B0BAD" not in url)
    assert pk.choose("https://example.com/monstera-yellow-leaves/", [], "t")[0].item.asin == "B0GOOD0001"
    assert not pk.failed


def test_an_image_outage_leaves_a_live_box_in_place():
    site = Site(domain="example.com", name="Example", tags=["ex-20"])
    cfg = Config(account_tag_prefix="ex", marketplace="www.amazon.com", sites=[site], auto_fix=["box"], default_tag="papalex-20")
    row = Row(site=site, page=Page(url="https://example.com/monstera-yellow-leaves/", status=200, has_box=True), gsc=None)
    good = products.render(chosen_products(), "monstera care", "Example")
    post = "<p>" + "w " * 40 + "</p>" + good + "<h2>x</h2>"
    api = FakeAPI(items={"B0AAAA0001": item("B0AAAA0001", "Soil Moisture Meter")},
                  searches={("soil moisture meter", "GardenAndOutdoor"): [item("B0GOOD0001", "Soil Moisture Meter")]})
    action = fixer.Action(row=row, fixes=["box"])
    new, counts = fixer.transform_post(cfg, action, post, _picker(api, lambda url: None))
    assert new == post and counts.get("amazon_unavailable_left_as_is") == 1
    assert "box_removed_no_product" not in counts and not action.products


def test_image_state_reports_could_not_check_separately():
    calls = []
    pk = _picker(FakeAPI(), lambda url: calls.append(url) or None)
    assert pk.image_state("https://m.media-amazon.com/a.jpg") is None
    assert pk.image_state("https://m.media-amazon.com/a.jpg") is None and len(calls) == 1  # one check per run
    assert _picker(FakeAPI(), lambda url: False).image_state("https://m.media-amazon.com/a.jpg") is False
    assert _picker(FakeAPI(), lambda url: True).image_state("") is False


# ---------- registered marks and accented letters ----------

@pytest.mark.parametrize("title,term", [
    ("Garmin Forerunner® 165, Running Smartwatch", "forerunner 165"),
    ("Garmin Venu® Sq 2 GPS Smartwatch", "venu sq 2"),
    ("Garmin vívoactive® 5, Health and Fitness GPS Smartwatch", "vivoactive 5"),
    ("Garmin vívoactive® 5", "vívoactive 5"),
    ("Garmin fēnix® 8 – 47 mm, AMOLED", "fenix 8"),
    ("Garmin Instinct™ 3 AMOLED", "instinct 3"),
])
def test_has_term_ignores_marks_and_accents(title, term):
    assert products.has_term(title, term)


def test_folding_keeps_numbers_whole():
    assert not products.has_term("Garmin Forerunner® 1650", "forerunner 165")
    assert not products.has_term("Garmin fēnix® 8.5", "fenix 8")
    # canonical folding only: "10½" stays "10" and "½", it does not become "101/2"
    assert products.has_term("Trail Shoe Size 10½", "size 10")
    assert not products.has_term("Trail Shoe Size 10½", "size 101")


@pytest.mark.parametrize("name,must", [
    ("Garmin fēnix 8", ("garmin", "fenix 8")),
    ("Garmin vívoactive 6", ("garmin", "vivoactive 6")),
    ("Garmin Forerunner® 165", ("garmin", "forerunner 165")),
])
def test_model_pick_keeps_accented_names_whole(name, must):
    assert products.model_pick(name).must == must


def test_a_named_pick_matches_the_real_amazon_title():
    pick = products.model_pick("Garmin Forerunner 165")
    assert products.matches(item("B0FR165001", "Garmin Forerunner® 165, Running Smartwatch, Colorful AMOLED Display"), pick)
    assert products.fits("Garmin vívoactive® 6 Health and Fitness GPS Smartwatch", products.model_pick("Garmin Vivoactive 6"))


# ---------- a review of a bare brand plans no box ----------

@pytest.mark.parametrize("title", [
    "INK Review 2026: Is INK for All Still Worth It for SEO Writing?", "Canva Review", "Notion Review",
    "GetResponse Review", "Best Pet Insurance for French Bulldogs", "Best Surfer SEO Alternatives",
])
def test_brand_only_reviews_and_services_get_no_plan(title):
    e = products.auto_entry("https://example.com/x/", title)
    assert e is None or not planner.critique(e, title)["passed"]


def test_picker_puts_no_box_on_a_new_software_review():
    pk = products.Picker(FakeAPI(), {}, image_check=lambda u: True, log=lambda *a: None, auto_plan={})
    assert not pk.wants_box("https://example.com/ink-review/", "INK Review 2026: Is INK for All Still Worth It for SEO Writing?")


@pytest.mark.parametrize("title,must", [
    ("Theragun Prime Review", ("theragun", "prime")),       # a brand and a product line: every word, as before
    ("Garmin Fenix 8 Review", ("garmin", "fenix 8")),        # a named model
    ("Treadmill Review", ("treadmill",)),                    # a product noun from the lexicon
])
def test_reviews_that_name_a_product_still_get_a_plan(title, must):
    e = products.auto_entry("https://example.com/x/", title)
    assert e is not None and e.picks[0].must == must
