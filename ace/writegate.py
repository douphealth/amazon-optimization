"""The last gate before an ACE WordPress POST. Shared across jobs, sites and commands."""
from __future__ import annotations

import hashlib
import math
import os
import re
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from urllib.parse import urlsplit

from . import config, guard, locks

WRITERS = frozenset({"fix", "withdraw", "rollback", "seo-copy"})
PLAN_ONLY = frozenset({"heal", "refresh-boxes", "expire-boxes"})
BUDGET = "policy/portfolio-v1.json"
INTERVAL = 24 * 3600
COOLDOWN = 28 * INTERVAL
_ACTIVE = ContextVar("ace_selected_write", default=None)


class Held(RuntimeError):
    """Refused before a POST. Never translate this into a successful change."""


def _digest(key):
    return hashlib.sha256(key.encode()).hexdigest()


def reserve(store, url, action, now):
    """Reserve before sending. Ambiguous results spend the slot; there is no blind retry."""
    if store is None or not math.isfinite(now) or now <= 0:
        raise Held("no shared write budget")
    key = _digest(config.norm_url(url))
    try:
        state, version = store.read(BUDGET)
        if state is None and version is None:
            state = {"v": 1, "events": []}
        if (not isinstance(state, dict) or state.get("v") != 1
                or not isinstance(state.get("events"), list) or (version is not None and not state["events"])):
            raise Held("invalid shared write budget")
        recent = []
        for event in state["events"]:
            at = event["at"]
            if (not isinstance(at, (int, float)) or not math.isfinite(at) or not 0 < at <= now
                    or not re.fullmatch(r"[a-f0-9]{64}", event["page"])):
                raise Held("invalid or future write reservation")
            if now - at < INTERVAL:
                raise Held("portfolio limit: one page per rolling 24 hours")
            if now - at < COOLDOWN:
                if event["page"] == key:
                    raise Held("page held for 28 days after a change")
                recent.append(event)
        recent.append({"at": now, "page": key, "action": action})
        if not store.write(BUDGET, {"v": 1, "events": recent}, version):
            raise Held("another run reserved the write slot")
    except Held:
        raise
    except Exception as exc:
        raise Held("write budget unavailable; no save") from exc


@dataclass
class Permit:
    url: str
    domain: str
    action: str
    target: tuple | None = None
    recovered: bool = False


@contextmanager
def selected(cfg, args, check_url):
    """Reject bulk calls before crawling, updating plans, taking page locks or sending submissions."""
    cmd = args.command
    if not args.apply or cmd not in WRITERS | PLAN_ONLY | {"submit"}:
        yield
        return
    if cmd in PLAN_ONLY:
        raise SystemExit(f"{cmd}: bulk apply is disabled; use verification and review one URL")
    raw = getattr(args, "url", None)
    urls = [raw] if isinstance(raw, str) else raw
    if not urls or len(urls) != 1 or check_url(cfg, urls[0]):
        raise SystemExit(f"{cmd}: live operation needs exactly one approved https --url")
    url = urls[0]
    parts = urlsplit(url)
    domain = parts.hostname.removeprefix("www.")
    site = cfg.site(domain)
    if (parts.query or parts.fragment or not parts.path.strip("/") or (args.site and args.site != [domain])
            or re.search(r"(^|/)\.{1,2}(/|$)|%2[fFeE]|%5[cC]|//", parts.path)):
        raise SystemExit(f"{cmd}: use the canonical article URL without a query or fragment")
    if cmd == "submit":
        yield
        return
    if not site.wordpress or (site.skip_fix and re.search(site.skip_fix, parts.path)):
        raise SystemExit(f"{cmd}: not an editable WordPress article")
    if os.getenv("ACE_ENABLE_SINGLE_WRITES") != "1":
        raise SystemExit(f"{cmd}: preview only; single-page writes are disabled")
    if os.getenv("GITHUB_ACTIONS") == "true" and (
        os.getenv("GITHUB_EVENT_NAME") != "workflow_dispatch"
        or os.getenv("GITHUB_REF") != "refs/heads/main"
        or not os.getenv("GITHUB_WORKFLOW_REF", "").endswith("/.github/workflows/control.yml@refs/heads/main")
    ):
        raise SystemExit(f"{cmd}: only the main-branch single-page Control is allowed in Actions")
    if locks.store_from() is None:
        raise SystemExit(f"{cmd}: no shared write budget configured")
    action = "seo-rollback" if cmd == "seo-copy" and args.rollback else cmd
    if action in ("fix", "seo-copy"):
        if config.pause_reason(site):
            raise SystemExit(f"{cmd}: owner paused optional edits on {domain}")
        doc = guard.load()
        row = doc.get("sites", {}).get(domain) or {}
        if (not guard.enabled(site) or guard.blocked(doc, domain) or row.get("state") != "closed"
                or not guard.evidence_ok(row.get("evidence"))):
            raise SystemExit(f"{cmd}: need a current, closed site guard with fresh evidence")
    token = _ACTIVE.set(Permit(url, domain, action))
    try:
        yield
    finally:
        _ACTIVE.reset(token)


def before_post(wp, kind, post_id, *, meta=False, recovery=False):
    """Require the selected URL to have resolved to this exact published post, never just a slug."""
    permit = _ACTIVE.get()
    if not permit or wp.domain != permit.domain or meta != (permit.action in ("seo-copy", "seo-rollback")):
        raise Held("no single-page approval for this write")
    target = (wp.domain, kind, post_id)
    if kind not in ("posts", "pages") or not isinstance(post_id, int) or post_id < 1:
        raise Held("invalid post identity")
    if recovery:
        # Only the existing in-transaction restoration of an intervening human edit, never a new page.
        if permit.target != target or permit.recovered or meta:
            raise Held("recovery outside the original target")
        permit.recovered = True
        return
    if permit.target is not None:
        raise Held("this request already spent its write slot")
    if wp.matched.get((kind, post_id)) != config.norm_url(permit.url):
        raise Held("the published post does not match the approved URL")
    store = locks.store_from()
    if os.getenv("GITHUB_ACTIONS") == "true" and not isinstance(store, locks.GitHubCAS):
        raise Held("Actions requires a shared GitHub lock store")
    reserve(store, permit.url, permit.action, time.time())
    permit.target = target
