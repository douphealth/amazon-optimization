"""affiliate_click events with an Amazon affiliate_host count as Amazon clicks, never twice."""
import requests

from ace import ga4


def test_max_merge_never_double_counts():
    gtag = [["/a/", "3"], ["/b/", "1"]]
    own = [["/a/", "2"], ["/c/", "4"]]
    assert sorted(ga4._max_merge(gtag, own, 1)) == [["/a/", "3"], ["/b/", "1"], ["/c/", "4"]]


def test_a_property_without_the_dimension_gives_no_rows(monkeypatch):
    resp = requests.Response(); resp.status_code = 400
    def boom(*a, **k):
        raise requests.HTTPError(response=resp)
    monkeypatch.setattr(ga4, "_report", boom)
    assert ga4._affiliate_amazon(None, "1", {}, [{"name": "pagePath"}], []) == []


def test_other_errors_still_raise(monkeypatch):
    resp = requests.Response(); resp.status_code = 500
    monkeypatch.setattr(ga4, "_report", lambda *a, **k: (_ for _ in ()).throw(requests.HTTPError(response=resp)))
    try:
        ga4._affiliate_amazon(None, "1", {}, [{"name": "pagePath"}], [])
    except requests.HTTPError:
        return
    raise AssertionError("a 500 must not read as zero clicks")


def test_amazon_host_pattern():
    import re
    assert re.search(ga4.AMAZON_LINK, "amazon.com") and re.search(ga4.AMAZON_LINK, "amzn.to") and not re.search(ga4.AMAZON_LINK, "chewy.com")
