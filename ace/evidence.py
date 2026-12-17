"""Shared URL-level evidence contract (docs/evidence-contract.md).

ACE already crawls every page, pulls Search Console, Bing and GA4, and inspects Google's index.
`ace evidence` writes what it knows per URL to data/evidence/urls.csv, so the Index Engine, AEO
optimisation and the Backlink Command Center read one file instead of crawling the sites again,
plus data/evidence/sites.json (per-site index summary and the index-priority list).

Mutations are coordinated through leases: each engine owns one file, data/evidence/leases/<engine>.json,
listing the URLs it is changing or measuring and until when. ACE writes leases/ace.json (pages it
edited inside the lift window, so nobody else moves them while their effect is measured) and makes no
optional edit on a URL another engine has leased. Deadline work does not wait (ace/fixer.py `_deadline_fix`):
compliance fixes, a box Amazon's 24-hour limit forces and the owner's `ace withdraw`, each under the shared
URL lock and after a re-read of the post.
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

from .config import norm_url

ROOT = Path("data/evidence")
LEASES = ROOT / "leases"
ENGINE = "ace"
LEASE_DAYS = 28                 # the longest lift window (ace/lift.py): an edit is measured that long
SUPPRESSED_MIN_INSPECTED = 50   # enough inspected pages to call a site-wide pattern (1 of 50 is not chance)
SUPPRESSED_SHARE = 0.05         # under 5% of inspected pages indexed: a site-level problem, not per URL
SCOPES = {"content", "meta", "links", "index"}

FIELDS = ["url", "site", "status", "noindex", "noindex_intended", "canonical", "google_verdict",
          "google_coverage", "google_canonical", "last_crawl", "inspected", "gsc_clicks", "gsc_impressions",
          "gsc_position", "bing_clicks", "bing_impressions", "ga4_sessions", "amazon_clicks", "has_box",
          "last_mutation", "last_change", "lease_engine", "lease_until", "lease_scope", "index_tier", "index_priority",
          "amazon_telemetry", "est_amazon_clicks_28d", "index_action", "index_reason"]
OPPORTUNITY_FIELDS = ["rank", "url", "site", "index_tier", "est_amazon_clicks_28d", "amazon_clicks", "amazon_telemetry",
                      "index_action", "index_reason", "google_coverage", "inspected", "noindex", "noindex_intended",
                      "has_box", "submitted_unchanged", "lease_engine", "lease_until"]
INSPECT_STALE_DAYS = 28
# What an engine may do for an unindexed URL (index_action). None of them removes a noindex or sends
# a URL again whose content has not changed since it was last sent.
ACTIONS = {
    "inspect": "no URL inspection, or older than 28 days: inspect before anything else",
    "submit": "Google does not know the page (or only discovered it) and it changed since it was last sent",
    "wait_submitted_unchanged": "already sent with this content: sending it again changes nothing",
    "improve_content": "Google crawled it and chose not to index it: resubmitting the same page will not help",
    "hold_site_suppressed": "Google indexes almost none of this site: per-URL requests will not help; diagnose the site",
    "review_noindex": "noindex the site's rules do not intend, on a page with demand or Amazon links: a person decides",
    "review_canonical": "the page's canonical names another URL, on a page with demand or Amazon links: a person decides",
}


def _day(s: str) -> date | None:
    try:
        return date.fromisoformat((s or "")[:10])
    except ValueError:
        return None


def load_leases(root: Path = LEASES, today: date | None = None, exclude: str = ENGINE) -> dict[str, dict]:
    """{normalised url: lease} for unexpired leases held by engines other than `exclude`.
    A lease is {"url", "until": "YYYY-MM-DD", "scope": [...], "reason"}; no scope means every scope.
    A file that cannot be read is skipped rather than blocking the run."""
    today = today or date.today()
    out: dict[str, dict] = {}
    root = Path(root)
    if not root.is_dir():
        return out
    for path in sorted(root.glob("*.json")):
        engine = path.stem
        if engine == exclude:
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for lease in payload.get("leases", []) if isinstance(payload, dict) else []:
            until = _day(str(lease.get("until", "")))
            raw = str(lease.get("url", ""))
            url = norm_url(raw) if raw else ""
            if not url or until is None or until < today:
                continue
            scope = set(lease.get("scope") or SCOPES) & SCOPES or SCOPES
            current = out.get(url)
            if current is None:
                out[url] = {"url": raw, "engine": engine, "until": until.isoformat(), "scope": sorted(scope),
                            "reason": str(lease.get("reason", ""))[:200]}
            else:  # overlapping external leases on one page: union scopes and keep the latest expiry
                merged_scope = sorted(set(current["scope"]) | scope)
                if until.isoformat() > current["until"]:
                    out[url] = {"url": raw, "engine": engine, "until": until.isoformat(), "scope": merged_scope,
                                "reason": str(lease.get("reason", ""))[:200]}
                else:
                    current["scope"] = merged_scope
    return out


def blocks(lease: dict | None, scope: str) -> bool:
    return bool(lease) and scope in lease.get("scope", SCOPES)


def ace_leases(edits: list[dict], today: date | None = None, days: int = LEASE_DAYS) -> dict[str, dict]:
    """ACE's own leases: every URL it edited within the last `days`, held until the edit is measured."""
    from .lift import upkeep
    today = today or date.today()
    out: dict[str, dict] = {}
    for e in edits:
        if upkeep(e):   # the daily price/stock refresh of a box is maintenance, not a change to measure
            continue
        day = _day(e.get("date", ""))
        url = norm_url(e.get("url", ""))
        if day is None or not url:
            continue
        until = day + timedelta(days=days)
        if until < today:
            continue
        scope = ["meta"] if e.get("change", "").startswith("seo_") else ["content", "links"]
        current = out.get(url)
        if current is None:
            out[url] = {"url": e.get("url", ""), "until": until.isoformat(), "scope": scope,
                        "reason": e.get("change", "edit")}
        else:  # a later meta edit must never drop an active content/links lease on the same page
            merged_scope = sorted(set(current["scope"]) | set(scope))
            if until.isoformat() > current["until"]:
                out[url] = {"url": e.get("url", ""), "until": until.isoformat(), "scope": merged_scope,
                            "reason": e.get("change", "edit")}
            else:
                current["scope"] = merged_scope
    return out


