"""Why a commercial page earns nothing: one reason per live commercial-intent page with no Amazon link.

Every page the crawl marks commercial (pages.csv commercial_intent=1) that is live (200) and carries no
Amazon link gets exactly one primary reason, the first of these that holds, and who acts on it:

    removed_by_other_editor  the engine's box was there after its save and went later (data/lift.json
                             removed_by: an aeo save or a site snippet stripping it at render)  owner
    box_not_rendered         the registry has a live box for the page but the crawl saw no Amazon
                             link (render-time filter, cache, or a save the engine did not record)  owner
    not_wordpress            the site or section is not edited by the engine (action pack)  owner
    noindex                  the page is noindex: nothing to monetize until it is indexable  owner
    edits_paused             the owner paused the engine's optional edits on the site  owner
    breaker_open             the site's circuit breaker is open (data/guard.json)  engine
    no_product               no Amazon product matched the page's words (no-product.json)  engine
    plan_no_box              the reviewed or auto plan decided no box, with its reason  owner
    critic_failed            the plan's box failed the critic (reasons kept)  engine
    queued                   planned, waiting for a weekly run (expansion cap a run)  engine
    not_planned              no plan entry yet: `ace plan-new` picks it up  engine

Pages are ordered by Search Console impressions, then clicks: the pages with demand first. The file
is data/monetization-gaps.json; nothing is written to any site."""
from __future__ import annotations

import csv
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .config import norm_url

OUT = Path("data/monetization-gaps.json")
ORDER = ["removed_by_other_editor", "box_not_rendered", "not_wordpress", "noindex", "edits_paused",
         "breaker_open", "no_product", "plan_no_box", "critic_failed", "queued", "not_planned"]
OWNER = {"removed_by_other_editor": "owner", "box_not_rendered": "owner", "not_wordpress": "owner",
         "noindex": "owner", "edits_paused": "owner", "plan_no_box": "owner"}
TEXT = {
    "removed_by_other_editor": "the box was taken down after the engine's save by another editor or a site filter",
    "box_not_rendered": "a box is stored for this page but the live page shows no Amazon link",
    "not_wordpress": "the engine does not edit this site or section: use the action pack",
    "noindex": "the page is noindex: make it indexable before monetizing it",
    "edits_paused": "the owner paused the engine's edits on this site",
    "breaker_open": "the site's safety breaker is open after engine edits went wrong",
    "no_product": "no Amazon product matched the page's topic",
    "plan_no_box": "the plan decided this page gets no box",
    "critic_failed": "the planned box failed the quality check",
    "queued": "planned: the next weekly run places it (a capped number of new pages a run)",
    "not_planned": "not planned yet: the next weekly run plans it",
}


def _num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _json(path: Path) -> dict:
    try:
        doc = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _yes(v) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes")


def reason(row: dict, site, plan: dict, no_product: dict, live_boxes: set, removed: dict, guard: dict) -> tuple[str, str]:
    """(reason code, detail) for one commercial page without Amazon links."""
    url, key = row["url"], norm_url(row["url"])
    if key in removed:
        r = removed[key]
        if r.get("editor") == "editor":
            return "removed_by_other_editor", f"an editor took the box out of the post (seen {r.get('seen', '')})"
        who = "aeo save" if r.get("editor") == "aeo" else "no engine save: site filter, cache or unrecorded edit"
        return "removed_by_other_editor", f"{who}; links went between {' and '.join(r.get('window') or [])}"
    if key in live_boxes:
        return "box_not_rendered", "registry box is live; crawl saw 0 Amazon links"
    path = urlsplit(url).path or "/"
    if site is not None and (not getattr(site, "wordpress", True)
                             or (getattr(site, "skip_fix", "") and re.search(site.skip_fix, path))):
        return "not_wordpress", ""
    if "noindex" in (row.get("issues") or "").split():
        return "noindex", ""
    if site is not None and getattr(site, "edits_paused", ""):
        return "edits_paused", str(site.edits_paused) if site.edits_paused is not True else ""
    g = (guard.get("sites") or {}).get(row["site"]) or {}
    if g.get("state") == "open":
        return "breaker_open", "; ".join(g.get("reasons") or [])
    if key in no_product:
        return "no_product", str(no_product[key].get("why") or "")
    entry = plan.get(key)
    if entry is None:
        return "not_planned", ""
    if not _yes(entry.get("box")):
        return "plan_no_box", str(entry.get("why") or "")
    critic = entry.get("critic")
    if isinstance(critic, str):
        try:
            critic = json.loads(critic.replace("'", '"').replace("True", "true").replace("False", "false"))
        except ValueError:
            critic = {}
    if isinstance(critic, dict) and critic.get("passed") is False:
        return "critic_failed", "; ".join(str(r) for r in critic.get("reasons") or [])[:300]
    cap = ((g.get("expansion") or {}).get("box_added") or {})
    return "queued", "" if cap.get("allowed", True) else f"expansion capped: {cap.get('reason', '')}"


