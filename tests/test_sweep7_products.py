"""Regression tests for sweep 7 product-path fixes: the earnings column of an Associates export
that splits ad fees by seller, and the accessory filter on review titles without a model number."""
import pytest

from ace import associates, products
from ace.amazon import Item


# ---------------------------------------------------------------- associates.map_columns: Total Ad Fees wins

def test_earnings_takes_total_ad_fees_over_split_columns():
    header = ["Tracking Id", "Clicks", "Items Shipped (Amazon)", "Items Shipped (3rd Party)", "Total Items Shipped",
              "Revenue (Amazon)", "Revenue (3rd Party)", "Total Revenue",
              "Ad Fees (Amazon)", "Ad Fees (3rd Party)", "Total Ad Fees"]
    cols = associates.map_columns(header)
    assert header[cols["earnings"]] == "Total Ad Fees"
    assert header[cols["items_shipped"]] == "Total Items Shipped"
    assert header[cols["revenue"]] == "Total Revenue"


def test_earnings_plain_ad_fees_still_found():
    cols = associates.map_columns(["Tracking Id", "Clicks", "Ad Fees($)"])
    assert cols["earnings"] == 2


# ---------------------------------------------------------------- products.auto_entry: review without a model number

def _item(title):
    return Item(asin="B000000001", title=title, url="https://www.amazon.com/dp/B000000001", image="x.jpg", available=True)


@pytest.mark.parametrize("title, accessory, device", [
    ("Theragun Prime Review", "Massage Gun Heads Replacement Compatible with Theragun Prime, 4 Pack",
     "Theragun Prime Massage Gun, Deep Tissue Percussion Muscle Treatment"),
    ("adidas Dropset Pro Hybrid Review", "Replacement Insoles Compatible with adidas Dropset Pro Hybrid",
     "adidas Dropset Pro Hybrid Training Shoes"),
])
def test_review_without_model_number_skips_accessories(title, accessory, device):
    entry = products.auto_entry("https://example.com/r/", title)
    assert entry is not None
    pick = entry.picks[0]
    assert pick.avoid == products.MODEL_AVOID
    assert not products.matches(_item(accessory), pick)
    assert products.matches(_item(device), pick)


def test_single_noun_review_keeps_no_avoid():
    entry = products.auto_entry("https://example.com/r/", "Treadmill Review")
    assert entry is not None  # a one-word noun review is not a named model: unchanged
    assert entry.picks[0].avoid == ()


@pytest.mark.parametrize("title, item", [
    ("Screen Protector Review", "Tempered Glass Screen Protector for iPhone 16, 3 Pack"),
    ("ZAGG InvisibleShield Glass Elite Screen Protector Review", "ZAGG InvisibleShield Glass Elite Screen Protector for iPhone 16"),
    ("Theragun Replacement Heads Review", "Theragun Replacement Heads, Dampener and Thumb Attachments"),
])
def test_accessory_review_does_not_avoid_its_own_name(title, item):
    entry = products.auto_entry("https://example.com/r/", title)
    assert entry is not None
    assert products.matches(_item(item), entry.picks[0])
