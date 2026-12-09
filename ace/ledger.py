"""The edit ledger: one row per change the engine made to a live page, in data/edits.csv.

Fix logs say what happened to each page in one run, and a later run overwrites a page's row. The
ledger is the dated history that measuring lift needs: it is only ever appended to, never rewritten.

    date,site,url,post_id,change,asins,run,detail

date    UTC day of the live save (YYYY-MM-DD)
change  box_added | box_updated | box_removed | box_fallback | rel_added | disclosure_added | blocked_repointed |
        tags_fixed | short_expanded | affiliate_link_added | affiliate_rel_added | affiliate_link_removed |
        restored | rollback | edited (a save whose change was not logged)
asins   the product box's ASINs, space-separated (box rows only)
detail  the fixer status and count; affiliate_link_added rows also name the programs linked,
        affiliate_link_removed rows the retired programs whose links the engine took out
run     the report folder of the run (reports/<run>/fix-log.csv), or "backup" for rows found only in backups/

`ace ledger --backfill` builds rows for edits made before the ledger existed, from every
reports/*/fix-log.csv and the backups/<site>/<post id>-<date>.html file names, skipping rows
already present. It also fills the registry's `placed` and `checked` dates where they are missing.
"""
from __future__ import annotations

import csv
import fcntl
import json
import re
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

EDITS = Path("data/edits.csv")
FIELDS = ["date", "site", "url", "post_id", "change", "asins", "run", "detail"]

# Keys of the fixer's change counts (fix-log "changes" column) that alter the live post, and the
# ledger's name for each. Other keys (no_matching_product, old_box_kept_no_product, ...) change nothing.
CHANGES = {
    "box_added": "box_added",
    "box_updated": "box_updated",
    "box_removed_no_product": "box_removed",
    "box_withdrawn_by_plan": "box_removed",
    "box_fallback": "box_fallback",  # products not confirmable with Amazon in time: names and images taken off
    "rel_added": "rel_added",
    "disclosure_added": "disclosure_added",
    "blocked_links_repointed": "blocked_repointed",
    "tags_fixed": "tags_fixed",
    "short_links_expanded": "short_expanded",
    "affiliate_links_added": "affiliate_link_added",
    "affiliate_rel_added": "affiliate_rel_added",
    "affiliate_links_removed": "affiliate_link_removed",  # the owner's links to a retired program taken out
}
BOX_CHANGES = {"box_added", "box_updated", "box_fallback"}
# Fixer statuses after a save that reached WordPress. Statuses starting "live_" are saves too
# (finer verification outcomes of later engine versions).
SAVED = {"fixed", "saved_but_live_page_unchanged"}
# Statuses written by hand in working sessions: the status itself names the change.
STATUS_CHANGES = {"restored_old_box": "restored", "box_removed_no_safe_place": "box_removed", "rolled_back": "rollback"}

DATE = re.compile(r"(\d{4}-\d{2}-\d{2})")
BACKUP_NAME = re.compile(r"^(\d+)-(\d{4}-\d{2}-\d{2})(?:-(.+))?\.html$")
ASIN_IN_DETAIL = re.compile(r"\b([0-9A-Z]{10}) \(")
PROGRAMS_IN_DETAIL = re.compile(r"\|\s*programs: ([^|]+)")
RETIRED_IN_DETAIL = re.compile(r"\|\s*retired: ([^|]+)")


def today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def stamp(epoch: float | None = None) -> str:
    """A UTC time to the second, e.g. 2026-12-09T03:52:10Z (the registry's `confirmed_at`)."""
    when = datetime.now(timezone.utc) if epoch is None else datetime.fromtimestamp(epoch, timezone.utc)
    return when.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def saved(status: str) -> bool:
    """True when a fixer status means the post was saved on the live site."""
    return status in SAVED or status.startswith("live_")


def parse_changes(detail: str) -> dict[str, int]:
    """"box_added=1, rel_added=2 | B0... (page)" -> {"box_added": 1, "rel_added": 2}. Text that is not
    a count (an error message, a note written by hand) is ignored."""
    out: dict[str, int] = {}
    for part in (detail or "").split(" | ")[0].split(","):
        key, _, value = part.strip().partition("=")
        if key and value.strip().isdigit():
            out[key.strip()] = int(value)
    return out


def parse_asins(detail: str) -> list[str]:
    """The box's ASINs from a fix-log detail: "box_added=1 | B0AAA (page); B0BBB (search)"."""
    _, _, tail = (detail or "").partition(" | ")
    return ASIN_IN_DETAIL.findall(tail)


