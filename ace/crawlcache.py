"""Persistent page fingerprints for the incremental crawl (ace/crawl.py).

data/crawl/<domain>.json: {"version": 1, "runs": n, "pages": {url: {"lastmod", "fetched", "fp", "page"}}}
- lastmod: the sitemap <lastmod> when the page was fetched;
- fetched: the day it was fetched;
- fp: sha1 of the parsed page (what the engine reads from it, not the raw HTML, so a per-request
  nonce or cache-buster does not count as a change);
- page: the parsed page itself, reused while the page is unchanged.

The file holds only what the public page shows (links, tags, title): no analytics. One URL per line
with sorted keys, so git stores a week's change as a small delta.
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path

from .page import Link, Page

ROOT = Path("data/crawl")
ROTATION = 4      # 1 page in 4 is fetched each run whatever its lastmod: every page at least every 4 runs
FULL_DAYS = 28    # a cached copy older than this is fetched again
VERSION = 1


def load(domain: str, root: Path = ROOT) -> dict:
    try:
        doc = json.loads((Path(root) / f"{domain}.json").read_text(encoding="utf-8"))
        if doc.get("version") == VERSION and isinstance(doc.get("pages"), dict):
            return doc
    except (OSError, ValueError, AttributeError):
        pass
    return {"version": VERSION, "runs": 0, "pages": {}}


def save(domain: str, doc: dict, root: Path = ROOT) -> Path:
    path = Path(root) / f"{domain}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    doc["runs"] = int(doc.get("runs") or 0) + 1
    lines = [f'{{"version": {VERSION}, "runs": {doc["runs"]}, "pages": {{']
    items = sorted(doc["pages"].items())
    for i, (url, entry) in enumerate(items):
        lines.append(f"{json.dumps(url)}: {json.dumps(entry, sort_keys=True)}" + ("," if i < len(items) - 1 else ""))
    lines.append("}}")
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


# What a template change (theme, widget, snippet) would alter and the engine acts on. Word counts and
# the duplicate sketch are left out: dynamic blocks (related posts, counters) move them on some sites
# between two fetches of an unchanged post (measured 2026-12-09: micegoneguide, mysticaldigits).
DRIFT_FIELDS = ("status", "title", "canonical", "noindex", "links", "cloaked_links", "amazon_images", "disclosure",
                "affiliate_notice", "onelink", "onelink_ids", "native_ads", "native_ads_tags", "legacy_widgets",
                "script_problems", "seo_plugin", "has_box", "affiliate_links")
DRIFT_SHARE = 0.25    # a template change shows on most pages; one noisy page is not drift
DRIFT_MIN = 2


def fingerprint(page: Page) -> str:
    return hashlib.sha1(json.dumps(asdict(page), sort_keys=True).encode()).hexdigest()


def drift_fingerprint(page: Page | dict) -> str:
    d = page if isinstance(page, dict) else asdict(page)
    return hashlib.sha1(json.dumps({k: d.get(k) for k in DRIFT_FIELDS}, sort_keys=True).encode()).hexdigest()


def _slot(url: str) -> int:
    return int(hashlib.sha1(url.encode()).hexdigest()[:8], 16) % ROTATION


@dataclass
class Plan:
    fetch: list[str] = field(default_factory=list)
    why: dict[str, int] = field(default_factory=lambda: {"new": 0, "lastmod": 0, "old": 0, "rotation": 0, "full": 0})


def plan(cache: dict, urls: list[str], lastmods: dict[str, str], run: int | None = None, full: bool = False,
         today: date | None = None) -> Plan:
    """Which of `urls` to fetch this run, and why (each URL counted under its first reason)."""
    today = today or date.today()
    run = int(cache.get("runs") or 0) if run is None else run
    out = Plan()
    for url in urls:
        entry = cache["pages"].get(url)
        if full:
            reason = "full"
        elif not entry or not entry.get("page") or (not entry["page"].get("words") and not entry["page"].get("links")):
            reason = "new"  # empty cached 200s (pre-PR #20 bad reads) are never reused
        elif not lastmods.get(url) or lastmods.get(url) != entry.get("lastmod"):
            reason = "lastmod"
        elif _age(entry, today) > FULL_DAYS:
            reason = "old"
        elif _slot(url) == run % ROTATION:
            reason = "rotation"
        else:
            continue
        out.fetch.append(url)
        out.why[reason] += 1
    return out


def _age(entry: dict, today: date) -> int:
    try:
        return (today - date.fromisoformat(entry.get("fetched", ""))).days
    except ValueError:
        return 10 ** 6


def drifted(cache: dict, fetched: dict[str, Page], lastmods: dict[str, str]) -> list[str]:
    """Fetched pages WordPress calls unchanged (same lastmod) whose links, tags, widgets, robots or
    title changed: a theme, widget or snippet change, which never moves <lastmod>. Returned only when
    at least DRIFT_MIN pages and DRIFT_SHARE of the unchanged pages checked differ (else [])."""
    checked, out = 0, []
    for url, page in fetched.items():
        entry = cache["pages"].get(url)
        if not (entry and entry.get("page") and lastmods.get(url) and lastmods.get(url) == entry.get("lastmod")
                and page.status == 200):
            continue
        checked += 1
        if drift_fingerprint(entry["page"]) != drift_fingerprint(page):
            out.append(url)
    return out if len(out) >= DRIFT_MIN and len(out) >= DRIFT_SHARE * checked else []


def page(cache: dict, url: str) -> Page:
    raw = dict(cache["pages"][url]["page"])
    raw["links"] = [Link(**l) for l in raw.get("links", [])]
    known = set(Page.__dataclass_fields__)
    return Page(**{k: v for k, v in raw.items() if k in known})


def update(cache: dict, fetched: dict[str, Page], lastmods: dict[str, str], today: date | None = None) -> None:
    """Record each page that loaded; a failed fetch keeps the previous copy (and is fetched next run)."""
    day = (today or date.today()).isoformat()
    for url, p in fetched.items():
        if p.status == 200 and not p.error:
            cache["pages"][url] = {"lastmod": lastmods.get(url, ""), "fetched": day, "fp": fingerprint(p), "page": asdict(p)}
        elif url in cache["pages"]:
            cache["pages"][url]["lastmod"] = ""   # not confirmed this run: never reuse it without a fetch


def forget(cache: dict, urls: list[str]) -> None:
    """Drop pages no sitemap lists any more."""
    keep = set(urls)
    for url in [u for u in cache["pages"] if u not in keep]:
        del cache["pages"][url]
