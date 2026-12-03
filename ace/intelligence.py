"""Read-only revenue opportunity analysis of the existing audit snapshot.

Rates are transparent heuristics, not earnings forecasts. Missing metrics never count
as measured zero. The input report is not modified and no product content is emitted.
"""
from __future__ import annotations

from collections import defaultdict
from math import isfinite
from .score import expected_ctr

TRACKING = frozenset({"native_ads_foreign_tag", "foreign_tag", "untagged_link",
                      "other_site_tag", "short_link_untagged", "short_link_foreign_tag",
                      "affiliate_foreign_id", "onelink_config_mismatch"})
CATEGORIES = ("tracking", "ctr", "indexation", "outbound", "commercial")
PILLARS = ("tracking", "placement", "ctr", "indexation", "commercial")
EXCLUDED = {"noindex", "canonical_elsewhere", "redirects"}
LIMIT = 25


def numeric(value):
    """Return a nonnegative finite number or None, including for blank CSV cells."""
    if value is None or isinstance(value, bool) or value == "":
        return None
    try:
        result = float(value)
        return result if isfinite(result) and result >= 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def n(row, key):
    return numeric(row.get(key)) or 0


def flags(row):
    return set((row.get("issues") or "").split())


def ctr_opportunities(row):
    """Separate Google/Bing estimates; minimum 100 impressions, positions 1–12."""
    out = []
    for source, prefix in (("Google", "gsc"), ("Bing", "bing")):
        impressions, clicks, position = (numeric(row.get(prefix + "_" + k))
                                         for k in ("impressions", "clicks", "position"))
        if (impressions is None or clicks is None or position is None
                or impressions < 100 or clicks > impressions or not 1 <= position <= 12):
            continue
        target = impressions * expected_ctr(position)
        out.append({"source": source, "impressions": int(impressions), "clicks": int(clicks),
                    "position": round(position, 1), "target": round(target, 2),
                    "missed": round(max(0, target - clicks), 2)})
    return out


def ratio(good, total):
    return round(100 * good / total, 1) if total > 0 else None


def summarize(rows, sites, affiliates):
    # Use the existing inventory only when the source is present. Active status is
    # not evidence of recurring commissions or of conversion.
    inventory = (affiliates or {}).get("pages", {})
    stats = defaultdict(float)
    candidates = {k: [] for k in CATEGORIES}
    for row in rows:
        if n(row, "status") != 200 or not row.get("url"):
            continue
        url, domain = row["url"], row["site"]
        codes = flags(row)
        stats["loaded"] += 1
        search = n(row, "gsc_clicks") + n(row, "bing_clicks")
        sessions = numeric(row.get("ga_sessions"))
        events = numeric(row.get("ga_amazon_clicks"))
        demand = max(search, sessions or 0)
        links = n(row, "amazon_links")
        nonamazon = bool(inventory.get(url))
        commercially_relevant = bool(n(row, "commercial_intent"))
        tracking = sorted(codes & TRACKING)
        base = {"url": url, "site": domain}
        if links or nonamazon or n(row, "native_ads") or tracking:
            stats["tracking_total"] += 1
            if not tracking:
                stats["tracking_good"] += 1
        if tracking:
            stats["tracking_pages"] += 1
            if "native_ads_foreign_tag" in tracking:
                stats["widget_pages"] += 1
            candidates["tracking"].append({**base, "value": round(demand, 1), "codes": tracking,
                                           "detail": "Verify shared widget or link ID ownership; do not infer lost commissions."})
        depth = numeric(row.get("first_link_depth"))
        if links and depth is not None:
            stats["placement_total"] += 1
            stats["placement_good"] += int(depth < 0.30)
        ctr = ctr_opportunities(row)
        missed = sum(c["missed"] for c in ctr)
        for c in ctr:
            stats["ctr_target"] += c["target"]
            stats["ctr_good"] += min(c["target"], c["clicks"])
        if missed > 0:
            stats["ctr_pages"] += 1
            stats["ctr_clicks"] += missed
            candidates["ctr"].append({**base, "value": round(missed, 1), "sources": ctr,
                                      "detail": "Inspect actual queries and improve title and description for matching intent."})
        verdict = row.get("google_verdict")
        eligible = not (codes & EXCLUDED) and not any(c.startswith("http_") for c in codes)
        # A valid inspection and real demand are prerequisites; unknown verdicts are not failures.
        if eligible and (demand > 0 or (events or 0) > 0 or n(row, "bing_impressions") >= 20):
            if verdict in ("PASS", "FAIL", "NEUTRAL"):
                stats["indexation_total"] += 1
                stats["indexation_good"] += int(verdict == "PASS")
            if "demand_page_not_in_google" in codes and verdict in ("FAIL", "NEUTRAL"):
                stats["indexation_pages"] += 1
                stats["bing_clicks"] += n(row, "bing_clicks")
                candidates["indexation"].append({**base, "value": round(n(row, "bing_clicks"), 1),
                    "demand": round(demand, 1), "detail": "Check canonical, crawl and quality; link from relevant indexed hubs, then inspect in GSC."})
        meta = sites.get(domain, {})
        if (eligible and links and sessions is not None and sessions >= 20 and
                not (events or 0) and meta.get("has_ga") and not meta.get("ga_health")):
            stats["outbound_pages"] += 1
            candidates["outbound"].append({**base, "value": int(sessions), "events": events,
                "detail": "No positive Amazon event in report; validate event tracking before testing relevant CTAs."})
        if eligible and commercially_relevant and demand > 0:
            stats["commercial_total"] += 1
            stats["commercial_good"] += int(bool(links or nonamazon))
            if not links and not nonamazon:
                stats["commercial_pages"] += 1
                candidates["commercial"].append({**base, "value": round(demand, 1),
                    "detail": "Review search intent and inventory; add a suitable disclosed affiliate link only if helpful."})
    pillars = {k: {"score": ratio(stats[k + "_good"], stats[k + ("_target" if k == "ctr" else "_total")]),
                   "basis": round(stats[k + ("_target" if k == "ctr" else "_total")], 2)}
               for k in PILLARS}
    observed = [v["score"] for v in pillars.values() if v["score"] is not None]
    return {"score": round(sum(observed) / len(observed), 1) if observed else None,
            "pillars": pillars, "measured_pillars": len(observed),
            "counts": {k: int(stats[k + "_pages"]) for k in CATEGORIES},
            "widget_pages": int(stats["widget_pages"]), "ctr_clicks": round(stats["ctr_clicks"], 1),
            "bing_clicks": int(stats["bing_clicks"]), "loaded": int(stats["loaded"])}, candidates


def build(rows, sites, affiliates=None):
    grouped = defaultdict(list)
    for row in rows:
        grouped[row.get("site")].append(row)
    metadata = {s["domain"]: s for s in sites}
    overall, candidates = summarize(rows, metadata, affiliates)
    scorecards = []
    for domain in sorted(grouped):
        result, _ = summarize(grouped[domain], metadata, affiliates)
        scorecards.append({"domain": domain, **result})
    leaders = {}
    for key, entries in candidates.items():
        leaders[key] = sorted(entries, key=lambda e: (-e["value"], -e.get("demand", 0), e["url"]))[:LIMIT]
    programs = (affiliates or {}).get("programs", [])
    return {"version": 1, "portfolio": overall, "sites": scorecards, "leaders": leaders,
            "programs": {"active": sum(p.get("status") == "active" for p in programs),
                         "listed": len(programs), "inventory_available": affiliates is not None},
            "method": "Equal-weight mean of observed pillars; no missing pillar scored zero. CTR targets are assumptions, not promised clicks."}
