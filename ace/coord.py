"""What the sibling engines published about their own actions, read-only.

douphealth/aeo-optimization publishes (docs/coordination.md there, schema portfolio-coord/1):
- data/coord/<domain>.json: its claims (kind edit|inspect|bing|indexnow, url, day, post_id);
- data/search/<domain>/gsc_index.csv: its URL inspections, the same columns as ACE's index.csv.

ACE uses them two ways:
1. `sibling_index`: inspections aeo made after ACE's own count as ACE's (newer verdict wins), so the
   weekly pull does not spend the property's 2,000-a-day quota re-inspecting what aeo inspected that
   week (aeo measured up to 1,398 duplicate calls on one Monday).
2. `sibling_leases`: a post aeo saved within EDIT_DAYS is leased (content, links) to aeo, so ACE
   holds new monetization there (compliance fixes still run, ace/fixer.py), and the two engines'
   effects are not mixed in one lift measurement. aeo already holds its saves for 3 days after ACE's.

A file that cannot be read is reported and treated as "no claims": coordination is advisory; the
fail-closed guards are in ace/guard.py.

index-engine keeps its state on the owner's PC (SQLite) and publishes nothing readable yet.
"""
from __future__ import annotations

import csv
import io
import json
from datetime import date, timedelta

from .config import norm_url

AEO = "douphealth/aeo-optimization"
RAW = "https://raw.githubusercontent.com/{repo}/main/{path}"
EDIT_DAYS = 3


def _fetch(url: str) -> tuple[int, str]:
    import requests
    try:
        r = requests.get(url, timeout=20)
        return r.status_code, r.text
    except requests.RequestException as exc:
        return 0, str(exc)


def _get(path: str, fetch=None, repo: str = AEO) -> str | None:
    status, text = (fetch or _fetch)(RAW.format(repo=repo, path=path))
    return text if status == 200 else None


def sibling_index(domain: str, fetch=None) -> list[dict]:
    """aeo's URL inspection rows for `domain` ([] when unreadable)."""
    text = _get(f"data/search/{domain}/gsc_index.csv", fetch)
    if not text:
        return []
    return [r for r in csv.DictReader(io.StringIO(text)) if r.get("url") and r.get("verdict") not in ("", "ERROR", None)]


def merge_index(known: dict[str, dict], rows: list[dict], fields: list[str]) -> int:
    """Put each sibling row whose inspection is newer than ours into `known` (normalised url -> row).
    Returns how many rows it replaced or added."""
    n = 0
    for r in rows:
        key = norm_url(r["url"])
        mine = known.get(key) or {}
        if r.get("inspected", "") > mine.get("inspected", "") or mine.get("verdict") in ("", "ERROR", None):
            if mine and r.get("inspected", "") <= mine.get("inspected", ""):
                continue
            known[key] = {f: r.get(f, "") for f in fields}
            n += 1
    return n


def sibling_leases(domain: str, fetch=None, today: date | None = None, days: int = EDIT_DAYS) -> dict[str, dict]:
    """{normalised url: lease} for posts aeo saved within `days`, in ace/evidence.py's lease shape."""
    text = _get(f"data/coord/{domain}.json", fetch)
    try:
        doc = json.loads(text) if text else {}
    except ValueError:
        doc = {}
    today = today or date.today()
    since = (today - timedelta(days=days)).isoformat()
    out: dict[str, dict] = {}
    for c in doc.get("claims") or []:
        if c.get("kind") != "edit" or not c.get("url") or str(c.get("day", "")) < since:
            continue
        until = (date.fromisoformat(str(c["day"])[:10]) + timedelta(days=days)).isoformat()
        key = norm_url(c["url"])
        if key not in out or until > out[key]["until"]:
            out[key] = {"url": c["url"], "engine": "aeo", "until": until, "scope": ["content", "links"],
                        "reason": f"aeo saved it on {c['day']} ({c.get('detail', 'edit')})"}
    return out


def sibling_edits(domain: str, fetch=None) -> dict[str, list[str]]:
    """{normalised url: [days aeo saved it]}, every edit claim it publishes (experiment contamination)."""
    text = _get(f"data/coord/{domain}.json", fetch)
    try:
        doc = json.loads(text) if text else {}
    except ValueError:
        doc = {}
    out: dict[str, list[str]] = {}
    for c in doc.get("claims") or []:
        if c.get("kind") == "edit" and c.get("url") and c.get("day"):
            out.setdefault(norm_url(c["url"]), []).append(str(c["day"])[:10])
    return out
