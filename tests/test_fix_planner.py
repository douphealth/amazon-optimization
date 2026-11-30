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
        # "vitamin d3" was the weight-loss-vitamins page, withdrawn by the 2026-11-30 plan review
        assert term in terms or term == "vitamin d3"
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


# ---------- the critic's medical list covers conditions and health claims ----------

@pytest.mark.parametrize("title,slug", [
    ("Best Shoes for Plantar Fasciitis", "best-shoes-for-plantar-fasciitis"),
    ("Best Massage Gun for Sciatica", "best-massage-gun-for-sciatica"),
    ("Best Mattress for Back Pain", "best-mattress-for-back-pain"),
    ("Best Supplements for Joint Pain", "best-supplements-for-joint-pain"),
    ("Best Pillows for Sleep Apnea", "best-pillows-for-sleep-apnea"),
    ("Best Compression Socks for Varicose Veins", "best-compression-socks-for-varicose-veins"),
    ("Best Running Shoes for Neuropathy", "best-running-shoes-for-neuropathy"),
    ("Best Glucose Monitor", "best-glucose-monitor"),
    ("Best Melatonin Gummies", "best-melatonin-gummies"),
    ("Best Probiotics for Gut Health", "best-probiotics-for-gut-health"),
    ("Best Humidifier for Allergies", "best-humidifier-for-allergies"),
    ("Best Protein Powder for Weight Loss", "best-protein-powder-for-weight-loss"),
    ("Best Ice Pack for Injury", "best-ice-pack-for-injury"),
    ("Best Cat Litter for UTI", "best-cat-litter-for-uti"),
    ("Best Knee Brace for Knee Pain", "knee-brace-guide"),
    ("Best Insoles for Bunions", "insoles-guide"),
    ("Best CBD Oil", "cbd-guide"), ("Best Fat Loss Supplements", "fat-loss"),
    ("Best Sleep Aids", "sleep-aids"), ("Best Pregnancy Pillows", "pregnancy-pillows"),
    ("Best Face Wash for Acne", "acne"), ("Best Lotion for Eczema", "eczema"),
    ("Best Stress Relief Gadgets", "stress-relief-gadgets"), ("Best Red Light Therapy Devices", "red-light"),
    ("Best Blood Sugar Supplements", "blood-sugar"), ("Best Menopause Supplements", "menopause"),
])
def test_critic_rejects_condition_and_claim_pages(title, slug):
    url = f"https://gearuptofit.com/health/{slug}/"
    e = products.auto_entry(url, title)
    assert e is not None  # the title names a product: the critic is what must stop it
    r = planner.critique(e, title)
    assert not r["passed"] and any(why.startswith("medical wording") for why in r["reasons"]), r


@pytest.mark.parametrize("title,slug", [
    ("Best Compression Boots for Recovery", "best-compression-boots-for-recovery"),
    ("Best Foam Rollers for Recovery", "best-foam-rollers"),
    ("Best Running Shoes for Flat Feet", "best-running-shoes-for-flat-feet"),
    ("Best Massage Guns", "best-massage-guns"), ("Best Knee Sleeves for Squats", "best-knee-sleeves"),
    ("Best Therapy Bands", "best-therapy-bands"), ("Best Ice Bath Tubs", "best-ice-bath-tubs"),
    ("Best Painters Tape", "best-painters-tape"),
])
def test_critic_still_passes_common_fitness_gear(title, slug):
    url = f"https://gearuptofit.com/review/{slug}/"
    e = products.auto_entry(url, title)
    assert e is not None and planner.critique(e, title) == {"passed": True, "reasons": []}
