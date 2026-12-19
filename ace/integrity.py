"""Box integrity: what other writers did to the engine's product boxes, and the one right answer to each.

Several systems edit these sites (AI agents rewriting posts, Code Snippets filtering `the_content`,
render layers rewriting links). Without a shared view they undo each other: one places a box, another
deletes it, a third hides it. This module compares, for every registered box, the registry with the
post WordPress stores and the HTML WordPress renders (one batched REST read per 50 posts), and
classifies what happened. Each class has a fixed response, chosen so that two systems never fight:

  ok                  stored and rendered as registered.
  removed             someone took out the box and changed little else (a deliberate removal, judged
                      from the revision that dropped it): respected for good (`removed_by_editor`).
  lost_in_rewrite     the box vanished in a rewrite of the whole article (an agent regenerated the body
                      and did not carry the box over): not a decision about the box, so the box goes
                      back once the post has been quiet for RESTORE_QUIET_HOURS, through the normal
                      fixer (locks, journal, guard, pauses and leases all apply).
  edited              someone took products out of the box and left the rest: the registry adopts
                      their box (asins) and remembers the products taken out (`excluded_asins`), so a
                      later rebuild never puts them back.
  hidden_at_render    stored, but a render filter strips it (e.g. a Code Snippet): never fought (no
                      counter-filter); the culprit is named in an alert so the owner settles it once.
                      The box is still refreshed daily: if the filter goes, it shows current content.
  rewritten_at_render stored with the site's tag, served with another: alert only (attribution).
  retagged_in_post    someone swapped the tracking ID inside the stored box: alert only (a counter-edit
                      would start a tug of war; the owner stops the other writer once).

Render-time classes (hidden, rewritten) are confirmed on the live page a visitor gets: the REST API's
rendered HTML runs `the_content` without the page context and edge layers, and differs from it.
  post_gone           the post is no longer published: alert only.
  redirected          the URL forwards to another page (a merge): info only; the stored box stays current.

Nothing here writes to WordPress except the restore, which goes through fixer.run.
"""
from __future__ import annotations

import difflib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import products, transform

CONFLICTS = Path("data/products/conflicts.json")
RESTORE_QUIET_HOURS = 48          # an agent mid-rewrite saves several times: wait until it is done
RESTORE_MAX_PER_SITE = 10         # per run; the rest follow on later runs
REWRITE_SIMILARITY = 0.97         # article text (box aside) this similar before/after = only the box went
REVISIONS_TO_SCAN = 10
BATCH = 50

OK, REMOVED, LOST, EDITED, HIDDEN, REWRITTEN, RETAGGED, GONE, UNKNOWN = (
    "ok", "removed", "lost_in_rewrite", "edited", "hidden_at_render", "rewritten_at_render", "retagged_in_post",
    "post_gone", "unknown")
STALE = "not_on_live_page"
REDIRECTED = "redirected"  # info only: the box stays current in the post in case the redirect goes
LIVE_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131 Safari/537.36"


def _text(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html or "").split())


def similarity(before: str, after: str) -> float:
    """How alike two article bodies are, box aside (0..1), on their visible words."""
    a, b = _text(transform.remove_box(before)[0]).split(), _text(transform.remove_box(after)[0]).split()
    if not a and not b:
        return 1.0
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def removal_kind(revisions: list[dict]) -> tuple[str, dict]:
    """Deliberate removal or collateral loss, from the newest revisions (newest first): find the
    newest revision that still had the engine's box and the one right after it (the one that dropped
    it). No revision with the box (revisions off, or older than the window) = `removed`: the
    conservative answer, the box is not put back without evidence it was lost by accident."""
    for i, rev in enumerate(revisions):
        if transform.find_box(rev.get("raw", "")):
            if i == 0:
                return UNKNOWN, {}
            dropped = revisions[i - 1]
            ratio = similarity(rev["raw"], dropped.get("raw", ""))
            info = {"revision": dropped.get("id"), "author": dropped.get("author"), "at": dropped.get("date_gmt", ""),
                    "similarity": round(ratio, 3)}
            return (REMOVED if ratio >= REWRITE_SIMILARITY else LOST), info
    return REMOVED, {"evidence": "no revision with the box in the last %d" % REVISIONS_TO_SCAN}


