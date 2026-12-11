"""The purge queue (data/purge-queue.json): pages the engine saved that visitors may not see yet.

The workflows append to it after every fix, refresh or control run; the gateway Worker
(infra/gateway/worker.js, every 10 minutes) reads it from the repository, purges each new entry
from Cloudflare and checks the live page for the entry's marker. Purging moved there so a page is
purged a few minutes after its save is committed, with no Cloudflare token in GitHub.

Entry: {"url", "expect", "saved", "run"} and, when sites.yaml names it, "zone" (the Cloudflare zone
id, so the Worker need not look it up).
  expect  "data-ace-box"   the fresh page carries the engine's product box (added where the page had none)
          'class="ace-quick-picks"'  a hand-written (boxes/) or text box was added: these carry no data-ace-box
          'data-asins="A,B"'  the engine's box was rebuilt: the old page carries a box too, only its new
                           products tell the fresh one apart
          "!data-ace-box"  the box was taken down: the fresh page must not carry it
          'via=alexios70"' links to another affiliate program were added: the fresh page carries the
                           first program's owner ID and the closing quote of its link (exact: "via=alexios"
                           alone would also match via=alexios32; every program link ends with its ID).
                           A program identified by its link's path (no id_param) has the link's host and
                           path instead: 'quillbot.sjv.io/qWXYBL"'
          '!href="https://www.marketmuse.com/?via=alexios"'  the owner's links to a retired program were
                           taken out: the fresh page must not carry the first one's link as an href (the
                           whole link: a bare 'via=alexios"' is also another program's ID; only as an href,
                           since the same URL in a post's JSON-LD schema is not a link readers can follow)
          ""               no marker to check: purge, then confirm the page loads

Kept small: one entry per URL (the newest save wins; one purge covers the older one too), the
last MAX_ENTRIES entries, and none older than MAX_AGE_DAYS (the Worker skips those). The Worker remembers what it processed by url + saved.
"""
from __future__ import annotations

import csv
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .config import Config, norm_url
from .ledger import parse_asins

QUEUE = Path("data/purge-queue.json")
MAX_ENTRIES = 2500   # a weekly run saves ~1,000 pages; the Worker purges 30 per 10 minutes
MAX_AGE_DAYS = 3     # the Worker's PURGE_MAX_AGE_MS: it never purges an older save, so add() drops it
MARKER = "data-ace-box"
BOX_CLASS_MARKER = 'class="ace-quick-picks"'   # every box carries it: the engine's, hand-written and text boxes
# fix-log statuses of a save that changed the post: every one is purged. A visitor fetch that shows the
# change ("fixed") proves only that one edge cache server missed; others in the same location can keep
# the old page for the zone's s-maxage (6 hours on affiliatemarketingforsuccess.com, seen 2026-11-30).
PURGE_STATUSES = ("fixed", "live_stale_cache", "live_unverified", "saved_but_live_page_unchanged")
FALLBACK_MARKER = 'data-ace-fallback="1"'   # products.FALLBACK_MARK
REMOVED = ("box_withdrawn_by_plan", "box_removed")   # box_removed_by_editor_left_out, box_removed_no_product


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def expect_for(changes: str, programs=None) -> str:
    """The marker the fresh page must (or, with "!", must not) carry after this save."""
    if any(k in changes for k in REMOVED):
        return "!" + MARKER
    if "box_fallback" in changes:  # the box without product content (products.render_fallback)
        return FALLBACK_MARKER
    if "box_updated" in changes:
        # The cached old page carries the engine's box as well: only the new box's products (in the log's
        # audit trail, in the box's order) are proof of the fresh page. Known limit: a daily rebuild that keeps
        # the same products (a new image or name) leaves the same data-asins, so the worker's check cannot tell
        # the copies apart; the purge itself still runs, and the fixer's own verification (verification.py,
        # which compares image URLs and alt texts) already reported whether visitors got the new box.
        asins = parse_asins(changes)
        return f'data-asins="{",".join(asins)}"' if asins else MARKER
    if "box_added" in changes:
        # The page had no box (transform.insert_box adds none to a page that has one). Only the engine's own
        # box, logged with its products, carries data-ace-box; a hand-written or text box carries the class.
        return MARKER if _lists_products(changes) else BOX_CLASS_MARKER
    if "affiliate_links_added" in changes and "programs: " in changes:
        return _program_marker(changes.split("programs: ", 1)[1].split("|")[0].split(",")[0].strip(), programs)
    if "affiliate_links_removed" in changes and "retired: " in changes:
        marker = _program_marker(changes.split("retired: ", 1)[1].split("|")[0].split(",")[0].strip(), programs, exact=True)
        return "!" + marker if marker else ""
    return ""


