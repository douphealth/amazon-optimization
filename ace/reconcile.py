"""Set the Associates reports against GA4's outbound Amazon clicks, period by period.

Associates counts clicks and earnings per tracking ID; GA4 counts outbound Amazon clicks per site. The
two only meet where the sites and the tracking IDs can be matched without guessing, so the unit is a
group of sites joined by any tracking ID they share (sites.yaml tags or default_tag, and every ID seen
live on their pages): papalex-20 on two sites makes them one unit. Nothing is split between sites or
attributed to a page.

For every Associates period that reports clicks (tracking-ID summary preferred, else daily trends):
  associates_clicks   the unit's tracking IDs over the period (all of them, or the period is `incomplete`)
  ga4_clicks          the unit's sites' outbound Amazon clicks over the same days (data/ga4/<domain>/daily.csv),
                      only when every site records outbound clicks and every day is present
  earnings, returns   from the same period's reports, when there are any
  ratio               associates_clicks / ga4_clicks

Status (thresholds are rules of thumb, not Amazon's figures: ad blockers and consent hide clicks from
GA4, so Associates normally sees more):
  consistent          RATIO_LOW <= ratio <= RATIO_HIGH
  associates_low      Associates sees far fewer clicks than GA4: links may carry an ID that is not
                      registered (Amazon credits nothing), or a page's ID belongs to another account
  ga4_low             GA4 sees far fewer: outbound-click tracking is missing on some pages or blocked
  too_few_clicks      under MIN_CLICKS on both sides: no conclusion
  incomplete          a tracking ID of the unit has no report for the period (unknown, never 0)
  ga4_unavailable     a site does not record outbound clicks, or GA4 has no data for some day
Missing data stays missing: no figure here is ever filled in with 0.
"""
from __future__ import annotations

import csv
import json
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from . import associates, safeio

OUT = Path("data/associates/reconcile.json")
CLICK_SOURCES = ("tracking_summary", "daily_trends")
EARNING_SOURCES = ("tracking_summary", "earnings")
RATIO_LOW, RATIO_HIGH = 0.5, 3.0
MIN_CLICKS = 20
TAG_SPLIT = re.compile(r"[\s;|,]+")


def live_tags(reports: Path = Path("reports")) -> dict[str, set[str]]:
    """{domain: tracking IDs on its pages} from the newest weekly report's pages.csv."""
    dated = sorted(p for p in Path(reports).glob("20[0-9][0-9]-[0-9][0-9]-[0-9][0-9]") if (p / "pages.csv").exists())
    if not dated:
        return {}
    out: dict[str, set[str]] = {}
    with open(dated[-1] / "pages.csv", newline="") as fh:
        for row in csv.DictReader(fh):
            tags = {t for t in TAG_SPLIT.split(row.get("tags") or "") if associates.TAG.fullmatch(t)}
            out.setdefault(row.get("site", ""), set()).update(tags)
    return out


def units(site_tags: dict[str, set[str]]) -> list[tuple[list[str], list[str]]]:
    """[(sites, tracking IDs)]: sites joined, transitively, by any tracking ID they share."""
    parent = {d: d for d in site_tags}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    owner: dict[str, str] = {}
    for d, tags in site_tags.items():
        for t in tags:
            if t in owner:
                parent[find(d)] = find(owner[t])
            else:
                owner[t] = d
    groups: dict[str, list[str]] = {}
    for d in site_tags:
        groups.setdefault(find(d), []).append(d)
    return sorted((sorted(ds), sorted({t for d in ds for t in site_tags[d]})) for ds in groups.values())


def ga4_daily(domain: str, root: Path = Path("data/ga4")) -> tuple[dict[date, int], str]:
    """({day: outbound Amazon clicks}, why it is unusable or ''). A file written before daily clicks were
    pulled has no amazon_clicks column: unknown, not zero."""
    meta_path, path = Path(root) / domain / "meta.json", Path(root) / domain / "daily.csv"
    try:
        meta = json.loads(meta_path.read_text())
    except (OSError, ValueError):
        return {}, "no GA4 data for the site"
    if not int(meta.get("click_events") or 0):
        return {}, "GA4 records no outbound clicks on the site"
    try:
        with open(path, newline="") as fh:
            rows = list(csv.DictReader(fh))
    except OSError:
        return {}, "no GA4 daily file"
    if not rows or "amazon_clicks" not in rows[0]:
        return {}, "GA4 daily file predates daily Amazon clicks (next GA4 pull adds them)"
    out = {}
    for r in rows:
        try:
            if r["amazon_clicks"] != "":
                out[date.fromisoformat(r["date"])] = int(float(r["amazon_clicks"]))
        except ValueError:
            continue
    return out, ""


def _days(start: date, end: date):
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


def _status(assoc: float, ga4: int) -> str:
    if assoc < MIN_CLICKS and ga4 < MIN_CLICKS:
        return "too_few_clicks"
    if not ga4:
        return "ga4_low"
    ratio = assoc / ga4
    return "associates_low" if ratio < RATIO_LOW else "ga4_low" if ratio > RATIO_HIGH else "consistent"


