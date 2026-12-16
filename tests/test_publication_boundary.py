"""Offline contracts for the publishing boundary, revalidation and the shortlist."""
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

from ace import amazon, cli, config, editorial, freshness, guard, ledger, locks, products, writegate
from ace.wp import WordPress

URL = "https://example.com/boots/"
ASIN = "B000000001"
NOW = datetime(2026, 12, 16, 8, tzinfo=timezone.utc)
T = NOW.timestamp()
TAG = "test-20"
ITEM = amazon.Item(asin=ASIN, url=f"https://www.amazon.com/dp/{ASIN}?tag={TAG}",
                   title="Walking boots", image="https://m.media-amazon.com/boot.jpg",
                   available=True, availability="available", fetched_at=T)


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("sites.yaml").write_text("account_tag_prefix: test\nmarketplace: www.amazon.com\n"
                                  "sites:\n  - domain: example.com\n    name: Example\n    tags: [test-20]\n")
    for key in ("ACE_ENABLE_SINGLE_WRITES", "GITHUB_ACTIONS", "ACE_LOCKS_URL",
                "AMAZON_CREATORS_CREDENTIAL_ID", "AMAZON_CREATORS_CREDENTIAL_SECRET"):
        monkeypatch.delenv(key, raising=False)
    return config.load()


def evidence(now=NOW):
    return {"generated": now.isoformat(), "lift_generated": now.isoformat(),
            "sites": {"example.com": {"state": "closed", "evidence": {"gsc": "fresh", "ga4": "measured"}}}}


def registered(**extra):
    return {"site": "example.com", "asins": [ASIN], "confirmed_at": ledger.stamp(T-18*3600),
            "image_fp": [products.fingerprint(ITEM.image)], "name_fp": [products.fingerprint(products.display_name(ITEM))],
            **extra}


class Source:
    broken = False

    def __init__(self, item=ITEM):
        self.item, self.calls = item, []

    def get_items(self, ids, tag, *, max_age):
        self.calls.append((ids, tag, max_age))
        return {ASIN: self.item} if self.item else {}


@pytest.mark.parametrize("command", ["fix", "rollback", "withdraw", "seo-copy", "submit", "refresh-boxes",
                                     "expire-boxes", "heal"])
def test_bulk_cannot_enter_any_publishing_command(project, monkeypatch, command):
    monkeypatch.setenv("ACE_ENABLE_SINGLE_WRITES", "1")
    for urls in ([[]] if command in writegate.PLAN_ONLY else [[], ["--url", URL, "--url", URL]]):
        with pytest.raises(SystemExit) as exc:
            cli.main([command, "--apply"] + urls)
        assert any(word in str(exc.value) for word in ("exactly one", "bulk apply"))
    assert not Path("data").exists()


def test_single_closed_by_default_and_cannot_be_unlocked_by_a_schedule(project, monkeypatch):
    monkeypatch.setenv("ACE_ALLOW_UNLOCKED_WRITES", "1")
    args = ["fix", "--apply", "--url", URL]
    with pytest.raises(SystemExit, match="disabled"):
        cli.main(args)
    monkeypatch.setenv("ACE_ENABLE_SINGLE_WRITES", "1")
    with pytest.raises(SystemExit, match="budget"):
        cli.main(args)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    with pytest.raises(SystemExit, match="Control"):
        cli.main(args)


def test_one_exact_target_one_attempt_even_when_save_times_out(project, monkeypatch, tmp_path):
    monkeypatch.setenv("ACE_ENABLE_SINGLE_WRITES", "1")
    monkeypatch.setenv("ACE_LOCKS_URL", (tmp_path / "budget").as_uri())
    monkeypatch.setattr(guard, "load", lambda: evidence(datetime.now(timezone.utc)))
    http = Mock(headers={})
    http.post.side_effect = TimeoutError()
    client = WordPress("example.com", "test", session=http)
    args = type("Args", (), dict(command="fix", apply=True, url=[URL], site=None))()
    with pytest.raises(writegate.Held):
        client.save("posts", 42, "not approved")
    with writegate.selected(project, args, cli.check_url):
        with pytest.raises(writegate.Held):
            client.save("posts", 42, "unresolved URL")
        client._match("posts", {"status": "publish", "link": URL, "id": 42, "modified": "1",
                                "content": {"raw": "prior"}}, URL)
        with pytest.raises(writegate.Held):
            client.save("posts", 43, "other")
        with pytest.raises(TimeoutError):
            client.save("posts", 42, "one")
        with pytest.raises(writegate.Held):
            client.save("posts", 42, "retry")
    with writegate.selected(project, args, cli.check_url):
        with pytest.raises(writegate.Held, match="portfolio"):
            client.save("posts", 42, "another job")
    assert http.post.call_count == 1
    assert http.post.call_args.kwargs["allow_redirects"] is False
    assert URL not in (tmp_path / "budget" / writegate.BUDGET).read_text()


