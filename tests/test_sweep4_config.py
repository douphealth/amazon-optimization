"""Sweep 4: the real product lexicon and the GearUpToFit app sections in sites.yaml.

Product titles below are real Amazon titles from data/amazon/cache/search/, except where noted."""
import re

import pytest

from ace import config, planner
from ace.page import Link, Page
from ace.products import has_term


def real_lexicon(domain=""):
    return planner.load_lexicon(domain)


def every_noun():
    return [n.phrase for n in real_lexicon().nouns]


def pick_for(noun, domain=""):
    made = planner.make_pick(noun, real_lexicon(domain))
    assert made, noun
    return made[0]


def takes(title, pick):
    """The picker's title test (products.matches without the availability/image checks)."""
    return all(has_term(title, m) for m in pick.must) and not any(has_term(title, a) for a in pick.avoid)


# ---------- 18 + 19: every lexicon noun is usable and passes the critic ----------

@pytest.mark.parametrize("noun", every_noun())
def test_every_lexicon_noun_makes_a_pick_the_critic_passes(noun):
    pick = pick_for(noun)
    critic = planner._entry_dict("https://example.com/x/", True, noun, "auto: test", [pick])["critic"]
    assert critic["passed"], (noun, critic["reasons"])


UV = [
    "MOWETOO UV Flashlight 395nm Rechargeable Black Light Flashlight Mini | 395nm Scorpion Detector, 300 Lumens, 6 Modes, Type-C Rechargeable, Dual Switch Control, Adjustable Focus, IPX4 Waterproof",
    "uvBeast V3 365nm Black Light UV Flashlight, High Power, Long Range, | High Definition Ultraviolet, Professional Grade Beam, Commercial Use, USA Stock, Engineered by uvBeast",
]
NOT_UV = [
    "Rechargeable Flashlights High Lumens, 100000LM LED Super Bright Flash Light | LCD Display, Long Range & Long Lasting, Zoomable, Waterproof, 5 Modes, Tactical Linternas for Home Emergencies Camping",
    "GAIN EXPRESS Jewelers Loupe Magnifier 10X Triplet Loupe | Jewelry Magnifying Glass with UV/LED Light, Foldable Jewelers Loop for Coin, Gem, Stamp, Diamond",
]


def test_uv_flashlight_takes_uv_flashlights_only():
    pick = pick_for("uv flashlight", "micegoneguide.com")
    assert all(takes(t, pick) for t in UV)
    assert not any(takes(t, pick) for t in NOT_UV)


def test_exercise_nouns_are_picked_but_exercise_articles_are_not():
    lex = real_lexicon("gearuptofit.com")
    assert planner.make_pick("exercise bike", lex)[1] == ("noun", "exercise bike")
    assert planner.make_pick("Exercise Mats", lex)[1] == ("noun", "exercise mat")
    for phrase in ("best exercise bike workouts", "exercises on an exercise bike", "ab exercises", "exercise ideas"):
        assert planner.make_pick(phrase, lex) is None, phrase


def test_exercise_bike_page_with_its_own_search_link_gets_a_box():
    site = next(s for s in config.load().sites if s.domain == "gearuptofit.com")
    page = Page(url="https://gearuptofit.com/fitness/best-exercise-bikes-for-small-spaces/", status=200,
                title="Best Exercise Bikes for Small Spaces",
                links=[Link(href="https://www.amazon.com/s?k=exercise+bike&tag=x-20", kind="search", tag="x-20")])
    e = planner.plan_page(page, site, real_lexicon("gearuptofit.com"))
    assert e["box"] and e["critic"]["passed"], e
    assert e["picks"][0]["must"] == ["bike"]


def test_exercise_bike_and_mat_rule_out_each_other():
    bike_mat = "Cycleclub Exercise Bike Mat - 6mm Thick Under Bike Trainer Mat for Stationary Indoor Spin Bikes, Hardwood Floor Carpet - Black Gym Equipment Mat"
    yoga = 'Amazon Basics 1/2 Inch Extra Thick Exercise Yoga Mat with Carrying Strap for Home Workouts and Fitness, 74" x 24", Black'
    assert not takes(bike_mat, pick_for("exercise bike", "gearuptofit.com"))
    assert not takes(bike_mat, pick_for("exercise mat", "gearuptofit.com"))
    assert takes(yoga, pick_for("exercise mat", "gearuptofit.com"))


# ---------- 20: avoid words that only an accessory's title carries ----------

