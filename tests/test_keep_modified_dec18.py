"""2026-12-18: one post that moves its date must not stop a site whose helper keeps every other date.

Run 50249280197: gearuptofit.com kept the modified date on 170 saves in a row, then
review/brooks-glycerin-flex moved (as it had on every save since 12-16) and the other 119 box restores
of the site waited a day. Now a moved date after quiet.PROVEN_KEEPS kept ones is that post's fault: the
post waits quiet.MOVER_DAYS (deadline work still goes out) and the site's saves go on. An early moved
date, or a second one, still stops the site. No network."""
import json
from datetime import date, timedelta

from ace import fixer, quiet
from tests.test_keep_modified_dec17 import BODY, DOMAIN, STORED, KMWP, _refresh_only, _row, _run, _state

MOVED = "2026-12-18T08:22:48"


class PostWP(KMWP):
    """Every post keeps its date except the paths in `movers`."""
    def __init__(self, movers=()):
        super().__init__()
        self.movers, self.ids = set(movers), {}
        self.current = None

    def find(self, url, title=""):
        self.current = url
        pid = self.ids.setdefault(url, 1000 + len(self.ids))
        return {"kind": "posts", "id": pid, "link": url, "modified": STORED, "raw": BODY}

    def save(self, kind, post_id, content, keep_modified=False):
        out = super().save(kind, post_id, content, keep_modified)
        if any(self.current.endswith(m) for m in self.movers):
            self.last_modified = MOVED
        return out


def _rows(n, mover_at=None, mover="/mover/"):
    rows = [_row(f"/p{i}/", (), has_box=True) for i in range(n)]
    if mover_at is not None:
        rows.insert(mover_at, _row(mover, (), has_box=True))
    return rows


def _movers(tmp_path):
    return quiet.load_movers(tmp_path / quiet.MOVERS)


def test_one_post_that_moves_after_proven_keeps_waits_alone_and_the_site_goes_on(tmp_path, monkeypatch):
    k = quiet.PROVEN_KEEPS
    wp = PostWP(movers=["/mover/"])
    acts = _run(tmp_path, wp, _rows(k + 5, mover_at=k), **_refresh_only(monkeypatch))
    assert len(wp.saved) == k + 6 and not any(a.status == quiet.HELD_KEEP_MODIFIED for a in acts)
    st = _state(tmp_path)
    assert st["state"] == "ok" and st["moved"] == 1 and st["kept"] == k + 5 and st["post_moved"].endswith("/mover/")
    rec = _movers(tmp_path)[DOMAIN][str(wp.ids[f"https://{DOMAIN}/mover/"])]
    assert rec["url"].endswith("/mover/") and rec["before"] == STORED and rec["after"] == MOVED
    # The next run: that post's optional save waits; every other page saves.
    wp2 = PostWP()
    wp2.ids = dict(wp.ids)
    acts2 = _run(tmp_path, wp2, _rows(3, mover_at=1), name="r2", **_refresh_only(monkeypatch))
    held = [a for a in acts2 if a.status == quiet.HELD_KEEP_MODIFIED]
    assert len(held) == 1 and held[0].row.page.url.endswith("/mover/") and "optional saves wait" in held[0].detail
    assert len(wp2.saved) == 3


def test_a_moved_date_before_the_helper_proved_itself_still_stops_the_site(tmp_path, monkeypatch):
    wp = PostWP(movers=["/mover/"])
    acts = _run(tmp_path, wp, _rows(4, mover_at=2), **_refresh_only(monkeypatch))
    assert len(wp.saved) == 3 and [a.status for a in acts[3:]] == [quiet.HELD_KEEP_MODIFIED] * 2
    assert _state(tmp_path)["state"] == "date_moved" and _movers(tmp_path) == {}


def test_a_second_moved_date_in_the_run_stops_the_site(tmp_path, monkeypatch):
    k = quiet.PROVEN_KEEPS
    wp = PostWP(movers=["/mover/", "/mover2/"])
    rows = _rows(k + 3, mover_at=k)
    rows.insert(k + 2, _row("/mover2/", (), has_box=True))
    acts = _run(tmp_path, wp, rows, **_refresh_only(monkeypatch))
    st = _state(tmp_path)
    assert st["state"] == "date_moved" and st["moved"] == 2 and "/mover2/" in st["reason"]
    assert all(a.status == quiet.HELD_KEEP_MODIFIED for a in acts[k + 3:])
    assert list(_movers(tmp_path)[DOMAIN].values())[0]["url"].endswith("/mover/")


def test_deadline_work_on_a_waiting_post_still_goes_out(tmp_path):
    wp = PostWP()
    url = f"https://{DOMAIN}/mover/"
    wp.ids[url] = 77
    quiet.add_mover(tmp_path / quiet.MOVERS, DOMAIN, 77, url, "r0", STORED, MOVED)
    [a] = _run(tmp_path, wp, [_row("/mover/")])   # a compliance fix (rel): Amazon's agreement, never waits
    assert a.status != quiet.HELD_KEEP_MODIFIED and wp.flags == [True]


