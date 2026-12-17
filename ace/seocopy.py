"""`ace seo-copy`: put reviewed search titles and meta descriptions live (dry run unless --apply).

Source: data/seo/copy.csv (url,new_title,new_meta_description,reviewed_by). A row is applied only when
`reviewed_by` is filled: the copy is written from the page's real Search Console and Bing queries and
reviewed before it goes here. Either column may be empty (that field is left alone).

Per row:
1. The site must run Yoast SEO (its REST index lists the yoast/v1 namespace) and be reachable with
   WP_AUTH_<DOMAIN>. Other SEO plugins (Squirrly, Rank Math, ...) are reported as `manual`: the
   action pack (ace/actionpack.py) lists their copy for pasting.
2. The copy is checked: title 20-70 characters, description 70-170, no Yoast variables (%%), no
   escaped-unicode residue ("u2013"), no line breaks. A failing row is skipped with the reason.
   The copy is written from search queries, so its title is query-led: it never goes on a health, safety,
   money or other YMYL page, nor on a product page (review, best-of, comparison, price; `title_guard`,
   the AEO engine's tier_a rule). There the title stays as it is and only the description is applied.
3. The post is found by URL; its current Yoast title and description are read. When the live <title>
   is not the one Yoast renders for the post, a render-time snippet sets it: `overridden`, nothing
   saved (a Yoast change would not show; that snippet's owner changes the title). Equal values are
   `already` (nothing saved), so the command can run every week.
4. With --apply: the old values go to backups/<domain>/<post_id>-seo-<run>.json, the new ones are
   saved through the REST API's `meta` with the AEO helper's keep_modified (a title or description is
   not a content change, ace/quiet.py); where the helper cannot keep the modified date nothing is saved
   (held_keep_modified_unavailable). What WordPress stored is compared with what was sent, and the
   modified date it reports with the post's: a date that moved anyway stops the site's saves for the run.
5. The live page is fetched: `live` when its <title> and description show the new copy, else
   `saved_live_pending` (a page cache still serves the old head; the purge queue clears it).
6. A ledger row (change `seo_copy`) records old and new title, so `ace lift` measures the change and
   the dashboard shows it; every save is queued for the gateway Worker's Cloudflare purge.

Undo: `ace seo-copy --rollback --url <page> --apply` writes the newest backup's values back (keeping the
modified date where the helper can; an undo is never held for it).

`ace seo-copy --audit-titles` lists the engine's title rewrites (the ledger's seo_copy rows) with whether
`title_guard` would now refuse each and whether it is still live, for the owner; it reverts nothing.
"""
from __future__ import annotations

import csv
import html as htmllib
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path

import requests

from . import htmlscan, locks, quiet
from .config import Config, norm_url
from .wp import WordPress, auth_for

COPY = Path("data/seo/copy.csv")
BACKUPS = Path("backups")
TITLE_KEY, DESC_KEY = "_yoast_wpseo_title", "_yoast_wpseo_metadesc"
TITLE_LEN, DESC_LEN = (20, 70), (70, 170)
RESIDUE = re.compile(r"(?<![A-Za-z])u(?:20[0-2][0-9a-f]|00[a-f][0-9a-f])|\\u[0-9a-fA-F]{4}")  # "55u201360u00b0F"
HELD_KEEP_MODIFIED = "held_keep_modified_unavailable"

