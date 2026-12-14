"""Read-only revenue opportunity analysis of the existing audit snapshot.

Rates are transparent heuristics, not earnings forecasts. Missing metrics never count as a
measured zero: every pillar and lever reports how many pages it could measure, and pages
without the metric are left out of both numerator and denominator. CTR targets come from the
portfolio's own observed CTR per position bucket (shrunk toward score.expected_ctr when a
bucket is thin, and never above the bucket's 95% upper bound). Affiliate clicks are modeled
only from a site's measured Amazon-click-per-session rate, and revenue only from measured
Associates earnings per click. The input report is not modified and no product content is
emitted.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import date
from math import isfinite, sqrt
from pathlib import Path
from urllib.parse import urlsplit

from .config import norm_url
from .score import expected_ctr

# Tracking findings in two classes. LOSS: the click may earn the owner nothing (no ID, or an ID
# outside the owner's account), so its measured Amazon clicks are "at stake". ATTRIBUTION: the click
# is credited to another tracking ID (usually another of the owner's), so no commission loss is
# established and its clicks never feed affiliate clicks or revenue.
TRACKING_LOSS = frozenset({"untagged_link", "foreign_tag", "native_ads_foreign_tag",
                           "short_link_untagged", "affiliate_foreign_id"})
TRACKING_ATTRIBUTION = frozenset({"other_site_tag", "native_ads_other_site_tag",
                                  "short_link_foreign_tag", "onelink_config_mismatch"})
TRACKING = TRACKING_LOSS | TRACKING_ATTRIBUTION
WIDGET_CODES = {"native_ads_foreign_tag": "widget_foreign_pages", "native_ads_other_site_tag": "widget_other_site_pages"}
ATTRIBUTION_ONLY = "Attribution only: clicks are credited to another tracking ID; no commission loss established"
CATEGORIES = ("tracking", "ctr", "indexation", "outbound", "commercial")
PILLARS = ("tracking", "placement", "ctr", "indexation", "commercial")
EXCLUDED = {"noindex", "canonical_elsewhere", "redirects"}
LIMIT = 25

# CTR calibration: page-level Search Console / Bing totals of the current report, pooled per
# source and position bucket across the portfolio.
SOURCES = (("Google", "gsc"), ("Bing", "bing"))
BUCKETS = ((1, 2, "1-1.9"), (2, 3, "2-2.9"), (3, 4, "3-3.9"), (4, 5, "4-4.9"),
           (5, 7, "5-6.9"), (7, 10, "7-9.9"), (10, 12, "10-12"))
MIN_PAGE_IMPRESSIONS = 100     # a page needs this many impressions before it gets a CTR target
MIN_BUCKET_IMPRESSIONS = 1000  # below this (or MIN_BUCKET_CLICKS) a bucket is thin
MIN_BUCKET_CLICKS = 10
PRIOR_WEIGHT = 1000            # pseudo-impressions of score.expected_ctr mixed into every bucket
Z = 1.96                       # 95% Wilson upper bound caps the target CTR

STALE_DAYS = 10                # same threshold as ace/health.py and the stale-data alert
LEVERS = {
    # effort/risk are fixed, documented judgements per lever; metric is what ace/lift.py compares
    "tracking": {"effort": "small", "risk": "medium", "metric": "amazon_clicks", "sources": ("audit",),
                 "risk_note": "Shared widget or tag settings affect many pages at once."},
    "ctr": {"effort": "small", "risk": "low", "metric": "search_clicks", "sources": ("gsc", "bing"),
            "risk_note": "Title and description changes can shift rankings; keep the page's intent."},
    "indexation": {"effort": "medium", "risk": "low", "metric": "search_clicks", "sources": ("inspect", "bing"),
                   "risk_note": "Canonical and internal-link work is reversible."},
    "outbound": {"effort": "medium", "risk": "low", "metric": "amazon_clicks", "sources": ("ga4",),
                 "risk_note": "Validate event tracking before testing CTAs."},
    "commercial": {"effort": "medium", "risk": "medium", "metric": "amazon_clicks", "sources": ("audit", "gsc", "bing", "ga4"),
                   "risk_note": "Only add disclosed links that help the reader (Amazon Operating Agreement)."},
}
LIFT_WINDOWS = (7, 14, 28)
NO_ASSOCIATES = "No Associates earnings imported"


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
    """A value only for counting known-present metrics (links, flags); never feeds a sum of unknowns."""
    return numeric(row.get(key)) or 0


def num_text(value):
    return f"{value:,.0f}" if isinstance(value, (int, float)) else str(value)


def flags(row):
    return set((row.get("issues") or "").split())


def total(values):
    """Sum of the measured values; None when none was measured."""
    known = [v for v in values if v is not None]
    return sum(known) if known else None


def search_metrics(row, prefix):
    """(impressions, clicks, position) when all three are measured and consistent, else None."""
    impressions, clicks, position = (numeric(row.get(prefix + "_" + k)) for k in ("impressions", "clicks", "position"))
    if impressions is None or clicks is None or position is None or clicks > impressions:
        return None
    return impressions, clicks, position


def bucket_of(position):
    for low, high, label in BUCKETS:
        if low <= position < high or (high == BUCKETS[-1][1] and position == high):
            return label
    return None


def wilson_upper(clicks, impressions, z=Z):
    if impressions <= 0:
        return None
    rate = clicks / impressions
    denom = 1 + z * z / impressions
    centre = rate + z * z / (2 * impressions)
    spread = z * sqrt(rate * (1 - rate) / impressions + z * z / (4 * impressions * impressions))
    return min(1.0, (centre + spread) / denom)


def calibrate(rows):
    """Observed CTR per (source, position bucket) across the given rows, with the rate used as target:
    the observed CTR shrunk toward score.expected_ctr by PRIOR_WEIGHT pseudo-impressions, capped at
    the bucket's 95% upper bound so a target never exceeds what the bucket's evidence supports."""
    acc = defaultdict(lambda: {"impressions": 0.0, "clicks": 0.0, "pages": 0, "prior": 0.0})
    for row in rows:
        if numeric(row.get("status")) != 200:
            continue
        for source, prefix in SOURCES:
            metrics = search_metrics(row, prefix)
            if metrics is None or metrics[0] <= 0:
                continue
            impressions, clicks, position = metrics
            label = bucket_of(position)
            if label is None:
                continue
            cell = acc[(source, label)]
            cell["impressions"] += impressions
            cell["clicks"] += clicks
            cell["pages"] += 1
            cell["prior"] += impressions * expected_ctr(position)
    table = []
    for source, _ in SOURCES:
        for low, high, label in BUCKETS:
            cell = acc.get((source, label))
            if not cell or cell["impressions"] <= 0:
                table.append({"source": source, "bucket": label, "pages": 0, "impressions": 0, "clicks": 0,
                              "observed": None, "prior": round(expected_ctr((low + high) / 2), 4), "used": None,
                              "thin": True, "basis": "No observations: no CTR target in this bucket"})
                continue
            impressions, clicks = cell["impressions"], cell["clicks"]
            observed, prior = clicks / impressions, cell["prior"] / impressions
            weight = impressions / (impressions + PRIOR_WEIGHT)
            shrunk = weight * observed + (1 - weight) * prior
            upper = wilson_upper(clicks, impressions)
            used = min(shrunk, upper)
            thin = impressions < MIN_BUCKET_IMPRESSIONS or clicks < MIN_BUCKET_CLICKS
            table.append({"source": source, "bucket": label, "pages": cell["pages"], "impressions": int(impressions),
                          "clicks": int(clicks), "observed": round(observed, 4), "prior": round(prior, 4),
                          "used": round(used, 4), "thin": thin,
                          "basis": ("capped at the 95% upper bound of observed CTR" if used == upper and used < shrunk
                                    else "observed CTR shrunk toward the default curve")
                                   + ("; thin bucket" if thin else "")})
    return table


def ctr_opportunities(row, calibration=None):
    """Separate Google/Bing estimates; minimum 100 impressions, positions 1-12. With a calibration
    table the target CTR is the bucket's `used` rate (no target in a bucket without evidence);
    without one, the fixed score.expected_ctr curve."""
    lookup = None if calibration is None else {(c["source"], c["bucket"]): c for c in calibration}
    out = []
    for source, prefix in SOURCES:
        metrics = search_metrics(row, prefix)
        if metrics is None:
            continue
        impressions, clicks, position = metrics
        if impressions < MIN_PAGE_IMPRESSIONS or not 1 <= position <= 12:
            continue
        label, thin = bucket_of(position), False
        if lookup is None:
            rate = expected_ctr(position)
        else:
            entry = lookup.get((source, label))
            if not entry or entry.get("used") is None:
                continue
            rate, thin = entry["used"], bool(entry.get("thin"))
        target = impressions * rate
        out.append({"source": source, "impressions": int(impressions), "clicks": int(clicks),
                    "position": round(position, 1), "bucket": label, "target_ctr": round(rate, 4), "thin": thin,
                    "target": round(target, 2), "missed": round(max(0, target - clicks), 2)})
    return out


def ratio(good, total_):
    return round(100 * good / total_, 1) if total_ > 0 else None


def _option(entry, key):
    if entry is None:
        return ""
    value = entry.get(key) if isinstance(entry, dict) else getattr(entry, key, "")
    return str(value or "")


def site_settings(config=None, options=None):
    """{domain: {noindex_ok, skip_fix}} from the loaded config (Site objects), falling back to the raw
    sites.yaml entries (dashdata.site_options) for keys the loader does not set."""
    out = {}
    for domain in set(config or {}) | set(options or {}):
        conf, raw = (config or {}).get(domain), (options or {}).get(domain)
        out[domain] = {k: _option(conf, k) or _option(raw, k) for k in ("noindex_ok", "skip_fix")}
    return out


def _matches(pattern, path):
    if not pattern:
        return False
    try:
        return re.search(pattern, path) is not None
    except re.error:
        return False


def seo_eligibility(row, codes, settings):
    """(ctr_eligible, indexation_eligible, note). Only a page that is not indexable (noindex,
    canonical_elsewhere, redirects, http_*) is no SEO recovery opportunity. sites.yaml's noindex_ok
    only says noindex is acceptable on a path, which the noindex code already covers; skip_fix only
    says the WordPress fixer cannot edit the path, so such a page stays CTR and indexation work,
    edited outside WordPress."""
    bad = sorted(c for c in codes if c in EXCLUDED or c.startswith("http_"))
    if bad:
        return False, False, "intentionally not indexable (" + ", ".join(bad) + ")"
    path = urlsplit(row.get("url") or "").path or "/"
    if _matches(settings.get("skip_fix", ""), path):
        return True, True, "app path (skip_fix): edit outside WordPress"
    return True, True, ""


def ga_status(site, rows, alert_keys=frozenset()):
    """What GA4 can tell about one site: property, sessions coverage, Amazon click events and the
    site's measured Amazon-click-per-session rate (None unless events are measured and trusted)."""
    meta = site.get("ga") if isinstance(site.get("ga"), dict) else {}
    domain = site.get("domain")
    prop = str(meta.get("property") or "") or None
    loaded = [r for r in rows if numeric(r.get("status")) == 200]
    page_sessions = [numeric(r.get("ga_sessions")) for r in loaded]
    page_events = [numeric(r.get("ga_amazon_clicks")) for r in loaded]
    sessions = numeric(meta.get("sessions"))
    if sessions is None:
        sessions = total(page_sessions)
    events = numeric(meta.get("amazon_clicks"))
    row_events = total(page_events)
    if row_events is not None and (events is None or row_events > events):
        events = row_events
    meta_flags = meta.get("flags")
    flagged = (meta_flags.get("ga_unreliable") if isinstance(meta_flags, dict)
               else "ga_unreliable" in meta_flags if isinstance(meta_flags, (list, tuple, set)) else False)
    health = site.get("ga_health") if isinstance(site.get("ga_health"), dict) else None
    alert = f"ga4-organic:{domain}" in alert_keys
    out = {"domain": domain, "property": prop, "property_configured": bool(prop or site.get("has_ga")),
           "window": f"{meta.get('start')}..{meta.get('end')}" if meta.get("start") else None,
           "sessions": None if sessions is None else int(sessions),
           "pages_with_sessions": sum(v is not None for v in page_sessions), "loaded_pages": len(loaded),
           "amazon_events": None if events is None else int(events),
           "pages_with_events": sum(v is not None for v in page_events), "rate": None,
           "affiliate_events": None if numeric(meta.get("affiliate_click_events")) is None else int(meta["affiliate_click_events"])}
    if not out["property_configured"]:
        status, reason = "not_configured", "No GA4 property configured: Amazon clicks are unknown."
    elif health or alert or flagged:
        why = (health or {}).get("title") or ("ga4-organic alert open" if alert else "flagged ga_unreliable in GA meta")
        status, reason = "unreliable", f"GA4 unknown for this site: {why}."
    elif not sessions:
        status, reason = "no_sessions", "GA4 recorded no sessions: Amazon clicks are unknown."
    elif not events and out["affiliate_events"]:
        status, reason = "affiliate_events_only", (f"{out['affiliate_events']} affiliate_click events (all networks) but no Amazon "
                                                   "outbound click event: tracking works, the Amazon share is unknown.")
    elif not events:
        status, reason = "events_not_measured", ("Sessions recorded but no Amazon click event anywhere on the site: "
                                                 "event tracking not measured, not a conversion failure.")
    else:
        status, reason = "measured", "Amazon click events measured site-wide."
        out["rate"] = round(events / sessions, 5)
    out.update({"status": status, "reason": reason})
    return out