def test_the_wait_ends_after_mover_days():
    movers = {DOMAIN: {"7": {"url": "u", "day": "2026-12-01", "before": STORED, "after": MOVED}}}
    assert quiet.mover_hold(movers, DOMAIN, 7, date(2026, 12, 18))
    assert quiet.mover_hold(movers, DOMAIN, 7, date(2026, 12, 1) + timedelta(days=quiet.MOVER_DAYS)) == ""
    assert quiet.mover_hold(movers, DOMAIN, 8, date(2026, 12, 18)) == "" and quiet.mover_hold({}, "x", 1) == ""


def test_an_unreadable_movers_file_holds_nothing(tmp_path):
    p = tmp_path / "m.json"
    p.write_text("{not json")
    assert quiet.load_movers(p) == {}
    p.write_text(json.dumps([1, 2]))
    assert quiet.load_movers(p) == {}


def test_two_runs_recording_movers_at_once_both_survive_the_push(tmp_path):
    """The daily refresh and the expiry guard both save boxes: their records merge by site and post."""
    from tests.test_fix_ci import ROOT, _git, _push, _remote_and_clones
    remote, (one, two) = _remote_and_clones(tmp_path)
    for clone, pid in ((one, 1), (two, 2)):
        quiet.add_mover(clone / quiet.MOVERS, DOMAIN, pid, f"https://{DOMAIN}/{pid}/", clone.name, STORED, MOVED)
    assert _push(one, ROOT, "data").returncode == 0
    second = _push(two, ROOT, "data")
    assert second.returncode == 0, second.stderr
    check = tmp_path / "check"
    _git(tmp_path, "clone", "-q", str(remote), str(check))
    assert set(quiet.load_movers(check / quiet.MOVERS)[DOMAIN]) == {"1", "2"}


def test_a_few_movers_among_many_kept_dates_each_wait_alone(tmp_path, monkeypatch):
    """gearuptofit.com, 12-17/12-18: the same handful of posts moved in two runs, ~2% of the saves."""
    k = 2 * quiet.MOVER_RATE
    wp = PostWP(movers=["/mover/", "/mover2/"])
    rows = _rows(k + 4, mover_at=k)
    rows.insert(k + 2, _row("/mover2/", (), has_box=True))
    acts = _run(tmp_path, wp, rows, **_refresh_only(monkeypatch))
    st = _state(tmp_path)
    assert st["state"] == "ok" and st["moved"] == 2 and st["post_moves"] == 2
    assert not any(a.status == quiet.HELD_KEEP_MODIFIED for a in acts) and len(_movers(tmp_path)[DOMAIN]) == 2


def test_moved_dates_above_the_rate_still_stop_the_site(tmp_path, monkeypatch):
    k = quiet.MOVER_RATE + 1   # one post may be blamed; the second moved date stops the site
    wp = PostWP(movers=["/mover/", "/mover2/"])
    rows = _rows(k + 3, mover_at=k)
    rows.insert(k + 1, _row("/mover2/", (), has_box=True))
    acts = _run(tmp_path, wp, rows, **_refresh_only(monkeypatch))
    assert _state(tmp_path)["state"] == "date_moved" and acts[-1].status == quiet.HELD_KEEP_MODIFIED


class RewritingWP(PostWP):
    """Link Whisper on gearuptogrow.com: on a mover's save the plugin adds its keyword link and re-saves the
    post outside the helper, so WordPress stores another body and a new date."""
    def save(self, kind, post_id, content, keep_modified=False):
        out = super().save(kind, post_id, content, keep_modified)
        if any(self.current.endswith(m) for m in self.movers):
            return out + '<a class="wpil_keyword_link" href="https://example.com/">Ex</a>'
        return out


def test_a_post_a_plugin_rewrote_on_the_save_waits_alone_at_once(tmp_path, monkeypatch):
    wp = RewritingWP(movers=["/mover/"])
    acts = _run(tmp_path, wp, _rows(3, mover_at=0), **_refresh_only(monkeypatch))   # the first save of the run
    st = _state(tmp_path)
    assert st["state"] == "ok" and st["moved"] == 1 and st["kept"] == 3 and len(wp.saved) == 4
    assert not any(a.status == quiet.HELD_KEEP_MODIFIED for a in acts) and len(_movers(tmp_path)[DOMAIN]) == 1


def test_more_rewritten_movers_than_rewrite_max_stop_the_site(tmp_path, monkeypatch):
    n = quiet.REWRITE_MAX + 1
    wp = RewritingWP(movers=[f"/m{i}/" for i in range(n)])
    rows = [_row(f"/m{i}/", (), has_box=True) for i in range(n)] + _rows(2)
    acts = _run(tmp_path, wp, rows, **_refresh_only(monkeypatch))
    st = _state(tmp_path)
    assert st["state"] == "date_moved" and len(_movers(tmp_path)[DOMAIN]) == quiet.REWRITE_MAX
    assert [a.status for a in acts[n:]] == [quiet.HELD_KEEP_MODIFIED] * 2


def test_an_early_moved_date_stored_as_sent_still_stops_the_site(tmp_path, monkeypatch):
    wp = PostWP(movers=["/mover/"])
    _run(tmp_path, wp, _rows(3, mover_at=0), **_refresh_only(monkeypatch))
    assert _state(tmp_path)["state"] == "date_moved" and _movers(tmp_path) == {}