# YMYL and product pages, as the AEO engine decides them (douphealth/aeo-optimization aeo/modules/tier_a.py
# YMYL and PRODUCT_PAGE, 2026-12-08 review): no query-led title there. Kept in step by hand.
YMYL = re.compile(
    r"\b(?:health|healthy|medical|medicine|medications?|disease|illness|symptoms?|diagnos\w*|treatments?|cure|therapy|"
    r"doctors?|vets?|veterinar\w*|injur\w*|pain|pregnan\w*|diabet\w*|cancer|blood pressure|cholesterol|anxiety|"
    r"depression|mental health|allerg\w*|infections?|weight[- ]loss|lose weight|losing weight|fat[- ]loss|burn(?:ing)? fat|"
    r"diets?|dieting|keto|fasting|calories?|nutrition\w*|supplements?|vitamins?|creatine|collagen|probiotics?|"
    r"protein powders?|detox|pills?|drugs?|dosage|cbd|financ\w*|invest\w*|stocks?|crypto\w*|bitcoin|trading|"
    r"retirement|401k|ira|loans?|mortgages?|credit cards?|credit scores?|debt|tax|taxes|insurance|make money|"
    r"making money|earn money|earning money|earnings|income|passive income|side hustles?|salary|"
    r"toxic\w*|poison\w*|venom\w*|safe|safety|unsafe|hazard\w*|dangers?|dangerous|side[- ]effects?|remed(?:y|ies)|"
    r"hormon\w*|testosterone|estrogen|sleep\w*|insomnia|dos(?:e|es|ing)|disease\w*|viral|virus\w*|hantavirus|"
    r"bacteri\w*|salmonella|parasit\w*|ticks?|fleas?|rabies|lyme|pre[- ]?workout|steroids?|"
    r"supplement\w*|boosters?|fertility|menopause|pregnancy|infant|child safety|whelping|vaccin\w*|surger\w*|"
    r"spay\w*|neuter\w*|seizures?|emergenc\w*|breathing problems?|"
    r"pets? safety|money|wealth|earn\w*|profit\w*|revenue|commissions?|payouts?|wages?|"
    r"legal|lawyers?|lawsuits?)\b", re.I)
# ACE adds buyer's guides, pros and cons and spelled-out top lists (review of PR 62, 2026-12-17).
PRODUCT_PAGE = re.compile(r"\b(?:reviews?|reviewed|best|top \d+|vs\.?|versus|compar\w*|alternatives?|prices?|pricing|"
                          r"cheap\w*|deals?|coupons?|discounts?|buy|buying|specs?|specifications?|ratings?|"
                          r"buyers?['\u2019]?s? guides?|pros and cons|pros & cons|"
                          r"top (?:three|five|six|seven|eight|nine|ten|twelve|fifteen|twenty|fifty))\b", re.I)


def title_guard(url: str, *titles: str) -> str:
    """Why a query-led title must not go on this page ("" when it may): a YMYL topic (health, safety,
    weight loss, nutrition, money, legal ...) or a product page (review, best-of, comparison, price),
    named in its address or in any of the titles given (the current one and the proposed one)."""
    from urllib.parse import urlsplit
    path = urlsplit(url or "").path.replace("-", " ").replace("_", " ").replace("/", " ")
    hay = " | ".join([path, *[str(t or "") for t in titles]])
    m = YMYL.search(hay)
    if m:
        return f"a YMYL page ({m.group(0).lower()!r}): no query-led title"
    m = PRODUCT_PAGE.search(hay)
    if m:
        return f"a product page ({m.group(0).lower()!r}): no query-led title"
    return ""


@dataclass
class Result:
    url: str
    status: str          # dry_run, already, live, saved_live_pending, stored_differs, skipped, manual, overridden, error, rolled_back
    detail: str = ""
    post_id: int | None = None
    old: dict = field(default_factory=dict)
    new: dict = field(default_factory=dict)


def load(path: Path = COPY) -> list[dict]:
    """Reviewed rows only, one per URL (the last row for a URL wins)."""
    if not Path(path).exists():
        return []
    with Path(path).open(newline="", encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if (r.get("reviewed_by") or "").strip() and (r.get("url") or "").startswith("https://")]
    return list({norm_url(r["url"]): r for r in rows}.values())