def _box_tags(box_html: str) -> set[str]:
    return set(re.findall(r"[?&;]tag=([A-Za-z0-9-]+)", (box_html or "").replace("&amp;", "&").replace("&#038;", "&")))


def _rendered_box(rendered: str) -> str:
    m = re.search(r'<div class="ace-quick-picks"(?:(?!</?div\b).)*</div>', rendered or "", re.S)
    return m.group(0) if m else ""


def classify(rec: dict, post: dict | None, tag: str, revisions=None) -> tuple[str, dict]:
    """(class, detail) for one registered box. `post` is {status, modified_gmt, raw, rendered} or None;
    `revisions` a callable returning the post's newest revisions (only asked for when the box is gone)."""
    if not post or post.get("status") != "publish":
        return GONE, {}
    raw, rendered = post.get("raw", ""), post.get("rendered", "")
    box = transform.find_box(raw)
    if not box:
        if transform.find_box(raw, any_box=True):
            return OK, {"note": "hand-written box"}
        return removal_kind(revisions() if revisions else [])
    stored_asins = products.box_asins(box)
    reg_asins = list(rec.get("asins") or [])
    if stored_asins and set(stored_asins) != set(reg_asins):
        if set(stored_asins) < set(reg_asins):
            return EDITED, {"asins": stored_asins, "taken_out": [a for a in reg_asins if a not in stored_asins]}
        return EDITED, {"asins": stored_asins, "foreign": [a for a in stored_asins if a not in reg_asins]}
    stored_tags = _box_tags(box)
    if tag and stored_tags and stored_tags != {tag}:
        return RETAGGED, {"tags": sorted(stored_tags)}
    if rendered and "ace-quick-picks" not in rendered:
        return HIDDEN, {}
    shown = _box_tags(_rendered_box(rendered))
    if tag and shown and shown != {tag}:
        return REWRITTEN, {"tags": sorted(shown)}
    return OK, {}


def confirm_live(url: str, cls: str, tag: str, get=None) -> tuple[str, dict]:
    """Re-judge a render-time finding on the page a visitor gets. Unreadable page = keep the finding
    out (UNKNOWN): never record a conflict that was not seen."""
    import requests
    get = get or (lambda u: requests.get(u, headers={"User-Agent": LIVE_UA}, timeout=45))
    try:
        resp = get(url)
    except Exception as exc:
        return UNKNOWN, {"error": type(exc).__name__}
    if resp.status_code != 200:
        return UNKNOWN, {"http": resp.status_code}
    if getattr(resp, "history", None):  # the URL now forwards elsewhere (a merge or move): nobody sees this post here
        return REDIRECTED, {"to": getattr(resp, "url", "")}
    box = _rendered_box(resp.text)
    if not box:
        if cls == HIDDEN:
            return HIDDEN, {}
        # Stored and rendered by WordPress, but not on the served page: a cached copy older than the box
        # (the purge queue's job) or an edge layer. Reported, not recorded as a conflict.
        return STALE, {"cache": resp.headers.get("cf-cache-status", ""), "age": resp.headers.get("age", "")}
    shown = _box_tags(box)
    if tag and shown and shown != {tag}:
        return REWRITTEN, {"tags": sorted(shown)}
    return OK, {"note": "the REST rendering differed; the live page is right"}


