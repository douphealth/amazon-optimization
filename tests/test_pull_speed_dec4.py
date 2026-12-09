"""2026-12-04: the weekly pull took 26 of 32 minutes, one site and one source at a time.
URL inspection now runs properties side by side under a per-property rate cap, Bing runs beside the
Google sources, and data files are replaced in one step."""
import json
import threading
import time
from datetime import date
from types import SimpleNamespace

import pytest

from ace import cli, gsc, safeio
from ace.config import Site


class _Resp:
    def __init__(self, payload=None, status=200, text=""):
        self._p, self.status_code, self.text = payload or {}, status, text
        self.ok = status < 400

    def json(self):
        return self._p

    def raise_for_status(self):
        pass


def _ok(url):
    return _Resp({"inspectionResult": {"indexStatusResult": {"verdict": "PASS", "coverageState": "Submitted and indexed"}}})


def _site(domain):
    return Site(domain=domain, name=domain, gsc_property=f"sc-domain:{domain}")


def _props(domains):
    return _Resp({"siteEntry": [{"siteUrl": f"sc-domain:{d}", "permissionLevel": "siteOwner"} for d in domains]})


def test_write_csv_keeps_the_old_file_when_the_write_fails(tmp_path):
    path = tmp_path / "pages.csv"
    safeio.write_csv(path, ["page"], [{"page": "old"}])

    def rows():
        yield {"page": "new"}
        raise RuntimeError("cancelled mid-write")

    with pytest.raises(RuntimeError):
        safeio.write_csv(path, ["page"], rows())
    assert path.read_text().splitlines() == ["page", "old"]      # never half a file
    assert [p.name for p in tmp_path.iterdir()] == ["pages.csv"]  # and no stray temporary file


def test_inspection_runs_properties_side_by_side_and_keeps_the_given_order(tmp_path):
    domains = ["a.com", "b.com", "c.com"]
    lock, live, peak = threading.Lock(), set(), [0]

    class Session:
        def get(self, url, **kw):
            return _props(domains)

        def post(self, url, json=None, timeout=None):
            host = json["siteUrl"]
            with lock:
                live.add(host)
                peak[0] = max(peak[0], len(live))
            time.sleep(0.05)
            with lock:
                live.discard(host)
            return _ok(json["inspectionUrl"])

    pairs = [(_site(d), [f"https://{d}/{i}/" for i in range(n)]) for d, n in zip(domains, (2, 6, 4))]
    done = gsc.inspect(pairs, root=tmp_path, session_factory=Session, today=date(2026, 12, 4), log=lambda *_: None)
    assert list(done.items()) == [("a.com", 2), ("b.com", 6), ("c.com", 4)]
    assert peak[0] >= 2  # more than one property in flight at once
    assert len(gsc.load_index("b.com", tmp_path)) == 6


def test_one_property_failing_does_not_stop_the_others(tmp_path, monkeypatch):
    real = gsc._inspect_site

    def flaky(site, *a, **k):
        if site.domain == "bad.com":
            raise RuntimeError("boom")
        return real(site, *a, **k)

    class Session:
        def get(self, url, **kw):
            return _props(["bad.com", "good.com"])

        def post(self, url, json=None, timeout=None):
            return _ok(json["inspectionUrl"])

    monkeypatch.setattr(gsc, "_inspect_site", flaky)
    logged = []
    done = gsc.inspect([(_site("bad.com"), ["https://bad.com/"]), (_site("good.com"), ["https://good.com/"])],
                       root=tmp_path, session_factory=Session, today=date(2026, 12, 4), log=logged.append)
    assert done == {"good.com": 1}
    assert any("bad.com" in m and "failed" in m for m in logged)


def test_a_per_minute_429_waits_and_retries_but_a_daily_one_stops_the_property(tmp_path, monkeypatch):
    waits = []
    monkeypatch.setattr(gsc.time, "sleep", waits.append)

    def run(first_429_text):
        calls = []

        class Session:
            def get(self, url, **kw):
                return _props(["x.com"])

            def post(self, url, json=None, timeout=None):
                calls.append(json["inspectionUrl"])
                if len(calls) == 1:
                    return _Resp(status=429, text=first_429_text)
                return _ok(json["inspectionUrl"])

        logged = []
        done = gsc.inspect([(_site("x.com"), ["https://x.com/1/"])], root=tmp_path / str(len(waits)), session_factory=Session,
                           today=date(2026, 12, 4), log=logged.append, workers=1)
        return done, calls, logged

    done, calls, logged = run("Quota exceeded for quota metric 'Queries' and limit 'Queries per minute' of service")
    assert done == {"x.com": 1} and len(calls) == 2 and waits == [gsc.INSPECT_MINUTE_WAITS[0]]
    assert not any("daily quota" in m for m in logged)
    done, calls, logged = run("Quota exceeded for quota metric 'Queries' and limit 'Queries per day'")
    assert done == {"x.com": 0} and len(calls) == 1
    assert any("daily quota reached" in m for m in logged)


