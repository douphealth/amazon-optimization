"""Quiet saves: the engine's edits must not look like fresh content to Google.

Read-only audit 2026-12-17 (data/edits.csv, data/write-journal.jsonl): every ACE save moved WordPress's
modified date. In 30 days ACE edited 58% of gearuptofit.com's posts (596 on 12-04, 446 on 12-16), 70% of
mysticaldigits.com's, 88% of plantastichaven.com's and 87% of micegoneguide.com's. A product box, a rel
attribute or a disclosure line is not a content change, and Google asks for dates to move only with one.

1. keep_modified (ace/fixer.py, ace/seocopy.py). Every engine save is non-substantive: a box added,
   refreshed, updated (price, availability, name, image) or taken down, the fallback box, rel, disclosure,
   blocked links, tracking IDs, affiliate links, a search title or description. Each is sent with the AEO
   engine helper's keep_modified (douphealth/aeo-optimization infra/wordpress/aeo-engine-helper.php,
   ace/wp.py). Where the helper does not offer it, the save is deferred (HELD_KEEP_MODIFIED), never sent
   with a moving date, and the run reports it (reports/<run>/keep-modified.json, the
   `keep-modified:<site>` alert). One exception: the fallback box takes Amazon product content down at
   Amazon's 24-hour limit, a deadline the Associates agreement sets; it is saved anyway and reported as
   a moved date. A save whose date moved although the helper said it would keep it stops the site's
   saves for the rest of the run. Only a real content rewrite may move the date; the engine makes none.
2. A daily cap on box refresh saves per site (RefreshPolicy): at most REFRESH_SHARE of the site's pages
   a day (data/evidence/urls.csv), counted from the edit ledger across the day's runs. Refreshes that
   Amazon's 24-hour rule forces (a product gone, changed or blocked, the fallback box) are never capped,
   because the only alternative is another save (the fallback), but they use up the day's cap; the rest
   (the full box back after a fallback, upgrades of old boxes) waits for a later day.
3. Google update holds: while a core or spam update rolls out, and until HOLD_DAYS_AFTER days after its
   end (the AEO engine's rule: a week of Search Console data after the end, plus its 3-day lag), the cap
   drops to HOLD_SHARE: no bulk refresh during an update. The updates are the AEO engine's public
   data/google/updates.json (read-only, through ace/coord.py's reader) and ACE's own
   data/google-updates.yaml; when the AEO file cannot be read, ACE's list alone decides and the run says so.
"""
from __future__ import annotations

import csv
import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

HELD_KEEP_MODIFIED = "held_keep_modified_unavailable"
HELD_REFRESH_CAP = "held_daily_refresh_cap"

REFRESH_SHARE = 0.05       # at most 5% of a site's pages get a box refresh save a day
HOLD_SHARE = 0.01          # during a Google core or spam update: 1%
REFRESH_CHANGES = {"box_updated", "box_removed", "box_fallback"}   # ledger changes that are box refreshes
HOLD_KINDS = ("core", "spam")
HOLD_DAYS_AFTER = 10       # aeo-optimization updates.evaluation_hold without a site's data: end + 7 + 3
AEO_UPDATES = "data/google/updates.json"
LOCAL_UPDATES = Path("data/google-updates.yaml")
URLS = Path("data/evidence/urls.csv")
STATE = "keep-modified.json"
RESTORE_REASON = "restoring the full box after the fallback"   # cli._check_box: no deadline behind it


def utc_day() -> str:
    return datetime.now(timezone.utc).date().isoformat()


# ---------- Google update holds ----------

def kind_of(name: str) -> str:
    n = (name or "").lower()
    return "core" if "core update" in n else "spam" if "spam update" in n else "other"


def _d(value) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def parse_aeo(doc) -> list[dict]:
    """[{name, kind, start, end}] from the AEO engine's data/google/updates.json (end None: still rolling out).
    A pre-announced update has no start yet and holds nothing."""
    out = []
    for u in (doc or {}).get("updates") or [] if isinstance(doc, dict) else []:
        if isinstance(u, dict) and _d(u.get("start")):
            out.append({"name": str(u.get("name") or ""), "kind": str(u.get("kind") or kind_of(u.get("name", ""))),
                        "start": _d(u["start"]), "end": _d(u.get("end"))})
    return out


def parse_local(path: Path = LOCAL_UPDATES) -> list[dict]:
    """The same shape from ACE's data/google-updates.yaml (no `end`: still rolling out)."""
    import yaml
    try:
        doc = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except (OSError, ValueError, yaml.YAMLError):
        return []
    out = []
    for u in doc.get("updates") or [] if isinstance(doc, dict) else []:
        if isinstance(u, dict) and _d(u.get("start")):
            out.append({"name": str(u.get("name") or ""), "kind": kind_of(str(u.get("name") or "")),
                        "start": _d(u["start"]), "end": _d(u.get("end"))})
    return out


def load_updates(fetch=None, local: Path = LOCAL_UPDATES) -> tuple[list[dict], str]:
    """(updates, note): the AEO engine's list and ACE's own, both read-only. `note` says when the AEO file
    could not be read (ACE's list alone then decides)."""
    from . import coord
    status, text = (fetch or coord._fetch)(coord._raw_url(coord.AEO, AEO_UPDATES))
    note, aeo = "", []
    if status == 200:
        try:
            aeo = parse_aeo(json.loads(text))
        except ValueError:
            note = f"{coord.AEO} {AEO_UPDATES} is not valid JSON: ACE's {local} alone decides update holds"
    else:
        note = f"{coord.AEO} {AEO_UPDATES} unreadable (HTTP {status or 'error'}): ACE's {local} alone decides update holds"
    return aeo + parse_local(local), note