def last_mutations(edits: list[dict]) -> dict[str, tuple[str, str]]:
    out: dict[str, tuple[str, str]] = {}
    for e in edits:
        url, day = norm_url(e.get("url", "")), (e.get("date") or "")[:10]
        if url and day and day >= out.get(url, ("", ""))[0]:
            out[url] = (day, e.get("change", ""))
    return out


def index_tier(row, intended: bool, telemetry: str = "measured") -> str:
    """Why an unindexed URL deserves Google's attention: 'commercial' (it sends Amazon clicks, or it
    carries Amazon links on a site whose Analytics cannot see the clicks: there zero clicks is not a
    measurement), 'demand' (visits or search impressions), '' (not a candidate: indexed, broken,
    noindex or canonicalised away)."""
    page, idx = row.page, row.index or {}
    if idx.get("verdict") == "PASS" or page.status != 200 or page.noindex or intended:
        return ""
    canonical = norm_url(page.canonical) if page.canonical else ""
    if canonical and canonical != norm_url(page.final_url or page.url):
        return ""
    impressions = (row.gsc.impressions if row.gsc else 0) + (row.bing.impressions if row.bing else 0)
    demand = row.visits > 0 or impressions > 0
    if row.amazon_clicks > 0 or (telemetry != "measured" and demand and (getattr(page, "links", None) or getattr(page, "has_box", False))):
        return "commercial"
    return "demand" if demand else ""


