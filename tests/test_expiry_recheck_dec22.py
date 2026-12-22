"""12-22: the expiry sweep swapped a box for the fallback, looked at the page seconds later, got the copy the
5-minute edge cache still held, and failed the run. It now looks again after the cache had time to expire, and
still fails for a page that keeps showing expiring content."""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from ace import cli, fixer, locks, products, verification

URL = "https://gearuptofit.com/nutrition/some-page/"
ASIN = "B08KD2VYYX"
FULL = f'<div class="ace-box" data-ace-box="2" data-asins="{ASIN}">box</div><!-- /ace-box -->'


@pytest.fixture
def sweep(tmp_path, monkeypatch):
    """Runs the sweep with one due box. `pages` is what each look at the live page returns: HTML, or None when
    it does not load. Returns (error or None, seconds waited, looks taken, deadline-health.json)."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data/products").mkdir(parents=True)
    old = (datetime.now(timezone.utc) - timedelta(hours=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rec = {"site": "gearuptofit.com", "asins": [ASIN], "sources": ["page"], "confirmed_at": old}
    site = SimpleNamespace(domain="gearuptofit.com", tags=["papalex-gutf-20"], name="GearUpToFit", user_agent="t")
    cfg = SimpleNamespace(site=lambda d: site, default_tag="", marketplace="www.amazon.com")
    monkeypatch.setattr(products, "load_registry", lambda *a: {URL: dict(rec)})
    monkeypatch.setattr(products, "render_fallback", lambda *a, **k: "fallback")
    monkeypatch.setattr(cli, "_picker", lambda *a, **k: SimpleNamespace(known={URL}, fallback={}))
    monkeypatch.setattr(fixer, "run", lambda *a, **k: [])
    monkeypatch.setattr(locks, "locker_from", lambda *a, **k: None)
    monkeypatch.setattr("ace.transform.find_box", lambda html: html)

    def run(pages, max_minutes=65):
        waited, looks = [], []

        def live(url, sc):
            html = pages[min(len(looks), len(pages) - 1)]
            looks.append(url)
            return SimpleNamespace(status=200 if html is not None else 0, final_url=url), html or ""
        monkeypatch.setattr(verification, "live_page", live)
        monkeypatch.setattr(time, "sleep", waited.append)
        error = None
        try:
            cli.cmd_expire_boxes(cfg, SimpleNamespace(site=None, apply=True, only_with_login=True, out=tmp_path, max_minutes=max_minutes))
        except SystemExit as exc:
            error = str(exc)
        return error, sum(waited), len(looks), json.loads((tmp_path / "data/products/deadline-health.json").read_text())
    return run


def test_a_cached_copy_that_expires_does_not_fail_the_run(sweep):
    error, waited, looks, health = sweep([FULL, FULL, "<p>no box</p>"])
    assert error is None and health["unresolved"] == {} and looks == 3
    assert waited == sum(cli.EXPIRY_RECHECKS[:2])  # stops looking once the page is settled


def test_a_page_that_keeps_the_old_box_still_fails(sweep):
    error, waited, looks, health = sweep([FULL])
    assert "1 pages still require live verification" in error and list(health["unresolved"]) == [URL]
    assert waited == sum(cli.EXPIRY_RECHECKS) > 300 and looks == len(cli.EXPIRY_RECHECKS) + 1


def test_nothing_waits_when_the_page_is_settled_or_does_not_load(sweep):
    assert sweep(["<p>no box</p>"])[:3] == (None, 0, 1)
    error, waited, looks, health = sweep([None])
    assert error and (waited, looks) == (0, 1) and list(health["unresolved"]) == [URL]


def test_the_waits_stay_inside_the_run_s_time_budget(sweep):
    error, waited, _, _ = sweep([FULL], max_minutes=0.5)
    assert error and waited == 0


def test_the_daily_run_records_health_after_the_guard_is_re_judged():
    """data/health.json said GearUpToFit's guard was open three seconds before `ace lift` closed it."""
    root = Path(__file__).resolve().parents[1]
    jobs = yaml.safe_load((root / ".github/workflows/daily-boxes.yml").read_text(encoding="utf-8"))["jobs"]
    steps = next(j["steps"] for j in jobs.values() if any(s.get("id") == "health" for s in j.get("steps", [])))
    runs = [s.get("run", "") for s in steps]
    at = lambda text: next(i for i, r in enumerate(runs) if text in r)
    assert at("ace refresh-boxes --apply") < at("ace lift") < at("ace health") < at("ace alerts") < at("tools/push.sh")
    assert steps[at("ace health")]["if"] == "${{ always() }}"
