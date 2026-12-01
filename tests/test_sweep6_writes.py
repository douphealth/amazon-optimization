"""Sweep 6 regressions in the write path (verification)."""
from ace import products, verification as v
from ace.amazon import Item
from ace.page import parse

URL = "https://example.com/soil-guide/"
PAGE = "<html><head><title>Soil</title></head><body><article>{}</article></body></html>"
OLD_IMG = "https://m.media-amazon.com/images/I/old-zeta._SL160_.jpg"
NEW_IMG = "https://m.media-amazon.com/images/I/new-zeta._SL160_.jpg"


def box(img=OLD_IMG, name="Zeta Fictional Moisture Meter"):
    chosen = [products.Product(Item(asin=a, title=name, url=f"https://www.amazon.com/dp/{a}?tag=papalex-ex-20",
                                    image=img, available=True), name, "Checks soil", "search")
              for a in ("B0AAAA0001", "B0BBBB0001")]
    return products.render(chosen, "soil care", "Example")


def post(b):
    return "<p>" + "Intro words here. " * 30 + f"</p>\n\n<!-- wp:html -->\n{b}\n<!-- /wp:html -->\n"


def _fetch(pages):
    def fetch(url, site):
        html = pages["busted" if "ace_verify=" in url else "visitor"]
        page = parse(url, html)
        page.status = 200
        return page, html
    return fetch


def _check(before, after, visitor, busted):
    want, gone = v.box_expectations(before, after)
    return v.verify(URL, None, _fetch({"visitor": PAGE.format(visitor), "busted": PAGE.format(busted)}),
                    lambda page, html: v.box_problems(page, html, want, gone))


def test_rebuilt_box_with_same_asins_and_new_image_is_not_fixed_while_cache_serves_old_box():
    before, after = post(box()), post(box(NEW_IMG))
    want, gone = v.box_expectations(before, after)
    stale = PAGE.format(before)
    assert v.box_problems(parse(URL, stale), stale, want, gone) == ["box_not_live", "old_box_still_live"]
    fresh = PAGE.format(after)
    assert v.box_problems(parse(URL, fresh), fresh, want, gone) == []
    assert _check(before, after, before, after)[0] == v.STALE
    assert _check(before, after, after, after) == (v.FIXED, [])
    assert _check(before, after, before, before)[0] == v.UNCHANGED


def test_rebuilt_box_with_a_new_name_only_is_checked_by_its_alt_text():
    before, after = post(box()), post(box(name="Zeta Fictional Moisture Meter Pro"))
    assert _check(before, after, before, after)[0] == v.STALE
    assert _check(before, after, after, after) == (v.FIXED, [])


def test_new_image_seen_through_a_cdn_rewrite_still_counts():
    before, after = post(box()), post(box(NEW_IMG))
    rewritten = after.replace('src="https://m.media-amazon.com', 'src="https://i0.wp.com/m.media-amazon.com')
    assert _check(before, after, rewritten, rewritten) == (v.FIXED, [])


def test_markers_not_checked_without_html_and_asin_changes_unchanged():
    before, after = post(box()), post(box(NEW_IMG))
    want, gone = v.box_expectations(before, after)
    assert want[0] == "B0AAAA0001,B0BBBB0001" and len(want) > 1
    assert v.box_problems(parse(URL, PAGE.format(after)), None, want, gone) == []
    assert v.box_expectations(before, before) == ([], [])
