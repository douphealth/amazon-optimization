"""Amazon Associates reports: read whatever exports are dropped in data/associates/, keep only
aggregates per tracking ID and period in data/associates/summary.json.

Accepted exports (Associates Central > Reports > Download), detected from their columns:

    tracking_summary   Tracking ID, Clicks, Items Ordered, Items Shipped, Revenue, Earnings / Ad Fees
    daily_trends       Date, Clicks, Items Ordered, ... (per tracking ID when the export has one)
    earnings           per item: Name, ASIN, Tracking ID, Date Shipped, Items Shipped, Revenue, Ad Fees
    orders             per item: Name, ASIN, Date, Qty, Tag

CSV, TSV (Associates' "CSV" download may arrive as a .txt file) or Excel .xlsx (first worksheet, read
with the standard library), with or without a byte-order mark, with the header row anywhere in the first 10 lines
(Associates puts a title line such as "Fee-Earnings report from 2026-11-01 to 2026-11-30" above it),
numbers with thousands separators and currency symbols. "Total" rows are dropped. The report's
period comes from that title line, else from the file name, else from the rows' own dates.

Per-item exports name products (titles, prices): they never stay where git would commit them.
The loader reads them, writes the per-tag aggregates to summary.json and moves the file into
data/associates/raw/, which .gitignore keeps out of the repository. summary.json holds tags,
periods and sums only. XML downloads are not read: download CSV (or XLSX) instead.

Checks before anything is stored (a refused file adds nothing; its tags stay "missing"):
- Total row: Associates ends most exports with one. The rows must add up to it (RECONCILE_ABS dollars
  or items plus RECONCILE_REL of the total, for rounding); otherwise rows were lost or mis-read and the
  file is refused. `reconciled` per file: yes, no_total_row, subtotals (several Total rows), mismatch.
- Currency: every site uses amazon.com tags, so amounts must be US dollars. An export whose money
  columns or title name another currency (GBP, EUR, CA$, £, ...) is refused, never converted.
- Returns: a Returns / Items Returned column is kept as items_returned. Earnings and revenue are taken
  as the report states them (net of returns and adjustments when Amazon nets them in the export).

Duplicate and overlapping exports: dated rows are de-duplicated per (report type, tag, day); the
rolled-up records are then kept per (report type, tag) only where their periods do not overlap,
the longest (then newest) first. summary.json is itself the durable store: records already in it
stay unless a new export covers the same period.

Revenue state, per tracking ID and per site (`revenue_states`), judged on the day it is asked:

    missing         no imported export reports earnings for the tracking ID (none at all, clicks only, or
                    an unreadable figure). Never read as $0.
    stale           an export does, but its newest covered day is more than STALE_DAYS (10) days old,
                    or it has no known period. `last` keeps what it showed (measured / measured_zero);
                    stale figures are not used as current EPC or weights.
    measured_zero   a current export covers the tracking ID and shows earnings of $0 or less.
    measured        a current export shows earnings above $0.

10 days: the same threshold as every other source (ace/health.py, ace/intelligence.py); a weekly
export (or one per weekly run) always stays current, a monthly one does not.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from . import safeio

ROOT = Path("data/associates")
SUMMARY = "summary.json"
RAW = "raw"


def root_for(root: Path = ROOT) -> Path:
    """Optional private Associates directory; explicit test/import roots stay explicit.

    Do not silently fall back to a public checkout if the configured private path is invalid.
    Environment configuration is evaluated at call time (not at module import).
    """
    root = Path(root)
    configured = os.environ.get("ACE_ASSOCIATES_DIR", "").strip()
    if not configured or root.resolve() != ROOT.resolve():
        return root
    path = Path(configured).expanduser()
    if not path.is_absolute():
        raise ValueError("ACE_ASSOCIATES_DIR must be an absolute private directory")
    path = path.resolve()
    # Find the checkout even when invoked from a subdirectory.
    cwd = Path.cwd().resolve()
    checkout = next((p for p in (cwd, *cwd.parents) if (p / ".git").exists()), cwd)
    if path == checkout or path.is_relative_to(checkout) or checkout.is_relative_to(path):
        raise ValueError("ACE_ASSOCIATES_DIR must be outside the repository checkout")
    return path


EXTENSIONS = {".csv", ".tsv", ".txt", ".xlsx"}
STALE_DAYS = 10
RECENT_DAYS = 30     # the window a tag's current revenue state is judged on (see tag_totals)
STATES = ("missing", "stale", "measured_zero", "measured")
CURRENT = ("measured", "measured_zero")      # states whose figures count as current measurements
HEADER_LINES = 10
METRICS = ("clicks", "items_ordered", "items_shipped", "items_returned", "revenue", "earnings")
CURRENCY = "USD"     # every site's tracking IDs are amazon.com (US) tags; figures in another currency are refused
# Money in another currency: an ISO code, or a symbol that is not the plain dollar sign. Never converted
# (no invented exchange rate): such an export is refused and the tag stays "missing".
# Match 3-letter ISO codes case-sensitively so ordinary English words like "try" in a preamble
# are never misread as Turkish Lira (TRY); currency symbols and prefixed dollars match anywhere.
FOREIGN_MONEY = re.compile(r"\b(GBP|EUR|CAD|AUD|JPY|INR|MXN|BRL|SEK|PLN|TRY|AED|SAR|SGD|EGP)\b|[£€¥₹]|"
                           r"\b(?:C|CA|A|AU|MX|R|S)\$")
RECONCILE_ABS = 0.02  # dollars (or items) of rounding allowed between the rows' sum and the report's Total row
RECONCILE_REL = 0.001
ITEM_TYPES = ("earnings", "orders")   # exports that list products
DATED_TYPES = ("daily_trends", "earnings", "orders")
TAG = re.compile(r"\b([a-z0-9][a-z0-9-]{1,40}-2[0-9])\b", re.I)
US_TAG_SUFFIX = "-20"   # amazon.com tracking IDs end in -20 (amazon.ca's do too: a .ca export is not told apart here)
# Amazon's export file names start with the report's name: "Fee-DailyTrends-<tag>-<dates>.csv".
REPORT_PREFIX = re.compile(r"^(?:(?:fee|fees|daily[ _-]?trends|earnings|orders|tracking|summary|report|bounty|"
                           r"link[ _-]?type|trends)[ _-]+)+", re.I)
TOTAL = re.compile(r"\s*(grand\s+)?totals?\s*:?\s*", re.I)   # a whole cell: "Total", "Totals:", "Grand Total"

# Column names after normalising (lower case, "($)" and the like removed, spaces collapsed).
# Exact names first, then names that start with one of these.
COLUMNS = {
    "tag": ("tracking id", "tracking_id", "trackingid", "tag", "tracking ids", "associate tag"),
    "date": ("date shipped", "shipped date", "date", "day", "order date"),
    "clicks": ("total clicks", "clicks"),
    "items_ordered": ("total items ordered", "items ordered", "ordered items", "qty", "quantity"),
    "items_shipped": ("total items shipped", "items shipped", "shipped items"),
    "items_returned": ("total returns", "returns", "items returned", "returned items"),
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
    # A refund can be written "-1.20", "$-1.20", "-$1.20", "\u22121.20" (Unicode minus), "($1.20)",
    # "$(1.20)" or "1.20-": judge the sign on the text without currency marks and letters.
    signed = re.sub(r"[^0-9.,()\-\u2212\u2012\u2013]", "", s)
    neg = (signed.startswith(("-", "\u2212", "\u2012", "\u2013")) or signed.endswith(("-", "\u2212"))
           or (signed.startswith("(") and signed.endswith(")")))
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
    if re.fullmatch(r"\d{5}(\.\d+)?", v) and 36526 <= float(v) <= 73051:  # an Excel date serial (2000..2100)
        return date(1899, 12, 30) + timedelta(days=int(float(v)))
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
    rows: list[dict]               # {tag, day (date|None), clicks, items_ordered, items_shipped, items_returned, revenue, earnings}
    start: date | None
    end: date | None
    has_items: bool                # the export lists products (titles, ASINs or prices)
    rows_read: int
    skipped: dict[str, int]
    note: str = ""
    reconciled: str = ""           # "yes": the rows sum to the report's Total row; "no_total_row"; "" (not read)
    currency: str = ""
    fields: tuple = ()             # the METRICS the export has a column for (an absent column is unknown, not 0)
    name_only: str = ""            # the tracking ID only the file name gives (no tag column, none in the title)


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
    title_tag = next(iter(TAG.findall(DATE_IN_TEXT.sub(" ", preamble))), "")
    name_tag = next(iter(TAG.findall(REPORT_PREFIX.sub("", DATE_IN_TEXT.sub(" ", Path(name).stem).strip()))), "")
    file_tag = title_tag or name_tag
    # a name someone typed on the file is not Amazon's word that the ID is registered (see registration)
    name_only = name_tag if not title_tag and "tag" not in cols else ""
    money_cols = [cols[m] for m in ("revenue", "earnings") if m in cols] + ([cols["price"]] if "price" in cols else [])
    header_money = " ".join(rows[h][i] for i in money_cols if i < len(rows[h]))
    # a money column's header is a label, not prose: "Ad Fees (gbp)" names its currency in any case
    foreign = FOREIGN_MONEY.search(header_money.upper() + " " + preamble)
    skipped: dict[str, int] = {}
    out: list[dict] = []
    totals: list[dict] = []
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
            totals.append({m: number(row[cols[m]]) for m in METRICS if m in cols and len(row) > cols[m]})
            continue
        if len(row) < width:
            skip("short row")
            continue
        if not foreign:  # before any row is skipped: one foreign amount refuses the whole export
            foreign = FOREIGN_MONEY.search(" ".join(row[i] for i in money_cols if i < len(row)))
        tag = tag_cell or file_tag
        if tag and not tag.lower().endswith(US_TAG_SUFFIX):
            skip("non-US tracking ID")  # amazon.co.uk/.de (-21), .co.jp (-22): another currency, never summed as USD
            continue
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
    if foreign:  # never summed as dollars, never converted: the tag stays "missing" until a USD export
        return Parsed(name, None, [], start, end, has_items, read, skipped,
                      f"refused: amounts in {foreign.group(0).upper()}, not {CURRENCY}; download the amazon.com report in US dollars",
                      currency=foreign.group(0).upper())
    reconciled = "no_total_row"
    if totals and out:  # (no rows: nothing is stored, so there is nothing to check)
        grand = totals[-1]  # the last Total row is the report's grand total
        off = [f"{m} {sum(r[m] for r in out):.2f} vs Total {t:.2f}" for m, t in grand.items()
               if abs(sum(r[m] for r in out) - t) > RECONCILE_ABS + RECONCILE_REL * abs(t)]
        # Also verify multi-total exports: either rows sum to the final grand total, OR the
        # preceding subtotal rows sum to the final grand total (else the file is truncated/corrupt).
        subtotals_ok = False
        if off and len(totals) > 1:
            sub_sum = {m: sum(sub.get(m, 0.0) for sub in totals[:-1]) for m in grand}
            subtotals_ok = all(abs(sub_sum[m] - t) <= RECONCILE_ABS + RECONCILE_REL * abs(t) for m, t in grand.items())
        if off and not subtotals_ok:  # rows lost or mis-read: refuse the file, never store numbers that disagree with it
            return Parsed(name, None, [], start, end, has_items, read, skipped,
                          "refused: rows do not add up to the report's Total row (" + "; ".join(off) + ")",
                          reconciled="mismatch", currency=CURRENCY)
        reconciled = "yes" if not off else "subtotals"
    fields = tuple(m for m in METRICS if m in cols and not (kind == "orders" and m in ("earnings", "items_shipped")))
    return Parsed(name, kind, out, start, end, has_items, read, skipped, reconciled=reconciled, currency=CURRENCY,
                  fields=fields, name_only=name_only)


def xlsx_text(raw: bytes) -> str:
    """The first worksheet of an .xlsx workbook as tab-separated text (shared and inline strings,
    numbers as written). Standard library only; formulas give their cached value."""
    import zipfile
    from xml.etree import ElementTree as ET
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        names = z.namelist()
        shared = []
        if "xl/sharedStrings.xml" in names:
            for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", ns):
                shared.append("".join(t.text or "" for t in si.iter(f"{{{ns['m']}}}t")))
        sheets = sorted((n for n in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)),
                        key=lambda n: int(re.findall(r"\d+", n)[-1]))
        if not sheets:
            return ""
        root = ET.fromstring(z.read(sheets[0]))
    lines = []
    for row in root.iter(f"{{{ns['m']}}}row"):
        cells: dict[int, str] = {}
        for c in row.findall("m:c", ns):
            ref = re.match(r"([A-Z]+)", c.get("r") or "")
            col = 0
            for ch in (ref.group(1) if ref else ""):
                col = col * 26 + ord(ch) - 64
            col = (col - 1) if ref else len(cells)
            kind, v = c.get("t"), c.find("m:v", ns)
            if kind == "s" and v is not None:
                text = shared[int(v.text)] if (v.text or "").isdigit() and int(v.text) < len(shared) else ""
            elif kind == "inlineStr":
                text = "".join(t.text or "" for t in c.iter(f"{{{ns['m']}}}t"))
            else:
                text = v.text if v is not None and v.text is not None else ""
            cells[col] = text.replace("\t", " ").replace("\n", " ")
        if cells:
            lines.append("\t".join(cells.get(i, "") for i in range(max(cells) + 1)))
    return "\n".join(lines) + "\n"


def parse_file(path: Path) -> Parsed:
    path = Path(path)
    if path.suffix.lower() == ".xlsx":
        return parse_text(xlsx_text(path.read_bytes()), path.name)
    return parse_text(_decode(path.read_bytes()), path.name)


# ---------- records ----------

def _blank(kind: str, tag: str, start, end, fields=None) -> dict:
    rec = {"report_type": kind, "tag": tag, "period_start": start.isoformat() if start else "",
           "period_end": end.isoformat() if end else "", **{m: 0.0 for m in METRICS}}
    if fields is not None:
        rec["fields"] = sorted(fields)
    return rec


def has_field(record: dict, metric: str) -> bool:
    """Whether the record's export had a column for `metric` (records stored before Dec 12 carry no
    "fields" list: every metric counts, as it did then)."""
    fields = record.get("fields")
    return metric in fields if isinstance(fields, list) else True


def records_from(parsed: list[Parsed], notes: list[str]) -> tuple[list[dict], int]:
    """Aggregate records per (report type, tag, period). Dated rows are de-duplicated by day first:
    the same (type, tag, day) in two exports counts once (the export that ends later wins)."""
    out: list[dict] = []
    duplicates = 0
    ordered = sorted((p for p in parsed if p.report_type), key=lambda p: (p.end or date.min, p.file))
    days: dict[tuple[str, str, date], tuple[str, dict]] = {}
    cover: dict[tuple[str, str], list[date]] = {}
    fields_of: dict[tuple[str, str], set] = {}  # (type, tag): metrics some contributing export had a column for
    in_content: set[tuple[str, str]] = set()   # (type, tag) some export names in its rows or title, not only its file name
    for p in ordered:
        if p.report_type in DATED_TYPES and all(r["day"] for r in p.rows):  # undated: one period record per tag
            per_day: dict[tuple[str, date], dict] = {}
            for r in p.rows:
                cell = per_day.setdefault((r["tag"], r["day"]), {m: 0.0 for m in METRICS})
                for m in METRICS:
                    cell[m] += r[m]
            for (tag, day), cell in per_day.items():
                fields_of.setdefault((p.report_type, tag), set()).update(p.fields or METRICS)
                if tag != p.name_only:
                    in_content.add((p.report_type, tag))
                key = (p.report_type, tag, day)
                if key in days:
                    duplicates += 1
                days[key] = (p.file, cell)
                c = cover.setdefault((p.report_type, tag), [])
                c += [d for d in (p.start, p.end) if d]
        else:
            by_tag: dict[str, dict] = {}
            for r in p.rows:
                rec = by_tag.setdefault(r["tag"], _blank(p.report_type, r["tag"], p.start, p.end, p.fields or METRICS))
                if r["tag"] == p.name_only:
                    rec["tag_from"] = "file name"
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
        rec = months.setdefault((kind, tag, m_start.isoformat()),
                                _blank(kind, tag, max(m_start, lo), min(m_end, hi), fields_of.get((kind, tag), METRICS)))
        if (kind, tag) not in in_content:
            rec["tag_from"] = "file name"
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
        "items_returned": ("tracking_summary", "earnings"),
        "items_ordered": ("tracking_summary", "orders", "daily_trends"),
        "revenue": ("tracking_summary", "earnings"),
    }
    out = {}
    for tag, kinds in sorted(by_tag.items()):
        t: dict = {"sources": {}}
        used: list[dict] = []
        selected: dict[str, list[dict]] = {}
        for metric, order in preference.items():
            # Only exports with a column for the metric can say anything about it (a clicks-only summary
            # says nothing about earnings or returns), and between those the one reaching the latest
            # day wins; the preferred report type only breaks a tie.
            have = {k: [r for r in kinds[k] if has_field(r, metric)] for k in order if k in kinds}
            have = {k: rs for k, rs in have.items() if rs}
            kind = max(have, key=lambda k: (max(r.get("period_end") or "" for r in have[k]), -order.index(k)),
                       default=None)
            t[metric] = round(sum(r[metric] for r in have[kind]), 2) if kind else 0.0
            if kind:
                t["sources"][metric] = kind
                selected[metric] = have[kind]
                used += have[kind]
        # Identical report types alone do not prove comparable clicks and earnings: a newer
        # clicks-only export can have the same type as an older full earnings export.
        c, e = selected.get("clicks", []), selected.get("earnings", [])
        t["same_report"] = bool(c and e and t["sources"].get("clicks") == t["sources"].get("earnings")
                                and [id(r) for r in c] == [id(r) for r in e]
                                and all(r.get("period_start") and r.get("period_end") for r in e))
        if used and all(r.get("tag_from") == "file name" for r in used):
            t["named_only_by_file"] = True
        starts = [r["period_start"] for r in used if r.get("period_start")]
        ends = [r["period_end"] for r in used if r.get("period_end")]
        t["period_start"], t["period_end"] = (min(starts) if starts else ""), (max(ends) if ends else "")
        if "earnings" in t["sources"]:  # the days the earnings figure covers (what the revenue state is judged on)
            earned = selected["earnings"]
            e_starts = [r["period_start"] for r in earned if r.get("period_start")]
            e_ends = [r["period_end"] for r in earned if r.get("period_end")]
            t["earnings_period_start"] = min(e_starts) if e_starts else ""
            t["earnings_period_end"] = max(e_ends) if e_ends else ""
            # What the newest RECENT_DAYS earned: the revenue state is judged on this, not on a total that
            # mixes an old good month with a current $0 week.
            if t["earnings_period_end"]:
                since = (date.fromisoformat(t["earnings_period_end"]) - timedelta(days=RECENT_DAYS - 1)).isoformat()
                recent = [r for r in earned if has_field(r, "earnings") and (r.get("period_end") or "") >= since]
                t["earnings_recent"] = round(sum(r["earnings"] for r in recent), 2)
                # These are period aggregates, not daily observations. Preserve the actual earliest
                # included date rather than pretending a partially overlapping report was prorated.
                t["earnings_recent_start"] = min((r.get("period_start") or since) for r in recent) if recent else since
        out[tag] = t
    return out


# ---------- revenue state ----------

def _figure(value) -> float | None:
    """A finite number (negative allowed: net earnings after refunds) or None for a blank or unreadable one."""
    if value is None or isinstance(value, bool) or value == "":
        return None
    try:
        x = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return x if x == x and abs(x) != float("inf") else None


def _day(value) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def tag_state(entry: dict | None, today: date, stale_days: int = STALE_DAYS) -> dict:
    """The revenue state of one tracking ID from its summary.json `tags` entry (see the module notes):
    {state, reason, clicks, earnings, newest_day, age_days, same_report, [last]}. `same_report` says the
    clicks and earnings come from the same Associates report (so the same period): only then is
    earnings / clicks an EPC."""
    if not isinstance(entry, dict):
        return {"state": "missing", "reason": "no imported Associates export covers this tracking ID",
                "clicks": None, "earnings": None, "newest_day": None, "age_days": None, "same_report": False}
    sources = entry.get("sources") if isinstance(entry.get("sources"), dict) else {}
    clicks = _figure(entry.get("clicks")) if "clicks" in sources else None
    earnings = _figure(entry.get("earnings")) if "earnings" in sources else None
    same = ("earnings" in sources and sources.get("earnings") == sources.get("clicks")
            and entry.get("same_report", True) is True)
    out = {"clicks": clicks, "earnings": earnings, "same_report": bool(same and clicks is not None and earnings is not None)}
    if "earnings" not in sources:
        return {**out, "state": "missing", "newest_day": None, "age_days": None,
                "reason": "the imported exports hold no earnings for this tracking ID (clicks or orders only)"}
    if earnings is None:
        return {**out, "state": "missing", "newest_day": None, "age_days": None,
                "reason": "the earnings figure for this tracking ID is not readable"}
    newest = _day(entry.get("earnings_period_end") or entry.get("period_end"))
    recent = _figure(entry.get("earnings_recent"))
    judged = recent if recent is not None else earnings  # summaries written before Dec 12 have no recent figure
    out["earnings_recent"] = recent
    shown = "measured" if judged > 0 else "measured_zero"
    if newest is None:
        return {**out, "state": "stale", "last": shown, "newest_day": None, "age_days": None,
                "reason": "the export has no report period (title line or file name), so it cannot be dated"}
    age = (today - newest).days
    out.update({"newest_day": newest.isoformat(), "age_days": age})
    if age < 0:
        return {**out, "state": "stale", "last": shown,
                "reason": f"report ends in the future ({newest.isoformat()}), so freshness is unverified"}
    if age > stale_days:
        return {**out, "state": "stale", "last": shown,
                "reason": f"newest day covered is {newest.isoformat()}, {age} days ago (more than {stale_days})"}
    start = _day(entry.get("earnings_recent_start"))
    period = (f" in selected report periods from {start.isoformat()} through {newest.isoformat()}"
              if recent is not None and start else f" through {newest.isoformat()}")
    if shown == "measured":
        return {**out, "state": "measured", "reason": f"${judged:,.2f} earned{period}"}
    # All-time clicks need not cover the same recent periods, so do not imply a matching denominator.
    return {**out, "state": "measured_zero", "reason": f"imported exports show ${judged:,.2f} earned{period}"}


def site_state(tags: list[str], states: dict[str, dict]) -> dict:
    """A site's revenue state from its tracking IDs' states: measured when a current tag earned,
    measured_zero when current tags all show $0, stale when the only data is old, missing otherwise.
    `complete` is False when some of its tags are not current (their sites' EPC then covers only part)."""
    tags = list(dict.fromkeys(t for t in tags or [] if t))
    per = {t: (states.get(t) or {"state": "missing"})["state"] for t in tags}
    current = [t for t in tags if per[t] in CURRENT]
    if not tags:
        state, reason = "missing", "no tracking ID is set for this site (sites.yaml tags or default_tag)"
    elif any(per[t] == "measured" for t in current):
        state, reason = "measured", "earnings measured for " + ", ".join(t for t in current if per[t] == "measured")
    elif current:
        state, reason = "measured_zero", "current exports show $0 earned for " + ", ".join(current)
    elif any(v == "stale" for v in per.values()):
        state, reason = "stale", "only old exports for " + ", ".join(t for t in tags if per[t] == "stale")
    else:
        state, reason = "missing", "no Associates export covers " + ", ".join(tags)
    return {"state": state, "reason": reason, "tags": per, "complete": bool(tags) and len(current) == len(tags),
            "missing_tags": [t for t in tags if per[t] == "missing"], "stale_tags": [t for t in tags if per[t] == "stale"]}


def revenue_states(summary: dict | None, sites: dict[str, list[str]], today: date | None = None,
                   stale_days: int = STALE_DAYS, verified: dict[str, str] | None = None) -> dict:
    """{as_of, stale_days, tags: {tag: tag_state}, sites: {domain: site_state}} for every tracking ID in
    summary.json and every tag a site expects (`sites`: {domain: [tags]}). A tag no export covers is
    `missing`, never $0."""
    today = today or date.today()
    entries = (summary or {}).get("tags") if isinstance((summary or {}).get("tags"), dict) else {}
    names = [t for t in entries if t != "(all)"] + [t for tags in sites.values() for t in tags or []]
    tag_states = {t: tag_state(entries.get(t), today, stale_days) for t in dict.fromkeys(names) if t}
    return {"as_of": today.isoformat(), "stale_days": stale_days, "tags": tag_states,
            "sites": {d: site_state(tags, tag_states) for d, tags in sites.items()},
            "registration": registration(summary, list(tag_states), verified, today=today)}


def registration(summary: dict | None, tags, verified: dict[str, str] | None = None,
                 today: date | None = None) -> dict[str, dict]:
    """{tracking ID: {status, source}}: `confirmed` when an imported Associates export lists the ID (the
    report is the account's own, so the ID is registered to it) or the owner recorded the day they saw it
    in Associates Central (sites.yaml tracking_ids_verified); `unconfirmed` otherwise. Nothing on a web
    page can show that an ID is registered, so unconfirmed is not "wrong": it is unknown."""
    raw = (summary or {}).get("tags")
    entries: dict = raw if isinstance(raw, dict) else {}
    checked = verified or {}
    today = today or date.today()
    out = {}
    for tag in dict.fromkeys(t for t in tags if t):
        entry = entries.get(tag)
        owner_day = _day(checked.get(tag))
        owner_confirmed = bool(owner_day and checked.get(tag) == owner_day.isoformat() and owner_day <= today)
        through_day = _day(entry.get("period_end")) if isinstance(entry, dict) else None
        if (isinstance(entry, dict) and entry.get("sources") and not entry.get("named_only_by_file")
                and (not entry.get("period_end") or (through_day and through_day <= today))):
            through = entry.get("period_end") or "an undated report"
            out[tag] = {"status": "confirmed", "source": f"Associates export through {through}"}
        elif owner_confirmed:
            out[tag] = {"status": "confirmed", "source": f"seen in Associates Central on {checked[tag]} (sites.yaml)"}
        elif isinstance(entry, dict) and entry.get("sources") and entry.get("named_only_by_file"):
            out[tag] = {"status": "unconfirmed",
                        "source": "only an export's file name gives this ID; no report row or title lists it"}
        else:
            out[tag] = {"status": "unconfirmed", "source": "no Associates export lists it and sites.yaml records no check"}
    return out


def registered_tags(summary: dict | None, cfg) -> set[str]:
    """The tracking IDs confirmed as registered to the account (see registration)."""
    names = [t for tags in expected_tags(cfg).values() for t in tags] + list(getattr(cfg, "tracking_ids_verified", {}) or {})
    names += [t for t in ((summary or {}).get("tags") or {}) if t != "(all)"]
    return {t for t, r in registration(summary, names, getattr(cfg, "tracking_ids_verified", {})).items()
            if r["status"] == "confirmed"}


def expected_tags(cfg) -> dict[str, list[str]]:
    """{domain: the tracking IDs it earns through}: its own tags, else default_tag (as score.site_tags)."""
    default = [cfg.default_tag] if getattr(cfg, "default_tag", "") else []
    return {s.domain: list(s.tags) or default for s in cfg.sites}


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


def stage(paths, root: Path = ROOT) -> list[str]:
    """Copy the owner's downloaded exports (files, folders of them, or .zip archives) into `root`, where
    ingest() reads them; the folder is git-ignored except summary.json, so the raw rows never reach the
    public repository. Returns the staged names. Only export types (EXTENSIONS) are taken; a zip member
    keeps its base name only, so no archive path can write outside `root`."""
    import shutil
    import zipfile
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    staged: list[str] = []

    def target(name: str) -> Path:
        base, n = Path(Path(name).name), 0
        out = root / base.name
        while out.exists():
            n += 1
            out = root / f"{base.stem}-{n}{base.suffix}"
        return out

    for item in paths:
        item = Path(item)
        if item.is_dir():
            staged += stage(sorted(p for p in item.iterdir() if p.is_file()), root)
        elif item.suffix.lower() == ".zip" and zipfile.is_zipfile(item):
            with zipfile.ZipFile(item) as z:
                for info in z.infolist():
                    if info.is_dir() or Path(info.filename).suffix.lower() not in EXTENSIONS or info.file_size > 200_000_000:
                        continue
                    out = target(info.filename)
                    with z.open(info) as src, out.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
                    staged.append(out.name)
        elif item.is_file() and item.suffix.lower() in EXTENSIONS:
            out = target(item.name)
            shutil.copyfile(item, out)
            staged.append(out.name)
        elif not item.exists():
            raise FileNotFoundError(str(item))
    return staged


def ingest(root: Path = ROOT, write: bool = True, now: datetime | None = None) -> dict:
    """Read every export in the folder (and raw/), merge with summary.json, and return the summary.
    With `write`, summary.json is rewritten and per-item exports are moved into raw/."""
    root = root_for(root)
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
                "rows_skipped": p.skipped, "per_item": p.has_items, "reconciled": p.reconciled, "currency": p.currency}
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
             "period_end": r.get("period_end", ""), **{m: float(r.get(m) or 0) for m in METRICS},
             # what the export could say (its columns) and where the ID came from survive a re-import
             **({"fields": sorted(r["fields"])} if isinstance(r.get("fields"), list) else {}),
             **({"tag_from": r["tag_from"]} if r.get("tag_from") else {})} for r in kept]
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


def load_summary(root: Path = ROOT) -> dict | None:
    """data/associates/summary.json as written by ingest(), or None when absent or unreadable."""
    try:
        data = json.loads((root_for(root) / SUMMARY).read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def load_tag_stats(root: Path = ROOT, write: bool = True, today: date | None = None):
    """{tag: data.TagStats} from the exports and summary.json (see `ingest`), each with its revenue
    state (`tag_state`), so a tag without earnings is never read as one that earned $0."""
    from .data import TagStats
    summary = ingest(root, write=write)
    today = today or date.today()
    out = {}
    for tag, t in (summary.get("tags") or {}).items():
        if tag == "(all)" or not isinstance(t, dict):
            continue
        st = tag_state(t, today)
        out[tag] = TagStats(clicks=st["clicks"] or 0.0, items=t.get("items_shipped") or t.get("items_ordered") or 0.0,
                            earnings=st["earnings"] or 0.0, state=st["state"], same_report=st["same_report"],
                            reason=st["reason"])
    return out