def rows_for(site: str, url: str, post_id, status: str, detail: str, run: str, day: str | None = None,
             asins: list[str] | None = None, remaining: list[str] | str = "") -> list[dict]:
    """Ledger rows for one fixer outcome: one per kind of change, none when nothing was saved."""
    day = day or today()
    still = remaining if isinstance(remaining, str) else " ".join(remaining)
    base = {"date": day, "site": site, "url": url, "post_id": str(post_id or ""), "run": run}
    if saved(status):
        counts = parse_changes(detail)
        box_asins = list(asins) if asins else parse_asins(detail)
        rows = []
        for key, n in counts.items():
            change = CHANGES.get(key)
            if not change or n <= 0:
                continue
            note = f"{status}; {key}={n}" + (f"; still failing: {still}" if still else "")
            linked = PROGRAMS_IN_DETAIL.search(detail or "")
            if change == "affiliate_link_added" and linked:
                note += f"; programs: {linked.group(1).strip()}"
            unlinked = RETIRED_IN_DETAIL.search(detail or "")
            if change == "affiliate_link_removed" and unlinked:
                note += f"; programs: {unlinked.group(1).strip()}"
            rows.append({**base, "change": change, "asins": " ".join(box_asins) if change in BOX_CHANGES else "", "detail": note})
        if not rows:  # saved, but the log does not say what changed
            rows.append({**base, "change": "edited", "asins": "", "detail": f"{status}; {detail}".strip("; ")[:200]})
        return rows
    if status in STATUS_CHANGES:
        return [{**base, "change": STATUS_CHANGES[status], "asins": "", "detail": f"{status}; {detail}".strip("; ")[:200]}]
    return []