def index_action(rec: dict, suppressed: bool, submitted_unchanged: bool, today: date) -> tuple[str, str]:
    """(action, reason) for one URL record; ('', '') when it needs none. See ACTIONS."""
    monetized = rec.get("has_box") or rec.get("amazon_clicks") or rec.get("_links")
    if rec["noindex"] and not rec["noindex_intended"] and (monetized or rec.get("ga4_sessions") or rec.get("gsc_impressions")):
        return "review_noindex", ACTIONS["review_noindex"]
    if rec.get("_canonical_elsewhere") and (monetized or rec.get("ga4_sessions") or rec.get("gsc_impressions")):
        return "review_canonical", ACTIONS["review_canonical"]
    if not rec["index_tier"]:
        return "", ""
    if suppressed:
        return "hold_site_suppressed", ACTIONS["hold_site_suppressed"]
    day = _day(rec.get("inspected", ""))
    if day is None or (today - day).days > INSPECT_STALE_DAYS:
        return "inspect", ACTIONS["inspect"]
    coverage = (rec.get("google_coverage") or "").lower()
    if coverage.startswith("url is unknown") or coverage.startswith("discovered"):
        return ("wait_submitted_unchanged", ACTIONS["wait_submitted_unchanged"]) if submitted_unchanged else ("submit", ACTIONS["submit"])
    if coverage.startswith("crawled"):
        return "improve_content", ACTIONS["improve_content"]
    return "inspect", ACTIONS["inspect"]


def build(cfg, rows, edits: list[dict], today: date | None = None, leases: dict[str, dict] | None = None,
          telemetry: dict[str, str] | None = None, submitted=None):
    """(per-URL records, per-site summary, ACE's leases). `telemetry`: {domain: data.amazon_click_telemetry};
    `submitted(row) -> bool`: the page was already sent to search engines with its current content."""
    from . import value
    from .score import index_blocker, noindex_intended
    today = today or date.today()
    if telemetry is None:
        from . import data
        telemetry = {d: data.amazon_click_telemetry(d) for d in {r.site.domain for r in rows}}
    rates = value.site_rates(rows, telemetry)
    unchanged: dict[str, bool] = {}
    mine = ace_leases(edits, today)
    others = leases if leases is not None else load_leases(today=today)
    mutated = last_mutations(edits)
    sites = {s.domain: s for s in cfg.sites}
    records, ranked = [], []
    for row in rows:
        page, idx, key = row.page, row.index or {}, norm_url(row.page.url)
        intended = noindex_intended(sites.get(row.site.domain, row.site), page.url)
        measured = telemetry.get(row.site.domain, "missing")
        tier = index_tier(row, intended, measured)
        est = value.smoothed_rate(row, rates.get(row.site.domain, 0.0), measured == "measured") * row.visits
        lease = others.get(key) or ({**mine[key], "engine": ENGINE} if key in mine else None)
        day, change = mutated.get(key, ("", ""))
        rec = {
            "url": page.url, "site": row.site.domain, "status": page.status, "noindex": int(bool(page.noindex)),
            "noindex_intended": int(intended), "canonical": page.canonical, "google_verdict": idx.get("verdict", ""),
            "google_coverage": idx.get("coverage", ""), "google_canonical": idx.get("google_canonical", ""),
            "last_crawl": idx.get("last_crawl", ""), "inspected": idx.get("inspected", ""),
            "gsc_clicks": row.gsc.clicks if row.gsc else "", "gsc_impressions": row.gsc.impressions if row.gsc else "",
            "gsc_position": round(row.gsc.position, 1) if row.gsc and row.gsc.position else "",
            "bing_clicks": row.bing.clicks if row.bing else "", "bing_impressions": row.bing.impressions if row.bing else "",
            "ga4_sessions": row.sessions or "", "amazon_clicks": row.amazon_clicks or "", "has_box": int(bool(page.has_box)),
            "last_mutation": day, "last_change": change,
            "lease_engine": lease["engine"] if lease else "", "lease_until": lease["until"] if lease else "",
            "lease_scope": " ".join(lease["scope"]) if lease else "", "index_tier": tier, "index_priority": "",
            "amazon_telemetry": measured, "est_amazon_clicks_28d": round(est, 2) if est else "",
            "index_action": "", "index_reason": "", "_links": int(bool(getattr(page, "links", None))),
            "_canonical_elsewhere": index_blocker(row) == "canonical_elsewhere",
        }
        unchanged[page.url] = bool(submitted(row)) if submitted else False
        records.append(rec)
        if tier:
            impressions = (row.gsc.impressions if row.gsc else 0) + (row.bing.impressions if row.bing else 0)
            ranked.append(((tier != "commercial", -est, -row.amazon_clicks, -row.visits, -impressions, page.url), rec))
    ranked.sort(key=lambda t: t[0])
    for n, (_, rec) in enumerate(ranked, 1):
        rec["index_priority"] = n
    sites = summarize(records)
    for rec in records:
        suppressed = (sites.get(rec["site"]) or {}).get("index_suppressed", False)
        rec["index_action"], rec["index_reason"] = index_action(rec, suppressed, unchanged.get(rec["url"], False), today)
        rec["submitted_unchanged"] = int(unchanged.get(rec["url"], False))
        rec.pop("_links", None)
        rec.pop("_canonical_elsewhere", None)
    return records, sites, mine


