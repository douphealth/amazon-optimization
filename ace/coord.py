"""What the sibling engines published about their own actions, read-only.

douphealth/aeo-optimization publishes (docs/coordination.md there, schema portfolio-coord/1):
- data/coord/<domain>.json: its claims (kind edit|inspect|bing|indexnow, url, day, post_id);
- data/search/<domain>/gsc_index.csv: its URL inspections, the same columns as ACE's index.csv.

ACE uses them two ways:
1. `sibling_index`: inspections aeo made after ACE's own count as ACE's (newer verdict wins), so the
   weekly pull does not spend the property's 2,000-a-day quota re-inspecting what aeo inspected that
   week (aeo measured up to 1,398 duplicate calls on one Monday).
2. `sibling_leases`: a post aeo saved within EDIT_DAYS is leased (content, links) to aeo, so ACE
   makes no optional save there (the daily box refresh included since 2026-12-17; only deadline work goes
   out: compliance fixes, boxes Amazon's 24-hour limit forces, `ace withdraw`; ace/fixer.py), and the two engines' effects are not
   mixed in one lift measurement. aeo already holds its saves for 3 days after ACE's.

Fail closed (`state`). Every write ACE makes to a site depends on knowing what aeo is doing there.
aeo rewrites data/coord/<domain>.json daily for every site (`updated`, schema portfolio-coord/1). When
that file cannot be read (network error, HTTP error, 404), is not valid JSON, has another schema or
domain, or its `updated` day is more than STALE_DAYS old, the site's coordination state is unknown:
`state` says why, and the callers treat every page on the site as leased to aeo. The fixer then saves
nothing there but the fallback box, and `seo-copy` saves nothing there. Unknown is never read as "no claims". Read-only work (audits, pulls, inspections)
goes on.

Lease scopes follow what aeo changed (the claim's `detail`): META_DETAILS (`meta_trim`: the title or
description) lease "meta", which `seo-copy` respects; every other edit (faq_schema, internal_links,
internal_redirect, internal_404, unlink, refresh, ...) leases "content" and "links", which the fixer
respects.

index-engine keeps its state on the owner's PC (SQLite) and publishes nothing readable yet.
"""
from __future__ import annotations

import csv
import io
import json
import os
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from .config import norm_url

AEO = "douphealth/aeo-optimization"
RAW = "https://raw.githubusercontent.com/{repo}/main/{path}"
EDIT_DAYS = 3
SCHEMA = "portfolio-coord/1"
STALE_DAYS = 2           # aeo rewrites every site's file daily; two missed days is no longer "current"
META_DETAILS = {"meta_trim"}
OK = "ok"


def utc_today() -> date:
    """Today in UTC: the AEO files are dated by UTC day, as are the CI runs that read them."""
    return datetime.now(timezone.utc).date()


@dataclass
class Coordination:
    """One site's coordination state. `status` is OK or why the state is unknown (missing, invalid, stale)."""
    domain: str
    status: str
    reason: str = ""
    doc: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status == OK


def _raw_url(repo: str, path: str) -> str:
    base = os.environ.get("AEO_COORD_BASE", "").strip().rstrip("/")
    if base and repo == AEO:
        return f"{base}/{path.lstrip('/')}"
    return RAW.format(repo=repo, path=path)


def state(domain: str, fetch=None, today: date | None = None, stale_days: int = STALE_DAYS) -> Coordination:
    """Read and validate aeo's data/coord/<domain>.json. Never raises: a problem is a non-OK state."""
    status, text = (fetch or _fetch)(_raw_url(AEO, f"data/coord/{domain}.json"))
    if status != 200:
        return Coordination(domain, "missing", f"aeo coordination file unreadable (HTTP {status or 'error'})")
    try:
        doc = json.loads(text)
    except ValueError:
        return Coordination(domain, "invalid", "aeo coordination file is not valid JSON")
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA or not isinstance(doc.get("claims"), list):
        return Coordination(domain, "invalid", f"aeo coordination file is not {SCHEMA} with a claims list")
    if str(doc.get("domain", "")).lower() != domain.lower():
        return Coordination(domain, "invalid", f"aeo coordination file names {doc.get('domain')!r}, not {domain}")
    try:
        updated = date.fromisoformat(str(doc.get("updated", ""))[:10])
    except ValueError:
        return Coordination(domain, "invalid", "aeo coordination file has no valid `updated` day")
    age = ((today or utc_today()) - updated).days
    if age < 0:
        return Coordination(domain, "invalid", f"aeo coordination file is future-dated ({updated})")
    if age > stale_days:
        return Coordination(domain, "stale", f"aeo coordination file last updated {updated} ({age} days ago)")
    for claim in doc["claims"]:
        if not isinstance(claim, dict):
            return Coordination(domain, "invalid", "aeo coordination contains a malformed claim")
        if claim.get("kind") == "edit":
            try:
                day = date.fromisoformat(str(claim.get("day", ""))[:10])
                if day > (today or utc_today()) or not isinstance(claim.get("url"), str) or not claim["url"]:
                    raise ValueError
            except ValueError:
                return Coordination(domain, "invalid", "aeo coordination contains an invalid or future-dated edit")
    return Coordination(domain, OK, "", doc)


