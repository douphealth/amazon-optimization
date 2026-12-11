"""Product truth (P0-B1): availability is available / unavailable / unknown, never guessed.

Amazon's offersV2 listing gives availability.type (IN_STOCK, IN_STOCK_SCARCE, PREORDER, LEADTIME,
AVAILABLE_DATE, OUT_OF_STOCK, UNAVAILABLE, UNKNOWN; some docs spell them without underscores). A listing
without a type, an unknown type or no listing at all is not proof a reader can buy the product."""
from ace import amazon


def item(listings):
    return amazon.parse_item({"asin": "B0TEST0001", "offersV2": {"listings": listings}})


def test_a_listing_without_an_availability_type_is_unknown_not_available():
    it = item([{"price": {"money": {"amount": 10}}}])  # no availability at all
    assert it.availability == "unknown"
    assert not it.available


def test_an_unrecognised_availability_type_is_unknown():
    assert item([{"availability": {"type": "SOMETHING_NEW"}}]).availability == "unknown"


def test_spellings_with_or_without_underscores_are_the_same_state():
    assert item([{"availability": {"type": "INSTOCKSCARCE"}}]).availability == "available"
    assert item([{"availability": {"type": "IN_STOCK_SCARCE"}}]).availability == "available"
    assert item([{"availability": {"type": "OUTOFSTOCK"}}]).availability == "unavailable"


def test_buyable_states_count_as_available():
    for t in ("IN_STOCK", "PREORDER", "LEADTIME", "AVAILABLE_DATE"):
        assert item([{"availability": {"type": t}}]).available, t


def test_no_listing_means_no_offer_today():
    it = item([])
    assert it.availability == "unavailable" and not it.available


def test_every_listing_is_read_not_only_the_first():
    # the first listing is out of stock, the buy-box winner (second) is in stock
    it = item([{"availability": {"type": "OUT_OF_STOCK"}},
               {"availability": {"type": "IN_STOCK"}, "isBuyBoxWinner": True}])
    assert it.available and it.buybox


def test_the_buy_box_listing_decides_when_it_states_its_availability():
    it = item([{"availability": {"type": "IN_STOCK"}},
               {"availability": {"type": "OUT_OF_STOCK"}, "isBuyBoxWinner": True}])
    # the offer a reader reaches through the link is out of stock: not featured
    assert not it.available and it.availability == "unavailable"


def test_unknown_buy_box_with_a_buyable_other_listing_is_available():
    it = item([{"availability": {"type": "UNKNOWN"}, "isBuyBoxWinner": True},
               {"availability": {"type": "IN_STOCK"}}])
    assert it.available


def test_all_listings_unknown_or_out_is_not_available():
    it = item([{"availability": {"type": "UNKNOWN"}}, {"availability": {"type": "OUT_OF_STOCK"}}])
    assert it.availability == "unknown" and not it.available


def test_cached_items_from_before_the_field_still_load():
    old = {"asin": "B0TEST0001", "title": "T", "available": True}
    it = amazon.Item(**old)
    assert it.available and it.availability in ("", "available")


def test_the_daily_check_keeps_a_box_whose_availability_is_unknown():
    import types
    from ace import cli
    unknown = amazon.Item(asin="B0TEST0001", title="T", url="https://www.amazon.com/dp/B0TEST0001?tag=t-20",
                          image="https://m.media-amazon.com/images/I/x.jpg", available=False, availability="unknown",
                          fetched_at=1.0)
    out = amazon.Item(asin="B0TEST0001", title="T", url=unknown.url, image=unknown.image, available=False,
                      availability="unavailable", fetched_at=1.0)
    for live, want in ((unknown, "image_unknown"), (out, "stale")):
        api = types.SimpleNamespace(get_items=lambda asins, tag, max_age=None, live=live: {"B0TEST0001": live})
        picker = types.SimpleNamespace(client=api, blocked=set(), image_state=lambda url: True)
        state, reasons, _ = cli._check_box(picker, {"asins": ["B0TEST0001"]}, "t-20")
        assert state == want, (live.availability, state, reasons)