def summarize(records: list[dict]) -> dict:
    """Per site: inspected and indexed pages, whether Google ignores the site as a whole (per-URL
    submissions will not fix that), and the unindexed pages worth Google's attention, best first."""
    out: dict[str, dict] = {}
    for r in records:
        s = out.setdefault(r["site"], {"pages": 0, "inspected": 0, "indexed": 0, "commercial_unindexed": 0,
                                       "demand_unindexed": 0, "amazon_clicks_unindexed": 0.0, "index_priority": []})
        s["pages"] += 1
        if r["inspected"]:
            s["inspected"] += 1
            s["indexed"] += r["google_verdict"] == "PASS"
        if r["index_tier"]:
            s[f"{r['index_tier']}_unindexed"] += 1
            s["amazon_clicks_unindexed"] += float(r["amazon_clicks"] or 0)
            s["index_priority"].append((r["index_priority"], r["url"], r["index_tier"], r["amazon_clicks"] or 0))
    for s in out.values():
        share = s["indexed"] / s["inspected"] if s["inspected"] else None
        s["indexed_share"] = round(share, 4) if share is not None else None
        s["index_suppressed"] = bool(share is not None and s["inspected"] >= SUPPRESSED_MIN_INSPECTED and share < SUPPRESSED_SHARE)
        s["index_priority"] = [{"rank": p, "url": u, "tier": t, "amazon_clicks": c} for p, u, t, c in sorted(s["index_priority"])[:50]]
    return out


def write(records: list[dict], sites: dict, mine: dict[str, dict], root: Path = ROOT, today: date | None = None) -> None:
    from .safeio import write_csv, write_text
    root = Path(root)
    day = (today or date.today()).isoformat()
    write_csv(root / "urls.csv", FIELDS, sorted(({k: r.get(k, "") for k in FIELDS} for r in records), key=lambda r: (r["site"], r["url"])))
    # For the Index Engine: the URLs worth Google's attention, best first, each with what may be done.
    opp = sorted((r for r in records if r.get("index_tier") or r.get("index_action")),
                 key=lambda r: (r["index_priority"] == "", r["index_priority"] or 0, r["site"], r["url"]))
    write_csv(root / "index-opportunities.csv", OPPORTUNITY_FIELDS,
              [{**{k: r.get(k, "") for k in OPPORTUNITY_FIELDS}, "rank": n} for n, r in enumerate(opp, 1)])
    write_text(root / "sites.json", json.dumps({"generated": day, "sites": sites}, indent=1, sort_keys=True) + "\n")
    lines = ",\n".join(json.dumps(l, separators=(",", ":")) for l in sorted(mine.values(), key=lambda l: l["url"]))
    write_text(root / "leases" / f"{ENGINE}.json",
               f'{{"engine":"{ENGINE}","updated":"{day}","leases":[\n{lines}\n]}}\n')   # one lease per line: small diffs
