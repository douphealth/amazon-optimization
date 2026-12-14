"""Read the first-party data sources: Search Console, Bing Webmaster, Google Analytics and Amazon
Associates reports. `ace pull` writes the first three; any of them may also be dropped in by hand.

Both readers accept the files as exported by the vendor UI, so no API access is required:
  data/gsc/<domain>/pages.csv         Search Console > Performance > Export > Pages.csv
  data/associates/*.csv|tsv           Associates Central > Reports > any report > Download (ace/associates.py)
"""
from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from .config import norm_url


@dataclass
class GscRow:
    clicks: float = 0
    impressions: float = 0
    position: float = 0
    weeks: tuple = ()   # ((clicks, impressions, position), ...) per week inside the window, when pulled


def _num(value: str) -> float:
    cleaned = re.sub(r"[^0-9.\-]", "", value or "")
    try:
        return float(cleaned) if cleaned not in ("", "-", ".") else 0.0
    except ValueError:
        return 0.0


def _find(header: list[str], *needles: str) -> int | None:
    """Index of the first column whose lowercased name contains one of the needles."""
    lowered = [h.strip().lower() for h in header]
    for needle in needles:
        for i, h in enumerate(lowered):
            if needle in h:
                return i
    return None


def load_gsc(domain: str, root: str | Path = "data/gsc") -> tuple[dict[str, GscRow], dict]:
    """Return ({normalised url: GscRow}, meta). URL-fragment rows are dropped: Search Console
    reports jump links as separate rows and adding them would double count the page."""
    folder = Path(root) / domain
    path = folder / "pages.csv"
    meta_path = folder / "meta.json"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    if not path.exists():
        return {}, meta
    rows = list(csv.reader(io.StringIO(path.read_text(encoding="utf-8-sig"))))
    if not rows:
        return {}, meta
    header = rows[0]
    c_page = _find(header, "page", "url")
    c_clicks, c_impr, c_pos = _find(header, "clicks"), _find(header, "impressions"), _find(header, "position")
    if None in (c_page, c_clicks, c_impr, c_pos):
        raise ValueError(f"{path}: need page, clicks, impressions and position columns, got {header}")
    out: dict[str, GscRow] = {}
    for row in rows[1:]:
        if len(row) <= max(c_page, c_clicks, c_impr, c_pos) or "#" in row[c_page]:
            continue
        _add(out, norm_url(row[c_page]), _num(row[c_clicks]), _num(row[c_impr]), _num(row[c_pos]))
    attach_weeks(out, folder, meta)
    return out, meta


def _add(out: dict[str, GscRow], key: str, clicks: float, impressions: float, position: float) -> None:
    """Merge a row into `out`. Rows whose URLs differ only by www, a trailing slash or a query string
    belong to the same page: clicks and impressions add up, position is impression-weighted."""
    if key not in out:
        out[key] = GscRow(clicks, impressions, position)
        return
    old = out[key]
    weight = old.impressions + impressions
    pos = (old.position * old.impressions + position * impressions) / weight if weight else (old.position or position)
    out[key] = GscRow(old.clicks + clicks, weight, round(pos, 2))


def attach_weeks(out: dict[str, GscRow], folder: Path, meta: dict) -> None:
    """Give each row its weekly numbers from page_weekly.csv, limited to the weeks that start inside the
    aggregate's window (meta start..end), so a score can tell a steady shortfall from a one-week spike."""
    path, start, end = folder / "page_weekly.csv", meta.get("start") or "", meta.get("end") or ""
    if not (path.exists() and start and end and out):
        return
    weeks: dict[str, list] = {}
    for row in csv.DictReader(io.StringIO(path.read_text(encoding="utf-8-sig"))):
        page = (row.get("page") or "").strip()
        if page and "#" not in page and start <= (row.get("week_start") or "") <= end:
            weeks.setdefault(norm_url(page), []).append(
                (_num(row.get("clicks", "")), _num(row.get("impressions", "")), _num(row.get("position", ""))))
    for key, rows in weeks.items():
        if key in out:
            out[key].weeks = tuple(rows)


def load_bing(domain: str, root: str | Path = "data/bing") -> tuple[dict[str, GscRow], dict]:
    """({normalised url: GscRow}, meta) from data/bing/<domain>/ (written by `ace pull`)."""
    folder = Path(root) / domain
    meta = json.loads((folder / "meta.json").read_text()) if (folder / "meta.json").exists() else {}
    path = folder / "pages.csv"
    if not path.exists():
        return {}, meta
    out: dict[str, GscRow] = {}
    for row in csv.DictReader(io.StringIO(path.read_text(encoding="utf-8-sig"))):
        page = (row.get("page") or "").strip()
        if page and "#" not in page:
            _add(out, norm_url(page), _num(row.get("clicks", "")), _num(row.get("impressions", "")), _num(row.get("position", "")))
    attach_weeks(out, folder, meta)
    return out, meta