def test_pace_never_starts_more_than_the_cap_in_a_minute():
    now, slept = [0.0], []

    def sleep(s):
        slept.append(s)
        now[0] += s

    pace = gsc._Pace(3, clock=lambda: now[0], sleep=sleep)
    for _ in range(3):
        pace.wait()
    assert slept == []          # under the cap: no waiting at all
    pace.wait()                 # the 4th call in the same minute waits for the window to move on
    assert sum(slept) == pytest.approx(60)
    gsc._Pace(0).wait()         # 0 = no cap


def _pull_args(tmp_path, sources=None):
    return SimpleNamespace(site=None, sources=sources, days=28, out=tmp_path / "out")


def test_pull_runs_bing_beside_the_google_sources_and_inspection_last(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.gcp, "available", lambda: True)
    monkeypatch.setattr(cli.bing, "available", lambda: True)
    monkeypatch.setattr(cli, "_inspection_targets", lambda cfg, args: [])
    order, bing_running, overlap = [], threading.Event(), []

    def bing_pull(sites, log=print):
        bing_running.set()
        time.sleep(0.2)
        bing_running.clear()
        order.append("bing")

    def gsc_pull(sites, days=28, log=print):
        time.sleep(0.05)
        overlap.append(bing_running.is_set())
        order.append("gsc")

    monkeypatch.setattr(cli.bing, "pull", bing_pull)
    monkeypatch.setattr(cli.gsc, "pull", gsc_pull)
    monkeypatch.setattr(cli.ga4, "pull", lambda sites, days=28, log=print: order.append("ga4"))
    monkeypatch.setattr(cli.gsc, "inspect", lambda targets, log=print, **_: order.append("inspect"))
    cli.cmd_pull(SimpleNamespace(sites=[]), _pull_args(tmp_path))
    assert overlap == [True]                                   # Search Console ran while Bing was still going
    assert [s for s in order if s != "bing"] == ["gsc", "ga4", "inspect"]
    status = json.loads((tmp_path / "data" / "pull-status.json").read_text())
    assert status["sources"] == {"gsc": "ok", "bing": "ok", "ga4": "ok", "inspect": "ok"}


def test_pull_records_a_failing_source_and_still_runs_the_rest(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.gcp, "available", lambda: True)
    monkeypatch.setattr(cli.bing, "available", lambda: True)
    monkeypatch.setattr(cli, "_inspection_targets", lambda cfg, args: [])
    ran = []

    def boom(sites, log=print):
        raise RuntimeError("Bing is down")

    monkeypatch.setattr(cli.bing, "pull", boom)
    monkeypatch.setattr(cli.gsc, "pull", lambda sites, days=28, log=print: ran.append("gsc"))
    monkeypatch.setattr(cli.ga4, "pull", lambda sites, days=28, log=print: ran.append("ga4"))
    monkeypatch.setattr(cli.gsc, "inspect", lambda targets, log=print, **_: ran.append("inspect"))
    with pytest.raises(SystemExit) as exc:
        cli.cmd_pull(SimpleNamespace(sites=[]), _pull_args(tmp_path))
    assert "bing" in str(exc.value) and ran == ["gsc", "ga4", "inspect"]
    status = json.loads((tmp_path / "data" / "pull-status.json").read_text())["sources"]
    assert status["bing"].startswith("problems: ") and status["gsc"] == status["inspect"] == "ok"


def test_pull_of_one_source_needs_no_second_lane(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.bing, "available", lambda: True)
    monkeypatch.setattr(cli.bing, "pull", lambda sites, log=print: None)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "pull-status.json").write_text(json.dumps({"sources": {"gsc": "ok"}}))
    cli.cmd_pull(SimpleNamespace(sites=[]), _pull_args(tmp_path, sources="bing"))
    assert json.loads((tmp_path / "data" / "pull-status.json").read_text())["sources"] == {"gsc": "ok", "bing": "ok"}