def _date(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


SITE_SOURCES = {
    "gsc": lambda s: (s.get("gsc_window") or {}).get("end") if isinstance(s.get("gsc_window"), dict) else None,
    "bing": lambda s: (s.get("bing_window") or {}).get("end") if isinstance(s.get("bing_window"), dict) else None,
    "ga4": lambda s: (s.get("ga") or {}).get("end") if isinstance(s.get("ga"), dict) else None,
    "inspect": lambda s: s.get("inspected_at"),
}


def _age(values, today):
    dates = [d for d in (_date(v) for v in values) if d]
    last = max(dates) if dates else None
    age = (today - last).days if last else None
    return {"last_date": last.isoformat() if last else None, "age_days": age,
            "stale": None if age is None else age > STALE_DAYS}


def freshness(sites, pull_status=None, report_date=None, associates=None, today=None):
    """{as_of, report_date, sources: {name: {last_date, age_days, stale, pull, degraded}},
    sites: {domain: {source: {last_date, age_days, stale}}}}. `sources` is the portfolio headline (the
    newest data date per source across sites and the last pull's status, data/pull-status.json);
    `sites` holds each site's own Search Console, Bing, GA4 and URL-inspection dates, so one site whose
    window stopped advancing is stale even while the others are current."""
    today = _date(today) or date.today()
    pulls = (pull_status or {}).get("sources") or {}
    newest = {name: [get(s) for s in sites] for name, get in SITE_SOURCES.items()}
    newest["audit"] = [report_date]
    newest["associates"] = [t.get("period_end") for t in ((associates or {}).get("tags") or {}).values() if isinstance(t, dict)]
    out = {}
    for name, values in newest.items():
        pull = str(pulls[name])[:200] if name in pulls else None
        out[name] = {**_age(values, today), "pull": pull, "degraded": bool(pull) and not pull.startswith("ok")}
    per_site = {s["domain"]: {name: _age([get(s)], today) for name, get in SITE_SOURCES.items()}
                for s in sites if isinstance(s, dict) and s.get("domain")}
    return {"as_of": today.isoformat(), "report_date": report_date, "stale_days": STALE_DAYS, "sources": out,
            "sites": per_site}


def stale_for(fresh, source, domain):
    """Whether a source is stale (too old) or degraded for this site. Staleness is the site's own data
    date where the source is per site (Search Console, Bing, GA4, URL inspection), else the portfolio's;
    degraded is a failed pull naming the site, or naming no site at all."""
    info = ((fresh or {}).get("sources") or {}).get(source)
    site_info = (((fresh or {}).get("sites") or {}).get(domain) or {}).get(source)
    if site_info is not None:
        if site_info.get("stale"):
            return True
    elif info and info.get("stale"):
        return True
    if info and info.get("degraded"):
        named = re.findall(r"\[([^\]]+)\]", info.get("pull") or "")
        return not named or domain in named
    return False


def _signed(value):
    """A finite number (negative allowed, e.g. net earnings after refunds) or None."""
    if value is None or isinstance(value, bool) or value == "":
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if isfinite(result) else None


def associates_epc(associates, tags, today=None, shared=()):
    """Measured Amazon EPC (earnings per Associates click) for a site's tracking IDs, or (None, reason).
    Uses the revenue state of each tag (associates.tag_state): a `missing` tag (no earnings export) is
    unknown, never $0; a `stale` one (newest day over 10 days before `today`) is not a current EPC; a
    `measured_zero` tag is a real $0. Clicks and earnings must come from the same Associates report (so
    the same period): associates.py may take clicks from daily trends and earnings from the earnings
    report, which can cover different ranges and would skew the ratio. Without `today` staleness is
    not judged (the caller has no date).
    `shared` names tracking IDs other sites also earn through: their EPC is pooled across those sites,
    so it is labelled pooled, never "Measured" for this site. When some of the site's IDs have no
    Associates data, the EPC covers only the others and is labelled partial."""
    from . import associates as assoc
    if not associates or not isinstance(associates.get("tags"), dict) or not associates["tags"]:
        return None, NO_ASSOCIATES
    when = _date(today) or date.max
    earnings = clicks = 0.0
    found, stale, used, absent = False, [], [], []
    for tag in dict.fromkeys(tags or []):
        entry = associates["tags"].get(tag)
        if not isinstance(entry, dict):
            absent.append(tag)
            continue
        sources = entry.get("sources") or {}
        if "earnings" not in sources or "clicks" not in sources:
            absent.append(tag)
            continue
        if sources["earnings"] != sources["clicks"] or entry.get("same_report", True) is not True:
            return None, "Associates clicks and earnings come from different reports/periods"
        tag_earnings, tag_clicks = _signed(entry.get("earnings")), numeric(entry.get("clicks"))
        if tag_earnings is None or tag_clicks is None:
            return None, "Associates clicks or earnings not readable for this site's tracking IDs"
        if today is not None and assoc.tag_state(entry, when)["state"] == "stale":
            stale.append(tag)
            continue
        if tag_clicks <= 0:
            absent.append(tag)
            continue
        found = True
        used.append(tag)
        earnings += tag_earnings
        clicks += tag_clicks
    if not found and stale:
        return None, f"Associates data stale for {', '.join(stale)} (newest day over {assoc.STALE_DAYS} days old): re-export"
    if not found:
        return None, "No Associates earnings for this site's tracking IDs"
    if clicks <= 0:
        return None, "Associates report shows no clicks for this site's tracking IDs"
    if earnings < 0:
        return None, "Associates net earnings are negative for this period (refunds); EPC not used"
    pooled = [t for t in used if t in set(shared or ())]
    if pooled:
        return round(earnings / clicks, 4), (f"Pooled EPC: {', '.join(pooled)} is shared with other sites, so this is "
                                             "not this site's own measured EPC")
    if absent or stale:
        return round(earnings / clicks, 4), (f"Partial EPC: measured for {', '.join(used)}; missing, stale or "
                                             f"non-comparable click evidence for {', '.join(absent + stale)}")
    return round(earnings / clicks, 4), "Measured Associates earnings per click"


def lift_index(lift):
    out = defaultdict(list)
    for edit in (lift or {}).get("edits") or []:
        if isinstance(edit, dict) and edit.get("url"):
            out[norm_url(edit["url"])].append(edit)
    for edits in out.values():
        edits.sort(key=lambda e: e.get("date") or "")
    return out


def lift_for(index, url):
    """The lift engine's pre/post status for past engine edits on this page, or None."""
    edits = index.get(norm_url(url)) if url else None
    if not edits:
        return None
    latest = edits[-1]
    windows = latest.get("windows") or {}
    longest = max((d for d in windows if str(d).isdigit() and isinstance(windows[d], dict)), key=int, default=None)
    window = None
    if longest is not None:
        w = windows[longest]
        window = {"days": int(longest), **{k: w.get(k) for k in ("metric", "before", "after", "ratio", "status")}}
    return {"edits": len(edits), "date": latest.get("date"), "change": latest.get("change"),
            "status": latest.get("status"), "statuses": dict(Counter(e.get("status") for e in edits)), "window": window}


def summarize(rows, sites, affiliates, settings=None, calibration=None, ga=None):
    """Pillars, counts, coverage and raw candidates for the rows. `ga` is {domain: ga_status}."""
    # Use the existing inventory only when the source is present. Active status is
    # not evidence of recurring commissions or of conversion.
    inventory = (affiliates or {}).get("pages", {})
    settings, ga = settings or {}, ga or {}
    stats = defaultdict(float)
    coverage = {k: {"measured": 0, "total": 0} for k in set(CATEGORIES) | set(PILLARS)}
    sums = defaultdict(list)
    candidates = {k: [] for k in CATEGORIES}

    def cover(key, measured):
        coverage[key]["total"] += 1
        coverage[key]["measured"] += int(bool(measured))

    for row in rows:
        if numeric(row.get("status")) != 200 or not row.get("url"):
            continue
        url, domain = row["url"], row.get("site")
        codes = flags(row)
        stats["loaded"] += 1
        site_ga = ga.get(domain) or {}
        ga_trusted = site_ga.get("status") == "measured"
        search_parts = [numeric(row.get("gsc_clicks")), numeric(row.get("bing_clicks"))]
        search = total(search_parts)
        sessions = numeric(row.get("ga_sessions"))
        events = numeric(row.get("ga_amazon_clicks"))
        demand = None if search is None and sessions is None else max(search or 0, sessions or 0)
        links_value = numeric(row.get("amazon_links"))
        links = links_value or 0
        nonamazon = bool(inventory.get(url))
        intent = numeric(row.get("commercial_intent"))
        tracking = sorted(codes & TRACKING)
        ctr_ok, index_ok, eligibility_note = seo_eligibility(row, codes, settings.get(domain) or {})
        app_note = " App path: edit outside WordPress." if eligibility_note.startswith("app path") else ""
        base = {"url": url, "site": domain}
        cover("tracking", links_value is not None)
        if links or nonamazon or n(row, "native_ads") or tracking:
            stats["tracking_total"] += 1
            if not tracking:
                stats["tracking_good"] += 1
        if tracking:
            stats["tracking_pages"] += 1
            widget = [WIDGET_CODES[c] for c in tracking if c in WIDGET_CODES]
            if widget:
                stats["widget_pages"] += 1
            for key in widget:
                stats[key] += 1
            loss = bool(codes & TRACKING_LOSS)
            candidates["tracking"].append({**base, "value": None if demand is None else round(demand, 1), "codes": tracking,
                                           "events": events, "loss": loss, "sample": 2,
                                           "detail": ("Verify shared widget or link ID ownership; do not infer lost commissions."
                                                      if loss else "Credited to another tracking ID; set this site's own ID "
                                                      "for clean attribution. No commission loss established.")})
        depth = numeric(row.get("first_link_depth"))
        if links:
            cover("placement", depth is not None)
            if depth is not None:
                stats["placement_total"] += 1
                stats["placement_good"] += int(depth < 0.30)
        if ctr_ok:
            measured_search = any(search_metrics(row, prefix) for _, prefix in SOURCES)
            cover("ctr", measured_search)
            ctr = ctr_opportunities(row, calibration)
            for c in ctr:
                stats["ctr_target"] += c["target"]
                stats["ctr_good"] += min(c["target"], c["clicks"])
            missed = sum(c["missed"] for c in ctr)
            if measured_search:
                sums["ctr_clicks"].append(missed)
            if missed > 0:
                stats["ctr_pages"] += 1
                impressions = sum(c["impressions"] for c in ctr)
                candidates["ctr"].append({**base, "value": round(missed, 1), "sources": ctr,
                                          "incremental_search_clicks": round(missed, 1),
                                          "sample": 2 if impressions >= 1000 else 1 if impressions >= 300 else 0,
                                          "thin": any(c["thin"] for c in ctr),
                                          "detail": "Inspect actual queries and improve title and description for matching intent."
                                                    + app_note})
        verdict = row.get("google_verdict")
        known_verdict = verdict in ("PASS", "FAIL", "NEUTRAL")
        # A valid inspection and real demand are prerequisites; unknown verdicts are not failures.
        bing_impressions = numeric(row.get("bing_impressions"))
        if index_ok and ((demand or 0) > 0 or (events or 0) > 0 or (bing_impressions or 0) >= 20):
            cover("indexation", known_verdict)
            if known_verdict:
                stats["indexation_total"] += 1
                stats["indexation_good"] += int(verdict == "PASS")
            if "demand_page_not_in_google" in codes and verdict in ("FAIL", "NEUTRAL"):
                stats["indexation_pages"] += 1
                bing_clicks = numeric(row.get("bing_clicks"))
                sums["bing_clicks"].append(bing_clicks)
                candidates["indexation"].append({**base, "value": None if bing_clicks is None else round(bing_clicks, 1),
                    "demand": None if demand is None else round(demand, 1),
                    "sample": 2 if (bing_impressions or 0) >= 200 or (demand or 0) >= 20 else 1 if (demand or 0) >= 5 else 0,
                    "detail": "Check canonical, crawl and quality; link from relevant indexed hubs, then inspect in GSC."
                              + app_note})
        eligible = not any(c in EXCLUDED or c.startswith("http_") for c in codes)
        if eligible and links:
            cover("outbound", ga_trusted and sessions is not None)
            # Only a site whose GA4 records Amazon events at all can show a page without them.
            if ga_trusted and sessions is not None and sessions >= 20 and not events:
                stats["outbound_pages"] += 1
                candidates["outbound"].append({**base, "value": int(sessions), "events": events,
                    "sample": 2 if sessions >= 100 else 1,
                    "detail": "No Amazon click event recorded on this page while the site records them elsewhere; check the CTA and link placement."})
        if eligible and intent is not None:
            cover("commercial", demand is not None)
        if eligible and intent and (demand or 0) > 0:
            stats["commercial_total"] += 1
            stats["commercial_good"] += int(bool(links or nonamazon))
            if not links and not nonamazon:
                stats["commercial_pages"] += 1
                candidates["commercial"].append({**base, "value": round(demand, 1), "demand": round(demand, 1),
                    "sample": 2 if demand >= 50 else 1 if demand >= 10 else 0,
                    "detail": "Review search intent and inventory; add a suitable disclosed affiliate link only if helpful."})
    for key in coverage:
        cov = coverage[key]
        cov["ratio"] = round(cov["measured"] / cov["total"], 3) if cov["total"] else None
    pillars = {}
    for k in PILLARS:
        basis = stats[k + ("_target" if k == "ctr" else "_total")]
        pillars[k] = {"score": ratio(stats[k + "_good"], basis), "basis": round(basis, 2), "coverage": coverage[k]}
    observed = [v["score"] for v in pillars.values() if v["score"] is not None]
    ctr_clicks, bing_clicks = total(sums["ctr_clicks"]), total(sums["bing_clicks"])
    return {"score": round(sum(observed) / len(observed), 1) if observed else None,
            "pillars": pillars, "measured_pillars": len(observed),
            "counts": {k: int(stats[k + "_pages"]) for k in CATEGORIES},
            "coverage": {k: coverage[k] for k in CATEGORIES},
            "widget_pages": int(stats["widget_pages"]),
            "widget_foreign_pages": int(stats["widget_foreign_pages"]),
            "widget_other_site_pages": int(stats["widget_other_site_pages"]),
            "ctr_clicks": None if ctr_clicks is None else round(ctr_clicks, 1),
            "bing_clicks": None if bing_clicks is None else int(bing_clicks),
            "loaded": int(stats["loaded"])}, candidates


def _confidence(sample, stale_sources, unmeasured, thin):
    """high/medium/low from the sample size, then one step down for each of: a stale or degraded
    source, an input of this opportunity that is not measured, a thin calibration bucket."""
    level, reasons = max(0, min(2, sample)), []
    if sample < 2:
        reasons.append("small sample")
    if stale_sources:
        level -= 1
        reasons.append("stale or degraded: " + ", ".join(stale_sources))
    if unmeasured:
        level -= 1
        reasons.append("not measured: " + ", ".join(unmeasured))
    if thin:
        level -= 1
        reasons.append("thin calibration bucket")
    return ("low", "medium", "high")[max(0, level)], reasons


def enrich(kind, entry, site_ga, epc, epc_reason, fresh, lifts, windows):
    """Add affiliate clicks, revenue, confidence, effort, risk, attribution and lift status."""
    lever = LEVERS[kind]
    rate = site_ga.get("rate")
    rate_note = (f"site Amazon-click rate per session {round(100 * rate, 2)}% (GA4 {site_ga.get('window')})"
                 if rate is not None else None)
    clicks, basis, reason = None, None, None
    if kind == "ctr":
        if rate is not None:
            clicks, basis = round(entry["incremental_search_clicks"] * rate, 2), "incremental (modeled)"
        else:
            reason = site_ga.get("reason") or "GA4 not measured"
        sources = ", ".join(f"{c['source']} {c['impressions']} impr. at position {c['position']}"
                            + (f" ({windows[c['source']]})" if windows.get(c["source"]) else "") for c in entry["sources"])
        attribution = {"basis": "modeled", "note": f"Measured: {sources}. "
                       "Modeled: target CTR from the portfolio calibration bucket"
                       + (f"; affiliate clicks = extra search clicks x {rate_note}." if rate_note else ".")}
    elif kind == "commercial":
        if rate is not None:
            clicks, basis = round(entry["demand"] * rate, 2), "if linked (modeled)"
        else:
            reason = site_ga.get("reason") or "GA4 not measured"
        attribution = {"basis": "mixed", "note": "Measured: page demand (search clicks or sessions) and missing links."
                       + (f" Modeled: affiliate clicks at the {rate_note}." if rate_note else "")}
    elif kind == "tracking":
        loss = entry.pop("loss", bool(set(entry.get("codes") or ()) & TRACKING_LOSS))
        events_measured = site_ga.get("status") == "measured" and entry.get("events") is not None
        entry["attribution_only"] = not loss
        if not loss:
            # Clicks credited to another ID earn a commission all the same: never clicks or revenue at stake.
            reason = ATTRIBUTION_ONLY + (f" ({num_text(entry['events'])} Amazon clicks on the page)" if events_measured else "")
        elif events_measured:
            clicks, basis = round(entry["events"], 2), "at stake (measured)"
        else:
            reason = "Amazon click events on this page not measured" if site_ga.get("status") == "measured" else (site_ga.get("reason") or "GA4 not measured")
        attribution = {"basis": "measured", "note": "Measured: the crawl found " + ", ".join(entry["codes"])
                       + (". Lost commissions are not inferred." if loss else ". Attribution only: no commission lost.")}
    elif kind == "indexation":
        reason = "Google clicks after indexing are not modeled"
        attribution = {"basis": "measured", "note": "Measured: URL inspection verdict and Bing demand. Google gain not modeled."}
    else:
        reason = "Effect of a CTA change is not modeled"
        attribution = {"basis": "measured", "note": f"Measured: GA4 landing sessions and no Amazon event on this page ({site_ga.get('window')})."}
    if clicks is not None and epc is not None:
        basis_word = "measured" if str(epc_reason).startswith("Measured") else str(epc_reason).split(" ", 1)[0].lower()
        revenue, revenue_reason = round(clicks * epc, 2), f"Modeled: affiliate clicks x {basis_word} EPC {epc}"
    elif entry.get("attribution_only"):
        revenue, revenue_reason = None, "Attribution only: no commission lost, so no revenue at stake"
    else:
        revenue, revenue_reason = None, epc_reason if epc is None else "Affiliate clicks not measured"
    stale = [s for s in lever["sources"] if stale_for(fresh, s, entry["site"])]
    if kind == "ctr":
        used = {c["source"] for c in entry["sources"]}
        stale = [s for s in stale if (s == "gsc" and "Google" in used) or (s == "bing" and "Bing" in used)]
    # The opportunity's own inputs: what it needs measured to be ranked by affiliate clicks.
    needed = {"ctr": {"affiliate clicks": rate is not None}, "commercial": {"affiliate clicks": rate is not None},
              "tracking": {"Amazon clicks on page": site_ga.get("status") == "measured" and entry.get("events") is not None},
              "indexation": {"Bing clicks": entry.get("value") is not None}, "outbound": {}}[kind]
    unmeasured = [name for name, known in needed.items() if not known]
    level, reasons = _confidence(entry.pop("sample", 0), stale, unmeasured, entry.pop("thin", False))
    lift = lift_for(lifts, entry["url"])
    entry.update({"affiliate_clicks": clicks, "affiliate_clicks_basis": basis, "affiliate_clicks_reason": reason,
                  "revenue": revenue, "revenue_reason": revenue_reason, "confidence": level,
                  "confidence_reasons": reasons,
                  "measurement_coverage": {"measured": 1 + len(needed) - len(unmeasured), "total": 1 + len(needed)}, "effort": lever["effort"], "risk": lever["risk"],
                  "attribution": attribution, "lift": lift})
    entry.setdefault("incremental_search_clicks", None)
    return entry


def _rank(entry):
    clicks = entry.get("affiliate_clicks")
    return (clicks is None, -(clicks or 0), entry.get("value") is None, -(entry.get("value") or 0),
            -(entry.get("demand") or 0), entry["url"])


def build(rows, sites, affiliates=None, settings=None, pull_status=None, lift=None, alerts=None,
          associates=None, report_date=None, today=None):
    grouped = defaultdict(list)
    for row in rows:
        grouped[row.get("site")].append(row)
    metadata = {s["domain"]: s for s in sites}
    alert_keys = frozenset(a.get("key", "") for a in (alerts or {}).get("alerts") or [] if isinstance(a, dict))
    ga = {d: ga_status(metadata.get(d, {"domain": d}), grouped.get(d, []), alert_keys)
          for d in sorted(set(grouped) | set(metadata), key=str) if d}
    calibration = calibrate(rows)
    fresh = freshness(sites, pull_status, report_date, associates, today)
    lifts = lift_index(lift)
    overall, _ = summarize(rows, metadata, affiliates, settings, calibration, ga)
    scorecards, leaders_raw = [], {k: [] for k in CATEGORIES}
    epc_by_site = {}
    from . import associates as assoc
    states = assoc.revenue_states(associates, {d: list(metadata.get(d, {}).get("revenue_tags") or metadata.get(d, {}).get("expected_tags") or [])
                                               for d in sorted(set(grouped) | set(metadata), key=str) if d},
                                  _date(fresh["as_of"]))
    tag_owners = Counter(t for d in set(grouped) | set(metadata) if d
                         for t in set(metadata.get(d, {}).get("revenue_tags") or metadata.get(d, {}).get("expected_tags") or []))
    shared_tags = {t for t, n in tag_owners.items() if n > 1}
    for domain in sorted(grouped, key=str):
        result, candidates = summarize(grouped[domain], metadata, affiliates, settings, calibration, ga)
        site_meta = metadata.get(domain, {})
        epc, epc_reason = associates_epc(associates, site_meta.get("revenue_tags") or site_meta.get("expected_tags"),
                                         fresh["as_of"], shared=shared_tags)
        site_state = states["sites"].get(domain) or {}
        observed_epc = epc
        if epc_reason != "Measured Associates earnings per click":
            epc = None  # partial/pooled observations are useful diagnostics, not site-wide profit evidence
        epc_by_site[domain] = {"epc": epc, "observed_epc": observed_epc, "reason": epc_reason,
                               "state": site_state.get("state", "missing"),
                               "state_reason": site_state.get("reason", "")}
        site_ga = ga.get(domain) or {}
        windows = {}
        for source, key in (("Google", "gsc_window"), ("Bing", "bing_window")):
            window = site_meta.get(key) if isinstance(site_meta.get(key), dict) else {}
            windows[source] = f"{window['start']}..{window.get('end')}" if window.get("start") else None
        for kind, entries in candidates.items():
            leaders_raw[kind] += [enrich(kind, e, site_ga, epc, epc_reason, fresh, lifts, windows) for e in entries]
        scorecards.append({"domain": domain, **result, "ga": site_ga.get("status"),
                           "amazon_click_rate": site_ga.get("rate"), "epc": epc})
    leaders, levers = {}, {}
    for kind, entries in leaders_raw.items():
        leaders[kind] = sorted(entries, key=_rank)[:LIMIT]
        known = [e["affiliate_clicks"] for e in entries if e["affiliate_clicks"] is not None]
        revenue = [e["revenue"] for e in entries if e["revenue"] is not None]
        edited = [e["lift"] for e in entries if e["lift"]]
        levers[kind] = {**{k: LEVERS[kind][k] for k in ("effort", "risk", "risk_note", "metric")},
                        "coverage": overall["coverage"][kind], "candidates": len(entries),
                        "affiliate_clicks": round(sum(known), 2) if known else None,
                        "affiliate_clicks_measured": len(known),
                        "revenue": round(sum(revenue), 2) if revenue else None,
                        "confidence": dict(Counter(e["confidence"] for e in entries)),
                        "measurement": {"engine": "ace/lift.py (data/lift.json)", "metric": LEVERS[kind]["metric"],
                                        "windows": list(LIFT_WINDOWS), "edited_pages": len(edited),
                                        "statuses": dict(Counter(x["status"] for x in edited))}}
    programs = (affiliates or {}).get("programs", [])
    any_epc = any(v["epc"] is not None for v in epc_by_site.values())
    return {"version": 2, "portfolio": overall, "sites": scorecards, "leaders": leaders, "levers": levers,
            "calibration": {"table": calibration, "min_page_impressions": MIN_PAGE_IMPRESSIONS,
                            "min_bucket_impressions": MIN_BUCKET_IMPRESSIONS, "min_bucket_clicks": MIN_BUCKET_CLICKS,
                            "prior_weight": PRIOR_WEIGHT,
                            "method": "Pooled page-level CTR per source and position bucket from the current report; "
                                      f"shrunk toward the default curve with {PRIOR_WEIGHT} pseudo-impressions and capped "
                                      "at the bucket's 95% upper bound."},
            "freshness": fresh, "ga": list(ga.values()),
            "revenue": {"measured": any_epc, "reason": None if any_epc else (NO_ASSOCIATES if not (associates or {}).get("tags")
                                                                              else "No current Associates earnings for the portfolio's tracking IDs"),
                        "epc_by_site": epc_by_site, "states": {"as_of": states["as_of"], "stale_days": states["stale_days"],
                                                               "tags": {t: {k: v.get(k) for k in ("state", "reason", "newest_day", "last")}
                                                                        for t, v in states["tags"].items()},
                                                               "counts": dict(Counter(v["state"] for v in states["sites"].values()))}},
            "programs": {"active": sum(prog.get("status") == "active" for prog in programs),
                         "listed": len(programs), "inventory_available": affiliates is not None},
            "method": "Equal-weight mean of observed pillars; no missing pillar scored zero and pages without a metric are "
                      "left out of its numerator and denominator. CTR targets come from the portfolio's calibrated CTR, "
                      "not promised clicks. Ranked by expected affiliate clicks where GA4 measures them."}


def inputs(config=None, options=None, report_date=None, data_root=Path("data"), today=None):
    """The optional signals build() reads, from the files the dashboard build already uses."""
    from . import dashdata
    return {"settings": site_settings(config, options),
            "pull_status": dashdata._json(Path(data_root) / "pull-status.json"),
            "lift": dashdata.load_lift(Path(data_root)), "alerts": dashdata.load_alerts(Path(data_root)),
            "associates": dashdata.load_associates_summary(Path(data_root) / "associates" / "summary.json"),
            "report_date": report_date, "today": today}