WATCHES = [
    "Apple Watch Series 12 GPS 46mm Smartwatch | Black Aluminum Case, Black Sport Band - M/L. Health + Fitness + Sleep Tracking, Heart Rate, Safety",
    'OnePlus Watch Lite Smartwatch, Steel Case, Dual GPS, 10-Day Battery, Black | Stainless steel case, 1.46" AMOLED, 2.5D curved glass, 3000nits, ultra-light 35g, 4GB storage, 5ATM, NFC, health tracking',
    "Garmin tactix 7, Pro Edition, Ruggedly Built Tactical GPS Watch with Solar Charging Capabilities and Nylon Band",
]
WATCH_ACCESSORIES = [
    "10 Pack Silicone Sport Bands Compatible with Apple Watch Band Women Men | 38mm 40mm 41mm 42mm 44mm 45mm 46mm 49mm Soft Waterproof Wrist Band for iWatch Series 12 11 10 9 8 7 6 5 4 3 2 1 SE Ultra",
    "Ailun 3 Pack Screen Protector for Apple Watch Ultra 4/3/2/Ultra [Clear] | 49mm, Tempered Glass Film, Anti-Scratch, High Definition, Touch Sensitive",
    "Fotovea 22mm Steel Watch Band Compatible with CARBINOX X-Ranger/Vortex/Vesta/Blaze S Smart Watch, 2 Packs Adjustable Sports Replacement Straps for AMAZTIM M2/T3/M3 Ultra/M3/T2/M3E Men",
    "Spigen Athlex Air for Apple Watch Band, Lightweight Adjustable Strap | For Apple Watch Ultra 4/3/2/1 49mm, Series 12/11/10 46mm, 9/8/7 45mm, SE3/SE2/SE/6/5/4 44mm, 3/2/1 42mm, Active Black Gray",
    "Apple Watch Band - Sport Loop (45mm) - Cypress - Regular",
    "Lamshaw Compatible with Carbinox X-Ranger Bands, Rugged Nylon Sports Strap with Woven Loop Design Compatible with Carbinox X-Ranger, Vortex, Vesta Smart Watch (Black)",
    "JZK Case with Screen Protector for Apple Watch SE3 Series 6/5/4 40mm,Clear | 2 Pack,for Apple Watch 40mm Cover with Tempered Glass,HD,Slim Guard Bumper,Hard PC Protective Cover for iWatch 6/5/4/SE 40mm",
    "Sport Loop for Apple Watch Bands 46mm SE 44mm 45mm 42mm for iWatch 49mm Men | Ribbed Stretchy Nylon for Apple Watch SE Ultra Series 12 11 10 9 8 7 6 5 4 3 2 1,Breathable Sweatproof Workout Band,Hook Loop",
    "Portable Watch Charger for Fitbit Sense/Sense 2/Versa 3/Versa 4 Smartwatch | Replacement Charger for Fitbit, Upgraded Magnetic Watch Charger Dock Stand for Fitbit with USB-C Charging Cable (Black)",
]


@pytest.mark.parametrize("noun", ["smartwatch", "running watch"])
def test_watch_nouns_take_watches_that_name_their_case_and_band_but_not_accessories(noun):
    pick = pick_for(noun, "gearuptofit.com")
    for t in WATCHES:
        assert takes(t, pick), t
    for t in WATCH_ACCESSORIES:
        assert not takes(t, pick), t


TRACKERS = [
    "Google Fitbit Charge 6 - Fitness Tracker - Obsidian/Black | Google apps, heart rate on exercise equipment, 3-month Google Health Premium membership included, small and large bands",
    'Xiaomi Mi Smart Band 10 (2025) Global Version - 1.72" AMOLED Display | 21 Days Battery Life | Touchscreen, Multi-Sport Tracker, Activity Tracker, Heart Rate Monitor | BT5.4 - (Midnight Black)',
    'mibro GS Active2 GPS Running Smartwatch with Dual Band GPS, Lightweight | 46mm, Built-in Running Plans, 1.32" AMOLED Display, 15-Day Battery, 150+ Sport Modes, Fitness Tracker, Dark Gray',
]
TRACKER_ACCESSORIES = [
    "Amzpas TPU Bands for Amazfit Band 7 Fitness & Health Tracker, 3 Pack Soft Breathable Wristband, Adjustable Replacement Sportt Strap for Women Men",
    "QGHXO Band for Amazfit T-Rex 3, Soft Silicone Replacement Band for Amazfit T-Rex 3 Smartwatch (No Tracker, Replacement Bands Only)",
    "Portage Fitness & Workout Notebook - Fitness Journal, Workout Log, Exercise & Weight Training Notebook Planner, Fitness Tracker Log for Bodybuilding – 4 x 8 Inches, 140 Pages, 70 Sheets (Pack of 3)",
]


