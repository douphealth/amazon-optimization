"""Regression tests for the fifth sweep of the data pipeline. Everything here is offline."""
import json
from datetime import date

from ace import ga4
from ace.config import Site
from tests.test_engine import _Resp


# ---------- a failed GA4 property must not fall back to an empty one ----------

class _Session:
    def get(self, url, params=None, timeout=None):
        return _Resp({"accountSummaries": []})


def _page(url, **kw):
    return type("P", (), {"text": "gtag('config', 'G-ABCDEF12');"})()


def _empty():
    return {"sessions": [], "amazon_clicks": [], "sources": [], "daily": [],
            "totals": {"sessions": 0, "engaged_sessions": 0, "organic_sessions": 0}}


def _seed(folder):
    folder.mkdir(parents=True)
    old = {"property": "1", "pulled": "2026-11-20", "sessions": 50, "organic_sessions": 9, "page_weekly": {"2026-W40": 1}}
    (folder / "meta.json").write_text(json.dumps(old))
    (folder / "sessions.csv").write_text("page,sessions,engaged_sessions\n/a/,5,3\n")
    (folder / "page_weekly.csv").write_text("week,page,amazon_clicks\n2026-W45,/a/,4\n")
    return old


def _pull(tmp_path, monkeypatch, props, raising):
    calls = []

    def pull_property(session, pid, domain, start, end):
        if pid in raising:
            raise RuntimeError("503 backend")
        return _empty()

    monkeypatch.setattr(ga4, "pull_property", pull_property)
    monkeypatch.setattr(ga4, "pull_page_weekly", lambda *a, **k: calls.append(a) or [])
    monkeypatch.setattr(ga4.weekly, "merge", lambda *a, **k: calls.append(("merge", a)))
    logged = []
    site = Site(domain="example.com", name="Example", ga4_properties=props)
    out = ga4.pull([site], root=tmp_path, session=_Session(), today=date(2026, 12, 1), log=logged.append, get=_page)
    return out, logged, calls


def test_a_ga4_property_that_raised_is_not_replaced_by_an_empty_one(tmp_path, monkeypatch):
    for props in (["1", "2"], ["2", "1"]):  # the order of the two properties does not matter
        root = tmp_path / "-".join(props)
        folder = root / "example.com"
        old = _seed(folder)
        sessions, weekly_rows = (folder / "sessions.csv").read_text(), (folder / "page_weekly.csv").read_text()
        out, logged, calls = _pull(root, monkeypatch, props, raising={"1"})
        assert out["example.com"]["failed"] is True
        assert len(logged) == 1 and "Analytics pull failed" in logged[0] and "property 1: 503" in logged[0]
        assert json.loads((folder / "meta.json").read_text()) == old
        assert (folder / "sessions.csv").read_text() == sessions
        assert (folder / "page_weekly.csv").read_text() == weekly_rows
        assert calls == []  # neither the weekly series nor its merge ran


def test_a_ga4_pull_where_every_property_answered_with_no_visits_still_writes_the_zero_fallback(tmp_path, monkeypatch):
    folder = tmp_path / "example.com"
    _seed(folder)
    out, logged, _ = _pull(tmp_path, monkeypatch, ["1", "2"], raising=set())
    meta = json.loads((folder / "meta.json").read_text())
    assert "failed" not in out["example.com"] and " failed" not in logged[0]
    assert meta["property"] == "1" and meta["sessions"] == 0 and meta["pulled"] == "2026-12-01"