def rolled_back(path: Path | None = None) -> dict[str, str]:
    """{normalised URL: date} for pages whose newest seo-copy ledger row is a rollback. The weekly run
    leaves them alone: a rolled-back title stays off until someone applies it again by naming the URL."""
    from . import ledger
    path = Path(path or ledger.EDITS)
    if not path.exists():
        return {}
    last: dict[str, tuple[str, str]] = {}
    with path.open(newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r.get("change") in ("seo_copy", "seo_copy_rolled_back"):
                last[norm_url(r.get("url", ""))] = (r["change"], r.get("date", ""))
    return {u: d for u, (c, d) in last.items() if c == "seo_copy_rolled_back"}


def problems(title: str, desc: str) -> list[str]:
    """Why this copy must not go live (empty = fine). Empty fields are not checked: they stay as they are."""
    out = []
    for name, text, (lo, hi) in (("title", title, TITLE_LEN), ("description", desc, DESC_LEN)):
        if not text:
            continue
        if not lo <= len(text) <= hi:
            out.append(f"{name} is {len(text)} characters (allowed {lo}-{hi})")
        if "%%" in text:
            out.append(f"{name} holds a Yoast variable (%%)")
        if RESIDUE.search(text):
            out.append(f"{name} holds escaped-unicode residue")
        if "\n" in text or "\r" in text:
            out.append(f"{name} has a line break")
    if not title and not desc:
        out.append("neither a title nor a description")
    return out


def _clean(text: str) -> str:
    return " ".join(htmllib.unescape(text or "").split())


def live_head(page_html: str) -> tuple[str, str]:
    """(<title>, meta description) of a page, unescaped, whitespace collapsed.
    Ignores <svg><title> icon labels and handles apostrophes/extra attributes in <meta>."""
    no_svg = re.sub(r"<svg\b[^>]*>.*?</svg>", " ", page_html, flags=re.S | re.I)
    title = re.search(r"<title[^>]*>(.*?)</title>", no_svg, re.S | re.I)
    desc_val = ""
    for tag in htmlscan.start_tags(page_html, "meta"):
        name = tag.attr("name")
        if name and (name.value or "").strip().lower() == "description":
            content = tag.attr("content")
            if content and content.value is not None:
                desc_val = content.value
                break
    return _clean(title.group(1) if title else ""), _clean(desc_val)


def uses_yoast(domain: str, user_agent: str, session=None) -> bool:
    try:
        index = (session or requests).get(f"https://{domain}/wp-json/", headers={"User-Agent": user_agent}, timeout=40).json()
    except (requests.RequestException, ValueError):
        return False
    return "yoast/v1" in (index.get("namespaces") or [])


def marker(title: str) -> str:
    """Purge-queue marker: the longest run of plain words in the title (escaping-proof), else ''."""
    runs = sorted(re.findall(r"[A-Za-z0-9][A-Za-z0-9 ]{10,}[A-Za-z0-9]", title), key=len, reverse=True)
    return runs[0] if runs else ""


def same_title(live: str, yoast: str) -> bool:
    """Whether the page shows Yoast's title, give or take a layer that adds the brand or trims it.
    A layer that replaces it (a snippet or Worker with its own title for the page) fails: sharing only
    the first words is not enough, because such titles are usually rewrites of the same topic."""
    live, yoast = live.strip().lower(), yoast.strip().lower()
    if not live or live.startswith(yoast):
        return True
    core = re.split(r"\s+[|\u2013\u2014-]\s+(?=[^|\u2013\u2014-]*$)", live)[0].rstrip(" .\u2026")
    return len(core) >= 20 and yoast.startswith(core)


def _meta(wp: WordPress, kind: str, post_id: int) -> tuple[dict, str | None]:
    """(post meta, the <title> Yoast renders for the post now, or None when the API does not say)."""
    resp = wp._check(wp.session.get(f"{wp.base}/{kind}/{post_id}", params={"context": "edit", "_fields": "id,meta,yoast_head_json"}, timeout=40))
    data = resp.json()
    return data.get("meta") or {}, (data.get("yoast_head_json") or {}).get("title")


def _save_meta_dated(wp: WordPress, kind: str, post_id: int, values: dict, keep: bool | None = None) -> tuple[dict, str | None]:
    """(the meta WordPress stored, the post's modified date after the save, None when the answer has none)."""
    body: dict = {"meta": values}
    if keep:
        body["aeo_keep_modified"] = True  # a title or description is not a content change
    resp = wp._check(wp.session.post(f"{wp.base}/{kind}/{post_id}", params={"context": "edit", "_fields": "id,meta,modified"},
                                     json=body, timeout=60))
    data = resp.json()
    return data.get("meta") or {}, data.get("modified")


def _save_meta(wp: WordPress, kind: str, post_id: int, values: dict, keep: bool | None = None) -> dict:
    return _save_meta_dated(wp, kind, post_id, values, keep)[0]


def _backup_path(domain: str, post_id: int, run: str, root: Path = BACKUPS) -> Path:
    return root / domain / f"{post_id}-seo-{run}.json"


def run(cfg: Config, rows: list[dict], run_id: str, apply: bool = False, user_agent: str = "", fetch=None,
        wp_factory=None, yoast=None, backups: Path = BACKUPS, ledger_path: Path | None = None,
        queue_path: Path | None = None, log=print, named: bool = False, leases: dict | None = None,
        coordination: dict[str, str] | None = None, locker=None, paused: dict[str, str] | None = None) -> list[Result]:
    """Apply (or dry-run) each reviewed row; see the module docstring. `fetch(url) -> html`,
    `wp_factory(domain) -> WordPress` and `yoast(domain) -> bool` are injectable for tests.
    `leases`: the other engines' leases (the CLI adds the AEO engine's, ace/coord.py); a "meta" lease
    holds the row. `coordination` ({domain: why}): sites whose AEO state is unknown, where nothing is
    saved (fail closed). `paused` ({domain: why}, config.paused): sites where the owner paused this
    engine's optional edits, where nothing is saved either. A URL named on the command line is the
    owner's call: none of these applies."""
    from . import ledger, purgequeue
    ua = user_agent or (cfg.sites[0].user_agent if cfg.sites else "Mozilla/5.0")
    http_session = requests.Session()
    http_session.headers.update({"User-Agent": ua})

    def _default_fetch(u: str) -> str:
        import time
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                r = http_session.get(u, timeout=60)
                if r.status_code not in (429, 500, 502, 503, 504):
                    r.raise_for_status()
                    return r.text
                last_exc = requests.HTTPError(f"HTTP {r.status_code} for {u}")
            except requests.RequestException as exc:
                last_exc = exc
            if attempt < 2:
                time.sleep(2 ** attempt)
        raise last_exc or RuntimeError(f"could not fetch {u}")

    fetch = fetch or _default_fetch
    injected = wp_factory is not None   # tests bring their own WordPress; a real run needs the login
    clients: dict[str, WordPress] = {}   # one session (and connection pool) per site, not per row
    make = wp_factory or (lambda d: WordPress(d, ua))
    wp_factory = lambda d: clients[d] if d in clients else clients.setdefault(d, make(d))
    held = {} if named else rolled_back(ledger_path)
    from . import evidence
    leases = {} if named else (evidence.load_leases() if leases is None else leases)
    cache: dict[str, bool] = {}
    date_moved: dict[str, str] = {}   # sites where a save moved the modified date despite keep_modified
    yoast = yoast or (lambda d: cache.setdefault(d, uses_yoast(d, ua)))
    domains = {s.domain: s for s in cfg.sites}
    results, ledger_rows, queue = [], [], []
    for row in rows:
        url = row["url"].strip()
        new = {TITLE_KEY: (row.get("new_title") or "").strip(), DESC_KEY: (row.get("new_meta_description") or "").strip()}
        new = {k: v for k, v in new.items() if v}
        domain = re.sub(r"^www\.", "", url.split("/")[2])
        site = domains.get(domain)
        if site is None or not site.wordpress:
            results.append(Result(url, "skipped", "not a WordPress site in sites.yaml"))
            continue
        bad = problems(new.get(TITLE_KEY, ""), new.get(DESC_KEY, ""))
        if bad:
            results.append(Result(url, "skipped", "; ".join(bad)))
            continue
        note = ""
        guard = title_guard(url, new.get(TITLE_KEY, "")) if TITLE_KEY in new else ""
        if guard:  # the description may still go; the title stays as it is
            del new[TITLE_KEY]
            note = f"title left as it is: {guard}"
            if not new:
                results.append(Result(url, "skipped", note))
                continue
        if norm_url(url) in held:
            results.append(Result(url, "skipped", f"rolled back on {held[norm_url(url)]}; apply it again with --apply --url"))
            continue
        if not named and paused and domain in paused:
            results.append(Result(url, "skipped", f"{paused[domain]}; apply it with --apply --url"))
            continue
        if not named and coordination and domain in coordination:
            results.append(Result(url, "skipped", f"coordination unknown ({coordination[domain]}); apply it with --apply --url"))
            continue
        lease = leases.get(norm_url(url))
        if evidence.blocks(lease, "meta"):
            results.append(Result(url, "skipped", f"leased by {lease['engine']} until {lease['until']}; apply it with --apply --url"))
            continue
        if auth_for(domain) is None and not injected:
            results.append(Result(url, "skipped", f"no WP_AUTH for {domain}"))
            continue
        if not yoast(domain):
            results.append(Result(url, "manual", "site does not run Yoast SEO: paste from the action pack"))
            continue
        try:
            wp = wp_factory(domain)
            post = wp.find(url)
            if not post:  # a custom permalink: the slug differs from the URL; the page names its own ID
                ids = re.findall(r"\bpostid-(\d+)\b|\bpage-id-(\d+)\b|[?&]p=(\d+)", fetch(url))
                found = next((int(n) for t in ids for n in t if n), None)
                post = wp.find_by_id(found, url) if found else None
            if not post:
                results.append(Result(url, "error", "post not found by URL"))
                continue
            current, yoast_title = _meta(wp, post["kind"], post["id"])
            if yoast_title is not None:
                live_title, _ = live_head(fetch(url))
                if live_title and not same_title(live_title, _clean(yoast_title)):
                    results.append(Result(url, "overridden", f"live title {live_title[:70]!r} is not Yoast's "
                                          f"{_clean(yoast_title)[:70]!r}: another layer sets it", post["id"]))
                    continue
            if TITLE_KEY not in current and DESC_KEY not in current:
                results.append(Result(url, "manual", "Yoast fields are not exposed in the REST API", post["id"]))
                continue
            guard = title_guard(url, current.get(TITLE_KEY, "") or "", yoast_title or "") if TITLE_KEY in new else ""
            if guard:  # the page's current title names the topic the address does not
                del new[TITLE_KEY]
                note = f"title left as it is: {guard}"
                if not new:
                    results.append(Result(url, "skipped", note, post["id"]))
                    continue
            old = {k: current.get(k, "") or "" for k in new}
            if all(old[k] == v for k, v in new.items()):
                results.append(Result(url, "already", note, post["id"], old, new))
                continue
            if not apply:
                results.append(Result(url, "dry_run", note, post["id"], old, new))
                continue
            keep = quiet.keeps_date(wp)
            if domain in date_moved:  # the helper said it keeps the date and a save here moved it anyway
                results.append(Result(url, HELD_KEEP_MODIFIED, date_moved[domain], post["id"], old, new))
                continue
            if keep is False:  # never a moving modified date for a title or a description
                results.append(Result(url, HELD_KEEP_MODIFIED, "the AEO helper's keep_modified is not available on "
                                      f"{domain}: nothing saved, so the modified date does not move", post["id"], old, new))
                continue
            path = _backup_path(domain, post["id"], run_id, backups)
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():  # a re-run on the same day keeps the first (original) values
                path.write_text(json.dumps({"url": url, "kind": post["kind"], "post_id": post["id"], "meta": old,
                                            "saved": datetime.now(timezone.utc).isoformat(timespec="seconds")},
                                           ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
            if locks.write_blocked(apply, locker):  # fail closed: no live write without the shared lock store
                results.append(Result(url, locks.HELD_NO_STORE, locks.NO_STORE_DETAIL, post["id"], old, new))
                continue
            lock = locker.acquire(url, ["meta"], key=f"seo-{run_id}:{post['id']}") if locker is not None else None
            if lock is not None and not lock.ok:
                results.append(Result(url, "held_locked", lock.detail, post["id"], old, new))
                continue
            try:
                if lock is not None and not locker.check(lock):
                    results.append(Result(url, "held_locked", "lost the lock before saving", post["id"], old, new))
                    continue
                stored, after = _save_meta_dated(wp, post["kind"], post["id"], new, keep)
            finally:
                if lock is not None:
                    locker.release(lock)
            before = post.get("modified")
            if keep and before and after and after != before:  # saved, but not as promised: no more saves here
                date_moved[domain] = (f"the helper was asked to keep the modified date of {url}, and WordPress moved it "
                                      f"from {before} to {after}: no more seo-copy saves on {domain} this run")
                note = "; ".join(x for x in (note, date_moved[domain]) if x)
                log(f"::warning::[{domain}] {date_moved[domain]}")
            if any(stored.get(k) != v for k, v in new.items()):
                results.append(Result(url, "stored_differs", "WordPress stored other values than were sent", post["id"], old, new))
                continue
            title, desc = live_head(fetch(url))
            shows = ((TITLE_KEY not in new or same_title(title, _clean(new[TITLE_KEY])))
                     and (DESC_KEY not in new or desc == _clean(new[DESC_KEY])))
            status = "live" if shows else "saved_live_pending"
            results.append(Result(url, status, "; ".join(x for x in (note, "" if shows else f"live title still {title[:70]!r}") if x),
                                  post["id"], old, new))
            detail = "; ".join(f"{'title' if k == TITLE_KEY else 'description'}: {old[k][:90]!r} -> {v[:90]!r}" for k, v in new.items())
            row_entry = {"date": run_id[:10], "site": domain, "url": post["link"], "post_id": post["id"], "change": "seo_copy",
                         "asins": "", "run": run_id, "detail": f"{status}; {detail}; reviewed by {row['reviewed_by'].strip()}"[:600]}
            q_entry = purgequeue.entry(cfg, post["link"], marker(new.get(TITLE_KEY, "")), f"seo-{run_id}")
            # Flush per save so a mid-run kill never drops already-saved edits from the ledger or purge queue.
            ledger.record(ledger_path or ledger.EDITS, [row_entry])
            purgequeue.add([q_entry], queue_path or purgequeue.QUEUE)
        except Exception as exc:  # one page's failure never stops the others
            results.append(Result(url, "error", f"{type(exc).__name__}: {exc}"[:200]))
    for r in results:
        log(f"{r.status:18} {r.url}" + (f"  ({r.detail})" if r.detail else ""))
    return results


def rollback(cfg: Config, url: str, apply: bool = False, user_agent: str = "", wp_factory=None, backups: Path = BACKUPS,
             ledger_path: Path | None = None, today: str | None = None, queue_path: Path | None = None,
             locker=None) -> Result:
    """Write the newest seo backup's values for `url` back to the post."""
    from . import ledger, purgequeue
    domain = re.sub(r"^www\.", "", url.split("/")[2])
    found = []
    from . import vault
    try:  # seo backups moved to the access-controlled store come back first (hash-checked)
        vault.ensure_glob(f"{backups.name}/{domain}/*-seo-*.json", backups.parent, backups.parent / vault.MANIFEST)
    except vault.VaultError as e:
        return Result(url, "error", f"seo backups could not be restored from the vault: {e}")
    for p in (backups / domain).glob("*-seo-*.json"):
        b = json.loads(p.read_text(encoding="utf-8"))
        if norm_url(b.get("url", "")) == norm_url(url):
            found.append((p.name.split("-seo-", 1)[1].removesuffix(".json"), b))
    if not found:
        return Result(url, "error", "no seo backup for this URL")
    run_id, backup = max(found, key=lambda x: x[0])
    if not apply:
        return Result(url, "dry_run", f"would restore {backup['meta']} from run {run_id}", backup["post_id"], new=backup["meta"])
    ua = user_agent or (cfg.sites[0].user_agent if cfg.sites else "Mozilla/5.0")
    if locks.write_blocked(apply, locker):  # fail closed, as for every live write
        return Result(url, locks.HELD_NO_STORE, locks.NO_STORE_DETAIL, backup["post_id"])
    wp = (wp_factory or (lambda d: WordPress(d, ua)))(domain)
    lock = locker.acquire(url, ["meta"], key=f"seo-rollback:{backup['post_id']}") if locker is not None else None
    if lock is not None and not lock.ok:
        return Result(url, "held_locked", lock.detail, backup["post_id"])
    try:  # an undo keeps the modified date where the helper can, and is never held for it
        stored = _save_meta(wp, backup["kind"], backup["post_id"], backup["meta"], quiet.keeps_date(wp))
    finally:
        if lock is not None:
            locker.release(lock)
    if any(stored.get(k) != v for k, v in backup["meta"].items()):
        return Result(url, "stored_differs", "WordPress stored other values than were sent", backup["post_id"])
    day = today or date.today().isoformat()
    ledger.record(ledger_path or ledger.EDITS, [{"date": day, "site": domain, "url": url, "post_id": backup["post_id"],
                                                 "change": "seo_copy_rolled_back", "asins": "", "run": f"seo-rollback-{day}",
                                                 "detail": f"restored values from run {run_id}"}])
    # The page cache still serves the rolled-back title: queue the page for the same purge as a save.
    purgequeue.add([purgequeue.entry(cfg, url, marker(backup["meta"].get(TITLE_KEY, "")), f"seo-rollback-{day}")],
                   queue_path or purgequeue.QUEUE)
    return Result(url, "rolled_back", f"restored run {run_id}", backup["post_id"], new=backup["meta"])


TITLE_CHANGE = re.compile(r"title: (?P<old>'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\") -> (?P<new>'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")")
AUDIT_FIELDS = ["date", "site", "url", "post_id", "run", "old_title", "new_title", "guard", "now"]


def title_audit(ledger_path: Path | None = None) -> list[dict]:
    """The engine's title rewrites (ledger rows `seo_copy` that changed the title), oldest first, each with
    what `title_guard` says about it now and where it stands: rolled back, replaced by a later engine title,
    or the newest engine title (still live unless someone changed it by hand). Read-only: it reverts nothing."""
    import ast
    from . import ledger
    path = Path(ledger_path or ledger.EDITS)
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if r.get("change") in ("seo_copy", "seo_copy_rolled_back")]
    out = []
    for i, r in enumerate(rows):
        m = TITLE_CHANGE.search(r.get("detail") or "") if r["change"] == "seo_copy" else None
        if not m:
            continue
        old, new = (ast.literal_eval(m.group(k)) for k in ("old", "new"))
        later = [x for x in rows[i + 1:] if norm_url(x.get("url", "")) == norm_url(r["url"])]
        if any(x["change"] == "seo_copy_rolled_back" for x in later[:1]):
            now = f"rolled back on {later[0]['date']}"
        elif later:
            now = f"replaced by a later engine title on {later[0]['date']}"
        else:
            now = "newest engine title (live unless changed by hand)"
        out.append({"date": r["date"], "site": r["site"], "url": r["url"], "post_id": r.get("post_id", ""), "run": r.get("run", ""),
                    "old_title": old, "new_title": new, "guard": title_guard(r["url"], old, new) or "not YMYL or product by the rule",
                    "now": now})
    return out


def write_title_audit(rows: list[dict], path: Path) -> Path:
    from . import safeio
    safeio.write_csv(path, AUDIT_FIELDS, rows)
    return path
