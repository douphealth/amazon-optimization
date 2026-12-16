"""Catalog response, cache, quota and earnings-period regressions; no network or credentials."""
from datetime import date

import pytest

from ace import amazon, associates, intelligence
from ace.data import TagStats
from tests.test_products import RAW, Clock, FakeHTTP, Resp, client

ASIN = RAW["asin"]
TAG = "papalex-ph-20"


@pytest.fixture(autouse=True)
def reset_gates():
    amazon._GATES.clear()
    yield
    amazon._GATES.clear()


@pytest.mark.parametrize("payload", [
    {}, [], {"itemsResult": {}}, {"itemsResult": {"items": None}},
    {"itemsResult": {"items": [{"asin": "bad"}]}},
    {"itemsResult": {"items": [RAW, RAW]}},
    {"itemsResult": {"items": [{**RAW, "asin": "B000000001"}]}},
    {"itemsResult": {"items": [{**RAW, "itemInfo": "invalid"}]}},
    {"itemsResult": {"items": []}, "errors": [{"code": "InternalError"}]},
])
def test_bad_success_is_not_a_negative_cache(tmp_path, payload):
    http = FakeHTTP([Resp(200, payload), Resp(200, {"itemsResult": {"items": [RAW]}})])
    c = client(http, Clock(), tmp_path)
    with pytest.raises(amazon.AmazonError):
        c.get_items([ASIN], TAG)
    assert c.failures == 1
    assert not list((tmp_path / "item").glob("*.json"))
    assert c.get_items([ASIN], TAG)[ASIN].available
    assert c.failures == 0


def test_partial_results_require_identified_missing_asins(tmp_path):
    missing = "B000000001"
    http = FakeHTTP([Resp(200, {"itemsResult": {"items": [RAW]},
                              "errors": [{"code": "ItemNotFound", "message": "Item unavailable"}]}),
                     Resp(200, {"itemsResult": {"items": [RAW]},
                               "errors": [{"code": "InvalidParameterValue", "message": f"Invalid ItemIds {missing}"}]})])
    c = client(http, Clock(), tmp_path)
    with pytest.raises(amazon.AmazonError, match="unresolved"):
        c.get_items([ASIN, missing], TAG)
    assert not list((tmp_path / "item").glob("*.json"))
    assert set(c.get_items([ASIN, missing], TAG)) == {ASIN}
    assert set(c.get_items([ASIN, missing], TAG)) == {ASIN}
    assert len(http.calls) == 2


def test_provider_not_found_is_distinct_from_gateway_404(tmp_path):
    http = FakeHTTP([Resp(404, {"message": "route missing"}),
                     Resp(404, {"__type": "com.amazon.creators#ResourceNotFoundException"})])
    c = client(http, Clock(), tmp_path)
    with pytest.raises(amazon.AmazonError, match="HTTP 404"):
        c.search("meter", TAG)
    assert c.search("meter", TAG) == []
    assert len(http.calls) == 2


def test_marketplace_cache_isolation_and_future_timestamps(tmp_path):
    clock = Clock()
    us = client(FakeHTTP([Resp(200, {"itemsResult": {"items": [RAW]}})]), clock, tmp_path)
    assert us.get_items([ASIN], TAG)
    uk_http = FakeHTTP([Resp(200, {"itemsResult": {"items": []}})])
    uk = amazon.Creators("id", "secret", marketplace="www.amazon.co.uk", session=uk_http,
                         cache_dir=tmp_path, clock=clock, sleep=clock.sleep)
    assert uk.get_items([ASIN], TAG) == {}
    assert len(uk_http.calls) == 1
    key = f"{TAG}:{ASIN}"
    assert us._cache_path("item", key) != uk._cache_path("item", key)
    clock.t -= 50
    us.http.api = [Resp(200, {"itemsResult": {"items": [RAW]}})]
    assert us.get_items([ASIN], TAG)[ASIN].available
    assert len(us.http.calls) == 2


