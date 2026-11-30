"""Regression tests for the planner/products review findings: offline, no Amazon calls."""
import json
from pathlib import Path

import pytest

from ace import products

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