def test_fitness_tracker_takes_trackers_with_bands_but_not_bands_or_logbooks():
    pick = pick_for("fitness tracker", "gearuptofit.com")
    for t in TRACKERS:
        assert takes(t, pick), t
    for t in TRACKER_ACCESSORIES:
        assert not takes(t, pick), t


EARBUDS = [
    # from the sweep-4 finding (real listings); the cache holds few earbud titles
    "Soundcore by Anker P20i True Wireless Earbuds, 10mm Drivers with Big Bass, Bluetooth 5.3, 30H Long Playtime, Water-Resistant, 2 Mics for AI Clear Calls, 22 Preset EQs, Customization via App, Charging Case",
    "Apple AirPods Pro 2 Wireless Earbuds, Active Noise Cancellation, Hearing Aid Feature, Bluetooth Headphones, Transparency, Personalized Spatial Audio, High-Fidelity Sound, H2 Chip, USB-C Charging Case",
    "Apple AirPods Pro 3 Wireless Earbuds with Active Noise Cancellation | Live Translation, Heart Rate Sensing, Hearing Aid Feature, Bluetooth Headphones, Spatial Audio, USB-C Charging",
]
EARBUD_ACCESSORIES = [  # typical accessory listings (not from the cache)
    "Silicone Earbuds Case Cover Compatible with Samsung Galaxy Buds 3 Pro, Shockproof Protective Skin",
    "Hard Carrying Case for Wireless Earbuds, Travel Storage Pouch with Carabiner",
    "Earbuds Case Compatible with Beats Studio Buds Plus, Soft Silicone Cover with Keychain",
    "Wireless Charging Case Replacement for AirPods Pro 2nd Generation Earbuds, Bluetooth Pairing Sync Button",
    "Memory Foam Ear Tips for Wireless Earbuds, 3 Pairs S/M/L Replacement Tips",
]
HEADPHONE_ACCESSORIES = [  # typical accessory listings (not from the cache)
    "Hard Travel Case for Sony WH-1000XM5 Headphones, Protective Carrying Case Bag",
    "Headphones Case Compatible with Bose QuietComfort Ultra, Hard Shell Storage Box",
    "Replacement Ear Pads Cushions for Beats Studio Pro Headphones, Protein Leather",
]


def test_earbuds_take_titles_that_list_the_charging_case_but_not_cases_sold_alone():
    pick = pick_for("earbuds", "gearuptofit.com")
    for t in EARBUDS:
        assert takes(t, pick), t
    for t in EARBUD_ACCESSORIES:
        assert not takes(t, pick), t


def test_headphones_take_headphones_but_not_their_cases():
    pick = pick_for("headphones", "gearuptofit.com")
    assert takes("Beats Solo 4 On-Ear Headphones, 50 Hours Battery Life - Metallic Pink | Rich, Bass-Forward Sound Quality, "
                 "Spatial Audio, USB-C Fast Fuel Charging, Compatible with Apple & Android Devices", pick)
    assert takes(EARBUDS[1], pick)  # names "Bluetooth Headphones" and its "Charging Case"
    for t in HEADPHONE_ACCESSORIES:
        assert not takes(t, pick), t


# ---------- 21: GearUpToFit app sections are not WordPress ----------

def gutf():
    return next(s for s in config.load().sites if s.domain == "gearuptofit.com")


@pytest.mark.parametrize("path", ["/watch-match/compare/a-2-vs-b-3/", "/shoe-finder/", "/shoe-finder/shoes/topo-ultrafly-6/",
                                  "/shoe-finder/results/unsure-10k-road-neutral", "/compare/adidas-adios-pro-4-vs-asics-superblast-3/"])
def test_gearuptofit_app_paths_are_skipped(path):
    site = gutf()
    assert re.search(site.skip_fix, path)
    e = planner.plan_page(Page(url=f"https://gearuptofit.com{path}", status=200, title="Brooks Cascadia 20 Review"),
                          site, real_lexicon("gearuptofit.com"))
    assert e["box"] is False and e["why"].startswith("not WordPress")


@pytest.mark.parametrize("path", ["/", "/review/best-running-shoes/", "/compare-running-shoes/", "/running/compare/a-vs-b/",
                                  "/shoe-finder-guide/"])
def test_gearuptofit_wordpress_paths_are_not_skipped(path):
    assert not re.search(gutf().skip_fix, path)


def test_skip_fix_widening_noindexes_nothing():
    # noindex_ok covers only the apps' own noindexed sub-pages (tests/test_attribution_dec3.py), never a hub or a post
    for path in ("/", "/watch-match/", "/shoe-finder/", "/compare/a-vs-b/", "/review/best-running-shoes/"):
        assert not re.search(gutf().noindex_ok, path)