def fetch_posts(wp, ids_by_kind: dict[str, list[int]]) -> dict[int, dict]:
    """{post_id: {kind, status, modified_gmt, raw, rendered}} for the given IDs, BATCH per request."""
    out: dict[int, dict] = {}
    for kind in ("posts", "pages"):
        ids = sorted(set(ids_by_kind.get(kind, [])) - set(out))
        for i in range(0, len(ids), BATCH):
            chunk = ids[i:i + BATCH]
            resp = wp._check(wp._get(f"{wp.base}/{kind}", timeout=90, params={
                "include": ",".join(map(str, chunk)), "per_page": len(chunk), "context": "edit", "status": "any",
                "_fields": "id,status,modified_gmt,content"}))
            for item in resp.json():
                c = item.get("content") or {}
                out[item["id"]] = {"kind": kind, "status": item.get("status"), "modified_gmt": item.get("modified_gmt", ""),
                                   "raw": c.get("raw", ""), "rendered": c.get("rendered", "")}
        if kind == "posts":  # what is not a post may be a page
            ids_by_kind = {"pages": [i for i in ids_by_kind.get("posts", []) if i not in out] + list(ids_by_kind.get("pages", []))}
    return out


def render_culprits(wp) -> list[str]:
    """Active Code Snippets that name the engine's box: the usual reason a stored box does not render.
    [] when the site has no Code Snippets REST API (the alert then says where else to look)."""
    try:
        resp = wp._get(f"https://{wp.base.split('/')[2]}/wp-json/code-snippets/v1/snippets", timeout=60)
    except Exception:
        return []
    if resp.status_code != 200:
        return []
    found = []
    for s in resp.json():
        if s.get("active") and re.search(r"ace-quick-picks|data-ace-box", s.get("code") or ""):
            found.append(f"Code Snippet #{s.get('id')} \"{s.get('name', '')}\"")
    return found


def quiet(modified_gmt: str, now: datetime, hours: int = RESTORE_QUIET_HOURS) -> bool:
    try:
        t = datetime.fromisoformat(modified_gmt).replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return False
    return now - t >= timedelta(hours=hours)


VERIFIED_REMOVAL = ("integrity-", "rollback-")


def unverified_removal(rec: dict) -> bool:
    """A `removed_by_editor` that a fixer run wrote from "the box is not in the post" alone, before any
    look at the revisions: it may be a box lost in someone's rewrite. Integrity checks it once more."""
    mark = str(rec.get("removed_by_editor") or "")
    return bool(mark) and not mark.startswith(VERIFIED_REMOVAL) and not rec.get("removal_checked")


def check_site(cfg, site, registry: dict, wp=None, now: datetime | None = None, log=print, live_get=None, live_all: bool = True) -> dict:
    """Classify every registered box on one site. Returns {url: {"class", ...detail}} plus "_culprits"."""
    from . import wp as wpmod
    now = now or datetime.now(timezone.utc)
    wp = wp or wpmod.WordPress(site.domain, site.user_agent)
    mine = {u: r for u, r in registry.items() if r.get("site") == site.domain and not r.get("withdrawn_by_plan")
            and (not r.get("removed_by_editor") or unverified_removal(r))}
    if not mine:
        return {}
    posts = fetch_posts(wp, {"posts": [int(r["post_id"]) for r in mine.values()]})
    tag = (site.tags or [cfg.default_tag])[0]
    result: dict[str, dict] = {}
    for url, rec in sorted(mine.items()):
        post = posts.get(int(rec["post_id"]))
        revs = (lambda p=post, r=rec: wp.revisions((p or {}).get("kind", "posts"), int(r["post_id"]), REVISIONS_TO_SCAN))
        try:
            cls, detail = classify(rec, post, tag, revs)
        except Exception as exc:  # one unreadable page never stops the check of the others
            cls, detail = UNKNOWN, {"error": type(exc).__name__}
        if cls == LOST:
            detail["quiet"] = quiet((post or {}).get("modified_gmt", ""), now)
        result[url] = {"class": cls, **detail}
    # Every box the REST view calls fine is also looked at as a visitor gets it: edge layers (Workers,
    # output buffers) rewrite links after WordPress, where only the live page shows it.
    render = [u for u, f in result.items() if f["class"] in (HIDDEN, REWRITTEN)
              or (live_all and f["class"] == OK and not f.get("note"))]
    if render:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=8) as pool:
            for url, (cls, detail) in zip(render, pool.map(lambda u: confirm_live(u, result[u]["class"], tag, live_get), render)):
                result[url] = {"class": cls, **detail}
    if any(v["class"] == HIDDEN for v in result.values()):
        result["_culprits"] = render_culprits(wp)
    counts: dict[str, int] = {}
    for k, v in result.items():
        if not k.startswith("_"):
            counts[v["class"]] = counts.get(v["class"], 0) + 1
    log(f"[{site.domain}] integrity: " + ", ".join(f"{k} {n}" for k, n in sorted(counts.items())))
    return result


