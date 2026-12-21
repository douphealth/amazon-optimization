"""Persistent hard-rule incident evidence. No network calls, writes or automatic rollback.

Detection is deliberately separate from recovery. An aged-out edit, an absent URL, an undone
ledger row, or a stale inspection is not evidence that a live page recovered.
"""
from __future__ import annotations

import csv
from datetime import date
from pathlib import Path

from . import gsc
from .config import norm_url

RULES = frozenset({"lost_index", "amazon_links_gone", "noindex"})
FRESH_DAYS = 10


def day(value):
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def fresh_after(value, opened, today):
    observed, first = day(value), day(opened)
    return bool(observed and first and first < observed <= today
                and (today - observed).days <= FRESH_DAYS)


def active_for_site(entries, site, since, today, undoing):
    """Deduplicate by canonical page and rule, keeping the newest affected edit date."""
    found = {}
    for entry in entries:
        edited = day(entry.get("date"))
        url = entry.get("url") or ""
        if (entry.get("site") != site or entry.get("status") != "regression"
                or entry.get("undone") or entry.get("change") in undoing
                or not edited or not since <= edited <= today or not url):
            continue
        key = norm_url(url)
        if key.split("/", 1)[0] != site:
            continue
        for rule in RULES.intersection(entry.get("hard_rules") or ()):
            ident = (key, rule)
            record = {"url": url, "rule": rule, "last_edit": edited.isoformat()}
            if ident not in found or found[ident]["last_edit"] < record["last_edit"]:
                found[ident] = record
    return found


class Evidence:
    """Read the newest dated crawl at most once and the site's inspection file at most once."""

    def __init__(self, data_root, reports_root, today):
        self.data_root = Path(data_root)
        self.reports_root = Path(reports_root)
        self.today = today
        self.report_day = ""
        self.pages = {}
        self.index = {}
        self.loaded = False

    def _load_report(self):
        if self.loaded:
            return
        self.loaded = True
        try:
            folders = [p for p in self.reports_root.iterdir()
                       if p.is_dir() and day(p.name) and day(p.name) <= self.today]
            if not folders:
                return
            folder = max(folders, key=lambda p: p.name)
            with (folder / "pages.csv").open(newline="", encoding="utf-8") as handle:
                reader = csv.DictReader(handle)
                required = {"site", "url", "status", "words", "issues", "amazon_links"}
                if not required.issubset(reader.fieldnames or ()):
                    return
                self.pages = {(r["site"], norm_url(r["url"])): r
                              for r in reader if r.get("url") and r.get("site")}
            self.report_day = folder.name
        except (OSError, ValueError, TypeError, csv.Error):
            self.pages = {}

    def _redirects(self, row, opened):
        """The page no longer exists under this URL: it redirects, so its links cannot come back and none
        are missing. The crawl of the day the incident opened counts too, since it is not a recovery but
        the proof of what that crawl read. Only reached once lift no longer reports the loss (reconcile),
        so a loss seen on the page itself before it was redirected holds for its whole window. The other
        rules still need their own evidence."""
        observed, first = day(self.report_day), day(opened)
        try:
            return bool(row and observed and first and first <= observed <= self.today
                        and (self.today - observed).days <= FRESH_DAYS
                        and str(row["status"]) == "200" and int(row["words"]) > 0
                        and "redirects" in (row["issues"] or "").split())
        except (KeyError, ValueError, TypeError):
            return False

    def recovered(self, site, record):
        opened = record["first_seen"]
        key = norm_url(record["url"])
        self._load_report()
        row = self.pages.get((site, key))
        if record["rule"] == "amazon_links_gone" and self._redirects(row, opened):
            return True
        if not fresh_after(self.report_day, opened, self.today):
            return False
        try:
            if (not row or str(row["status"]) != "200" or int(row["words"]) <= 0
                    or "noindex" in (row["issues"] or "").split()):
                return False
            if record["rule"] == "amazon_links_gone":
                return int(row["amazon_links"]) > 0
            if record["rule"] == "noindex":
                return True
        except (KeyError, ValueError, TypeError):
            return False
        if record["rule"] != "lost_index":
            return False
        if site not in self.index:
            try:
                self.index[site] = gsc.load_index(site, self.data_root / "gsc")
            except (OSError, ValueError, KeyError, TypeError, csv.Error):
                self.index[site] = {}
        result = self.index[site].get(key) or {}
        inspected, crawled = result.get("inspected"), result.get("last_crawl")
        return (result.get("verdict") == "PASS"
                and fresh_after(inspected, opened, self.today)
                and fresh_after(crawled, opened, self.today)
                and day(crawled) <= day(inspected))


def reconcile(site, active, previous, evidence, today, threshold):
    """A wave opens at threshold; subsequent missing evidence never clears its individual incidents."""
    old = {}
    for record in previous or ():
        if (not isinstance(record, dict) or record.get("rule") not in RULES
                or not record.get("url") or not day(record.get("first_seen"))
                or not day(record.get("last_edit"))):
            continue
        key = norm_url(record["url"])
        if key.split("/", 1)[0] == site:
            old[(key, record["rule"])] = dict(record)
    if old or len({key for key, _ in active}) >= threshold:
        for ident, record in active.items():
            prior = old.get(ident)
            if prior is None:
                old[ident] = {**record, "first_seen": today.isoformat()}
            elif record["last_edit"] > prior["last_edit"]:
                old[ident] = {**record, "first_seen": today.isoformat()}
    # A current hard-rule result takes precedence over apparently healthy observations from
    # another source; recovery requires both the rule to disappear AND fresh affirmative proof.
    return [record for ident, record in sorted(old.items())
            if ident in active or not evidence.recovered(site, record)]