def _lists_products(changes: str) -> bool:
    """True when the fix-log entry lists the box's products ("box_added=1 | B0AAA (page); ...")."""
    return any(part.strip() and not part.strip().startswith(("programs: ", "retired: ", "lock token ")) for part in changes.split(" | ")[1:])


def _program_marker(name: str, programs=None, exact: bool = False) -> str:
    """`id_param=owner_id"` of the program called `name`, else "". The closing quote makes it exact (one
    owner ID can be the start of another's) and HTML escaping cannot touch it: every program link ends
    with its ID parameter (checked here; a link that does not gets no marker). A program identified by
    its link's path has `host/path"` instead, and only when its link has no query or fragment.
    `exact` (a removal, checked as absent): `href="<the whole link>"`, since an ID alone can also be
    another program's and the same URL can sit in a JSON-LD schema block, which is no link; none when
    the link holds "&" (WordPress escapes it)."""
    from . import affiliates
    try:
        programs = affiliates.default_programs() if programs is None else programs
    except Exception:  # an unreadable programs file: purge without a marker rather than not at all
        return ""
    for p in programs:
        if p.name == name and exact:
            return f'href="{p.link}"' if _link_marker(p.link, query=True) else ""
        if p.name == name and not p.id_param:
            return _link_marker(p.link)
        marker = f"{p.id_param}={p.owner_id}"
        if p.name == name and p.owner_id and p.link.endswith(marker):
            return marker + '"'
    return ""


def _link_marker(link: str, query: bool = False) -> str:
    """`host/path"` of a link (with `?query` when `query`), else "" (a fragment, a query not asked
    for, an "&" or no path)."""
    try:
        parts = urlsplit(link)
    except ValueError:
        return ""
    if parts.fragment or (parts.query and not query) or "&" in parts.query or not parts.hostname:
        return ""
    if not query and not parts.path.strip("/"):
        return ""
    return f"{parts.hostname}{parts.path}" + (f"?{parts.query}" if parts.query else "") + '"'