def apply_to_registry(registry: dict, findings: dict[str, dict], run: str) -> dict[str, int]:
    """Record each finding on the registry (in place). Returns how many records each class changed."""
    changed: dict[str, int] = {}
    day = run
    for url, f in findings.items():
        rec = registry.get(url)
        if rec is None or url.startswith("_"):
            continue
        cls = f["class"]
        before = json.dumps(rec, sort_keys=True)
        if unverified_removal(rec):
            if cls in (UNKNOWN, GONE, STALE, REDIRECTED):
                continue  # no new evidence: the earlier mark stands
            rec.pop("removed_by_editor", None)  # lost in a rewrite, or the box is back: decided below
        if cls == REMOVED:
            rec["removed_by_editor"] = f"integrity-{day}"
            rec.pop("lost_in_rewrite", None)
        elif cls == LOST:
            rec.setdefault("lost_in_rewrite", {"day": day, **{k: f[k] for k in ("revision", "author", "at") if k in f}})
        elif cls == EDITED and f.get("taken_out"):
            old = list(rec.get("asins") or [])
            keep = [i for i, a in enumerate(old) if a in set(f["asins"])]
            for key in ("sources", "roles", "name_fp", "image_fp"):  # the per-product lists stay aligned
                vals = rec.get(key)
                if isinstance(vals, list) and len(vals) == len(old):
                    rec[key] = [vals[i] for i in keep]
            rec["asins"] = [old[i] for i in keep]
            rec["excluded_asins"] = sorted(set(rec.get("excluded_asins") or []) | set(f["taken_out"]))
            rec["edited_by_other"] = day
        elif cls == HIDDEN:
            rec.setdefault("hidden_at_render", day)
        if cls != HIDDEN:
            rec.pop("hidden_at_render", None)
        if cls == OK:
            rec.pop("lost_in_rewrite", None)
        if json.dumps(rec, sort_keys=True) != before:
            changed[cls] = changed.get(cls, 0) + 1
    return changed


def restorable(registry: dict, findings: dict[str, dict], cap: int | None = RESTORE_MAX_PER_SITE) -> list[str]:
    """Pages whose box was lost in a rewrite and whose post has been quiet long enough, at most `cap`
    per site (None: all of them, for a caller that filters first and caps after, see per_site)."""
    urls = [u for u, f in findings.items() if not u.startswith("_") and f["class"] == LOST and f.get("quiet")
            and u in registry and not registry[u].get("removed_by_editor")]
    by_site: dict[str, list[str]] = {}
    for u in sorted(urls):
        by_site.setdefault(registry[u]["site"], []).append(u)
    return [u for site_urls in by_site.values() for u in (site_urls if cap is None else site_urls[:cap])]


def per_site(items: list, site_of, cap: int = RESTORE_MAX_PER_SITE) -> list:
    """The first `cap` items of each site, in order."""
    seen: dict[str, int] = {}
    kept = []
    for item in items:
        site = site_of(item)
        if seen.get(site, 0) < cap:
            kept.append(item)
            seen[site] = seen.get(site, 0) + 1
    return kept


def summary(findings_by_site: dict[str, dict], day: str) -> dict:
    """data/products/conflicts.json: per site, the boxes in each class (ok counted only) and culprits."""
    sites = {}
    for domain, findings in sorted(findings_by_site.items()):
        entry: dict = {"counts": {}, "pages": {}}
        for url, f in findings.items():
            if url == "_culprits":
                entry["culprits"] = f
                continue
            entry["counts"][f["class"]] = entry["counts"].get(f["class"], 0) + 1
            if f["class"] != OK:
                entry["pages"].setdefault(f["class"], []).append(url)
        sites[domain] = entry
    return {"generated": day, "sites": sites}
