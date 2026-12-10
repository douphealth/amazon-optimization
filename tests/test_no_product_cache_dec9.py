"""The box step's "no product found" memory (products.NO_PRODUCT): a page Amazon had nothing for is not
planned, fetched and searched again every run for NO_PRODUCT_DAYS, unless its title changes."""
import json

from ace import amazon, fixer, products
from ace.config import Config, Site
from ace.page import Page
from ace.score import Row

from test_products import FakeAPI, FakeWP, item, picker

SITE = Site(domain="example.com", name="Example", tags=["ex-20"])
CFG = Config(account_tag_prefix="x", marketplace="www.amazon.com", sites=[SITE], auto_fix=["box"], default_tag="papalex-20")
TITLE = "Best Dog Harness for French Bulldogs"


def _rows(n, title=TITLE):
    return [Row(site=SITE, page=Page(url=f"https://example.com/harness-{i}/", status=200, h1=title), gsc=None) for i in range(n)]


def _run(tmp_path, api, apply=True, rows=None):
    return fixer.run(CFG, rows or _rows(2), tmp_path / "r", apply=apply, picker=picker(api), registry=tmp_path / "boxes.json",
                     backups=tmp_path / "bk", wp_factory=FakeWP, verify=lambda u, s: Page(url=u, status=200), log=lambda *a: None)


def test_hold_lasts_28_days_and_ends_when_the_title_changes(tmp_path):
    path = tmp_path / "no-product.json"
    products.record_no_product(path, "https://Example.com/a/?utm_source=x", "Best  Dog Harness", "no_matching_product", "2026-12-01")
    data = products.load_no_product(path)
    assert products.no_product_hold(data, "https://example.com/a/", "best dog harness", "2026-12-28")       # 27 days, same title
    assert not products.no_product_hold(data, "https://example.com/a/", "best dog harness", "2026-12-29")   # 28 days: search again
    assert not products.no_product_hold(data, "https://example.com/a/", "Best Cat Harness", "2026-12-09")  # rewritten page
    assert not products.no_product_hold(data, "https://example.com/b/", "best dog harness", "2026-12-09")
    assert products.load_no_product(tmp_path / "missing.json") == {}
    (tmp_path / "bad.json").write_text("{not json")
    assert products.load_no_product(tmp_path / "bad.json") == {}  # a damaged file never stops a run


def test_a_page_with_no_product_is_recorded_on_apply_and_skipped_next_run(tmp_path, capsys):
    first = FakeAPI()
    acts = _run(tmp_path, first)
    assert [a.status for a in acts] == ["nothing_to_change_in_post_body"] * 2
    assert all("no_matching_product=1" in a.detail for a in acts) and first.asked
    memo = json.loads((tmp_path / "no-product.json").read_text())
    assert set(memo) == {"example.com/harness-0", "example.com/harness-1"}  # products.norm_url keys
    assert {e["why"] for e in memo.values()} == {"no_matching_product"}

    second = FakeAPI()
    capsys.readouterr()
    assert _run(tmp_path, second) == [] and second.asked == []  # nothing planned, fetched or searched
    assert "2 page(s) skipped: no product found" in capsys.readouterr().out

    # the page was rewritten: it is a new question for Amazon
    third = FakeAPI(searches={("Dog Harness for Pugs", "All"): [item("B0HARN0001", "Dog Harness")]})
    acts = _run(tmp_path, third, rows=_rows(1, "Best Dog Harness for Pugs"))
    assert [a.row.page.url for a in acts] == ["https://example.com/harness-0/"] and third.asked


def test_a_dry_run_or_an_amazon_outage_remembers_nothing(tmp_path):
    _run(tmp_path, FakeAPI(), apply=False)
    assert not (tmp_path / "no-product.json").exists()

    class Down(FakeAPI):  # the Creators API could not answer: that is not "no product"
        def search(self, keywords, tag, index="All", count=10):
            self.asked.append(("search", keywords, index, tag))
            raise amazon.AmazonError("searchItems: HTTP 503")
    acts = _run(tmp_path, Down(), rows=_rows(1))
    assert "amazon_unavailable_left_as_is=1" in acts[0].detail
    assert not (tmp_path / "no-product.json").exists()


def test_compliance_fixes_are_never_held_by_the_memory():
    site = Site(domain="example.com", name="Example", tags=["ex-20"])
    cfg = Config(account_tag_prefix="x", marketplace="www.amazon.com", sites=[site], auto_fix=["box", "rel"], default_tag="papalex-20")
    row = Row(site=site, page=Page(url="https://example.com/harness-0/", status=200, h1=TITLE), gsc=None, issues=["missing_rel_sponsored"])
    memo = {products.norm_url("https://example.com/harness-0/"): {"day": "2099-01-01", "title": products._title_key(TITLE), "why": "no_matching_product"}}
    [a] = fixer.plan(cfg, [row], picker=picker(FakeAPI()), programs=[], no_product=memo)
    assert a.fixes == ["rel"]
    [b] = fixer.plan(cfg, [row], picker=picker(FakeAPI()), programs=[], no_product={})
    assert b.fixes == ["rel", "box"]


def test_a_hand_written_box_is_remembered_too(tmp_path):
    hand = ('<div class="ace-quick-picks" style="border:1px solid #d6e4d6"><p>What string of pearls needs</p>'
            '<ul><li><a href="https://www.amazon.com/s?k=cactus+mix&tag=ex-20">Cactus mix</a></li></ul></div>')

    class HandWP(FakeWP):
        def find(self, url, title=""):
            return {"kind": "posts", "id": 7, "link": url, "modified": "", "raw": "<p>" + "w " * 40 + "</p>" + hand + "<h2>x</h2>"}
    api = FakeAPI()
    acts = fixer.run(CFG, _rows(1), tmp_path / "r", apply=True, picker=picker(api), registry=tmp_path / "boxes.json",
                     backups=tmp_path / "bk", wp_factory=HandWP, verify=lambda u, s: Page(url=u, status=200), log=lambda *a: None)
    assert acts[0].status == "box_not_placed_hand_box_present" and api.asked == []  # no product search either
    memo = json.loads((tmp_path / "no-product.json").read_text())
    assert [e["why"] for e in memo.values()] == ["hand_box_present"]
    assert _run(tmp_path, FakeAPI(), rows=_rows(1)) == []  # not planned or fetched next week


def test_a_redirected_url_is_never_planned():
    rows = [Row(site=SITE, page=Page(url="https://example.com/old/", final_url="https://example.com/new/", status=200, h1=TITLE), gsc=None),
            Row(site=SITE, page=Page(url="https://example.com/new/", final_url="https://example.com/new/", status=200, h1=TITLE), gsc=None)]
    assert [a.row.page.url for a in fixer.plan(CFG, rows, picker=picker(FakeAPI()), programs=[], no_product={})] == ["https://example.com/new/"]