def load_ga4(domain: str, root: str | Path = "data/ga4") -> dict[str, dict]:
    """Per-page numbers from Google Analytics, keyed by normalised URL.

    data/ga4/<domain>/amazon_clicks.csv   page,amazon_clicks   outbound clicks to Amazon
    data/ga4/<domain>/sessions.csv        page,sessions        visits that landed on the page

    `page` is a path (/review/x/) or a full URL. Either file may be missing. Unlike Search
    Console this counts visitors from every source, so it shows pages Google never sends anyone to."""
    out: dict[str, dict] = {}
    for name, key in (("amazon_clicks.csv", "amazon_clicks"), ("sessions.csv", "sessions")):
        path = Path(root) / domain / name
        if not path.exists():
            continue
        for row in csv.DictReader(io.StringIO(path.read_text(encoding="utf-8-sig"))):
            page = (row.get("page") or "").strip()
            if not page or "#" in page:
                continue
            url = page if page.startswith("http") else f"https://{domain}{page}"
            entry = out.setdefault(norm_url(url), {"url": url, "amazon_clicks": 0.0, "sessions": 0.0})
            entry[key] += _num(row.get(key, ""))
    return out


TELEMETRY_STALE_DAYS = 10   # the same freshness limit as every other source


def amazon_click_telemetry(domain: str, root: str | Path = "data/ga4", today: date | None = None) -> str:
    """Whether a site's Amazon click count is a measurement: `measured` (the stream records outbound
    clicks, so a zero is a real zero), `unmeasured` (no outbound click event of any kind arrived:
    enhanced measurement off or a tag that loads late; a zero means nothing), `missing` (no Analytics
    data) or `stale` (the last pull is over TELEMETRY_STALE_DAYS old). Only `measured` zeros count."""
    try:
        meta = json.loads((Path(root) / domain / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "missing"
    if not isinstance(meta, dict) or not meta.get("property") or not meta.get("sessions"):
        return "missing"
    try:
        pulled = date.fromisoformat(str(meta.get("pulled", ""))[:10])
    except ValueError:
        return "stale"
    age = ((today or date.today()) - pulled).days
    if not 0 <= age <= TELEMETRY_STALE_DAYS:
        return "stale"
    if (meta.get("amazon_clicks") or 0) > 0:
        return "measured"
    clicks = meta.get("click_events")
    audit_site = None
    try:
        audit = json.loads((Path(root) / "audit.json").read_text(encoding="utf-8"))
        audit_site = (audit.get("sites") or {}).get(domain) if isinstance(audit, dict) else None
    except (OSError, ValueError, AttributeError):
        audit_site = None
    if clicks is None and isinstance(audit_site, dict):  # a pull from before click_events was recorded
        clicks = ((audit_site.get("events") or {}).get("events") or {}).get("click")
    if not clicks:
        return "unmeasured"
    # A handful of stray clicks across thousands of sessions when the GA4 audit flags a lazy/silent
    # tag (e.g. tag_on_interaction + affiliate_event_silent) is not reliable zero-click telemetry.
    sessions = float(meta.get("sessions") or 0)
    if sessions >= 500 and float(clicks) < 5:
        codes = {f.get("code") for f in ((audit_site or {}).get("findings") or []) if isinstance(f, dict)}
        if codes & {"tag_on_interaction", "no_outbound_clicks", "affiliate_event_silent", "enhanced_measurement_off"}:
            return "unmeasured"
    return "measured"


@dataclass
class TagStats:
    clicks: float = 0
    items: float = 0
    earnings: float = 0
    # Revenue state from ace/associates.py (missing / stale / measured_zero / measured). "" = built by
    # hand with known figures (tests, callers that measured them): read as current.
    state: str = ""
    same_report: bool = True   # clicks and earnings from the same Associates report (so an EPC)
    reason: str = ""

    @property
    def current(self) -> bool:
        """Earnings measured, from a current export (or given directly): a figure, $0 included, that counts."""
        return self.state in ("", "measured", "measured_zero") and self.same_report

    @property
    def epc(self) -> float | None:
        """Historical ratio for comparable records; ranking additionally requires current=True."""
        return self.earnings / self.clicks if self.same_report and self.state != "missing" and self.clicks > 0 else None


def load_associates(root: str | Path = "data/associates", write: bool = True) -> dict[str, TagStats]:
    """Clicks, items and earnings per tracking ID from the Associates exports in the folder and
    data/associates/summary.json (see ace/associates.py: layout detection, Total rows, duplicate
    exports, and per-item exports moved out of the repository)."""
    from . import associates
    return associates.load_tag_stats(Path(root), write=write)


def ensure_folders(domains: list[str], root: str | Path = "data") -> None:
    """Make sure each site has its data folders, so the dashboard's upload links have a target.
    Git does not keep empty folders, hence the placeholder file."""
    root = Path(root)
    for folder in [root / "associates", *(root / kind / d for kind in ("gsc", "ga4") for d in domains)]:
        folder.mkdir(parents=True, exist_ok=True)
        if not any(folder.iterdir()):
            (folder / ".gitkeep").touch()
