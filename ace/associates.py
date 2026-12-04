"""Amazon Associates reports: read whatever exports are dropped in data/associates/, keep only
aggregates per tracking ID and period in data/associates/summary.json.

Accepted exports (Associates Central > Reports > Download), detected from their columns:

    tracking_summary   Tracking ID, Clicks, Items Ordered, Items Shipped, Revenue, Earnings / Ad Fees
    daily_trends       Date, Clicks, Items Ordered, ... (per tracking ID when the export has one)
    earnings           per item: Name, ASIN, Tracking ID, Date Shipped, Items Shipped, Revenue, Ad Fees
    orders             per item: Name, ASIN, Date, Qty, Tag

CSV or TSV, with or without a byte-order mark, with the header row anywhere in the first 10 lines
(Associates puts a title line such as "Fee-Earnings report from 2026-11-01 to 2026-11-30" above it),
numbers with thousands separators and currency symbols. "Total" rows are dropped. The report's
period comes from that title line, else from the file name, else from the rows' own dates.

Per-item exports name products (titles, prices): they never stay where git would commit them.
The loader reads them, writes the per-tag aggregates to summary.json and moves the file into
data/associates/raw/, which .gitignore keeps out of the repository. summary.json holds tags,
periods and sums only.

Duplicate and overlapping exports: dated rows are de-duplicated per (report type, tag, day); the
rolled-up records are then kept per (report type, tag) only where their periods do not overlap,
the longest (then newest) first. summary.json is itself the durable store: records already in it
stay unless a new export covers the same period.
"""
from __future__ import annotations

import csv
import io
import json
import re
import shutil
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from . import safeio

ROOT = Path("data/associates")
SUMMARY = "summary.json"
RAW = "raw"
EXTENSIONS = {".csv", ".tsv", ".txt"}
HEADER_LINES = 10
METRICS = ("clicks", "items_ordered", "items_shipped", "revenue", "earnings")
ITEM_TYPES = ("earnings", "orders")   # exports that list products
DATED_TYPES = ("daily_trends", "earnings", "orders")
TAG = re.compile(r"\b([a-z0-9][a-z0-9-]{1,40}-2[0-9])\b", re.I)
TOTAL = re.compile(r"\s*(grand\s+)?totals?\s*:?\s*", re.I)   # a whole cell: "Total", "Totals:", "Grand Total"

# Column names after normalising (lower case, "($)" and the like removed, spaces collapsed).
# Exact names first, then names that start with one of these.
COLUMNS = {
    "tag": ("tracking id", "tracking_id", "trackingid", "tag", "tracking ids", "associate tag"),
    "date": ("date shipped", "shipped date", "date", "day", "order date"),
    "clicks": ("total clicks", "clicks"),
    "items_ordered": ("total items ordered", "items ordered", "ordered items", "qty", "quantity"),
    "items_shipped": ("total items shipped", "items shipped", "shipped items"),
    "revenue": ("total revenue", "revenue", "shipped revenue", "ordered revenue"),
    "earnings": ("total earnings", "total ad fees", "earnings", "ad fees", "advertising fees", "commission", "commissions"),
    "title": ("name", "product name", "product title", "title", "item name", "item"),
    "asin": ("asin", "asin/isbn", "asin isbn"),
    "price": ("price", "item price"),
}


def _norm_header(h: str) -> str:
    h = (h or "").replace("﻿", "").strip().lower()
    h = re.sub(r"\([^)]*\)", " ", h)          # "Ad Fees($)", "Items Ordered (Amazon)"
    h = re.sub(r"[$€£%*:]", " ", h)
    return re.sub(r"\s+", " ", h).strip()


