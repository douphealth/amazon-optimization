"""Verify the registered display values, never rewrite a post to refresh a date.

Only the original source timestamps of complete, matching records move forward.
No response body, title, image URL, product link or credential is persisted here.
"""
from __future__ import annotations

import json
import math
import re
import time
from collections import Counter, defaultdict
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import amazon, ledger, products, safeio
from .fixer import locked

CHECK_AFTER = 8 * 3600
MAX_BATCHES = 120
HEALTH = Path("data/products/deadline-health.json")


def _flagged(rec):
    return any(rec.get(k) for k in ("withdrawn_by_plan", "removed_by_editor", "fallback"))


def _tag(cfg, url, rec):
    site = cfg.site(rec["site"])
    page = urlsplit(url)
    if (not site.wordpress or page.scheme != "https" or page.netloc not in (site.domain, "www." + site.domain)
            or not page.path.strip("/") or page.query or page.fragment):
        raise ValueError("registry/site mismatch")
    tag = (site.tags or [cfg.default_tag])[0]
    ids = rec["asins"]
    if (not tag or not isinstance(ids, list) or not 1 <= len(ids) <= products.MAX_PRODUCTS
            or not all(isinstance(a, str) and re.fullmatch(r"[A-Z0-9]{10}", a) for a in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError("registry products")
    for field in ("name_fp", "image_fp"):
        fp = rec.get(field)
        if not isinstance(fp, list) or len(fp) != len(ids) or not all(
                isinstance(x, str) and re.fullmatch(r"[a-f0-9]{12}", x) for x in fp):
            raise ValueError("incomplete fingerprints")
    if "link_fp" in rec:
        links = rec["link_fp"]
        if not isinstance(links, list) or len(links) != len(ids) or not all(links):
            raise ValueError("incomplete destination fingerprints")
    return tag


def _review(cfg, rec, tag, live, started, now):
    """Match the exact registered name/image hashes and ASIN/tag destination, not price or sales."""
    oldest = now
    for i, asin in enumerate(rec["asins"]):
        item = live.get((tag, asin))
        if asin in cfg.blocked_asins:
            return "blocked product", 0
        if not item or item.asin != asin or not item.title or not item.url or not item.image:
            return "incomplete product data", 0
        if item.availability != "available" or not item.available:
            return "availability changed or unknown", 0
        if not (isinstance(item.fetched_at, (int, float)) and math.isfinite(item.fetched_at)
                and started <= item.fetched_at <= now and now - item.fetched_at < amazon.OFFERS_TTL):
            return "source timestamp not fresh", 0
        try:
            link, image = urlsplit(item.url), urlsplit(item.image)
            if (link.scheme != "https" or link.netloc.lower() != cfg.marketplace.lower()
                    or parse_qs(link.query).get("tag") != [tag]
                    or not re.search(r"/(?:dp|gp/product)/" + re.escape(asin) + r"(?:/|$)", link.path)
                    or image.scheme != "https" or image.netloc.lower() not in
                    {"m.media-amazon.com", "images-na.ssl-images-amazon.com"}):
                return "product destination needs review", 0
        except ValueError:
            return "invalid destination", 0
        if "link_fp" in rec and rec["link_fp"][i] != products.fingerprint(item.url):
            return "published destination changed", 0
        if (rec["image_fp"][i] != products.fingerprint(item.image)
                or rec["name_fp"][i] != products.fingerprint(products.display_name(item))):
            return "displayed product changed", 0
        oldest = min(oldest, item.fetched_at)
    return "", oldest


def verify(cfg, client, *, registry=None, health=HEALTH, clock=time.time,
           image_check=products.image_loads, max_batches=MAX_BATCHES, max_minutes=60):
    """Read each unique tag/ASIN once. A failed batch never implies a product was removed."""
    if not math.isfinite(max_minutes) or not 0 < max_minutes <= 65:
        raise ValueError("product verification budget must be positive and at most 65 minutes")
    registry = registry or products.REGISTRY
    started = clock()
    snapshot = products.load_registry(registry)
    if not registry.is_file() or not isinstance(snapshot, dict) or not snapshot:
        raise ValueError("missing or empty product registry; no freshness conclusions")
    pending, candidates = {}, {}
    batches = defaultdict(dict)
    for url, rec in snapshot.items():
        if not isinstance(rec, dict):
            pending[url] = "invalid registry record"
            continue
        if _flagged(rec):
            continue
        try:
            tag = _tag(cfg, url, rec)
            if rec.get("confirmed_at"):
                stamp = datetime.fromisoformat(str(rec["confirmed_at"]).replace("Z", "+00:00"))
                if not stamp.tzinfo:
                    raise ValueError("ambiguous timestamp")
                stamp = stamp.timestamp()
            else:
                stamp = 0  # date-only legacy records need direct source verification
            if stamp > started:
                pending[url] = "future registry timestamp"
                continue
            if stamp > 0 and started - stamp < CHECK_AFTER:
                continue
            candidates[url] = tag
            for asin in rec["asins"]:
                batches[tag][asin] = min(stamp, batches[tag].get(asin, stamp))
        except (KeyError, ValueError, TypeError, IndexError, AttributeError, OverflowError):
            pending[url] = "invalid registry data"
    live = {}
    attempted = 0
    work = []
    for tag, stamps in batches.items():
        ids = sorted(stamps, key=lambda a: (stamps[a], a))
        for i in range(0, len(ids), 10):
            work.append((stamps[ids[i]], tag, ids[i:i+10]))
    until = started + max_minutes * 60
    for _, tag, batch in sorted(work):
        if client is None or client.broken or attempted >= min(max_batches, MAX_BATCHES) or clock() >= until:
            break
        try:
            attempted += 1
            # Explicitly bypass resource caches. _item() reports the oldest display part.
            fetched = client.get_items(batch, tag, max_age=0)
            for asin in batch:
                if asin in fetched:
                    live[tag, asin] = fetched[asin]
        except amazon.AmazonError:
            continue  # the client owns the quota/breaker; never reset the breaker
    matching = {}
    images = set()
    for url, tag in candidates.items():
        rec = snapshot[url]
        try:
            reason, when = _review(cfg, rec, tag, live, started, clock())
        except (ValueError, KeyError, TypeError, AttributeError, IndexError):
            reason, when = "invalid product response", 0
        if reason:
            pending[url] = reason if client else "missing Creators API credentials"
        else:
            matching[url] = when
            images.update(live[tag, a].image for a in rec["asins"])

    def probe(image):
        if clock() >= until:
            return False
        try:
            return image_check(image) is True
        except Exception:
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        urls = sorted(images)
        reachable = dict(zip(urls, pool.map(probe, urls)))
    confirmed = legacy = 0
    with locked(registry):
        current = products.load_registry(registry)
        for url, when in matching.items():
            rec = snapshot[url]
            if current.get(url) != rec:
                pending[url] = "registry changed during verification"
            elif not all(reachable.get(live[candidates[url], a].image) for a in rec["asins"]):
                pending[url] = "image not verified"
            elif not 0 <= clock() - when < amazon.OFFERS_TTL:
                pending[url] = "verification took too long"
            else:
                ts = ledger.stamp(when)
                current[url].update(confirmed_at=ts, checked=ts[:10])
                confirmed += 1
                legacy += int("link_fp" not in rec)
        if confirmed:
            products.save_registry(current, registry)
        now = clock()
        due = {u for u, r in current.items() if not isinstance(r, dict) or products.deadline_due(r, now)}
        for url in due:
            pending.setdefault(url, "deadline approaching; review or suppress expired product content")
        result = {"checked": ledger.stamp(now), "mode": "source-verification-only", "due": len(due),
                  "legacy_link_fingerprint_missing": legacy, "live_html_checked": False,
                  "verified": confirmed, "candidates": len(candidates), "requests": attempted,
                  "unique_products": sum(map(len, batches.values())), "images": len(images),
                  "reasons": dict(Counter(pending.values())), "unresolved": pending}
        safeio.write_text(health, json.dumps(result, indent=2, sort_keys=True) + "\n")
    return result