def build(cfg, report: Path, data_root: Path = Path("data"), now: datetime | None = None) -> dict:
    sites = {s.domain: s for s in cfg.sites}
    products = Path(data_root) / "products"
    plan = {**_json(products / "plan-auto.json"), **_json(products / "plan.json")}  # reviewed wins
    no_product = _json(products / "no-product.json")
    registry = {norm_url(u): b for u, b in _json(products / "boxes.json").items() if isinstance(b, dict)}
    live_boxes = {k for k, b in registry.items() if not b.get("removed_by_editor") and not b.get("withdrawn_by_plan")}
    removed = {k: {"editor": "editor", "seen": str(b["removed_by_editor"])} for k, b in registry.items()
               if b.get("removed_by_editor")}  # an editor took the box out of the post: never put back
    for e in (_json(Path(data_root) / "lift.json").get("edits") or []):
        if isinstance(e, dict) and isinstance(e.get("removed_by"), dict) and e.get("url") and not e.get("undone"):
            removed[norm_url(e["url"])] = e["removed_by"]  # the measured window beats the registry flag
    guard = _json(Path(data_root) / "guard.json")
    pages = []
    with (Path(report) / "pages.csv").open(newline="") as f:
        for row in csv.DictReader(f):
            if not (_yes(row.get("commercial_intent")) and str(row.get("status")) == "200"
                    and _num(row.get("amazon_links")) == 0 and row.get("url")):
                continue
            code, detail = reason(row, sites.get(row.get("site", "")), plan, no_product, live_boxes, removed, guard)
            pages.append({"url": row["url"], "site": row.get("site", ""), "reason": code, "detail": detail,
                          "owner": OWNER.get(code, "engine"), "in_google": row.get("google_verdict") == "PASS",
                          "impressions": int(_num(row.get("gsc_impressions"))), "clicks": int(_num(row.get("gsc_clicks")))})
    pages.sort(key=lambda p: (-p["impressions"], -p["clicks"], ORDER.index(p["reason"]), p["url"]))
    by_reason: dict[str, int] = {}
    by_site: dict[str, dict[str, int]] = {}
    for p in pages:
        by_reason[p["reason"]] = by_reason.get(p["reason"], 0) + 1
        s = by_site.setdefault(p["site"], {})
        s[p["reason"]] = s.get(p["reason"], 0) + 1
    return {"generated": (now or datetime.now(timezone.utc)).replace(microsecond=0).isoformat(),
            "report": Path(report).name, "total": len(pages),
            "by_reason": {k: by_reason[k] for k in ORDER if k in by_reason},
            "owner_actions": sum(1 for p in pages if p["owner"] == "owner"),
            "sites": by_site, "text": TEXT, "pages": pages}


def write(doc: dict, path: Path = OUT) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    tmp.write_text(json.dumps(doc, indent=1, sort_keys=False) + "\n")
    tmp.replace(path)
    return path


def load(path: Path = OUT) -> dict | None:
    doc = _json(path)
    return doc if isinstance(doc.get("pages"), list) else None