@contextmanager
def _locked(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + ".lock"), "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def record(path: Path, rows: list[dict]) -> int:
    """Append rows to the ledger (header first if the file is new). Existing rows are never touched."""
    rows = list(rows)
    if not rows:
        return 0
    path = Path(path)
    with _locked(path):
        new = not path.exists() or path.stat().st_size == 0
        with path.open("a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
            if new:
                w.writeheader()
            for row in rows:
                row = {k: row.get(k, "") for k in FIELDS}
                if isinstance(row["asins"], (list, tuple)):
                    row["asins"] = " ".join(row["asins"])
                row["post_id"] = "" if row["post_id"] is None else str(row["post_id"])
                w.writerow(row)
    return len(rows)


def load(path: Path = EDITS) -> list[dict]:
    """Every ledger row, as written (all values are strings; asins space-separated)."""
    path = Path(path)
    if not path.exists():
        return []
    with path.open(newline="") as f:
        return [dict(r) for r in csv.DictReader(f)]


def _key(row: dict) -> tuple:
    return (row["date"], row["site"], row["url"], row["change"])


def _run_keys(row: dict) -> set[tuple]:
    """The same change in the same run, whatever the date: a run's fix-log folder is named after
    the day it started, while the fixer dates each row on the day of the save."""
    run = row.get("run", "")
    if not run or run == "backup":
        return set()
    return {(row["site"], ident, row["change"], run) for ident in (row.get("url", ""), row.get("post_id", "")) if ident}


def _saves(rows: list[dict]) -> dict[tuple[str, str, str], int]:
    """(day, site, post id) -> how many saves of that post the rows record for that day's run. A backup
    file is named after the run (<post id>-<run date>.html) while a ledger row is dated the day of the
    save, so a row counts under its run's date (its own date when the run names none, e.g. "backup").
    One save writes one row per kind of change, so the most rows of one kind is the count."""
    per_change = Counter((d, r["site"], r["post_id"], r["change"]) for r in rows if r.get("post_id")
                         for d in [run_date(r.get("run", "")) or r["date"]] if d)
    out: dict[tuple[str, str, str], int] = {}
    for (d, site, post_id, _), n in per_change.items():
        out[(d, site, post_id)] = max(out.get((d, site, post_id), 0), n)
    return out


def run_date(run: str) -> str:
    """The date in a report folder name: "2026-11-28" or "refresh-2026-11-29" -> that date."""
    m = DATE.search(run or "")
    return m.group(1) if m else ""


def backfill(path: Path = EDITS, reports: Path = Path("reports"), backups: Path = Path("backups"),
             registry: Path | None = None) -> list[dict]:
    """Add rows for edits made before the ledger existed. Returns the rows added."""
    existing = load(path)
    seen = {_key(r) for r in existing}
    same_run = set().union(*(_run_keys(r) for r in existing))
    urls: dict[tuple[str, str], str] = {}  # (site, post id) -> url, to name the page behind a backup
    found: list[dict] = []
    for log in sorted(Path(reports).glob("*/fix-log.csv")):
        day = run_date(log.parent.name)
        if not day:
            continue
        with log.open(newline="") as f:
            for r in csv.DictReader(f):
                site, url, post_id = r.get("site", ""), r.get("url", ""), r.get("post_id", "")
                if site and post_id and url:
                    urls.setdefault((site, post_id), url)
                found += rows_for(site, url, post_id, r.get("status", ""), r.get("changes", ""), log.parent.name,
                                  day=day, remaining=r.get("still_failing_on_live_page", ""))
    if registry is not None and Path(registry).exists():
        for url, rec in json.loads(Path(registry).read_text()).items():
            urls.setdefault((rec.get("site", ""), str(rec.get("post_id", ""))), url)
    saves = _saves(existing)
    for k, n in _saves(found).items():  # fix-log rows repeat ledger rows: the larger count, not the sum
        saves[k] = max(saves.get(k, 0), n)
    for folder in sorted(p for p in Path(backups).glob("*") if p.is_dir() and "." in p.name):
        for file in sorted(folder.glob("*.html")):
            m = BACKUP_NAME.match(file.name)
            if not m:
                continue
            post_id, day, suffix = m.groups()
            nth = 1 if not suffix else int(suffix) if suffix.isdigit() else 0  # <id>-<run>-<n>.html: the run's nth save
            if nth and nth <= saves.get((day, folder.name, post_id), 0):
                continue  # the ledger or a fix log already records this save
            note = f"backup {file.name}" + ("" if suffix else "; the change was not logged")
            found.append({"date": day, "site": folder.name, "url": urls.get((folder.name, post_id), ""), "post_id": post_id,
                          "change": "edited", "asins": "", "run": "backup", "detail": note})
    added = []
    for row in sorted(found, key=lambda r: (r["date"], r["site"], r["url"], r["change"])):
        if _key(row) in seen or _run_keys(row) & same_run:
            continue  # already in the ledger (from this run, possibly dated the day of the save)
        seen.add(_key(row))
        added.append(row)
    record(path, added)
    if registry is not None:
        fill_registry_dates(Path(registry), existing + added)
    return added


def fill_registry_dates(registry: Path, rows: list[dict]) -> int:
    """Give every registered box `placed` (the day the box now live was first placed) and `checked`
    (the last day the engine checked or rebuilt it), where missing. Returns how many entries changed."""
    if not registry.exists():
        return 0
    from . import products
    from .fixer import locked
    history: dict[str, list[tuple[str, str]]] = {}
    for r in rows:
        if r["change"] in BOX_CHANGES or r["change"] in ("box_removed", "restored"):
            history.setdefault(r["url"], []).append((r["date"], r["change"]))
    changed = 0
    with locked(registry):
        reg = products.load_registry(registry)
        for url, rec in reg.items():
            ran = run_date(str(rec.get("run", "")))
            events = sorted(history.get(url, []))
            last_removed = max((d for d, c in events if c == "box_removed"), default="")
            placed = [d for d, c in events if c in BOX_CHANGES and d >= last_removed]
            before = dict(rec)
            if not rec.get("placed"):
                rec["placed"] = placed[0] if placed else ran
            if not rec.get("checked"):
                rec["checked"] = max([d for d, _ in events] + [ran])
            changed += rec != before
        if changed:
            products.save_registry(reg, registry)
    return changed


def mark_checked(registry: Path, urls, day: str | None = None, confirmed: dict[str, str] | None = None) -> int:
    """Record that the daily refresh checked these boxes and found them current, and (`confirmed`, URL ->
    `stamp()`) when the product content of each box it confirmed with Amazon was fetched."""
    from . import products
    from .fixer import locked
    day, urls, confirmed = day or today(), set(urls), dict(confirmed or {})
    if not (urls or confirmed) or not registry.exists():
        return 0
    with locked(registry):
        reg = products.load_registry(registry)
        n = 0
        for url in urls & set(reg):
            if reg[url].get("checked") != day:
                reg[url]["checked"] = day
                n += 1
        for url in set(confirmed) & set(reg):
            if str(reg[url].get("confirmed_at") or "") < confirmed[url]:  # never move it back in time
                reg[url]["confirmed_at"] = confirmed[url]
                n += 1
        if n:
            products.save_registry(reg, registry)
    return n


def summary(rows: list[dict]) -> str:
    by = Counter((r["site"], r["change"]) for r in rows)
    lines = [f"{site:36} {change:20} {n}" for (site, change), n in sorted(by.items())]
    days = sorted({r["date"] for r in rows if r["date"]})
    head = f"{len(rows)} edits" + (f", {days[0]} to {days[-1]}" if days else "")
    return "\n".join([head] + lines)