def test_missing_part_timestamp_is_never_fresh():
    c = client(FakeHTTP([]), Clock())
    entry = {"found": True, "fields": {}, "at": {}}
    assert c._stale_parts(entry, None) == set(amazon.PARTS)


def test_corrupt_daily_budget_fails_closed(tmp_path):
    c = client(FakeHTTP([]), Clock(), tmp_path)
    c.max_calls_per_day = 2
    path = tmp_path / "_state" / "usage.json"
    path.parent.mkdir()
    path.write_text("{broken", encoding="utf-8")
    with pytest.raises(amazon.AmazonError, match="state is unreadable"):
        c.get_items([ASIN], TAG)
    assert not c.http.calls and path.read_text() == "{broken"


def test_invalid_search_payload_does_not_create_empty_cache(tmp_path):
    http = FakeHTTP([Resp(200, {"searchResult": {"items": "invalid"}}),
                     Resp(200, {"searchResult": {"items": [RAW]}})])
    c = client(http, Clock(), tmp_path)
    with pytest.raises(amazon.AmazonError):
        c.search("meter", TAG)
    assert [it.asin for it in c.search("meter", TAG)] == [ASIN]


def record(start, end, fields, clicks=0, earnings=0):
    r = associates._blank("tracking_summary", TAG, date.fromisoformat(start), date.fromisoformat(end), fields)
    r.update(clicks=clicks, earnings=earnings)
    return r


def test_same_report_type_does_not_make_different_periods_comparable():
    entries = [record("2026-10-01", "2026-10-31", ["clicks", "earnings"], 100, 10),
               record("2026-12-01", "2026-12-07", ["clicks"], 1000)]
    totals = associates.tag_totals(entries)
    t = totals[TAG]
    assert t["earnings_period_end"] == "2026-10-31"
    assert t["same_report"] is False
    s = associates.tag_state(t, date(2026, 12, 12))
    assert s["state"] == "stale" and not s["same_report"]
    assert intelligence.associates_epc({"tags": totals}, [TAG], "2026-12-12")[0] is None
    assert TagStats(clicks=1000, earnings=10, state="measured", same_report=False).epc is None


def test_comparable_current_records_and_future_dates():
    rows = [record("2026-11-01", "2026-12-07", ["clicks", "earnings"], 200, 10)]
    totals = associates.tag_totals(rows)
    t = totals[TAG]
    assert t["same_report"] is True
    assert t["earnings_recent_start"] == "2026-11-01"  # not an invented prorated 30-day start
    assert associates.tag_state(t, date(2026, 12, 12))["state"] == "measured"
    assert intelligence.associates_epc({"tags": totals}, [TAG], "2026-12-12")[0] == 0.05
    assert associates.tag_state(t, date(2026, 12, 1))["state"] == "stale"


def test_historical_epc_remains_available_but_never_drives_current_ranking():
    from ace import value
    old = TagStats(clicks=300, earnings=4.5, state="stale", same_report=True)
    assert old.epc == 0.015 and not old.current
    assert value.smoothed_epc({TAG: old}, {"a.com": [TAG]}) == {"a.com": None}
    assert TagStats(clicks=300, earnings=4.5, state="missing", same_report=True).epc is None


@pytest.mark.parametrize("body", [{}, [], {"access_token": ""}, {"access_token": "fixture", "expires_in": "bad"},
                                  {"access_token": "fixture", "expires_in": 0}])
def test_malformed_token_response_uses_the_normal_outage_path(tmp_path, body):
    c = client(FakeHTTP([]), Clock(), tmp_path)
    c.http.post = lambda *a, **k: Resp(200, body)
    with pytest.raises(amazon.AmazonError, match="invalid success response"):
        c.get_items([ASIN], TAG)
    assert c.failures == 1 and not c._token