def unknown_sites(states: dict[str, Coordination]) -> dict[str, str]:
    """{domain: reason} for every site whose coordination state is not OK (the callers' hold list)."""
    return {d: f"{c.status}: {c.reason}" for d, c in states.items() if not c.ok}


def _fetch(url: str) -> tuple[int, str]:
    import requests
    headers = {}
    token = os.environ.get("AEO_COORD_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    last = (0, "")
    for attempt in range(3):
        try:
            r = requests.get(url, headers=headers, timeout=20)
            if r.status_code not in (429, 500, 502, 503, 504):
                return r.status_code, r.text
            last = (r.status_code, r.text)
        except requests.RequestException as exc:
            last = (0, str(exc))
        if attempt < 2:
            time.sleep(1.5 * (attempt + 1))
    return last


def _get(path: str, fetch=None, repo: str = AEO) -> str | None:
    status, text = (fetch or _fetch)(_raw_url(repo, path))
    return text if status == 200 else None


def sibling_index(domain: str, fetch=None) -> list[dict]:
    """aeo's URL inspection rows for `domain` ([] when unreadable)."""
    text = _get(f"data/search/{domain}/gsc_index.csv", fetch)
    if not text:
        return []
    return [r for r in csv.DictReader(io.StringIO(text)) if r.get("url") and r.get("verdict") not in ("", "ERROR", None)]


def merge_index(known: dict[str, dict], rows: list[dict], fields: list[str]) -> int:
    """Put each sibling row whose inspection is newer than ours (or replaces an ERROR/empty verdict)
    into `known` (normalised url -> row). Returns how many rows it replaced or added."""
    n = 0
    for r in rows:
        key = norm_url(r["url"])
        mine = known.get(key) or {}
        mine_bad = mine.get("verdict") in ("", "ERROR", None)
        newer = r.get("inspected", "") > mine.get("inspected", "")
        if newer or mine_bad:
            if mine and not mine_bad and r.get("inspected", "") <= mine.get("inspected", ""):
                continue
            known[key] = {f: r.get(f, "") for f in fields}
            n += 1
    return n


def sibling_leases(domain: str, fetch=None, today: date | None = None, days: int = EDIT_DAYS,
                   doc: dict | None = None) -> dict[str, dict]:
    """{normalised url: lease} for posts aeo saved within `days`, in ace/evidence.py's lease shape.
    `doc`: a coordination file `state` already read and validated (else it is fetched here). An empty
    result does not mean "no claims" unless `state` was OK: callers check `state` first."""
    if doc is None:
        text = _get(f"data/coord/{domain}.json", fetch)
        try:
            doc = json.loads(text) if text else {}
        except ValueError:
            doc = {}
    today = today or utc_today()
    since = (today - timedelta(days=days)).isoformat()
    out: dict[str, dict] = {}
    for c in doc.get("claims") or []:
        if c.get("kind") != "edit" or not c.get("url") or str(c.get("day", "")) < since:
            continue
        try:
            until = (date.fromisoformat(str(c["day"])[:10]) + timedelta(days=days)).isoformat()
        except ValueError:
            continue
        scope = ["meta"] if c.get("detail") in META_DETAILS else ["content", "links"]
        key = norm_url(c["url"])
        lease = out.get(key)
        if lease is None:
            out[key] = {"url": c["url"], "engine": "aeo", "until": until, "scope": scope,
                        "reason": f"aeo saved it on {c['day']} ({c.get('detail', 'edit')})"}
        else:  # several claims on one post: the union of what was changed, the latest expiry
            lease["scope"] = sorted(set(lease["scope"]) | set(scope))
            if until > lease["until"]:
                lease["until"], lease["reason"] = until, f"aeo saved it on {c['day']} ({c.get('detail', 'edit')})"
    return out


def sibling_edits(domain: str, fetch=None) -> dict[str, list[str]]:
    """{normalised url: [days aeo saved it]}, every edit claim it publishes (experiment contamination)."""
    text = _get(f"data/coord/{domain}.json", fetch)
    try:
        doc = json.loads(text) if text else {}
    except ValueError:
        doc = {}
    return edit_days(doc)


def edit_days(doc: dict) -> dict[str, list[str]]:
    """{normalised url: [days]} of a coordination file's edit claims."""
    out: dict[str, list[str]] = {}
    for c in (doc or {}).get("claims") or []:
        if isinstance(c, dict) and c.get("kind") == "edit" and c.get("url") and c.get("day"):
            out.setdefault(norm_url(c["url"]), []).append(str(c["day"])[:10])
    return out
