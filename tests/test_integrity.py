"""ace/integrity.py: every way another writer can touch the engine's box gets one fixed answer."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from ace import alerts, integrity, products

A, B, C = "B000000001", "B000000002", "B000000003"
TAG = "papalex-ph-20"
WORDS = " ".join(f"word{i}" for i in range(400))


def box(asins, tag=TAG):
    items = "".join(f'<li><a href="https://www.amazon.com/dp/{a}/?tag={tag}" rel="sponsored nofollow">x</a></li>' for a in asins)
    return (f'<div class="ace-quick-picks" data-ace-box="2" data-asins="{",".join(asins)}" style="x">'
            f'<p>As an Amazon Associate, Site earns from qualifying purchases.</p><ul>{items}</ul></div>')


def post(raw, rendered=None, status="publish", modified="2026-12-01T00:00:00"):
    return {"status": status, "raw": raw, "rendered": raw if rendered is None else rendered, "modified_gmt": modified}


REC = {"site": "plantastichaven.com", "post_id": 7, "asins": [A, B, C], "sources": ["search", "page", "search"],
       "roles": ["r1", "r2", "r3"], "name_fp": ["n1", "n2", "n3"], "image_fp": ["i1", "i2", "i3"]}


def test_ok_box():
    html = f"<p>{WORDS}</p>\n" + box([A, B, C])
    assert integrity.classify(REC, post(html), TAG)[0] == integrity.OK


def test_removal_of_only_the_box_is_deliberate():
    before = f"<p>{WORDS}</p>\n" + box([A, B, C])
    after = f"<p>{WORDS}</p>\n"
    revs = [{"id": 2, "raw": after, "author": 9, "date_gmt": "x"}, {"id": 1, "raw": before}]
    cls, info = integrity.classify(REC, post(after), TAG, lambda: revs)
    assert cls == integrity.REMOVED and info["revision"] == 2 and info["author"] == 9


def test_box_lost_in_a_rewrite_is_not_a_decision():
    before = f"<p>{WORDS}</p>\n" + box([A, B, C])
    after = "<p>" + " ".join(f"other{i}" for i in range(600)) + "</p>"
    revs = [{"id": 2, "raw": after}, {"id": 1, "raw": before}]
    assert integrity.classify(REC, post(after), TAG, lambda: revs)[0] == integrity.LOST


def test_no_revision_evidence_means_respect_the_removal():
    assert integrity.classify(REC, post(f"<p>{WORDS}</p>"), TAG, lambda: [])[0] == integrity.REMOVED


def test_products_taken_out_of_the_box_are_adopted_and_kept_out():
    html = f"<p>{WORDS}</p>\n" + box([A, C])
    cls, detail = integrity.classify(REC, post(html), TAG)
    assert cls == integrity.EDITED and detail["taken_out"] == [B]
    reg = {"u": json.loads(json.dumps(REC))}
    integrity.apply_to_registry(reg, {"u": {"class": cls, **detail}}, "2026-12-17")
    rec = reg["u"]
    assert rec["asins"] == [A, C] and rec["excluded_asins"] == [B]
    assert rec["roles"] == ["r1", "r3"] and rec["name_fp"] == ["n1", "n3"] and rec["sources"] == ["search", "search"]


def test_hidden_at_render_and_retagged_in_post():
    html = f"<p>{WORDS}</p>\n" + box([A, B, C])
    assert integrity.classify(REC, post(html, rendered=f"<p>{WORDS}</p>"), TAG)[0] == integrity.HIDDEN
    retagged = f"<p>{WORDS}</p>\n" + box([A, B, C], tag="papalex-20")
    assert integrity.classify(REC, post(retagged), TAG) == (integrity.RETAGGED, {"tags": ["papalex-20"]})


def test_render_findings_are_judged_on_the_live_page():
    ok = lambda u: SimpleNamespace(status_code=200, text=box([A]), headers={})
    swapped = lambda u: SimpleNamespace(status_code=200, text=box([A], tag="papalex-20"), headers={})
    none = lambda u: SimpleNamespace(status_code=200, text="<p>no box</p>", headers={"cf-cache-status": "HIT"})
    down = lambda u: SimpleNamespace(status_code=503, text="", headers={})
    assert integrity.confirm_live("u", integrity.REWRITTEN, TAG, ok)[0] == integrity.OK
    assert integrity.confirm_live("u", integrity.OK, TAG, swapped)[0] == integrity.REWRITTEN
    assert integrity.confirm_live("u", integrity.HIDDEN, TAG, none)[0] == integrity.HIDDEN
    assert integrity.confirm_live("u", integrity.OK, TAG, none)[0] == integrity.STALE
    assert integrity.confirm_live("u", integrity.HIDDEN, TAG, down)[0] == integrity.UNKNOWN  # never record what was not seen
    moved = lambda u: SimpleNamespace(status_code=200, text="<p>hub</p>", headers={}, history=[1], url="https://x/hub/")
    assert integrity.confirm_live("u", integrity.OK, TAG, moved) == (integrity.REDIRECTED, {"to": "https://x/hub/"})


def test_registry_flags_and_restore_after_quiet():
    reg = {u: dict(REC, site="s.com") for u in ("r", "l", "h", "q")}
    findings = {"r": {"class": integrity.REMOVED}, "l": {"class": integrity.LOST, "quiet": True},
                "q": {"class": integrity.LOST, "quiet": False}, "h": {"class": integrity.HIDDEN}}
    integrity.apply_to_registry(reg, findings, "2026-12-17")
    assert reg["r"]["removed_by_editor"] == "integrity-2026-12-17"
    assert reg["l"]["lost_in_rewrite"]["day"] == "2026-12-17" and reg["h"]["hidden_at_render"] == "2026-12-17"
    assert integrity.restorable(reg, findings) == ["l"]  # "q" waits: its post was edited less than 48 h ago
    integrity.apply_to_registry(reg, {"h": {"class": integrity.OK}, "l": {"class": integrity.OK}}, "2026-12-18")
    assert "hidden_at_render" not in reg["h"] and "lost_in_rewrite" not in reg["l"]


def test_quiet_window():
    now = datetime(2026, 12, 17, 12, tzinfo=timezone.utc)
    assert integrity.quiet((now - timedelta(hours=49)).strftime("%Y-%m-%dT%H:%M:%S"), now)
    assert not integrity.quiet((now - timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%S"), now)
    assert not integrity.quiet("", now)


def test_lost_box_has_no_content_to_expire():
    rec = dict(REC, confirmed_at="2026-01-01T00:00:00Z")
    assert products.deadline_due(rec, datetime(2026, 12, 17, tzinfo=timezone.utc).timestamp())
    assert not products.deadline_due(dict(rec, lost_in_rewrite={"day": "x"}), datetime(2026, 12, 17, tzinfo=timezone.utc).timestamp())


class _Client:
    def __init__(self, items):
        self.items = items

    def get_items(self, asins, tag, max_age=None):
        return {a: self.items[a] for a in asins if a in self.items}

    def search(self, keywords, tag, index="All"):
        return list(self.items.values())


def _item(asin):
    return SimpleNamespace(asin=asin, title=f"Thing {asin}", available=True, image=f"https://m.media-amazon.com/{asin}.jpg",
                           url=f"https://www.amazon.com/dp/{asin}", fetched_at=0)


def test_picker_never_puts_back_products_an_editor_took_out():
    picker = products.Picker(_Client({a: _item(a) for a in (A, B, C)}), plan={}, image_check=lambda u: True,
                             auto_plan={}, auto_rejected=set())
    picker.excluded = {"u": {B}}
    chosen = picker.choose("u", [A, B, C], TAG)
    assert [p.item.asin for p in chosen] == [A, C]


def test_conflict_alerts(tmp_path):
    (tmp_path / "products").mkdir()
    doc = integrity.summary({"md.com": {"u1": {"class": integrity.HIDDEN}, "u2": {"class": integrity.OK},
                                        "_culprits": ['Code Snippet #432 "scope"']},
                             "ph.com": {"u3": {"class": integrity.LOST}}}, "2026-12-17")
    (tmp_path / "products" / "conflicts.json").write_text(json.dumps(doc))
    found, read = alerts.conflict_alerts(tmp_path)
    assert read
    by = {a.key: a for a in found}
    assert by["conflict-hidden:md.com"].severity == "critical" and "#432" in by["conflict-hidden:md.com"].body
    assert by["conflict-lost:ph.com"].urls == ["u3"] and "conflict-hidden:ph.com" not in by


def test_unverified_removal_mark_is_rechecked_and_corrected():
    # A fixer run marked the box removed only because it was missing; the revisions show a rewrite.
    reg = {"u": {**json.loads(json.dumps(REC)), "removed_by_editor": "control-2026-12-17-1"},
           "kept": {**json.loads(json.dumps(REC)), "removed_by_editor": "control-2026-12-17-1"},
           "owner": {**json.loads(json.dumps(REC)), "removed_by_editor": "rollback-2026-12-10"},
           "seen": {**json.loads(json.dumps(REC)), "removed_by_editor": "integrity-2026-12-17"}}
    assert integrity.unverified_removal(reg["u"]) and not integrity.unverified_removal(reg["owner"])
    assert not integrity.unverified_removal(reg["seen"])
    findings = {"u": {"class": integrity.LOST, "revision": 5, "quiet": True},
                "kept": {"class": integrity.UNKNOWN}}
    integrity.apply_to_registry(reg, findings, "2026-12-18")
    assert "removed_by_editor" not in reg["u"] and reg["u"]["lost_in_rewrite"]["revision"] == 5
    assert reg["kept"]["removed_by_editor"] == "control-2026-12-17-1"  # no new evidence: the mark stands
    assert integrity.restorable(reg, findings) == ["u"]
    integrity.apply_to_registry(reg, {"kept": {"class": integrity.REMOVED}}, "2026-12-18")
    assert reg["kept"]["removed_by_editor"] == "integrity-2026-12-18"  # now verified, never re-checked


def test_fixer_reads_the_revisions_before_calling_a_missing_box_removed(tmp_path):
    from ace import fixer
    before = f"<p>{WORDS}</p>\n" + box([A, B, C])
    rewrite = "<p>" + " ".join(f"other{i}" for i in range(600)) + "</p>"
    path = tmp_path / "boxes.json"

    class WP:
        def __init__(self, revs):
            self.revs = revs

        def revisions(self, kind, post_id, per_page=5):
            return self.revs

    def mark(revs, wp=True):
        products.save_registry({"u": json.loads(json.dumps(REC))}, path)
        fixer._mark_removed_by_editor(path, "u", "control-x", WP(revs) if wp else None, {"id": 7, "kind": "posts"})
        return products.load_registry(path)["u"]

    lost = mark([{"id": 2, "raw": rewrite}, {"id": 1, "raw": before}])
    assert "removed_by_editor" not in lost and lost["lost_in_rewrite"]["revision"] == 2
    removed = mark([{"id": 2, "raw": f"<p>{WORDS}</p>"}, {"id": 1, "raw": before}])
    assert removed["removed_by_editor"] == "control-x" and removed["removal_checked"] == "control-x"
    assert "removed_by_editor" not in mark([{"id": 1, "raw": before}])  # revision lag: decide later
    assert mark([], wp=False)["removed_by_editor"] == "control-x"  # no client: the conservative answer


def test_deadline_sweep_settles_pages_refreshed_inside_the_window():
    import time
    now = time.time()
    iso = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")
    fresh = {**json.loads(json.dumps(REC)), "confirmed_at": iso(now - 3600)}
    stale = {**fresh, "confirmed_at": iso(now - 23 * 3600)}
    assert products.deadline_resolved(fresh, box([A, B, C]), now)            # rebuilt by refresh-boxes
    assert not products.deadline_resolved(stale, box([A, B, C]), now)        # still due: stays listed
    assert not products.deadline_resolved(fresh, box([A, B]), now)           # live shows other products
    assert not products.deadline_resolved(None, box([A, B, C]), now)
    assert not products.deadline_resolved({**fresh, "fallback": "r"}, box([A, B, C]), now)
    assert products.deadline_resolved(stale, "", now)                        # no engine box: nothing expires


def test_confirm_only_flag_is_registered():
    from ace import cli
    import inspect
    src = inspect.getsource(cli.cmd_refresh_boxes)
    assert 'getattr(args, "confirm_only", False)' in src and "nothing saved" in src
    wf = open(".github/workflows/expiry-guard.yml", encoding="utf-8").read()
    # the confirmation runs before the sweep, may fail without stopping it, and the sweep is unchanged
    assert wf.index("refresh-boxes --confirm-only --apply") < wf.index("expire-boxes --apply")
    assert "continue-on-error: true\n        timeout-minutes: 15" in wf


def test_restore_waits_for_demand_without_starving_the_site(capsys):
    """12-19: pages the planner gives no box (box_needs_demand: not indexed, no visits) took 6 of
    mysticaldigits.com's 10 restore places on every run, so the site's other lost boxes never went back."""
    from ace import cli
    site = SimpleNamespace(domain="s.com")
    rows = [SimpleNamespace(site=site, page=SimpleNamespace(url=f"https://s.com/p{i:02}/", has_box=False),
                            index=None, visits=0.0, amazon_clicks=0.0, bing=None) for i in range(15)]
    for r in rows[6:]:
        r.index = {"verdict": "PASS"}
    cfg = SimpleNamespace(box_needs_demand=True)
    ready = cli._restore_rows(cfg, rows)
    assert ready == rows[6:6 + integrity.RESTORE_MAX_PER_SITE]  # the cap counts only pages that can go back
    assert "6 page(s) wait for search demand" in capsys.readouterr().out
    assert cli._restore_rows(SimpleNamespace(box_needs_demand=False), rows) == rows[:integrity.RESTORE_MAX_PER_SITE]
    reg = {u: {"site": "s.com"} for u in "abc"}
    lost = {u: {"class": integrity.LOST, "quiet": True} for u in "abc"}
    assert integrity.restorable(reg, lost, cap=None) == ["a", "b", "c"] and integrity.restorable(reg, lost, cap=2) == ["a", "b"]