def reconcile(summary: dict | None, site_tags: dict[str, set[str]], ga4_root: Path = Path("data/ga4")) -> dict:
    """{generated_from, units: [{sites, tags, periods: [...], status}]} (see the module notes)."""
    records = [r for r in ((summary or {}).get("records") or []) if isinstance(r, dict) and r.get("tag")]
    ga4 = {d: ga4_daily(d, ga4_root) for ds, _ in units(site_tags) for d in ds}
    out: list[dict[str, Any]] = []
    for sites, tags in units(site_tags):
        mine = [r for r in records if r["tag"] in tags]
        if not mine:
            out.append({"sites": sites, "tags": tags, "status": "missing", "periods": [],
                        "reason": "no imported Associates export covers " + ", ".join(tags)})
            continue
        source = next((k for k in CLICK_SOURCES if any(r["report_type"] == k for r in mine)), None)
        periods: list[dict[str, Any]] = []
        spans = sorted({(r["period_start"], r["period_end"]) for r in mine if r["report_type"] == source and r["period_start"]})
        for ps, pe in spans:
            same = [r for r in mine if (r["period_start"], r["period_end"]) == (ps, pe)]
            click_rows = [r for r in same if r["report_type"] == source]
            covered = {r["tag"] for r in click_rows}
            p: dict[str, Any] = {"period_start": ps, "period_end": pe, "source": source,
                 "associates_clicks": round(sum(float(r.get("clicks") or 0) for r in click_rows), 2)}
            # only an export with an earnings column says anything about earnings (a clicks-only summary does not)
            earn_kind = next((k for k in EARNING_SOURCES
                              if any(r["report_type"] == k and associates.has_field(r, "earnings") for r in same)), None)
            if earn_kind:
                earned = [r for r in same if r["report_type"] == earn_kind and associates.has_field(r, "earnings")]
                p["earnings"] = round(sum(float(r.get("earnings") or 0) for r in earned), 2)
                # no Returns column: returns are unknown (None), never 0
                p["items_returned"] = (round(sum(float(r.get("items_returned") or 0) for r in earned), 2)
                                       if all(associates.has_field(r, "items_returned") for r in earned) else None)
                p["earnings_complete"] = {r["tag"] for r in earned} >= set(tags)
            missing_tags = sorted(set(tags) - covered)
            start, end = date.fromisoformat(ps), date.fromisoformat(pe)
            why = next((f"{d}: {w}" for d in sites for w in [ga4[d][1]] if w), "")
            if not why:
                gaps = [d for d in sites for day in _days(start, end) if day not in ga4[d][0]]
                why = f"GA4 has no daily figure for {len(gaps)} site-day(s) of the period" if gaps else ""
            if missing_tags:
                p.update(status="incomplete", reason="no report for " + ", ".join(missing_tags) + " in this period (unknown, not 0)")
            elif why:
                p.update(status="ga4_unavailable", reason=why)
            else:
                g = sum(ga4[d][0][day] for d in sites for day in _days(start, end))
                p["ga4_clicks"] = g
                p["ratio"] = round(p["associates_clicks"] / g, 3) if g else None
                p["status"] = _status(p["associates_clicks"], g)
                if p.get("earnings_complete") and p["associates_clicks"]:
                    p["epc_associates"] = round(p["earnings"] / p["associates_clicks"], 4)
                if p.get("earnings_complete") and g:
                    p["earnings_per_ga4_click"] = round(p["earnings"] / g, 4)
            periods.append(p)
        decided = [p["status"] for p in periods if p["status"] in ("consistent", "associates_low", "ga4_low")]
        status = decided[-1] if decided else (periods[-1]["status"] if periods else "missing")
        out.append({"sites": sites, "tags": tags, "status": status, "periods": periods,
                    **({} if periods else {"reason": "the exports for these IDs report no clicks"})})
    return {"units": out}


def site_tags_for(cfg, reports: Path = Path("reports")) -> dict[str, set[str]]:
    """{domain: tracking IDs}: the ones sites.yaml expects plus the ones seen live."""
    live = live_tags(reports)
    return {d: set(tags) | live.get(d, set()) for d, tags in associates.expected_tags(cfg).items()}


def run(cfg, summary: dict | None = None, reports: Path = Path("reports"), ga4_root: Path = Path("data/ga4"),
        out: Path | None = OUT) -> dict:
    summary = associates.load_summary() if summary is None else summary
    result = reconcile(summary, site_tags_for(cfg, reports), ga4_root)
    if out is not None and summary:   # nothing imported: nothing to write
        target = associates.root_for(Path(out).parent) / Path(out).name
        safeio.write_text(target, json.dumps(result, indent=1, sort_keys=True) + "\n")
    return result


def report(result: dict) -> str:
    lines = ["GA4 outbound Amazon clicks against Associates clicks (per group of sites sharing tracking IDs):"]
    for u in result["units"]:
        head = f"  {', '.join(u['sites'])} [{', '.join(u['tags'])}]: {u['status']}"
        last = u["periods"][-1] if u["periods"] else None
        if last and "ga4_clicks" in last:
            head += (f" ({last['period_start']}..{last['period_end']}: Associates {last['associates_clicks']:g}, "
                     f"GA4 {last['ga4_clicks']}, ratio {last['ratio']})")
        elif last or u.get("reason"):
            head += f" ({(last or {}).get('reason') or u.get('reason')})"
        lines.append(head)
    return "\n".join(lines)