def test_concurrent_budget_and_rolling_limits(tmp_path):
    store = locks.FileCAS(tmp_path)

    def try_write(i):
        try:
            writegate.reserve(store, f"{URL}{i}", "fix", T)
            return True
        except writegate.Held:
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(try_write, range(16)))
    assert sum(results) == 1
    prior = f"{URL}{results.index(True)}"
    writegate.reserve(store, "https://other.example/test", "withdraw", T + 86400)
    with pytest.raises(writegate.Held, match="28 days"):
        writegate.reserve(store, prior + "/", "rollback", T + 172800)
    writegate.reserve(store, prior, "fix", T + 28 * 86400)


def test_verification_deduplicates_without_posting_or_storing_product_data(project, monkeypatch):
    registry = {URL: registered(), URL+"other/": registered(), URL+"gone/": registered(removed_by_editor=True)}
    products.save_registry(registry)
    source = Source()
    monkeypatch.setattr(WordPress, "save", lambda *a, **k: pytest.fail("unexpected WordPress operation"))
    probe = Mock(return_value=True)
    result = freshness.verify(project, source, clock=lambda: T, image_check=probe)
    assert source.calls == [([ASIN], TAG, 0)] and probe.call_count == 1
    assert result["verified"] == 2 and result["due"] == 0 and not result["unresolved"]
    assert products.load_registry()[URL]["confirmed_at"] == ledger.stamp(T)
    assert products.load_registry()[URL+"gone/"] == registry[URL+"gone/"]
    for raw in (ITEM.title, ITEM.url, ITEM.image):
        assert raw not in freshness.HEALTH.read_text() + products.REGISTRY.read_text()
    assert freshness.verify(project, source, clock=lambda: T+3600, image_check=probe)["requests"] == 0


@pytest.mark.parametrize("item", [
    None, replace(ITEM, title="Replacement"), replace(ITEM, image=ITEM.image+"x"),
    replace(ITEM, url=ITEM.url.replace(TAG, "unexpected-20")), replace(ITEM, fetched_at=T-1),
    replace(ITEM, fetched_at=T+1), replace(ITEM, availability="unknown"),
    replace(ITEM, image="https://not-amazon.test/boot.jpg"), replace(ITEM, asin="B000000002"),
])
def test_unverified_values_never_extend_the_deadline(project, item):
    products.save_registry({URL: registered()})
    result = freshness.verify(project, Source(item), clock=lambda: T, image_check=lambda _: True)
    assert result["verified"] == 0 and result["due"] == 1 and URL in result["unresolved"]
    assert products.load_registry() == {URL: registered()}


def test_missing_credentials_failure_is_visible_without_fallback_writes(project):
    old = registered(confirmed_at="2001-01-01T10:00:00Z")
    products.save_registry({URL: old})
    with pytest.raises(SystemExit, match="incomplete"):
        cli.main(["verify-products"])
    assert products.load_registry() == {URL: old}
    assert json.loads(freshness.HEALTH.read_text())["due"] == 1
    assert not Path("data/edits.csv").exists()


def test_changed_during_verification_is_never_certified(project):
    products.save_registry({URL: registered()})

    def race(image):
        products.save_registry({URL: registered(image_fp=["a"*12])})
        return True

    result = freshness.verify(project, Source(), clock=lambda: T, image_check=race)
    assert result["verified"] == 0 and "registry changed" in result["unresolved"][URL]
    assert products.load_registry()[URL]["image_fp"] == ["a"*12]


def test_shortlist_has_real_demand_one_per_site_no_stale_or_repeated_edits(project):
    page = {"site": "example.com", "url": URL, "issues": "low_serp_ctr", "status": "200",
            "gsc_impressions": "60", "gsc_clicks": "3", "gsc_position": "11"}
    rows = [page, {**page, "url": URL+"other", "gsc_clicks": "6"}, {**page, "url": URL+"no", "issues": "noindex"},
            {**page, "url": URL+"unknown", "gsc_clicks": ""}, page, {**page, "url": URL+"recent"}]
    logs = [{"url": URL+"recent", "date": "2026-12-15", "change": c} for c in ("box_updated", "box_fallback")]
    report = editorial.build(project, "2026-12-14", rows, logs, doc=evidence(), now=NOW)
    assert [r["gsc_clicks"] for r in report["proposals"]] == [6]
    assert report["latest_edits"]["fallback_and_update"] == 1
    assert report["holds"]["28-day observation"] == 1
    assert report["holds"]["insufficient measured demand"] == 1
    assert not editorial.build(project, "2025-01-01", rows, [], doc=evidence(), now=NOW)["proposals"]
    assert not editorial.build(project, "2026-12-16", rows, [], doc={}, now=NOW)["proposals"]
    project.sites[0].edits_paused = True
    assert not editorial.build(project, "2026-12-16", rows, [], doc=evidence(), now=NOW)["proposals"]


def test_scheduled_jobs_have_no_site_write_permission_or_submission():
    workflows = Path(__file__).resolve().parents[1] / ".github" / "workflows"
    for filename in ("weekly-audit.yml", "daily-boxes.yml", "expiry-guard.yml"):
        text = (workflows / filename).read_text()
        assert "--apply" not in text and "WP_AUTH_" not in text and "INDEXNOW_KEY" not in text
        jobs = yaml.safe_load(text)["jobs"]
        commands = [s.get("run", "") for job in jobs.values() for s in job["steps"]]
        assert any("ace review " in c or "ace verify-products " in c for c in commands)
