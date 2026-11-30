"""Per-page weekly series, kept for measuring lift after an edit (ace/lift.py).

Each source writes data/<source>/<domain>/page_weekly.csv, one row per page and week:

    gsc   page, week_start, clicks, impressions, position     ISO weeks (Monday to Sunday)
    bing  page, week_start, clicks, impressions, position     Bing's own weeks (Friday to Thursday)
    ga4   page, week_start, amazon_clicks, sessions           ISO weeks (Monday to Sunday)

Only complete weeks are written. A pull replaces the weeks it covers and keeps older weeks, so the
history grows past what the API still returns (up to MAX_WEEKS). The covered range is recorded in
the source's meta.json as {"page_weekly": {"start", "end"}}: a page with no row in a covered week
had nothing that week (the APIs leave zero rows out), while a week outside the range is unknown.
"""
from __future__ import annotations

import csv
import json
from datetime import date, timedelta
from pathlib import Path

WEEKS = 16          # weeks fetched per pull: four 28-day windows' worth, enough for before and after
MAX_WEEKS = 104     # weeks kept in the file; older rows are dropped
FILE = "page_weekly.csv"


def iso_week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def complete_iso_weeks(end: date, weeks: int = WEEKS) -> tuple[date, date]:
    """(first Monday, last Sunday) of the `weeks` complete ISO weeks that end on or before `end`."""
    last_sunday = end - timedelta(days=(end.weekday() + 1) % 7)
    return last_sunday - timedelta(days=7 * weeks - 1), last_sunday


def by_iso_week(rows, day_of, page_of, metrics: dict, start: date, end: date) -> list[dict]:
    """Sum daily rows into page x ISO-week rows. `metrics` maps output field -> function(row) -> number;
    "position" (if present) is taken as impression-weighted. Days outside [start, end] are ignored."""
    out: dict[tuple[str, date], dict] = {}
    for r in rows:
        day, page = day_of(r), page_of(r)
        if day is None or not page or not (start <= day <= end):
            continue
        key = (page, iso_week_start(day))
        e = out.setdefault(key, {"page": page, "week_start": key[1].isoformat(), **{m: 0 for m in metrics}, "_pos": 0.0})
        for name, fn in metrics.items():
            if name == "position":
                continue
            e[name] += fn(r)
        if "position" in metrics and "impressions" in metrics:
            e["_pos"] += metrics["position"](r) * metrics["impressions"](r)
    rows_out = []
    for e in out.values():
        pos = e.pop("_pos")
        if "position" in metrics:
            e["position"] = round(pos / e["impressions"], 2) if e.get("impressions") else ""
        for k, v in list(e.items()):
            if isinstance(v, float) and v.is_integer():
                e[k] = int(v)
        rows_out.append(e)
    return sorted(rows_out, key=lambda r: (r["week_start"], r["page"]))


def read(path: Path) -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8-sig") as f:
        return [dict(r) for r in csv.DictReader(f)]


def merge(path: Path, fields: list[str], rows: list[dict], start: date, end: date, max_weeks: int = MAX_WEEKS) -> int:
    """Write `rows` (weeks within [start, end]) into the file, keeping older weeks outside that range.
    Returns the number of rows written."""
    path = Path(path)
    kept = [r for r in read(path) if not (start.isoformat() <= r.get("week_start", "") <= end.isoformat())]
    combined = kept + [{k: r.get(k, "") for k in fields} for r in rows]
    if combined:
        newest = max(r["week_start"] for r in combined)
        oldest = (date.fromisoformat(newest) - timedelta(days=7 * (max_weeks - 1))).isoformat()
        combined = [r for r in combined if r["week_start"] >= oldest]
    combined.sort(key=lambda r: (r["week_start"], r["page"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(combined)
    return len(combined)


def coverage(meta_path: Path, start: date, end: date, max_weeks: int = MAX_WEEKS) -> dict:
    """The covered range after a pull of [start, end], extended by what the previous meta.json recorded
    (when the two ranges touch or overlap, so no unknown gap is claimed as covered)."""
    old = {}
    try:
        old = (json.loads(Path(meta_path).read_text()) if Path(meta_path).exists() else {}).get("page_weekly") or {}
    except ValueError:
        old = {}
    s, e = start, end
    try:
        os_, oe = date.fromisoformat(old["start"]), date.fromisoformat(old["end"])
        if os_ <= end + timedelta(days=1) and oe >= start - timedelta(days=1):
            s, e = min(s, os_), max(e, oe)
    except (KeyError, TypeError, ValueError):
        pass
    s = max(s, e - timedelta(days=7 * max_weeks - 1))
    return {"start": s.isoformat(), "end": e.isoformat()}