def load(path: Path = QUEUE) -> list[dict]:
    """The queue's entries; an unreadable file counts as empty (the Worker only reads it)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    entries = data.get("entries") if isinstance(data, dict) else data
    return [e for e in entries or [] if isinstance(e, dict) and str(e.get("url", "")).startswith("https://")]


def save(entries: list[dict], path: Path = QUEUE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps({"entries": entries}, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def combine(entries: list[dict], new: list[dict], keep: int = MAX_ENTRIES) -> list[dict]:
    """One entry per URL, oldest first, newest save winning. The same save queued again (same url,
    expect and run) keeps its first entry, so re-running a step never makes the Worker purge twice."""
    by_url: dict[str, dict] = {}
    for e in list(entries) + list(new):
        key = norm_url(e["url"])
        old = by_url.get(key)
        if old and old.get("run") == e.get("run") and old.get("expect") == e.get("expect"):
            continue
        by_url.pop(key, None)   # re-inserted at the end: the order is the order of saves
        by_url[key] = e
    out = sorted(by_url.values(), key=lambda e: str(e.get("saved", "")))
    return out[-keep:] if keep else out


def merge(a: list[dict], b: list[dict]) -> list[dict]:
    """Both sides' entries (git merge): per URL the newer save. Over MAX_ENTRIES, the oldest saves drop
    off, and that is said on stderr (as add() does): they are never purged."""
    by_url: dict[str, dict] = {}
    for e in list(a) + list(b):
        key = norm_url(e["url"])
        if key not in by_url or str(e.get("saved", "")) > str(by_url[key].get("saved", "")):
            by_url[key] = e
    out = sorted(by_url.values(), key=lambda e: str(e.get("saved", "")))   # oldest first
    dropped = len(out) - MAX_ENTRIES
    if dropped > 0:
        print(f"purge-queue merge: {dropped} oldest entries dropped (more than {MAX_ENTRIES} queued); "
              "they will not be purged", file=sys.stderr)
        out = out[dropped:]
    return out


def site_of(cfg: Config, url: str):
    host = norm_url(url).split("/", 1)[0]
    return next((s for s in cfg.sites if s.domain == host), None)


def entry(cfg: Config | None, url: str, expect: str, run: str, saved: str | None = None) -> dict:
    e = {"url": url, "expect": expect, "saved": saved or _now(), "run": run}
    site = site_of(cfg, url) if cfg else None
    if site is not None and site.cloudflare_zone:
        e["zone"] = site.cloudflare_zone
    return e


def from_log(cfg: Config | None, log: Path, run: str = "", saved: str | None = None) -> list[dict]:
    """Entries for every save in the fix-log (PURGE_STATUSES): any cached copy of a saved page is old."""
    if not log.exists():
        return []
    run = run or log.parent.name
    out = []
    with log.open(newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r.get("status") in PURGE_STATUSES and str(r.get("url", "")).startswith("https://"):
                out.append(entry(cfg, r["url"], expect_for(r.get("changes", "")), run, saved))
    return out


def _expired(e: dict, now: datetime | None = None) -> bool:
    """Saved more than MAX_AGE_DAYS ago: past the Worker's window. An unreadable date is kept."""
    try:
        saved = datetime.fromisoformat(str(e.get("saved", "")).replace("Z", "+00:00"))
    except ValueError:
        return False
    if saved.tzinfo is None:
        saved = saved.replace(tzinfo=timezone.utc)
    return ((now or datetime.now(timezone.utc)) - saved).total_seconds() > MAX_AGE_DAYS * 86400


def add(new: list[dict], path: Path = QUEUE) -> list[dict]:
    """Append to the queue file; returns the entries that are new to it. When more than MAX_ENTRIES
    pages are queued, the oldest drop off, and that is said on stderr (they are never purged)."""
    before = load(path)
    known = {(norm_url(e["url"]), e.get("saved")) for e in before}
    live = [e for e in combine(before, new, keep=0) if not _expired(e)]   # expired saves leave silently
    after = live[-MAX_ENTRIES:] if MAX_ENTRIES else live
    dropped = len(live) - len(after)
    if dropped:
        print(f"purge-queue: {dropped} oldest entries dropped (more than {MAX_ENTRIES} queued); "
              "they will not be purged", file=sys.stderr)
    if after != before:
        save(after, path)
    return [e for e in after if (norm_url(e["url"]), e.get("saved")) not in known]


def merge_files(base, ours, theirs) -> int:
    """git merge driver: write the union of both sides into `ours`."""
    try:
        a = json.loads(Path(ours).read_text(encoding="utf-8") or "{}")
        b = json.loads(Path(theirs).read_text(encoding="utf-8") or "{}")
    except (OSError, ValueError) as exc:
        print(f"ace.purgequeue merge: {exc}", file=sys.stderr)
        return 1
    pick = lambda d: (d.get("entries") if isinstance(d, dict) else d) or []
    save(merge(pick(a), pick(b)), Path(ours))
    return 0


def main(argv: list[str]) -> int:
    if len(argv) >= 4 and argv[0] == "merge":
        return merge_files(*argv[1:4])
    print("usage: python -m ace.purgequeue merge BASE OURS THEIRS", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
