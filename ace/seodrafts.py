"""Title and meta description briefs for pages Google or Bing show but few people click.

The candidates are the crawl's own `low_serp_ctr` / `low_bing_ctr` findings (calibrated CTR per
position bucket, ace/intelligence.py), never a new guess. For each one the brief holds the page's live
<title> and meta description, its top search queries with impressions and position (data/gsc and
data/bing queries.csv), whether the title already carries the top query's words, and empty
new_title / new_meta_description / reviewed_by columns. Nothing here writes to a site: a reviewer fills
a row and copies it into data/seo/copy.csv, which `ace seo-copy` applies only when reviewed_by is set.

Pages already in copy.csv or rolled back are left out, so a brief never reopens a decided page."""
from __future__ import annotations

import csv
import re
from pathlib import Path

from . import seocopy
from .config import norm_url

OUT = Path("data/seo/drafts.csv")
FIELDS = ["url", "site", "source", "impressions", "clicks", "position", "current_title", "current_meta",
          "title_covers_top_query", "top_queries", "new_title", "new_meta_description", "reviewed_by"]
STOP = {"a", "an", "the", "of", "for", "to", "in", "on", "and", "or", "is", "are", "can", "do", "does", "how",
        "what", "why", "when", "with", "your", "my", "vs", "you", "i", "it", "at", "by", "be"}
TOP = 6


def _num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def words(text: str) -> set[str]:
    return {w.rstrip("s") for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if w not in STOP}


def covers(title: str, query: str) -> bool:
    """True when every content word of the query (singular/plural folded) is in the title."""
    need = words(query)
    return bool(need) and need <= words(title)


def queries(site: str, roots=(Path("data/gsc"), Path("data/bing"))) -> dict[str, list[dict]]:
    """{normalised page: [{query, impressions, clicks, position, source}]} best first, both engines."""
    out: dict[str, list[dict]] = {}
    for root in roots:
        path = Path(root) / site / "queries.csv"
        if not path.exists():
            continue
        with path.open(newline="") as f:
            for r in csv.DictReader(f):
                if r.get("page") and r.get("query"):
                    out.setdefault(norm_url(r["page"]), []).append(
                        {"query": r["query"], "impressions": int(_num(r.get("impressions"))), "clicks": int(_num(r.get("clicks"))),
                         "position": round(_num(r.get("position")), 1), "source": Path(root).name})
    for rows in out.values():
        rows.sort(key=lambda q: (-q["impressions"], -q["clicks"]))
    return out


def candidates(report: Path, decided: set[str], sites=None) -> list[dict]:
    rows = []
    with (Path(report) / "pages.csv").open(newline="") as f:
        for r in csv.DictReader(f):
            issues = set((r.get("issues") or "").split())
            if str(r.get("status")) != "200" or "noindex" in issues or norm_url(r["url"]) in decided:
                continue
            if sites and r.get("site") not in sites:
                continue
            for source, issue, prefix in (("google", "low_serp_ctr", "gsc"), ("bing", "low_bing_ctr", "bing")):
                if issue in issues:
                    rows.append({"url": r["url"], "site": r.get("site", ""), "source": source,
                                 "impressions": int(_num(r.get(f"{prefix}_impressions"))),
                                 "clicks": int(_num(r.get(f"{prefix}_clicks"))),
                                 "position": round(_num(r.get(f"{prefix}_position")), 1)})
                    break  # one brief per page: Google first
    rows.sort(key=lambda c: (-c["impressions"], c["url"]))
    return rows


def build(report: Path, fetch, sites=None, limit: int = 40, log=print) -> list[dict]:
    """The briefs, most impressions first. `fetch(url) -> html | None` reads the live page."""
    decided = {norm_url(r["url"]) for r in seocopy.load() if r.get("url")} | {norm_url(u) for u in seocopy.rolled_back()}
    by_site: dict[str, dict] = {}
    out = []
    for c in candidates(report, decided, sites)[:limit]:
        q = by_site.setdefault(c["site"], queries(c["site"])).get(norm_url(c["url"]), [])
        q = [x for x in q if x["source"] == ("gsc" if c["source"] == "google" else "bing")] or q
        html = fetch(c["url"])
        title, meta = seocopy.live_head(html) if html else ("", "")
        if not html:
            log(f"could not read {c['url']}: title left empty")
        top = q[:TOP]
        out.append({**c, "current_title": title, "current_meta": meta,
                    "title_covers_top_query": ("yes" if covers(title, top[0]["query"]) else "no") if top and title else "",
                    "top_queries": " | ".join(f"{x['query']} ({'Google' if x['source'] == 'gsc' else 'Bing'} {x['impressions']} impr, pos {x['position']})" for x in top),
                    "new_title": "", "new_meta_description": "", "reviewed_by": ""})
    return out


def merge(fresh: list[dict], path: Path = OUT) -> list[dict]:
    """Keep a reviewer's work: a page already in the drafts keeps its new_title, new_meta_description
    and reviewed_by; its numbers and live head are refreshed."""
    kept = {}
    if Path(path).exists():
        with Path(path).open(newline="") as f:
            kept = {norm_url(r["url"]): r for r in csv.DictReader(f) if r.get("url")}
    out = []
    for row in fresh:
        old = kept.get(norm_url(row["url"])) or {}
        out.append({**row, **{k: old.get(k, "") for k in ("new_title", "new_meta_description", "reviewed_by") if old.get(k)}})
    return out


def write(rows: list[dict], path: Path = OUT) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    with tmp.open("w", newline="") as f:
        w = csv.DictWriter(f, FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in FIELDS})
    tmp.replace(path)
    return path