def test_token_error_does_not_echo_response_body(tmp_path):
    c = client(FakeHTTP([]), Clock(), tmp_path)
    c.http.post = lambda *a, **k: Resp(400, {"message": "fixture-secret"})
    with pytest.raises(amazon.AmazonError, match="HTTP 400") as err:
        c.token()
    assert "fixture-secret" not in str(err.value)


# ---------- 2026-12-16: ItemNotAccessible ----------

def _batch(n, start=0):
    return [f"B{str(i).zfill(9)}" for i in range(start, start + n)]


def test_an_inaccessible_asin_is_absent_and_never_trips_the_breaker(tmp_path):
    """The live shape of 2026-12-16: each batch of ten holds one ASIN Amazon will not serve. Before the
    fix each batch was rejected whole, three in a row broke the client and 230 boxes went to fallback."""
    batches = [_batch(10, k * 10) for k in range(3)]
    resps = [Resp(200, {"itemsResult": {"items": [{**RAW, "asin": a} for a in b[1:]]},
                        "errors": [{"code": "ItemNotAccessible",
                                    "message": f"The ItemId {b[0]} is not accessible through the Product Advertising API."}]})
             for b in batches]
    c = client(FakeHTTP(resps), Clock(), tmp_path)
    got = c.get_items([a for b in batches for a in b], TAG)
    assert set(got) == {a for b in batches for a in b[1:]}          # the inaccessible ones are absent
    assert c.failures == 0 and not c.broken


def test_item_not_accessible_must_name_exactly_the_missing_asin(tmp_path):
    asked = _batch(2)
    payload = {"itemsResult": {"items": [{**RAW, "asin": asked[0]}]},
               "errors": [{"code": "ItemNotAccessible", "message": "The ItemId B999999999 is not accessible."}]}
    c = client(FakeHTTP([Resp(200, payload)]), Clock(), tmp_path)
    with pytest.raises(amazon.AmazonError, match="unresolved"):
        c.get_items(asked, TAG)
    empty = {"itemsResult": {"items": []}, "errors": [{"code": "ItemNotAccessible", "message": f"The ItemId {asked[0]} x"}]}
    c = client(FakeHTTP([Resp(200, empty)]), Clock(), tmp_path / "2")
    with pytest.raises(amazon.AmazonError, match="unresolved"):   # names one of the two asked: not a complete answer
        c.get_items(asked, TAG)


def test_a_batch_of_only_inaccessible_asins_is_all_absent_and_never_trips_the_breaker(tmp_path):
    batches = [_batch(3, start=i * 10) for i in range(3)]
    resps = [Resp(200, {"itemsResult": {"items": []},
                        "errors": [{"code": "ItemNotAccessible",
                                    "message": f"The ItemId {a} is not accessible through the Product Advertising API."}
                                   for a in b]})
             for b in batches]
    c = client(FakeHTTP(resps), Clock(), tmp_path)
    for b in batches:
        assert c.get_items(b, TAG) == {}
    assert c.failures == 0 and not c.broken


@pytest.mark.parametrize("errors", [
    [{"code": "ItemNotAccessible", "message": "not accessible"}],             # names no ASIN
    [{"code": "InternalError", "message": "The ItemId B000000001 failed"}],   # not an item-level error
])
def test_an_empty_batch_is_absence_only_when_every_asin_is_named_by_an_item_error(tmp_path, errors):
    c = client(FakeHTTP([Resp(200, {"itemsResult": {"items": []}, "errors": errors})]), Clock(), tmp_path)
    with pytest.raises(amazon.AmazonError):
        c.get_items(["B000000001"], TAG)
    assert c.failures == 1
    assert not list((tmp_path / "item").glob("*.json"))


def test_an_empty_search_with_errors_is_still_rejected(tmp_path):
    payload = {"searchResult": {"items": []}, "errors": [{"code": "ItemNotFound", "message": "B000000001"}]}
    with pytest.raises(amazon.AmazonError, match="cannot establish absence"):
        amazon.catalog_items(payload, "searchItems")
