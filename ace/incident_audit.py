"""Read-only incident reconciliation over two dated reports and the ACE edit ledger.

This diagnoses evidence, not causation. It never restores HTML, sets noindex, sends indexing
requests, changes tags, or dismisses a guard. Missing rows remain a separate category.
"""
from __future__ import annotations

import csv
from collections import defaultdict
from datetime import date
from pathlib import Path

from .config import norm_url

REMOVALS = {"box_removed", "rollback", "restored", "affiliate_link_removed"}
REQUIRED = {"site", "url", "status", "words", "amazon_links", "issues"}


def _day(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _snapshot(path, sites):
    out = {}
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if not REQUIRED.issubset(reader.fieldnames or ()):
            raise ValueError(f"{path.name}: incomplete crawl columns")
        for r in reader:
            if r["site"] not in sites or not r["url"]:
                continue
            key = norm_url(r["url"])
            if key.split("/", 1)[0] != r["site"]:
                continue
            ident = (r["site"], key)
            if ident in out:
                raise ValueError(f"duplicate canonical URL in crawl: {r['url']}")
            out[ident] = r
    return out


def _number(value):
    try:
        x = int(value)
        return x if x >= 0 else None
    except (ValueError, TypeError):
        return None


def _loaded(r):
    return (r is not None and str(r.get("status")) == "200"
            and (_number(r.get("words")) or 0) > 0
            and _number(r.get("amazon_links")) is not None)


def build(sites, before=None, after=None, reports=Path("reports"), ledger=Path("data/edits.csv")):
    """Compare explicit snapshots (default newest two) and retain evidence for each affected URL."""
    sites = set(sites)
    dates = sorted(p.name for p in Path(reports).iterdir() if p.is_dir()
                   and _day(p.name) and _day(p.name) <= date.today() and (p / "pages.csv").is_file())
    after = after or (dates[-1] if dates else None)
    if after not in dates:
        raise ValueError("comparison date has no crawl")
    earlier = [d for d in dates if d < after]
    before = before or (earlier[-1] if earlier else None)
    if before not in earlier:
        raise ValueError("baseline must be a dated crawl before comparison")
    old = _snapshot(Path(reports) / before / "pages.csv", sites)
    new = _snapshot(Path(reports) / after / "pages.csv", sites)
    edits = defaultdict(list)
    ledger_available = Path(ledger).is_file()
    if ledger_available:
        with Path(ledger).open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            if not {"date", "site", "url", "change"}.issubset(reader.fieldnames or ()):
                raise ValueError("edit ledger has incomplete columns")
            for r in reader:
                if r["site"] in sites and r["url"] and _day(r["date"]) and before <= r["date"] <= after:
                    edits[(r["site"], norm_url(r["url"]))].append({"date": r["date"], "change": r["change"]})
    groups = {site: {"baseline_pages": 0, "current_pages": 0, "comparable_pages": 0,
                     "links_before_comparable": 0, "links_after_comparable": 0,
                     "gross_links_lost": 0, "gross_links_gained": 0,
                     "dropped_linked_pages": 0, "unreadable_linked_pages": 0,
                     "loss_classes": {}, "affected": []} for site in sorted(sites)}
    for (site, _), _r in new.items():
        groups[site]["current_pages"] += 1
    for ident, a in old.items():
        site, _key = ident
        s, b = groups[site], new.get(ident)
        s["baseline_pages"] += 1
        if not _loaded(a):
            continue
        prev = _number(a["amazon_links"])
        evidence = sorted(edits.get(ident, []), key=lambda x: (x["date"], x["change"]))
        classification = ("recorded_removal" if any(e["change"] in REMOVALS for e in evidence)
                          else "other_ace_edit" if evidence
                          else "no_ace_edit_in_window" if ledger_available else "ledger_unavailable")
        row = {"url": a["url"], "before_links": prev, "ledger": evidence,
               "classification": classification}
        if b is None or not _loaded(b):
            if prev:
                kind = "dropped_from_crawl" if b is None else "unreadable"
                s["dropped_linked_pages" if b is None else "unreadable_linked_pages"] += 1
                s["affected"].append({**row, "kind": kind, "after_links": None})
            continue
        curr = _number(b["amazon_links"])
        s["comparable_pages"] += 1
        s["links_before_comparable"] += prev
        s["links_after_comparable"] += curr
        if curr < prev:
            lost = prev - curr
            s["gross_links_lost"] += lost
            bucket = s["loss_classes"].setdefault(classification, {"pages": 0, "links": 0})
            bucket["pages"] += 1
            bucket["links"] += lost
            s["affected"].append({**row, "kind": "link_loss", "after_links": curr})
        elif curr > prev:
            s["gross_links_gained"] += curr - prev
        if prev and "noindex" not in a["issues"].split() and "noindex" in b["issues"].split():
            s["affected"].append({**row, "kind": "turned_noindex", "after_links": curr})
    for s in groups.values():
        s["affected"].sort(key=lambda r: (r["kind"], -r["before_links"], r["url"]))
    return {"before": before, "after": after, "ledger_available": ledger_available,
            "note": "Recorded edit timing is not causation; missing URLs and failed reads are not lost links. No writes.",
            "sites": groups}


def summary(report):
    lines = [f"Incident audit {report['before']} -> {report['after']} (read-only)",
             report["note"]]
    for domain, s in report["sites"].items():
        lines.append(f"{domain}: {s['comparable_pages']} comparable pages; "
                     f"{s['gross_links_lost']} links lost, {s['gross_links_gained']} gained; "
                     f"{s['dropped_linked_pages']} previously linked URLs absent, "
                     f"{s['unreadable_linked_pages']} unreadable")
        for kind, counts in sorted(s["loss_classes"].items()):
            lines.append(f"  {kind}: {counts['pages']} pages, {counts['links']} links")
    return "\n".join(lines)