def map_columns(header: list[str]) -> dict[str, int]:
    """{field: column index} for the columns this module knows."""
    names = [_norm_header(h) for h in header]
    out: dict[str, int] = {}
    for field, wanted in COLUMNS.items():
        hit = next((i for w in wanted for i, n in enumerate(names) if n == w and i not in out.values()), None)
        if hit is None and field not in ("tag", "date", "title", "price"):  # loose match for metrics only
            hit = next((i for w in wanted for i, n in enumerate(names) if n.startswith(w) and i not in out.values()), None)
        if hit is not None:
            out[field] = hit
    return out


def number(value: str) -> float:
    """"$1,234.56" -> 1234.56; "(1.20)" -> -1.2; "1.234,56" -> 1234.56; "" and "-" -> 0."""
    s = (value or "").strip().replace(" ", "").replace(" ", "")
    neg = s.startswith("(") and s.endswith(")") or s.startswith("-")
    s = re.sub(r"[^0-9.,]", "", s)
    if not s:
        return 0.0
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
    elif "," in s:
        s = s.replace(",", "") if re.fullmatch(r"\d{1,3}(,\d{3})+", s) else s.replace(",", ".")
    try:
        x = float(s)
    except ValueError:
        return 0.0
    return -x if neg else x


DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%m-%d-%Y", "%m/%d/%y", "%d.%m.%Y", "%b %d, %Y", "%B %d, %Y",
                "%d %b %Y", "%d %B %Y", "%Y%m%d")
_DATE = (r"(?:\d{4}-\d{2}-\d{2}|\d{4}/\d{2}/\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{4}|20\d{6}|"
         r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? \d{1,2},? \d{4})")
DATE_IN_TEXT = re.compile(_DATE, re.I)
DATE_RANGE = re.compile(rf"({_DATE})\s*(?:to|through|until|-|\u2013|and)\s*({_DATE})", re.I)


def parse_date(value: str) -> date | None:
    v = (value or "").strip()
    if re.search(r"[a-z]\.", v, re.I):  # "Sept. 3, 2026"
        v = re.sub(r"\bsept\b", "Sep", v.replace(".", ""), flags=re.I)
    v = re.sub(r"\s+", " ", v)
    if re.match(r"\d{4}-\d{2}-\d{2}[T ]", v):
        v = v[:10]  # a timestamp: the day is enough
    for fmt in DATE_FORMATS:
        try:
            d = datetime.strptime(v, fmt).date()
        except ValueError:
            continue
        if date(2000, 1, 1) <= d <= date(2100, 1, 1):
            return d
    return None


def dates_in(text: str) -> list[date]:
    """The report period named in a title line or file name: a "X to Y" range when there is one,
    else every date found."""
    m = DATE_RANGE.search(text or "")
    if m:
        found = [parse_date(m.group(1)), parse_date(m.group(2))]
    else:
        found = [parse_date(x) for x in DATE_IN_TEXT.findall(text or "")]
    return [d for d in found if d]


