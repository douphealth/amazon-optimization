"""Regression tests for the fifth sweep's live-write fixes: a box planned but not placed no longer
makes verification expect the late-link findings to clear, an editor's removal of a registered box
is recorded even when nothing else changes in the post, undoing the save that placed a box flags its
registry entry, and the fallback box never copies another account's tracking ID. Offline."""
from ace import fixer, fixes, products, rollback, score, verification
from ace import transform as t
from ace.config import Config, Site
from ace.page import Link, Page, parse
from ace.score import Row
from tests.test_fix_transform import NoProducts
from tests.test_transform import PAGE, SITE, URL, WP, boxed_post, live

AMAZON = "https://www.amazon.com/dp/B0LATE0001"


def _late_link_post():
    """A long article whose only Amazon link sits near the end and lacks rel="sponsored"."""
    intro = "<p>" + "Intro words here. " * 30 + "</p>"
    body = "".join(f"<h2>Part {i}</h2><p>" + "Plain article text. " * 40 + "</p>" for i in range(6))
    return f'{intro}\n\n{body}<p><a href="{AMAZON}?tag=papalex-ex-20">the meter</a></p>'


def _picker():
    return products.Picker(NoProducts(), {}, image_check=lambda url: True, log=lambda *a: None)


def _rows(cfg, raw):
    page = parse(URL, PAGE.format(raw))
    page.status = 200
    return score.build_rows(cfg, {"example.com": [page]}, {}, {})


def _run(tmp_path, raw, fixes_, picker, monkeypatch, registry=None):
    WP.store, WP.ids, WP.saves = {URL: raw}, {}, []
    cfg = Config("papalex", "www.amazon.com", [SITE], auto_fix=list(fixes_))
    rows = _rows(cfg, raw)
    monkeypatch.setattr(fixer, "plan", lambda *a, **k: [fixer.Action(row=rows[0], fixes=list(fixes_))])
    return fixer.run(cfg, rows, tmp_path / "reports" / "2026-12-01", apply=True, backups=tmp_path / "backups", pause=0,
                     wp_factory=WP, verify=live({"visitor": lambda: WP.store[URL], "busted": lambda: WP.store[URL]}),
                     log=lambda *_: None, picker=picker, registry=registry)[0]


# ---------- 1: a box planned but not placed does not fail the verification of another fix ----------

def test_a_box_that_was_not_placed_does_not_make_the_rel_fix_look_unchanged(tmp_path, monkeypatch):
    raw = _late_link_post()
    cfg = Config("papalex", "www.amazon.com", [SITE])
    issues = set(_rows(cfg, raw)[0].issues)
    assert {"missing_rel_sponsored"} <= issues and issues & {"first_link_late", "first_link_very_late"}
    action = _run(tmp_path, raw, ["rel", "box"], _picker(), monkeypatch)  # no product found: no box goes in
    assert "rel_added=1" in action.detail and "box_added" not in action.detail
    assert 'rel="sponsored' in WP.store[URL] and not t.find_box(WP.store[URL])
    assert action.status == verification.FIXED, (action.status, action.remaining)


# ---------- 2: an editor's removal of a registered box is recorded without a save ----------

def test_an_editor_removed_box_is_flagged_in_the_registry_when_nothing_else_changes(tmp_path, monkeypatch):
    raw = boxed_post().replace(t.find_box(boxed_post()), "")  # the editor deleted the engine's box
    raw = raw.replace('">meter</a>', '" rel="sponsored nofollow">meter</a>')  # nothing else to fix
    registry = tmp_path / "data" / "products" / "boxes.json"
    products.save_registry({URL: {"site": "example.com", "asins": ["B0AAAA0001"], "run": "2026-11-01"}}, registry)
    picker = _picker()
    picker.registered = {URL}
    action = _run(tmp_path, raw, ["box"], picker, monkeypatch, registry=registry)
    assert action.status == "nothing_to_change_in_post_body" and WP.saves == []
    assert products.load_registry(registry)[URL]["removed_by_editor"] == "2026-12-01"


# ---------- 3: undoing the save that placed a box takes it out of the registry's live boxes ----------

def test_rolling_back_the_save_that_placed_a_box_flags_the_registry_entry(tmp_path):
    article = boxed_post().replace(t.find_box(boxed_post()), "")
    placed = boxed_post()  # the engine's save added the box
    backups, run = tmp_path / "backups", "2026-12-01"
    backup = fixer._backup_file(backups / "example.com", 7, run, t.backup_copy(article))
    fingerprints = tmp_path / "data" / "products" / "saved-fingerprints.json"
    from ace import saves
    saves.record(fingerprints, URL, "example.com", 7, run, placed, str(backup), before=article)
    registry = tmp_path / "data" / "products" / "boxes.json"
    products.save_registry({URL: {"site": "example.com", "asins": ["B0AAAA0001", "B0BBBB0001"], "run": run}}, registry)
    WP.store, WP.ids, WP.saves = {URL: placed}, {}, []
    cfg = Config("papalex", "www.amazon.com", [SITE])
    kw = dict(backups=backups, registry=registry, wp_factory=WP, fingerprints=fingerprints, today=run)
    dry = rollback.rollback(cfg, URL, **kw)
    assert dry.status == "would_restore" and "box" in dry.detail
    assert "removed_by_editor" not in products.load_registry(registry)[URL]  # a dry run changes nothing
    done = rollback.rollback(cfg, URL, apply=True, **kw)
    assert done.status == "restored" and not t.find_box(WP.store[URL])
    entry = products.load_registry(registry)[URL]
    assert entry["removed_by_editor"] == f"rollback-{run}"  # not live any more, and never put back


# ---------- 4: the fallback box never carries another account's tracking ID ----------

def _row(tag, kind="product", href=None):
    link = Link(href=href or f"https://www.amazon.com/dp/B0FORE0001?tag={tag}", kind=kind, asin="B0FORE0001" if kind == "product" else "",
                tag=tag, text="Zeta Fictional Soil Meter")
    page = Page(url=URL, status=200, links=[link])
    return Row(site=Site(domain="example.com", name="Example", tags=["papalex-ex-20"]), page=page, gsc=None)


def test_the_fallback_box_uses_the_sites_id_for_a_product_linked_with_a_foreign_tag():
    div = fixes.box(_row("stranger-20"), prefix="papalex")
    assert div and "stranger-20" not in div and "tag=papalex-ex-20" in div


def test_the_fallback_box_keeps_the_accounts_own_id():
    assert "tag=papalex-other-20" in fixes.box(_row("papalex-other-20"), prefix="papalex")


def test_the_fallback_box_leaves_out_a_search_linked_with_a_foreign_tag():
    href = "https://www.amazon.com/s?k=soil+moisture+meter&tag=stranger-20"
    assert fixes.box(_row("stranger-20", kind="search", href=href), prefix="papalex") is None
    href = "https://www.amazon.com/s?k=soil+moisture+meter&tag=papalex-ex-20"
    assert "papalex-ex-20" in fixes.box(_row("papalex-ex-20", kind="search", href=href), prefix="papalex")


def test_the_fixer_builds_the_fallback_box_with_the_account_prefix():
    cfg = Config("papalex", "www.amazon.com", [SITE], auto_fix=["box"])
    action = fixer.Action(row=_row("stranger-20"), fixes=["box"])
    raw = "<p>" + "Intro words here. " * 30 + "</p><h2>Soil</h2><p>Text.</p>"
    new, counts = fixer.transform_post(cfg, action, raw)
    assert counts["box_added"] == 1 and "stranger-20" not in new and "papalex-ex-20" in new
