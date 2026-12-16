"""A small, evidence-first editorial queue. Planning never invokes a network client."""
from __future__ import annotations

import csv
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta
from urllib.parse import urlsplit

from . import config, guard, intelligence, ledger, products, safeio


def build(cfg, report, rows, edits, *, doc=None, now=None, plan=None):
    if plan is None:
        try:
            plan = products.load_plan()
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            plan = {}  # no reviewed product fit is not a reason to suggest an affiliate link
    now = now or datetime.now(timezone.utc)
    doc = guard.load() if doc is None else doc
    sites = {s.domain: s for s in cfg.sites}
    holds = Counter()
    touched = defaultdict(set)
    last = max((str(e.get("date", "")) for e in edits), default="")
    recent = set()
    for e in edits:
        key = config.norm_url(e.get("url") or "")
        if e.get("date") == last:
            touched[key].add(e.get("change"))
        if str(e.get("date", "")) >= (now.date() - timedelta(days=28)).isoformat():
            recent.add(key)
    best = {}
    seen = set()
    try:
        fresh = 0 <= (now.date() - datetime.fromisoformat(report).date()).days <= 10
    except (TypeError, ValueError):
        fresh = False
    reasons = {}
    for domain, site in sites.items():
        state = (doc.get("sites") or {}).get(domain) or {}
        if not isinstance(state, dict) or not isinstance(state.get("evidence"), dict):
            state = {}
        reasons[domain] = (
            "not a WordPress site" if not site.wordpress else
            "owner pause" if config.pause_reason(site) else
            "site guard open or disabled" if state.get("state") != "closed" or not guard.enabled(site) else
            "fresh evidence required" if guard.blocked(doc, domain, now) or not guard.evidence_ok(state.get("evidence")) else "")
    for r in rows:
        url, domain = r.get("url") or "", r.get("site")
        site = sites.get(domain)
        try:
            u = urlsplit(url)
        except ValueError:
            holds["invalid URL"] += 1
            continue
        if (not site or u.scheme != "https" or u.netloc not in (domain, "www." + domain) or u.query
                or u.fragment or not u.path.strip("/") or any(c.isspace() for c in url)):
            holds["invalid URL"] += 1
            continue
        key = config.norm_url(url)
        if key in seen:
            holds["duplicate URL"] += 1
            continue
        seen.add(key)
        codes = intelligence.flags(r)
        reason = "audit older than ten days or undated" if not fresh else reasons[domain]
        if not reason and (str(r.get("status")) != "200" or codes & {
            "noindex", "canonical_elsewhere", "redirects", "not_in_google",
            "demand_page_not_in_google", "near_duplicate", "google_verdict_outdated"
        } or (site.skip_fix and re.search(site.skip_fix, u.path))):
            reason = "review discovery or duplication first"
        if not reason and str(r.get("google_verdict") or "").upper() in {"FAIL", "PARTIAL", "ERROR"}:
            reason = "review discovery or duplication first"
        if not reason and key in recent:
            reason = "28-day observation"
        search = intelligence.search_metrics(r, "gsc")
        sessions = intelligence.numeric(r.get("ga_sessions"))
        clicks = intelligence.numeric(r.get("ga_amazon_clicks"))
        measured = max(search[1] if search else 0, sessions or 0, clicks or 0)
        if not reason and not measured and (not search or search[0] < 50):
            reason = "insufficient measured demand"
        if reason:
            holds[reason] += 1
            continue
        if codes & {"experience_claim", "no_disclosure", "missing_rel_sponsored", "untagged_link", "other_site_tag"}:
            priority = 3
            task = "Verify claims against first-hand evidence, disclosure, destination and ownership of the tracking ID."
            metric = "Documented claim and link checks; compare outbound clicks, not inferred revenue."
        elif codes & {"low_serp_ctr", "no_meta_description", "thin_content"}:
            priority = 2
            task = "Answer the leading search question with one worked example and a traceable source; check the search snippet."
            metric = "Compare organic clicks and CTR for the same query and position range."
        elif codes & {"no_amazon_links", "first_link_late", "first_link_very_late", "search_links_only"} and str(r.get("commercial_intent")) == "1":
            approved = plan.get(key)
            if (not approved or not approved.box or approved.withdrawn or not approved.picks
                    or config.norm_url(approved.url) != key):
                holds["no reviewed product fit"] += 1
                continue
            priority = 1
            task = "Compare two realistic alternatives, who should skip each, and evidence for the trade-off before adding any link."
            metric = "Compare outbound clicks per measured session; confirm earnings separately in Associates."
        else:
            holds["no specific intervention"] += 1
            continue
        item = {"url": url, "site": domain, "task": task, "metric": metric,
                "signals": sorted(codes), "gsc_clicks": search[1] if search else None,
                "impressions": search[0] if search else None, "sessions": sessions, "amazon_clicks": clicks,
                "position": search[2] if search and search[2] > 0 else None,
                "ctr_pct": round(100 * search[1] / search[0], 2) if search and search[0] else None}
        rank = (priority, measured, search[0] if search else 0, url)
        if domain not in best or rank > best[domain][0]:
            best[domain] = (rank, item)
    proposals = [v for _, v in sorted(best.values(), key=lambda p: p[0], reverse=True)[:3]]
    return {"mode": "review-only", "report": report, "proposals": proposals, "holds": dict(holds),
            "latest_edits": {"date": last, "pages": len(touched),
                             "fallback_and_update": sum({"box_fallback", "box_updated"} <= changes
                                                       for changes in touched.values())}}


def write(cfg, folder):
    with (folder / "pages.csv").open(newline="", encoding="utf-8") as f:
        result = build(cfg, folder.name, csv.DictReader(f), ledger.load())
    safeio.write_text(folder / "editorial-review.json", json.dumps(result, indent=2, allow_nan=False) + "\n")
    return result
