"""Regression tests for the planner/products review findings: offline, no Amazon calls."""
import json
from pathlib import Path

import pytest

from ace import planner, products

ROOT = Path(__file__).resolve().parent.parent


# ---------- has_term: short words match whole, longer stems still run on ----------

@pytest.mark.parametrize("title,term", [
    ("Mattress Topper", "mat"), ("Bedside lamp", "bed"), ("Fanny Pack for Running", "fan"),
    ("Pendulum Wall Clock", "pen"), ("Trapeze bar", "trap"), ("Gateway Arch Poster", "gate"),
    ("Toyota keychain", "toy"), ("Thick Yoga Mattress", "yoga mat"), ("Apple Watch Series 10", "apple watch se"),
    ("Running Shoelaces", "running shoe"), ("HOKA Skyward Xtra", "skyward x"),
])
def test_short_term_does_not_match_a_longer_word(title, term):
    assert not products.has_term(title, term)


@pytest.mark.parametrize("title,term", [
    ("Yoga Mats Extra Thick", "mat"), ("Yoga Mat", "yoga mat"), ("Dog Beds Large", "bed"), ("Misting Fans", "fan"),
    ("Gel Pens Set", "pen"), ("Pen-Set", "pen"), ("Mouse Traps", "trap"), ("Index Card Boxes", "box"),
    ("Dog Gate", "gate"), ("Kid's Watch", "kid"), ("Running Shoes", "running shoe"), ("Apple Watch SE", "apple watch se"),
    # Longer stems still run on, as the reviewed plan expects.
    ("Numerology Book", "numerolog"), ("Moisturizer", "moistur"), ("Supplements", "suppl"), ("Compression Boots", "boot"),
])
def test_short_term_matches_itself_and_its_plural(title, term):
    assert products.has_term(title, term)


def _plan_must_terms():
    plan = json.loads((ROOT / "data/products/plan.json").read_text())
    return sorted({m.lower() for e in plan.values() for p in e.get("picks") or [] for m in p.get("must") or []})


def test_every_reviewed_must_term_still_matches_its_own_word():
    terms = _plan_must_terms()
    assert terms
    broken = [t for t in terms if not (products.has_term(t + "s", t) and products.has_term(t + " ", t)
                                       and products.has_term(t, t))]
    assert broken == []


def test_reviewed_stems_that_ran_on_are_now_words_that_match_real_titles():
    """Short stems the reviewed data used as prefixes ("prun" for "Pruning", "row" for "Rowing") would
    stop matching once short terms must be whole words, so the data names the word itself."""
    terms = set(_plan_must_terms())
    assert not terms & {"bibl", "prun", "writ", "edit", "row", "flax", "vitamin d"}
    for title, term in [("Pruning Shears", "pruning"), ("Rowing Machine Seat Cushion", "rowing"),
                        ("Organic Ground Flaxseed", "flaxseed"), ("Vitamin D3 5000 IU", "vitamin d3"),
                        ("Self-Editing for Fiction Writers", "editing"), ("Biblical Numerology", "biblic"),
                        ("Carbohydrate Drink Mix", "carbohydrate"), ("Creative Writing Guide", "writing")]:
        assert products.has_term(title, term)
        assert term in terms
    lexicon = (ROOT / "data/products/lexicon.yaml").read_text()
    assert "must: prun}" not in lexicon and "must: mist}" not in lexicon


# ---------- informational listicles are not product pages ----------

LISTICLES = [
    "Top 10 Mistakes Beginners Make With Dumbbells", "Top Reasons to Buy a Treadmill", "Best Uses for Resistance Bands",
    "Top 5 Benefits of Rowing Machines", "Top 7 Facts About Kettlebells", "Top Benefits of Stationary Recumbent Bikes for Gyms",
    "Top 10 Kettlebell Mistakes to Avoid", "Best Myths About Protein Powder", "Top 20 Questions About Treadmills",
    "Top 12 Things to Pack for a Marathon", "Best Lessons From Running Shoes", "Top Rules of Gym Etiquette",
    "Top 5 Habits of Healthy Runners", "Best Examples of Home Gyms",
]


@pytest.mark.parametrize("title", LISTICLES)
def test_auto_entry_rejects_informational_listicles(title):
    assert products.auto_entry("https://example.com/fitness/x/", title) is None


@pytest.mark.parametrize("keywords,must", [
    ("Mistakes Beginners Make With Dumbbells", ("make",)), ("Reasons", ("reason",)), ("Uses for Resistance Bands", ("use",)),
    ("Benefits of Stationary Recumbent Bikes for Gyms", ("bike",)), ("Facts About Kettlebells", ("kettlebell",)),
    ("Kettlebell Mistakes", ("mistake",)),
])
def test_critic_flags_informational_keywords(keywords, must):
    e = {"url": "https://example.com/fitness/x/", "box": True, "topic": keywords.lower(),
         "picks": [{"keywords": keywords, "index": "All", "must": list(must), "avoid": []}]}
    r = planner.critique(e)
    assert not r["passed"] and any("informational" in why for why in r["reasons"])


@pytest.mark.parametrize("title", ["Best Compression Boots of 2026", "Top 10 Running Shoes for Flat Feet",
                                   "Best Habit Trackers", "Best Kettlebells for Beginners"])
def test_product_titles_still_get_a_plan(title):
    e = products.auto_entry("https://example.com/x/", title)
    assert e is not None and planner.critique(e, title)["passed"]


def test_reviewed_plan_keywords_are_not_flagged_as_informational():
    plan = json.loads((ROOT / "data/products/plan.json").read_text())
    flagged = [k for k, e in plan.items() if any("informational" in r for r in planner.critique(e)["reasons"])]
    assert flagged == []
