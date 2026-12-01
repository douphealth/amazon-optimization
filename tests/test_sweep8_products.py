"""Regression tests for the eighth sweep's product-picker fixes: one pick's avoid words do not drop
the page's own product of another pick, and a product a pick's avoid words rule out does not count
as that pick's type already in the box. Offline."""
from ace import products
from tests.test_products import FakeAPI, item

CHEW = "example.com/french-bulldog-chewing-solutions"
DENTAL = "example.com/french-bulldog-dental-care"
PLAN = {
    CHEW: products.PlanEntry(
        url=f"https://{CHEW}/", box=True, topic="chewing",
        picks=(products.Pick("puppy teething chew toys", "PetSupplies", ("chew",), ("cats", "spray"), "Teething toy"),
               products.Pick("bitter anti chew spray for dogs", "PetSupplies", ("chew", "spray"), (), "Bitter spray"))),
    DENTAL: products.PlanEntry(
        url=f"https://{DENTAL}/", box=True, topic="dental care",
        picks=(products.Pick("dog toothbrush toothpaste kit", "PetSupplies", ("dog", "toothbrush"), (), "Brushing kit"),
               products.Pick("dental chews for small dogs", "PetSupplies", ("dental",), ("toothbrush", "cats"), "Dental chew"))),
}


def _picker(api):
    return products.Picker(api, PLAN, image_check=lambda url: True, log=lambda *a: None)


def test_another_picks_avoid_word_does_not_drop_the_pages_own_product():
    own = item("B0OWNSPRY1", "Grannick's Bitter Apple Anti Chew Spray for Dogs")
    api = FakeAPI(items={own.asin: own},
                  searches={("puppy teething chew toys", "PetSupplies"): [item("B0CHEWTOY1", "Puppy Teething Chew Toy")],
                            ("bitter anti chew spray for dogs", "PetSupplies"): [item("B0SRCHSPRY", "Bitter Chew Spray")]})
    got = [(p.item.asin, p.source, p.role) for p in _picker(api).choose(f"https://{CHEW}/", [own.asin], "t")]
    assert got == [("B0CHEWTOY1", "search", "Teething toy"), ("B0OWNSPRY1", "page", "Bitter spray")]


def test_own_product_never_fills_a_type_whose_avoid_words_it_has():
    own = item("B0OWNSPRY1", "Grannick's Bitter Apple Anti Chew Spray for Dogs")
    api = FakeAPI(items={own.asin: own},
                  searches={("puppy teething chew toys", "PetSupplies"): [item("B0CHEWTOY1", "Puppy Teething Chew Toy")]})
    got = _picker(api).choose(f"https://{CHEW}/", [own.asin], "t")
    assert got[0].item.asin == "B0CHEWTOY1" and got[0].source == "search"


def test_a_product_an_avoid_word_rules_out_does_not_cover_that_type():
    kit = item("B0KIT00001", "Vetoquinol Enzadent Dog Dental Toothbrush and Toothpaste Kit")
    chew = item("B0CHEW0001", "Greenies Dental Chews for Small Dogs")
    api = FakeAPI(searches={("dog toothbrush toothpaste kit", "PetSupplies"): [kit],
                            ("dental chews for small dogs", "PetSupplies"): [chew]})
    got = [p.item.asin for p in _picker(api).choose(f"https://{DENTAL}/", [], "t")]
    assert got == ["B0KIT00001", "B0CHEW0001"]


def test_role_for_skips_a_pick_whose_avoid_words_rule_the_item_out():
    kit = item("B0KIT00001", "Dental Toothbrush Kit")
    picks = (products.Pick("dental chews", must=("dental",), avoid=("toothbrush",), role="Dental chew"),
             products.Pick("toothbrush", must=("toothbrush",), role="Brushing kit"))
    assert products.role_for(kit, picks) == "Brushing kit"


def test_a_product_every_pick_avoids_still_stays_out():
    med = item("B0MED00001", "Medicated Puppy Teething Gel")
    picks = (products.Pick("chew toys", must=("chew",), avoid=("medicated",), role="x"),)
    plan = {CHEW: products.PlanEntry(url=f"https://{CHEW}/", box=True, picks=picks)}
    api = FakeAPI(items={med.asin: med})
    pk = products.Picker(api, plan, image_check=lambda url: True, log=lambda *a: None)
    assert pk.choose(f"https://{CHEW}/", [med.asin], "t") == []