def update_hold(day: date, updates: list[dict]) -> str:
    """Why bulk refreshes are held on `day` ("" when none): a core or spam update rolling out, or ended
    less than HOLD_DAYS_AFTER days ago."""
    for u in sorted(updates, key=lambda u: u["start"], reverse=True):
        if u["kind"] not in HOLD_KINDS or u["start"] > day:
            continue
        if u["end"] is None:
            return f"{u['name']} rolling out since {u['start']}"
        until = u["end"] + timedelta(days=HOLD_DAYS_AFTER)
        if day <= until:
            return f"{u['name']} ({u['start']} to {u['end']}): held until {until}"
    return ""


# ---------- the daily refresh cap ----------

def site_pages(path: Path = URLS) -> dict[str, int]:
    """{domain: pages} from the engine's own crawl evidence (data/evidence/urls.csv)."""
    try:
        with Path(path).open(newline="", encoding="utf-8") as f:
            return dict(Counter(r.get("site", "") for r in csv.DictReader(f) if r.get("site")))
    except OSError:
        return {}


def refreshed_on(ledger_path: Path, day: str) -> Counter:
    """{domain: pages} that got a box refresh save on `day` (data/edits.csv), whichever run made it."""
    seen: set[tuple[str, str]] = set()
    try:
        with Path(ledger_path).open(newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if r.get("date") == day and r.get("change") in REFRESH_CHANGES:
                    seen.add((r.get("site", ""), r.get("url", "")))
    except OSError:
        pass
    return Counter(site for site, _ in seen)


@dataclass
class RefreshPolicy:
    """How many more box refresh saves each site may take today."""
    day: str
    pages: dict[str, int] = field(default_factory=dict)
    used: Counter = field(default_factory=Counter)
    hold: str = ""            # why a Google update holds bulk refreshes ("" when none)

    def cap(self, domain: str) -> int:
        share = HOLD_SHARE if self.hold else REFRESH_SHARE
        return max(1, int(self.pages.get(domain, 0) * share))   # a site the evidence does not list: 1 a day

    def allows(self, domain: str) -> bool:
        return self.used[domain] < self.cap(domain)

    def took(self, domain: str) -> None:
        self.used[domain] += 1

    def why(self, domain: str) -> str:
        share = HOLD_SHARE if self.hold else REFRESH_SHARE
        base = (f"{self.used[domain]} box refresh saves on {domain} on {self.day}, the cap is {self.cap(domain)} "
                f"({share:.0%} of {self.pages.get(domain, 0)} pages)")
        return base + (f"; Google update: {self.hold}" if self.hold else "") + ": a later day"


def refresh_policy(day: str | None = None, fetch=None, ledger_path: Path | None = None, urls: Path = URLS,
                   local: Path = LOCAL_UPDATES, log=print) -> RefreshPolicy:
    from . import ledger
    day = day or utc_day()
    updates, note = load_updates(fetch, local)
    if note:
        log(note)
    hold = update_hold(date.fromisoformat(day), updates)
    if hold:
        log(f"Google update hold: {hold}; box refreshes capped at {HOLD_SHARE:.0%} of each site's pages today")
    return RefreshPolicy(day, site_pages(urls), refreshed_on(ledger_path or ledger.EDITS, day), hold)


def needs_refresh_now(reasons: list[str]) -> bool:
    """Whether a box check's reasons are Amazon's 24-hour rule (the box shows content Amazon no longer
    confirms: a product gone, changed, blocked, its image broken) rather than a restore after the fallback."""
    return any(r != RESTORE_REASON for r in reasons)


# ---------- keeping the modified date ----------

def keeps_date(wp) -> bool | None:
    """Whether this WordPress client's site keeps the modified date on a save (the AEO helper offers
    keep_modified, ace/wp.py). False when the helper cannot be asked (unknown is not "available"); None
    for a client that cannot tell at all (a test double without `keeps_modified`), which saves as before."""
    probe = getattr(wp, "keeps_modified", None)
    if probe is None:
        return None
    try:
        return bool(probe())
    except Exception:
        return False


# ---------- the keep-modified report ----------

def write_state(out: Path, run: str, sites: dict[str, dict]) -> Path | None:
    """reports/<run>/keep-modified.json: per site, whether saves kept the modified date ("ok"),
    were deferred because the helper cannot keep it ("unavailable"), or moved it ("date_moved")."""
    if not sites:
        return None
    from . import safeio
    path = Path(out) / STATE
    stamp = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    safeio.write_text(path, json.dumps({"run": run, "checked": stamp, "sites": sites}, indent=1, sort_keys=True) + "\n")
    return path


def latest_states(reports_root: Path = Path("reports")) -> dict[str, dict]:
    """{domain: state} from the newest reports/*/keep-modified.json that names the site."""
    out: dict[str, tuple[str, dict]] = {}
    for path in Path(reports_root).glob(f"*/{STATE}"):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        checked = str(doc.get("checked") or "")
        for domain, s in (doc.get("sites") or {}).items() if isinstance(doc, dict) else []:
            if isinstance(s, dict) and checked >= out.get(domain, ("", {}))[0]:
                out[domain] = (checked, {**s, "run": doc.get("run", path.parent.name), "checked": checked})
    return {d: s for d, (_, s) in out.items()}