def _decode(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


@dataclass
class Parsed:
    file: str
    report_type: str | None
    rows: list[dict]               # {tag, day (date|None), clicks, items_ordered, items_shipped, revenue, earnings}
    start: date | None
    end: date | None
    has_items: bool                # the export lists products (titles, ASINs or prices)
    rows_read: int
    skipped: dict[str, int]
    note: str = ""


def _header_row(lines: list[list[str]]) -> int | None:
    best, best_score = None, 1
    for i, row in enumerate(lines[:HEADER_LINES]):
        cols = map_columns(row)
        score = len(cols) if {"tag", "clicks", "date", "asin", "earnings"} & set(cols) else 0
        if score > best_score:
            best, best_score = i, score
    return best


def detect_type(cols: dict[str, int]) -> str | None:
    if "title" in cols or "asin" in cols:
        if "earnings" in cols or "items_shipped" in cols:
            return "earnings"
        if "items_ordered" in cols or "date" in cols:
            return "orders"
        return None
    if "date" in cols and "clicks" in cols:
        return "daily_trends"
    if "tag" in cols and ("clicks" in cols or "earnings" in cols):
        return "tracking_summary"
    return None


def parse_text(text: str, name: str = "export.csv") -> Parsed:
    """Read one export. Nothing but tags, dates and sums leaves this function."""
    lines_raw = text.splitlines()
    head = "\n".join(lines_raw[:HEADER_LINES])
    delimiter = "\t" if head.count("\t") > head.count(",") else ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    h = _header_row(rows)
    if h is None:
        return Parsed(name, None, [], None, None, False, 0, {}, "no header row with known columns in the first 10 lines")
    cols = map_columns(rows[h])
    kind = detect_type(cols)
    has_items = bool({"title", "asin", "price"} & set(cols))
    if kind is None:
        return Parsed(name, None, [], None, None, has_items, 0, {}, f"unrecognised layout: {sorted(cols)}")
    preamble = " ".join(" ".join(r) for r in rows[:h])
    period = sorted(dates_in(preamble)) or sorted(dates_in(Path(name).stem.replace("_", " ")))
    # dates come out first: "2026-10-25" or "DailyTrends-10-24-2026" would otherwise read as a tracking ID
    file_tag = (next(iter(TAG.findall(DATE_IN_TEXT.sub(" ", preamble))), "")
                or next(iter(TAG.findall(DATE_IN_TEXT.sub(" ", Path(name).stem))), ""))
    skipped: dict[str, int] = {}
    out: list[dict] = []
    read = 0
    width = max(cols.values()) + 1

    def skip(reason):
        skipped[reason] = skipped.get(reason, 0) + 1

    for row in rows[h + 1:]:
        if not any(c.strip() for c in row):
            continue
        read += 1
        first = next((c for c in row if c.strip()), "")
        tag_cell = row[cols["tag"]].strip() if "tag" in cols and len(row) > cols["tag"] else ""
        if TOTAL.fullmatch(first) or TOTAL.fullmatch(tag_cell):
            skip("total row")
            continue
        if len(row) < width:
            skip("short row")
            continue
        tag = tag_cell or file_tag
        if not tag:
            if kind == "daily_trends":
                tag = "(all)"
            else:
                skip("no tracking ID")
                continue
        day = None
        if kind in DATED_TYPES and "date" in cols:
            day = parse_date(row[cols["date"]])
            if day is None:
                skip("unreadable date")
                continue
        entry = {"tag": tag, "day": day, **{m: 0.0 for m in METRICS}}
        for m in METRICS:
            if m in cols:
                entry[m] = number(row[cols[m]])
        if kind == "orders":  # an order row has no earnings; its quantity is items ordered
            entry["earnings"] = entry["items_shipped"] = 0.0
        out.append(entry)
    days = sorted(r["day"] for r in out if r["day"])
    start = period[0] if len(period) >= 2 else (days[0] if days else (period[0] if period else None))
    end = period[-1] if len(period) >= 2 else (days[-1] if days else (period[0] if period else None))
    return Parsed(name, kind, out, start, end, has_items, read, skipped)


def parse_file(path: Path) -> Parsed:
    return parse_text(_decode(Path(path).read_bytes()), Path(path).name)


# ---------- records ----------

def _blank(kind: str, tag: str, start, end) -> dict:
    return {"report_type": kind, "tag": tag, "period_start": start.isoformat() if start else "",
            "period_end": end.isoformat() if end else "", **{m: 0.0 for m in METRICS}}


def records_from(parsed: list[Parsed], notes: list[str]) -> tuple[list[dict], int]:
    """Aggregate records per (report type, tag, period). Dated rows are de-duplicated by day first:
    the same (type, tag, day) in two exports counts once (the export that ends later wins)."""
    out: list[dict] = []
    duplicates = 0
    ordered = sorted((p for p in parsed if p.report_type), key=lambda p: (p.end or date.min, p.file))
    days: dict[tuple[str, str, date], tuple[str, dict]] = {}
    cover: dict[tuple[str, str], list[date]] = {}
    for p in ordered:
        if p.report_type in DATED_TYPES and all(r["day"] for r in p.rows):  # undated: one period record per tag
            per_day: dict[tuple[str, date], dict] = {}
            for r in p.rows:
                cell = per_day.setdefault((r["tag"], r["day"]), {m: 0.0 for m in METRICS})
                for m in METRICS:
                    cell[m] += r[m]
            for (tag, day), cell in per_day.items():
                key = (p.report_type, tag, day)
                if key in days:
                    duplicates += 1
                days[key] = (p.file, cell)
                c = cover.setdefault((p.report_type, tag), [])
                c += [d for d in (p.start, p.end) if d]
        else:
            by_tag: dict[str, dict] = {}
            for r in p.rows:
                rec = by_tag.setdefault(r["tag"], _blank(p.report_type, r["tag"], p.start, p.end))
                for m in METRICS:
                    rec[m] += r[m]
            if not p.start:
                notes.append(f"{p.file}: no report period found (title line, file name); kept, but it cannot be matched with other periods")
            out += list(by_tag.values())
    # dated rows: one record per type, tag and calendar month, clipped to the exports' coverage
    months: dict[tuple[str, str, str], dict] = {}
    for (kind, tag, day), (_, cell) in days.items():
        span = cover.get((kind, tag)) or [day]
        lo, hi = min(span + [day]), max(span + [day])
        m_start = day.replace(day=1)
        m_end = (m_start + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        rec = months.setdefault((kind, tag, m_start.isoformat()), _blank(kind, tag, max(m_start, lo), min(m_end, hi)))
        for m in METRICS:
            rec[m] += cell[m]
    out += list(months.values())
    return out, duplicates


def _span(r: dict) -> tuple[str, str]:
    return r.get("period_start") or "", r.get("period_end") or ""


def _overlaps(a: dict, b: dict) -> bool:
    (a0, a1), (b0, b1) = _span(a), _span(b)
    if not a0 or not b0:
        return not a0 and not b0  # undated records only clash with each other
    return a0 <= b1 and b0 <= a1


def _length(r: dict) -> int:
    a0, a1 = _span(r)
    try:
        return (date.fromisoformat(a1) - date.fromisoformat(a0)).days + 1
    except ValueError:
        return 0


def _choose(items: list[tuple[int, dict]]) -> list[dict]:
    """The non-overlapping records that cover the most days (weighted interval scheduling); between
    equal choices a fresh record (rank 0) beats one already in summary.json (rank 1)."""
    dated = [(rank, r) for rank, r in items if r.get("period_start") and r.get("period_end")]
    undated = [(rank, r) for rank, r in items if not (r.get("period_start") and r.get("period_end"))]
    chosen = [min(undated, key=lambda x: x[0])[1]] if undated else []
    dated.sort(key=lambda x: (x[1]["period_end"], x[1]["period_start"], x[0]))
    weight = [_length(r) * 2 + (1 - rank) for rank, r in dated]
    best = [0] * (len(dated) + 1)
    take = [False] * len(dated)
    prev = []
    for i, (_, r) in enumerate(dated):
        j = i - 1
        while j >= 0 and dated[j][1]["period_end"] >= r["period_start"]:
            j -= 1
        prev.append(j)
        with_it = weight[i] + best[j + 1]
        take[i] = with_it > best[i]
        best[i + 1] = with_it if take[i] else best[i]
    i = len(dated) - 1
    while i >= 0:
        if take[i]:
            chosen.append(dated[i][1])
            i = prev[i]
        else:
            i -= 1
    return chosen


def dedupe(fresh: list[dict], kept: list[dict], notes: list[str]) -> tuple[list[dict], int]:
    """Per (report type, tag), the records whose periods do not overlap, chosen to cover the most
    days (a fresh export wins a tie with what summary.json already holds). Records left out are
    counted, and noted when they were not simply a duplicate or a part of a kept record."""
    groups: dict[tuple[str, str], list[tuple[int, dict]]] = {}
    for rank, records in ((0, fresh), (1, kept)):
        for r in records:
            groups.setdefault((r["report_type"], r["tag"]), []).append((rank, r))
    out, dropped = [], 0
    for (kind, tag), items in sorted(groups.items()):
        chosen = _choose(items)
        ids = {id(r) for r in chosen}
        for _, r in items:
            if id(r) in ids:
                continue
            dropped += 1
            clash = next((c for c in chosen if _overlaps(c, r)), None)
            inside = clash is not None and _span(clash)[0] <= _span(r)[0] and _span(r)[1] <= _span(clash)[1]
            if clash is not None and not inside:
                notes.append(f"{kind} {tag}: {_span(r)[0]}..{_span(r)[1]} overlaps {_span(clash)[0]}..{_span(clash)[1]} "
                             "and was left out (not double counted)")
        out += sorted(chosen, key=_span)
    return out, dropped


def tag_totals(records: list[dict]) -> dict[str, dict]:
    """Per tag: clicks, items and earnings over the records' periods. A tracking-ID summary is the
    preferred source; without one, clicks come from daily trends and earnings from the earnings
    report, items shipped from the earnings report and items ordered from orders or daily trends."""
    by_tag: dict[str, dict[str, list[dict]]] = {}
    for r in records:
        by_tag.setdefault(r["tag"], {}).setdefault(r["report_type"], []).append(r)
    preference = {
        "clicks": ("tracking_summary", "daily_trends"),
        "earnings": ("tracking_summary", "earnings"),
        "items_shipped": ("tracking_summary", "earnings"),
        "items_ordered": ("tracking_summary", "orders", "daily_trends"),
        "revenue": ("tracking_summary", "earnings"),
    }
    out = {}
    for tag, kinds in sorted(by_tag.items()):
        t: dict = {"sources": {}}
        used: list[dict] = []
        for metric, order in preference.items():
            kind = next((k for k in order if k in kinds), None)
            t[metric] = round(sum(r[metric] for r in kinds.get(kind, [])), 2) if kind else 0.0
            if kind:
                t["sources"][metric] = kind
                used += kinds[kind]
        starts = [r["period_start"] for r in used if r.get("period_start")]
        ends = [r["period_end"] for r in used if r.get("period_end")]
        t["period_start"], t["period_end"] = (min(starts) if starts else ""), (max(ends) if ends else "")
        out[tag] = t
    return out


# ---------- the loader ----------

def _exports(root: Path) -> list[Path]:
    files = []
    for folder in (root, root / RAW):
        if folder.is_dir():
            files += [p for p in sorted(folder.iterdir()) if p.is_file() and p.suffix.lower() in EXTENSIONS]
    return files


def _move_to_raw(path: Path, root: Path) -> Path:
    raw = root / RAW
    raw.mkdir(parents=True, exist_ok=True)
    target = raw / path.name
    n = 1
    while target.exists():
        target = raw / f"{path.stem}-{n}{path.suffix}"
        n += 1
    shutil.move(str(path), target)
    return target


def ingest(root: Path = ROOT, write: bool = True, now: datetime | None = None) -> dict:
    """Read every export in the folder (and raw/), merge with summary.json, and return the summary.
    With `write`, summary.json is rewritten and per-item exports are moved into raw/."""
    root = Path(root)
    now = now or datetime.now(timezone.utc).replace(microsecond=0)
    old = {}
    try:
        old = json.loads((root / SUMMARY).read_text()) if (root / SUMMARY).exists() else {}
    except ValueError:
        old = {}
    parsed, files, notes = [], [], []
    for path in _exports(root):
        try:
            p = parse_file(path)
        except Exception as exc:  # one broken file must not cost the others
            files.append({"file": path.name, "report_type": None, "rows_read": 0, "rows_used": 0, "rows_skipped": {},
                          "note": f"could not read: {type(exc).__name__}"})
            continue
        info = {"file": path.name, "report_type": p.report_type, "period_start": p.start.isoformat() if p.start else "",
                "period_end": p.end.isoformat() if p.end else "", "rows_read": p.rows_read, "rows_used": len(p.rows),
                "rows_skipped": p.skipped, "per_item": p.has_items}
        if p.note:
            info["note"] = p.note
        if write and (p.has_items or p.report_type in ITEM_TYPES) and path.parent == root:
            _move_to_raw(path, root)  # product titles never stay where git commits them
            info["moved_to"] = f"{RAW}/"
        files.append(info)
        parsed.append(p)
    fresh, duplicate_days = records_from(parsed, notes)
    kept = [r for r in (old.get("records") or []) if isinstance(r, dict) and r.get("report_type") and r.get("tag")]
    kept = [{"report_type": r["report_type"], "tag": r["tag"], "period_start": r.get("period_start", ""),
             "period_end": r.get("period_end", ""), **{m: float(r.get(m) or 0) for m in METRICS}} for r in kept]
    records, dropped = dedupe(fresh, kept, notes)
    for r in records:
        for m in METRICS:
            r[m] = round(r[m], 2)
    skipped: dict[str, int] = {}
    for f in files:
        for reason, n in (f.get("rows_skipped") or {}).items():
            skipped[reason] = skipped.get(reason, 0) + n
    summary = {
        "generated": now.isoformat(),
        "note": "Aggregates per Associates tracking ID and period only; product-level exports are kept out of the repository (raw/).",
        "tags": tag_totals(records),
        "records": records,
        "validation": {"files": files, "rows_skipped": skipped, "duplicate_days_dropped": duplicate_days,
                       "overlapping_records_dropped": dropped, "notes": notes},
    }
    unchanged = {k: v for k, v in old.items() if k != "generated"} == {k: v for k, v in summary.items() if k != "generated"}
    if write and parsed and not unchanged:  # an unchanged summary is not rewritten (no weekly diff)
        root.mkdir(parents=True, exist_ok=True)
        safeio.write_text(root / SUMMARY, json.dumps(summary, indent=1) + "\n")
    return summary


def validation_report(summary: dict) -> str:
    v = summary.get("validation") or {}
    lines = [f"{len(summary.get('tags') or {})} tracking IDs, {len(summary.get('records') or [])} records "
             f"from {len(v.get('files') or [])} export(s)"]
    for f in v.get("files") or []:
        skipped = ", ".join(f"{n} {k}" for k, n in sorted((f.get("rows_skipped") or {}).items()))
        lines.append(f"  {f['file']}: {f.get('report_type') or 'not read'} {f.get('period_start', '')}..{f.get('period_end', '')}, "
                     f"{f.get('rows_used', 0)} of {f.get('rows_read', 0)} rows used" + (f" (skipped: {skipped})" if skipped else "")
                     + (f"; {f['note']}" if f.get("note") else "") + (f"; moved to {f['moved_to']}" if f.get("moved_to") else ""))
    if v.get("duplicate_days_dropped"):
        lines.append(f"  {v['duplicate_days_dropped']} duplicate day(s) from overlapping exports counted once")
    if v.get("overlapping_records_dropped"):
        lines.append(f"  {v['overlapping_records_dropped']} overlapping period record(s) left out")
    lines += [f"  note: {n}" for n in v.get("notes") or []]
    return "\n".join(lines)


def load_tag_stats(root: Path = ROOT, write: bool = True):
    """{tag: data.TagStats} from the exports and summary.json (see `ingest`)."""
    from .data import TagStats
    summary = ingest(root, write=write)
    return {tag: TagStats(clicks=t.get("clicks", 0.0), items=t.get("items_shipped") or t.get("items_ordered") or 0.0,
                          earnings=t.get("earnings", 0.0))
            for tag, t in (summary.get("tags") or {}).items() if tag != "(all)"}
