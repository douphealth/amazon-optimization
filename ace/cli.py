"""Command line entry point: python -m ace <command>."""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

from . import amazon, bing, changes, config, crawl, data, fixer, fixes, ga4, gcp, gsc, indexnow, products, report, score, site
from . import coord, guard, ledger, safeio, shortlinks
from .page import Page
from .config import norm_url


def _sites(cfg, only):
    return [s for s in cfg.sites if not only or s.domain in only]


def cmd_audit(cfg, args) -> None:
    """Crawl every site. Incremental by default (ace/crawlcache.py, data/crawl/): only pages whose
    sitemap lastmod moved, new pages, a rotating quarter and, after a template change, everything;
    --full-crawl fetches every page."""
    from . import crawlcache
    sites = _sites(cfg, args.site)
    caches = {s.domain: crawlcache.load(s.domain) for s in sites}

    def one(site):  # also crawl pages analytics shows visitors on, even if no sitemap lists them
        ga = data.load_ga4(site.domain)
        search, _ = data.load_gsc(site.domain)
        priority = {key: (ga.get(key, {}).get("amazon_clicks", 0), ga.get(key, {}).get("sessions", 0),
                          getattr(search.get(key), "clicks", 0), getattr(search.get(key), "impressions", 0))
                    for key in ga.keys() | search.keys()}
        return crawl.crawl(site, extra_urls=[v["url"] for v in ga.values()],
                           cache=caches[site.domain], full=getattr(args, "full_crawl", False), priority=priority)

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(one, sites))
    pages_by_site = {s.domain: pages for s, (pages, _) in zip(sites, results)}
    sitemaps = {s.domain: sm for s, (_, sm) in zip(sites, results)}
    # judged on the pages fetched this run: reused copies say nothing about whether the sites answer now
    share = crawl.loaded_share({d: crawl.FETCHED.get(d, []) for d in pages_by_site})
    if share < 0.5:  # blocked crawl (e.g. a firewall challenge): never overwrite a good report with it
        raise SystemExit(f"Only {share:.0%} of pages loaded. The crawl looks blocked; nothing was saved.")
    report.save_audit(args.out, pages_by_site, sitemaps)
    report.save_coverage(args.out, {d: crawl.COVERAGE[d] for d in pages_by_site if d in crawl.COVERAGE})
    for domain, cache in caches.items():
        crawlcache.save(domain, cache)
    print(f"audit saved to {args.out}/audit.json")


def _load_inputs(cfg):
    """Everything scoring reads besides the crawl: Search Console, Bing, Analytics, Google's index
    verdicts, Bing crawl errors and Associates reports."""
    gsc_by_site, gsc_meta = {}, {}
    for s in cfg.sites:
        rows, meta = data.load_gsc(s.domain)
        if rows or meta:  # an empty export still means "Google showed nothing"
            gsc_by_site[s.domain], gsc_meta[s.domain] = rows, meta
    return {
        "gsc_by_site": gsc_by_site, "gsc_meta": gsc_meta, "tag_stats": data.load_associates(write=False),
        "ga": {s.domain: data.load_ga4(s.domain) for s in cfg.sites},
        "bing": {s.domain: data.load_bing(s.domain)[0] for s in cfg.sites},
        "index": {s.domain: gsc.load_index(s.domain) for s in cfg.sites},
        "bing_errors": {s.domain: bing.load_crawl_errors(s.domain) for s in cfg.sites},
    }


def _score(cfg, pages_by_site, inputs):
    return score.build_rows(cfg, pages_by_site, inputs["gsc_by_site"], inputs["tag_stats"], inputs["ga"],
                            bing_by_site=inputs["bing"], index_by_site=inputs["index"], bing_errors_by_site=inputs["bing_errors"])


def _scored(cfg, args):
    pages_by_site, _ = report.load_audit(args.out)
    return _score(cfg, pages_by_site, _load_inputs(cfg))


def _picker(cfg, need_client: bool = True, no_client: bool = False, restore: tuple[str, ...] | set[str] = ()):
    """Real-product boxes need Creators API credentials; without them boxes reuse page links only.
    With need_client=False (taking a box down needs no Amazon call) a picker without a client is
    returned instead of None."""
    client = None if no_client else amazon.Creators.from_env(marketplace=cfg.marketplace)
    if client is None and need_client:
        print("Creators API credentials not set (AMAZON_CREATORS_CREDENTIAL_ID/SECRET): product boxes reuse the page's own links only")
        return None
    picker = products.Picker(client, products.load_plan(), blocked=set(cfg.blocked_asins),
                             auto_plan=products.load_auto_plan(), auto_rejected=products.load_auto_rejected())
    registry = products.load_registry()
    picker.known = set(registry)
    picker.left_out = {u for u, r in registry.items() if r.get("removed_by_editor") or r.get("withdrawn_by_plan")
                       # a box lost in another writer's rewrite goes back only through `ace integrity --restore`
                       # (after the post has been quiet), never as a side effect of another run
                       or (r.get("lost_in_rewrite") and u not in restore)}
    picker.registered = picker.known - picker.left_out - set(restore)
    picker.known -= set(restore)
    picker.excluded = {u: set(r["excluded_asins"]) for u, r in registry.items() if r.get("excluded_asins")}
    return picker


def _fail_if_mostly_errors(actions, what: str) -> None:
    """An unattended run that failed on most pages must show as failed, not as a quiet success."""
    tried = [a for a in actions if a.status not in ("left_for_next_run_time_budget",)]
    errors = [a for a in tried if a.status == "error" or "amazon_unavailable" in a.detail]
    if tried and len(errors) > len(tried) / 2:
        raise SystemExit(f"{what}: {len(errors)} of {len(tried)} pages failed (first: {errors[0].detail[:200]})")


# ---------- single pages (the dashboard's buttons, through .github/workflows/control.yml) ----------

def check_url(cfg, url: str) -> str:
    """The reason `url` may not be acted on, or "" when it is an https page of a site in sites.yaml."""
    from urllib.parse import urlsplit
    if not isinstance(url, str) or not url.startswith("https://") or len(url) > 2000:
        return "the address must start with https://"
    if any(c.isspace() or ord(c) < 32 or c in "\\\"'<>`" for c in url):
        return "the address contains characters a page address cannot have"
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return "the address is not a valid web address"
    host = (parts.hostname or "").lower()
    if parts.username or parts.password or port is not None or parts.netloc.lower() != host:
        return "the address must be a plain https://<site>/... page address"
    if not any(host in (s.domain, "www." + s.domain) for s in cfg.sites):
        return f"{host or 'that host'} is not one of the sites in sites.yaml"
    return ""


def _latest_audit_pages() -> list:
    audits = sorted(Path("reports").glob("*/audit.json"))
    return [p for pages in report.load_audit(audits[-1].parent)[0].values() for p in pages] if audits else []


def _single_urls(cfg, urls) -> list[str]:
    """Validated page addresses, each spelled as the engine already knows it (the box registry's or
    the latest audit's spelling of the same page), so registry lookups match."""
    if not urls:
        return []
    by_key: dict[str, str] = {}
    for u in list(products.load_registry()) + [p.url for p in _latest_audit_pages()]:
        by_key.setdefault(norm_url(u), u)
    out = []
    for url in urls:
        problem = check_url(cfg, url)
        if problem:
            raise SystemExit(f"{url}: {problem}")
        out.append(by_key.get(norm_url(url), url))
    return list(dict.fromkeys(out))


def _rows_for_urls(cfg, urls: list[str], fetch=None) -> list:
    """Scored rows for just these pages, from the live page (the audit can be a week old). A page
    that does not load now (e.g. a firewall challenge) falls back to its copy in the latest local
    audit when there is one; a CI checkout has none (reports/*/audit.json is not committed), so
    there the row keeps the failed status and _fail_single reports it."""
    fetch = fetch or crawl.audit_url
    audited = {norm_url(p.url): p for p in _latest_audit_pages()}
    pages_by_site: dict = {}
    for url in urls:
        site_cfg = next(s for s in cfg.sites if norm_url(url).split("/", 1)[0] == s.domain)
        page = fetch(url, site_cfg)
        if page.status != 200 and norm_url(url) in audited:
            print(f"{url}: the live page did not load (HTTP {page.status or '-'} {page.error}): using the latest audit's copy")
            page = audited[norm_url(url)]
            page.url = url
        pages_by_site.setdefault(site_cfg.domain, []).append(page)
    return _score(cfg, pages_by_site, _load_inputs(cfg))


BLOCKING = ("error", "no_access", "site_unavailable", "not_in_wordpress", "aborted_would_shrink_post", "save_had_no_effect",
            "aborted_would_lose_affiliate_links")


def _fail_single(actions, urls, what: str, rows=()) -> None:
    """A page the owner asked for by name ends in a clear yes or no, never a quiet nothing. A page
    that did not load is a no: the fixer skips it, so "nothing to do" would be a quiet nothing."""
    done = {a.row.page.url for a in actions}
    unloaded = {r.page.url: r.page for r in rows if r.page.status != 200}
    problems = []
    for url in urls:
        page = unloaded.get(url)
        if page is not None and url not in done:
            problems.append(f"{url}: the live page did not load (HTTP {page.status or '-'} {page.error}".rstrip()
                            + "): try again later")
        elif url not in done:
            print(f"{url}: nothing to do (no fix applies to this page)")
    problems += [f"{a.row.page.url}: {a.status} {a.detail}".strip() for a in actions if a.status in BLOCKING]
    if problems:
        raise SystemExit(f"{what}: " + "; ".join(problems)[:600])


def cmd_check_url(cfg, args) -> None:
    """Exit non-zero unless the address is an https page on a site in sites.yaml."""
    problem = check_url(cfg, args.target)
    if problem:
        raise SystemExit(f"refused: {problem}")
    print(f"ok: {args.target}")


def _coordination(cfg, only_sites=None) -> tuple[dict[str, dict], dict[str, str]]:
    """The leases every write must respect, and the sites whose coordination state is unknown
    (ace/coord.py): the other engines' published leases (data/evidence/leases), plus what the AEO
    engine claims for each site. A site whose AEO file is missing, invalid or stale is held, not
    read as "no claims"."""
    from . import evidence
    leases = evidence.load_leases()
    states = {}
    for s in _sites(cfg, only_sites):
        if not s.wordpress:
            continue  # non-WordPress sites are never edited by ACE or AEO
        c = states[s.domain] = coord.state(s.domain)
        if c.ok:
            for key, lease in coord.sibling_leases(s.domain, doc=c.doc).items():
                existing = leases.get(key)
                if existing is None:
                    leases[key] = lease
                else:
                    merged_scope = sorted(set(existing.get("scope", [])) | set(lease.get("scope", [])))
                    if lease["until"] > existing["until"]:
                        leases[key] = {**lease, "scope": merged_scope}
                    else:
                        existing["scope"] = merged_scope
        else:
            print(f"coordination {s.domain}: {c.status} ({c.reason}): only deadline work there this run (compliance "
                  "fixes, boxes Amazon's 24-hour limit forces, withdrawn boxes)")
    return leases, coord.unknown_sites(states)


def cmd_fix(cfg, args) -> None:
    urls = _single_urls(cfg, args.url)
    picker = _picker(cfg)
    if picker and args.rebuild_boxes:
        picker.known = set()  # re-render registered boxes too (e.g. after a design change)
    if picker and urls:
        picker.known -= set(urls)  # a registered box on these pages is rebuilt now, not left to the daily refresh
    rows = _rows_for_urls(cfg, urls) if urls else _scored(cfg, args)
    leases, unknown = None, None
    if not urls:  # other engines' leases, plus posts the AEO engine saved in the last 3 days (ace/coord.py)
        leases, unknown = _coordination(cfg, args.site)
    from . import locks, quiet
    actions = fixer.run(cfg, rows, args.out, apply=args.apply, sites=args.site, limit=args.limit, leases=leases,
                        locker=locks.locker_from(),
                        refresh=None if urls else quiet.refresh_policy(),  # a page asked for by name is the owner's call
                        require_login=args.only_with_login, picker=picker,
                        registry=products.REGISTRY if picker else None, max_minutes=args.max_minutes, pause=args.pause,
                        edits=ledger.EDITS, only=fixer.BOX_FIXES if urls else None,  # one page (rebuild-box): its box only
                        guard=None if urls else guard.load(guard.GUARD),  # a page asked for by name is the owner's call
                        coordination=unknown, paused=None if urls else config.paused(cfg, args.site))
    _record_creators(picker.client if picker else None, "fix", args.out)  # for data/health.json
    if picker:
        print(f"Creators API calls: {picker.client.calls}")
    print(fixer.summarize(actions))
    if urls:
        _fail_single(actions, urls, "fix", rows)
    _fail_if_mostly_errors(actions, "fix")
    print(f"log: {args.out}/fix-log.csv" + ("" if args.apply else "  (dry run: nothing was changed; add --apply)"))


def _check_box(picker, rec: dict, tag: str) -> tuple[str, list[str], float]:
    """One registered box against Amazon now: (state, reasons to rebuild, when its content was fetched).
    state: "current", "stale" (rebuild it), "image_unknown" (the product data answered, the image server
    did not) or "unconfirmed" (Amazon could not be asked: no credentials, an outage, the breaker open)."""
    if picker.client is None:
        return "unconfirmed", ["no Creators API credentials"], 0.0
    try:
        live = picker.client.get_items(rec["asins"], tag, max_age=amazon.OFFERS_TTL)
    except amazon.AmazonError as exc:  # unknown is not gone: never rebuild on it
        return "unconfirmed", [str(exc)], 0.0
    reasons, unchecked = [], False
    for i, asin in enumerate(rec["asins"]):
        it = live.get(asin)
        if asin in picker.blocked:
            reasons.append(f"{asin} blocked")
        elif it and it.image and getattr(it, "availability", "") == "unknown":
            unchecked = True  # Amazon could not say if it is buyable: unknown is not gone, ask again next run
        elif not it or not it.available or not it.image:
            reasons.append(f"{asin} gone")
        elif (state := picker.image_state(it.image)) is None:  # image server down: not a reason to rebuild
            unchecked = True
        elif not state:
            reasons.append(f"{asin} image broken")
        elif (rec.get("image_fp") or [""] * 9)[i] not in ("", products.fingerprint(it.image)) or \
                (rec.get("name_fp") or [""] * 9)[i] not in ("", products.fingerprint(products.display_name(it))):
            reasons.append(f"{asin} changed")
    import time
    fetched = min((getattr(it, "fetched_at", 0.0) or time.time() for it in live.values()), default=time.time())
    if reasons:
        return "stale", reasons, fetched
    if rec.get("fallback"):  # Amazon answers again: the full box comes back
        return "stale", ["restoring the full box after the fallback"], fetched
    return ("image_unknown" if unchecked else "current"), [], fetched


def cmd_refresh_boxes(cfg, args) -> None:
    """Keep live product boxes current: a box whose product went out of stock, lost its image or
    changed its name or image is rebuilt (same rules as when it was placed). Others are left alone.

    Amazon allows the product content a box shows (names, image links) on a page for 24 hours after it
    was fetched (amazon.PRODUCT_CONTENT_MAX_AGE). A box this run cannot confirm (no credentials, an
    outage, the circuit breaker open) is asked about once more after products.FALLBACK_RETRY_WAIT; if it
    still cannot be confirmed and its content would pass the limit before the next daily check, it is
    swapped for the fallback box (no name or image: the disclosure and tagged links to the same ASINs),
    and the next successful check rebuilds the full box. Dry run unless --apply, like every edit."""
    import time
    from . import quiet
    picker = _picker(cfg) or _picker(cfg, need_client=False)
    client = picker.client
    if client is None:
        print("No Creators API credentials: no box can be confirmed, so boxes past Amazon's 24-hour limit get the fallback box")
    registry = products.load_registry()
    live_boxes = {u: r for u, r in registry.items() if not r.get("removed_by_editor") and not r.get("withdrawn_by_plan")
                  and not r.get("lost_in_rewrite")}  # no box left to keep current (ace/integrity.py)
    tag_of = lambda rec: (cfg.site(rec["site"]).tags or [cfg.default_tag])[0]
    if client is not None:
        by_tag: dict[str, set[str]] = {}
        for url, rec in live_boxes.items():  # ten ASINs per call across all pages, then per page from the cache
            if args.site and rec["site"] not in args.site:
                continue
            by_tag.setdefault(tag_of(rec), set()).update(rec["asins"])
        img_urls: set[str] = set()
        for tag, asins in by_tag.items():
            try:
                live = client.get_items(sorted(asins), tag, max_age=amazon.OFFERS_TTL)
            except amazon.AmazonError as exc:
                print(f"getItems for {tag}: {exc}")
                continue
            for it in (live or {}).values():
                if it and it.available and it.image:
                    img_urls.add(it.image)
        # Pre-check unique product image URLs in parallel instead of 700+ sequential HEADs.
        if img_urls:
            with ThreadPoolExecutor(max_workers=8) as img_pool:
                list(img_pool.map(picker.image_state, sorted(img_urls)))
    stale, current, unconfirmed, image_unknown = [], [], {}, []
    forced: set[str] = set()  # stale boxes Amazon's 24-hour rule makes due now (ace/quiet.py: never capped)
    undo: set[str] = set()    # the full box back after the engine's own recent fallback (quiet.undoes_recent_fallback)
    confirmed: dict[str, str] = {}  # URL -> when the content it shows was fetched (this run)

    def check(url: str, rec: dict) -> None:
        state, reasons, fetched = _check_box(picker, rec, tag_of(rec))
        if state == "unconfirmed":
            unconfirmed[url] = reasons[0] if reasons else ""
            return
        confirmed[url] = ledger.stamp(fetched)
        if state == "stale":
            print(f"{url}: {', '.join(reasons)}")
            stale.append(url)
            if quiet.needs_refresh_now(reasons):
                forced.add(url)
            elif quiet.undoes_recent_fallback(rec, reasons):
                undo.add(url)
        elif state == "image_unknown":  # unknown is not broken: leave the box, check again tomorrow
            image_unknown.append(url)
            print(f"{url}: could not check (product image did not answer)")
        else:
            current.append(url)

    for url, rec in live_boxes.items():
        if args.site and rec["site"] not in args.site:
            continue
        check(url, rec)
    if getattr(args, "confirm_only", False):
        # Between daily refreshes (expiry-guard.yml, before its sweep): Amazon's answer for unchanged boxes
        # renews their `confirmed_at`, so the sweep never takes down content Amazon still confirms. Nothing is
        # saved here; a changed, unconfirmed or held box keeps its old stamp and the sweep decides as before.
        fresh = {u: t for u, t in confirmed.items() if u in set(current)}
        print(f"confirm-only: {len(fresh)} of {len(live_boxes)} boxes confirmed unchanged, {len(stale)} changed, "
              f"{len(unconfirmed) + len(image_unknown)} not confirmed; {client.calls if client else 0} Creators API calls; nothing saved")
        _record_creators(client, "refresh-boxes", args.out)
        if args.apply and fresh:
            ledger.mark_checked(products.REGISTRY, list(fresh), confirmed=fresh)
        return
    due = [u for u in unconfirmed if products.fallback_due(live_boxes[u], time.time())]
    if due and client is not None:  # the grace period: one more batched try before any product content comes down
        print(f"{len(due)} boxes could not be confirmed with Amazon: asking again in {products.FALLBACK_RETRY_WAIT} s")
        time.sleep(products.FALLBACK_RETRY_WAIT)
        client.broken, client.failures = False, 0  # a fresh start for this one retry
        retry_by_tag: dict[str, set[str]] = {}
        for url in due:
            rec = live_boxes[url]
            retry_by_tag.setdefault(tag_of(rec), set()).update(rec["asins"])
        for tag, asins in retry_by_tag.items():
            try:
                client.get_items(sorted(asins), tag, max_age=amazon.OFFERS_TTL)
            except amazon.AmazonError as exc:
                print(f"retry getItems for {tag}: {exc}")
        for url in due:
            unconfirmed.pop(url, None)
            check(url, live_boxes[url])
        due = [u for u in unconfirmed if products.fallback_due(live_boxes[u], time.time())]
    # Amazon's 24-hour limit is a deadline, not a budget: every box whose content would outlive it goes to
    # the fallback box, the soonest deadline first (and ahead of ordinary rebuilds), however many there are.
    # Many at once means an outage or lost credentials: the run says so loudly (alerts.fallback_alerts) and
    # the boxes come back by themselves once Amazon confirms their products again.
    due.sort(key=lambda u: products.confirmed_at(live_boxes[u]))
    if len(due) > products.FALLBACK_MAX_PER_RUN:
        print(f"::error::FALLBACK BULK: {len(due)} boxes could not be confirmed with Amazon (more than "
              f"{products.FALLBACK_MAX_PER_RUN}): an outage or missing credentials, not dead products. Their product "
              "content comes down now to stay within Amazon's 24-hour limit; restore the Creators API and the next "
              "refresh rebuilds them.")
    for url, why in unconfirmed.items():
        rec = live_boxes[url]
        if url in due:
            print(f"{url}: could not confirm ({why}); its content is past Amazon's 24-hour limit by the next check: fallback box")
        elif rec.get("fallback"):
            print(f"{url}: could not confirm ({why}); already showing the fallback box")
        else:
            print(f"{url}: could not check ({why})")
    fallback = {}
    for url in due:
        rec = live_boxes[url]
        tag = tag_of(rec)
        if not tag:  # never an untagged link: leave it, the run reports it below
            print(f"{url}: no tracking ID for {rec['site']}: the fallback box cannot be built")
            continue
        fallback[url] = products.render_fallback(rec["asins"], tag, cfg.site(rec["site"]).name, cfg.marketplace,
                                                 rec.get("roles") or (), from_page=all(s == "page" for s in rec.get("sources") or ["search"]))
    unknown = len(unconfirmed) + len(image_unknown)
    print(f"{len(live_boxes)} boxes checked, {len(stale)} to rebuild, {len(fallback)} to the fallback box, "
          f"{unknown} could not be checked, {client.calls if client else 0} Creators API calls")
    _record_creators(client, "refresh-boxes", args.out)
    if args.apply:  # the registry's `checked`: the last day each box was confirmed current
        # A stale box still shows the content it showed before: Amazon did not confirm that, so its
        # `confirmed_at` stays until a rebuild saves new content (fixer.record_box). A rebuild held today
        # (cap, lease, no helper) must still look due to the expiry sweep (expire-boxes).
        ledger.mark_checked(products.REGISTRY, current,
                            confirmed={u: t for u, t in confirmed.items() if u not in set(stale)})
    rows = [score.Row(site=cfg.site(live_boxes[u]["site"]),
                      page=Page(url=u, status=200, has_box=True, h1=live_boxes[u].get("title", "")), gsc=None)
            for u in list(fallback) + stale]  # deadline work first: a time budget never leaves expired content up
    if rows:
        from . import locks
        picker.fallback = fallback
        picker.deadline = forced
        picker.undo = undo
        picker.known -= {r.page.url for r in rows}  # these are exactly the boxes to rebuild or degrade
        # The shared lease: the other engines' leases and the AEO engine's saves of the last 3 days hold an optional
        # rebuild (2026-12-17: all 16 pages both engines saved within 3 days were daily refreshes); one Amazon's
        # 24-hour rule forces does not wait (ace/fixer.py _deadline_fix).
        leases, unknown_sites = _coordination(cfg, args.site)
        actions = fixer.run(cfg, rows, args.out, apply=args.apply, require_login=args.only_with_login,
                            picker=picker, registry=products.REGISTRY, max_minutes=args.max_minutes, edits=ledger.EDITS,
                            locker=locks.locker_from(), leases=leases, coordination=unknown_sites,
                            refresh=quiet.refresh_policy(),  # no mass refresh days, none during a Google update
                            only=fixer.BOX_FIXES)  # the daily refresh rebuilds boxes; affiliate edits stay weekly
        _record_creators(client, "refresh-boxes", args.out)
        print(fixer.summarize(actions))
        _fail_if_mostly_errors(actions, "refresh-boxes")
    if live_boxes and unknown > len(live_boxes) / 2 and client is not None:  # without credentials the workflow says so itself
        raise SystemExit(f"refresh-boxes: {unknown} of {len(live_boxes)} boxes could not be checked")


def cmd_integrity(cfg, args) -> None:
    """What other writers did to the engine's boxes, and the one fixed answer to each (ace/integrity.py):
    deliberate removals are respected, edits inside a box adopted, boxes lost in a rewrite put back once
    the post is quiet (--restore), render filters and tag swaps reported, never fought. Read-only on
    WordPress unless --restore --apply; --apply records the findings in the registry."""
    from . import integrity, locks
    registry = products.load_registry()
    run = date.today().isoformat()
    findings_by_site: dict[str, dict] = {}
    for s in _sites(cfg, args.site):
        if not s.wordpress or not any(r.get("site") == s.domain for r in registry.values()):
            continue
        if args.only_with_login and not wpmod_auth(s.domain):
            print(f"[{s.domain}] integrity: no WordPress login, not checked")
            continue
        try:
            findings_by_site[s.domain] = integrity.check_site(cfg, s, registry)
        except Exception as exc:  # one site down never hides the others' conflicts
            print(f"[{s.domain}] integrity: not checked ({type(exc).__name__}: {exc})")
    summary = integrity.summary(findings_by_site, run)
    for domain, entry in summary["sites"].items():
        for cls, urls in sorted(entry["pages"].items()):
            for url in urls[:8]:
                print(f"  {cls:20} {url}")
            if len(urls) > 8:
                print(f"  {cls:20} ... {len(urls) - 8} more")
        if entry.get("culprits"):
            print(f"  render filter(s) on {domain}: {'; '.join(entry['culprits'])}")
    if not args.apply:
        print("dry run: nothing recorded (--apply records the findings in the registry)")
        return
    from .fixer import locked
    with locked(products.REGISTRY):
        reg = products.load_registry()
        changed: dict[str, int] = {}
        for findings in findings_by_site.values():
            for cls, n in integrity.apply_to_registry(reg, findings, run).items():
                changed[cls] = changed.get(cls, 0) + n
        products.save_registry(reg)
    safeio_write_json(integrity.CONFLICTS, summary)
    print("registry updated: " + (", ".join(f"{k} {n}" for k, n in sorted(changed.items())) or "no change"))
    if not args.restore:
        return
    reg = products.load_registry()
    merged = {u: f for findings in findings_by_site.values() for u, f in findings.items()}
    urls = integrity.restorable(reg, merged, cap=None)
    if not urls:
        print("restore: no box lost in a rewrite is due (each waits until its post has been quiet for "
              f"{integrity.RESTORE_QUIET_HOURS} h)")
        return
    picker = _picker(cfg, restore=set(urls))
    if picker is None:
        print("restore: no Creators API credentials, boxes stay out until the next run")
        return
    leases, unknown = _coordination(cfg, args.site)
    rows = _restore_rows(cfg, _rows_for_urls(cfg, urls))
    actions = fixer.run(cfg, rows, args.out, apply=True, require_login=args.only_with_login, picker=picker,
                        registry=products.REGISTRY, max_minutes=args.max_minutes, edits=ledger.EDITS,
                        locker=locks.locker_from(), only=fixer.BOX_FIXES, leases=leases, coordination=unknown,
                        guard=guard.load(guard.GUARD), paused=config.paused(cfg, args.site))
    _record_creators(picker.client, "integrity", args.out)
    print(fixer.summarize(actions))


def wpmod_auth(domain: str):
    from .wp import auth_for
    return auth_for(domain)


def safeio_write_json(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    tmp.replace(path)


# Waits (seconds) between looks at a page a cache still serves the old copy of: 330 s in all, past the
# 5-minute edge cache in front of gearuptofit.com.
EXPIRY_RECHECKS = (60, 120, 150)


def cmd_expire_boxes(cfg, args) -> None:
    """Independent, API-free expiry sweep: degrade only previously registered product boxes."""
    import time
    from . import locks, transform, verification
    from urllib.parse import urlsplit
    started = time.monotonic()
    picker = _picker(cfg, need_client=False, no_client=True)
    registry = products.load_registry()
    now = time.time()
    health_path = Path("data/products/deadline-health.json")
    previous = health_json(health_path) or {}
    pending = dict(previous.get("unresolved") or {})
    due = []
    rows = []
    fallback = {}
    for url, rec in sorted(registry.items(), key=lambda item: products.confirmed_at(item[1])):
        if args.site and rec.get("site") not in args.site:
            continue
        if not products.deadline_due(rec, now):
            continue
        due.append(url)
        pending[url] = "deadline: live confirmation required"
        try:
            sc = cfg.site(rec["site"])
            if norm_url(url).split("/", 1)[0] != norm_url("https://" + sc.domain).split("/", 1)[0]:
                raise ValueError("registry/site mismatch")
            tag = (sc.tags or [cfg.default_tag])[0]
            if not tag or not rec.get("asins"):
                raise ValueError("missing ASIN or tracking ID")
            fallback[url] = products.render_fallback(rec["asins"], tag, sc.name, cfg.marketplace,
                rec.get("roles") or (), from_page=all(s == "page" for s in rec.get("sources") or ["search"]))
            rows.append(score.Row(site=sc, page=Page(url=url, status=200, has_box=True), gsc=None))
        except (KeyError, ValueError, AttributeError) as exc:
            pending[url] = str(exc)
    print(f"Deadline sweep: {len(due)} due, {len(rows)} eligible; no Amazon API calls")
    if not args.apply:
        return
    picker.fallback = fallback
    picker.known -= set(fallback)
    refused: dict[str, str] = {}  # page -> why its site refused the save
    if rows:
        try:
            actions = fixer.run(cfg, rows, args.out, apply=True, require_login=args.only_with_login,
                                picker=picker, registry=products.REGISTRY, max_minutes=args.max_minutes,
                                edits=ledger.EDITS, locker=locks.locker_from(), only=fixer.BOX_FIXES)
            refused = {a.row.page.url: a.detail for a in actions or [] if a.status == "no_access"}
            # Recorded with the page: the alert (alerts.deadline_alert) then names the cause instead of guessing.
            pending.update({u: f"{verification.REFUSED}{why}" for u, why in refused.items() if u in pending})
        except Exception as exc:
            print(f"::error::Deadline writer failed: {type(exc).__name__}")
    # Recheck the public page, not merely a successful WordPress response. Retain uncertainty.
    registry = products.load_registry()  # the writer and today's refresh may have confirmed boxes since
    by_norm = {norm_url(u): u for u in registry}

    def look() -> bool:
        """Drop the pages that are settled now. True when a page that loaded still shows the old box."""
        stale = False
        for url in list(pending):
            rec = registry.get(url) or {}
            if args.site and rec.get("site") not in args.site:
                continue
            try:
                sc = cfg.site(rec.get("site") or urlsplit(url).hostname)
                if norm_url(url).split("/", 1)[0] != norm_url("https://" + sc.domain).split("/", 1)[0]:
                    continue
                page, html = verification.live_page(url, sc)
                if page.status == 200 and html:
                    # A redirect serves another page's box: judge it by that page's own record.
                    final = page.final_url or url
                    key = url if norm_url(final) == norm_url(url) else by_norm.get(norm_url(final))
                    if products.deadline_resolved(registry.get(key) if key else None, transform.find_box(html), time.time()):
                        del pending[url]
                    else:
                        stale = True
            except Exception:
                pass
        return stale

    # The save is seconds old and a cache may serve the old copy for minutes: look again before calling it
    # unconfirmed. What still shows expiring content after the last look fails the run, as before.
    stale = look()
    for wait in EXPIRY_RECHECKS:
        if not stale or (args.max_minutes and time.monotonic() - started + wait > args.max_minutes * 60):
            break
        print(f"Deadline sweep: {len(pending)} not confirmed live yet; looking again in {wait} s")
        time.sleep(wait)
        stale = look()
    now = time.time()
    safeio.write_text(health_path, json.dumps({"checked": ledger.stamp(now), "due": len(due),
        "unresolved": pending}, indent=2) + "\n")
    if pending:
        left = [u for u in refused if u in pending]
        for domain in sorted({urlsplit(u).hostname or "" for u in left}):
            why = next(refused[u] for u in left if (urlsplit(u).hostname or "") == domain)
            print(f"::error::{domain} refused the saves, so expiring product content stays on its pages: {why}")
        raise SystemExit(f"Deadline sweep: {len(pending)} pages still require live verification"
                         + (f"; {len(left)} of them because the site refused the save" if left else ""))


def _restore_rows(cfg, rows: list) -> list:
    """The pages this run puts a lost box back on. With box_needs_demand the planner gives no box to a page
    without search demand (score.has_demand), so such a page would take one of the site's
    RESTORE_MAX_PER_SITE places on every run and never be restored: the alphabetically first of them
    blocked the rest of the site for good (12-19: 6 of mysticaldigits.com's 10 places, 1 of gearuptofit.com's).
    They wait, listed, until the page shows demand; the per-site cap applies to the pages that can go back."""
    from . import integrity
    waiting = [r for r in rows if cfg.box_needs_demand and not r.page.has_box and not score.has_demand(r)]
    if waiting:
        print(f"restore: {len(waiting)} page(s) wait for search demand (box_needs_demand: not indexed, no visits): "
              + ", ".join(r.page.url for r in waiting[:5]) + (" ..." if len(waiting) > 5 else ""))
    ready = [r for r in rows if r not in waiting]
    return integrity.per_site(ready, lambda r: r.site.domain)


def requester_label(who: str | None) -> str:
    """Who asked, as it may be written to the plan (committed to a public repository) and the log:
    never an email address. The dashboard sends the signed-in person's; it becomes "the owner"."""
    who = " ".join((who or "").split())
    return "the owner" if not who or "@" in who else who


def withdraw_in_plan(url: str, who: str, path: Path | None = None) -> dict:
    """Mark the page's reviewed-plan entry box:false + withdrawn:true; returns the new entry."""
    who = requester_label(who)
    path = path or products.PLAN
    plan = json.loads(path.read_text()) if path.exists() else {}
    key = norm_url(url)
    entry = {**{"url": url, "topic": "", "picks": []}, **(plan.get(key) or {}),
             "box": False, "withdrawn": True,
             "why": f"removed by {who}" if who.startswith("ace ") else f"removed from the dashboard by {who}"}
    plan[key] = entry
    path.parent.mkdir(parents=True, exist_ok=True)
    safeio.write_text(path, json.dumps(plan, indent=1, ensure_ascii=False) + "\n")
    return entry


def cmd_withdraw(cfg, args) -> None:
    """Take the engine's product box off these pages for good: the reviewed plan says box:false,
    withdrawn:true (so no later run places it again), then the box step takes the box down.
    Dry run unless --apply (then the plan is left unchanged too)."""
    import os
    urls = _single_urls(cfg, args.url)
    if not urls:
        raise SystemExit("withdraw needs --url")
    who = requester_label(args.requested_by or os.environ.get("ACE_REQUESTED_BY"))
    picker = _picker(cfg, need_client=False)  # taking a box down needs no Amazon call
    reviewed = json.loads(products.PLAN.read_text()) if products.PLAN.exists() else {}
    for url in urls:
        key = norm_url(url)
        if args.apply:
            entry = withdraw_in_plan(url, who)
        else:
            entry = {"url": url, "topic": "", "picks": [], **(reviewed.get(key) or {}),
                     "box": False, "withdrawn": True,
                     "why": f"removed by {who}" if who.startswith("ace ") else f"removed from the dashboard by {who}"}
        picker.plan[key] = products.entry_from_dict(key, entry)
        picker.registered.add(url)  # take down an engine box even when the registry does not list it
        print(f"{url}: plan entry {'set' if args.apply else 'would be set'} to box:false, withdrawn ({entry['why']})")
    from . import locks
    rows = _rows_for_urls(cfg, urls)
    actions = fixer.run(cfg, rows, args.out, apply=args.apply, picker=picker,
                        locker=locks.locker_from(),
                        registry=products.REGISTRY, pause=args.pause, edits=ledger.EDITS, only=fixer.BOX_FIXES)
    actions = [a for a in actions if "box" in a.fixes]
    print(fixer.summarize(actions))
    _fail_single(actions, urls, "withdraw", rows)
    print(f"log: {args.out}/fix-log.csv" + ("" if args.apply else "  (dry run: nothing was changed; add --apply)"))
    return actions


def cmd_submit(cfg, args) -> None:
    urls = _single_urls(cfg, args.url)
    if urls:  # just these pages, sent again even when unchanged since their last submission
        batches = indexnow.run(_rows_for_urls(cfg, urls), args.out, apply=args.apply, only=set(urls))
        print(indexnow.summarize(batches))
        sent = {u for b in batches for u in b.urls}
        problems = [f"{u}: not submittable (it does not load, is noindex, redirects or names another canonical)"
                    for u in urls if u not in sent]
        problems += [f"{b.host}: {b.status} {b.detail}".strip() for b in batches if b.urls and b.status not in ("submitted", "would_submit")]
        print(f"log: {args.out}/indexnow-log.csv" + ("" if args.apply else "  (dry run: nothing was sent; add --apply)"))
        if problems:
            raise SystemExit("submit: " + "; ".join(problems))
        return
    batches = indexnow.run(_scored(cfg, args), args.out, apply=args.apply, sites=args.site)
    print(indexnow.summarize(batches))
    print(f"log: {args.out}/indexnow-log.csv" + ("" if args.apply else "  (dry run: nothing was sent; add --apply)"))


def cmd_site(cfg, args) -> None:
    out = site.build(args.site_out, cfg=cfg, mirrors=[Path(m) for m in args.mirror or []])
    print(f"dashboard written to {out}/index.html")


def cmd_rank(cfg, args) -> None:
    pages_by_site, sitemaps = report.load_audit(args.out)
    inputs = _load_inputs(cfg)
    gsc_meta, tag_stats = inputs["gsc_meta"], inputs["tag_stats"]
    rows = _score(cfg, pages_by_site, inputs)
    report.write_csvs(args.out, rows)
    report.write_summary(args.out, cfg, rows, sitemaps, gsc_meta, tag_stats, previous=changes.previous_report(args.out))
    written = fixes.write_fixes(rows, args.out / "fixes", top=args.fixes, blocked=cfg.blocked_asins,
                                prefix=cfg.account_tag_prefix)
    print(f"summary: {args.out}/summary.md | {len(written)} fix drafts in {args.out}/fixes/")


def cmd_run(cfg, args) -> None:
    data.ensure_folders([s.domain for s in cfg.sites])
    cmd_audit(cfg, args)
    cmd_rank(cfg, args)


def cmd_gsc_pull(cfg, args) -> None:
    gsc.pull(_sites(cfg, args.site), days=args.days)


RECENT_EDIT_DAYS = 42   # edits this recent are still inside a lift window (ace/lift.py, 28 days + data lag)


def _recently_edited(edits: list[dict], domain: str, today: date, days: int = RECENT_EDIT_DAYS) -> list[str]:
    """URLs of the site the engine edited in the last `days` days, most recent edit first."""
    cutoff = (today - timedelta(days=days)).isoformat()
    latest: dict[str, str] = {}
    for e in edits:
        if e.get("site") == domain and e.get("url") and e.get("date", "") >= cutoff:
            latest[e["url"]] = max(latest.get(e["url"], ""), e["date"])
    return sorted(latest, key=lambda u: (latest[u], u), reverse=True)


def _inspection_targets(cfg, args, edits: list[dict] | None = None, today: date | None = None) -> list:
    """URLs to inspect per site, most valuable first: pages the engine edited recently (so a page
    that drops out of Google's index after an edit is noticed, see ace/lift.py), then pages with
    search or analytics demand, then pages with Amazon links, then the rest. Taken from the audit in
    --out (or the latest one), else straight from the sitemaps."""
    audits = sorted(Path("reports").glob("*/audit.json"))
    source = args.out / "audit.json" if (args.out / "audit.json").exists() else (audits[-1] if audits else None)
    pages_by_site = report.load_audit(source.parent)[0] if source else {}
    edits = ledger.load(ledger.EDITS) if edits is None else edits
    today = today or date.today()
    targets = []
    for s in _sites(cfg, args.site):
        pages = pages_by_site.get(s.domain)
        if pages is None:
            urls = list(crawl.discover(s))
            linked = set()
        else:
            ok = [p for p in pages if p.status == 200 and not p.noindex]
            urls = [p.url for p in ok]
            linked = {p.url for p in ok if p.content_links}
        demand = {**bing.load_pages(s.domain), **data.load_gsc(s.domain)[0], **data.load_ga4(s.domain)}
        def weight(url):
            d = demand.get(norm_url(url))
            return (0 if d else 1, 0 if url in linked else 1)
        recent = _recently_edited(edits, s.domain, today)
        # edited pages come first even when the audit no longer lists them as indexable
        targets.append((s, list(dict.fromkeys(recent + sorted(urls, key=weight)))))
    return targets


def cmd_pull(cfg, args) -> None:
    """Pull every data source this run has credentials for: Search Console (pages, queries, daily,
    URL inspection), Bing Webmaster and Google Analytics. Sources without credentials are skipped."""
    sites = _sites(cfg, args.site)
    wanted = set((args.sources or "gsc,bing,ga4,inspect").split(","))
    requested = set(wanted)
    if wanted & {"gsc", "inspect", "ga4"} and not gcp.available():
        print("No Google service account (GSC_SERVICE_ACCOUNT_JSON): skipping Search Console and Analytics")
        wanted -= {"gsc", "inspect", "ga4"}
    if "bing" in wanted and not bing.available():
        print("No BING_API_KEY: skipping Bing")
        wanted.discard("bing")
    problems: dict[str, list[str]] = {}

    def logger(key):
        def log(message):
            print(message)
            # Only genuine source/site failures fail the pull — not informational notes like
            # "1 inspection(s) failed, last known verdicts kept" or "could not check which property the site's tag belongs to".
            low = message.lower()
            if "last known verdicts kept" in low or "could not check which property" in low:
                return
            if " failed" in message or "could not" in message:
                problems.setdefault(key, []).append(message)
        return log

    steps = [("gsc", "Search Console", lambda log: gsc.pull(sites, days=args.days, log=log)),
             ("bing", "Bing", lambda log: bing.pull(sites, log=log)),
             ("ga4", "Analytics", lambda log: ga4.pull(sites, days=args.days, log=log)),
             ("inspect", "URL inspection", lambda log: gsc.inspect(_inspection_targets(cfg, args), log=log, sibling_rows=coord.sibling_index))]
    path = Path("data") / "pull-status.json"
    try:  # sources not requested this time keep their last status
        status = json.loads(path.read_text()).get("sources", {}) if path.exists() else {}
    except ValueError:
        status = {}
    def run_lane(lane) -> None:
        for key, name, run in lane:
            try:
                run(logger(key))
            except Exception as exc:  # one source failing must not cost the others, or the report
                print(f"{name} pull failed: {exc}")
                problems.setdefault(key, []).append(f"{name} pull failed: {exc}")

    # Bing throttles by account and takes minutes at one call a second; the Google sources do not
    # depend on it. So Bing runs beside them. URL inspection stays last in the Google lane: it orders
    # pages by the demand just pulled (and by Bing's latest complete file, written in one step).
    active = [s for s in steps if s[0] in requested and s[0] in wanted]
    lanes = [lane for lane in ([s for s in active if s[0] == "bing"], [s for s in active if s[0] != "bing"]) if lane]
    if len(lanes) > 1:
        with ThreadPoolExecutor(len(lanes)) as ex:
            for future in [ex.submit(run_lane, lane) for lane in lanes]:
                future.result()
    elif lanes:
        run_lane(lanes[0])
    for key, name, run in steps:
        if key not in requested:
            continue
        if key not in wanted:
            status[key] = "skipped: no credentials"
        else:
            status[key] = "ok" if key not in problems else f"problems: {'; '.join(problems[key])[:400]}"
    safeio.write_text(path, json.dumps({"pulled": date.today().isoformat(), "sources": status}, indent=1))
    if problems:  # the workflow carries on (continue-on-error) but the run records the failure
        raise SystemExit(f"pull finished with problems in: {', '.join(problems)}")


def _record_creators(client, command: str, out: Path) -> None:
    """Creators API calls and circuit-breaker state of this command, for `ace health`."""
    from . import health
    health.record_creators(client, command, out)


def _env_run_url() -> str:
    import os
    server, repo, run_id = (os.environ.get(k, "") for k in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID"))
    return f"{server}/{repo}/actions/runs/{run_id}" if server and repo and run_id else ""


def cmd_health(cfg, args) -> None:
    """Write data/health.json (and with --record, the run record the dashboard reads) from the
    workflow's step outcomes, data/pull-status.json and the Creators API breaker file."""
    import os
    from . import affiliates, health
    steps = {}
    for item in args.step or []:
        name, _, value = item.partition("=")
        steps[name.strip()] = value
    h = health.build(steps, workflow=args.workflow or os.environ.get("GITHUB_WORKFLOW", "local"),
                     event=args.event or os.environ.get("GITHUB_EVENT_NAME", "manual"),
                     pull_status=health._read_json(health.PULL_STATUS), breaker=health._read_json(health.BREAKER),
                     run_id=os.environ.get("GITHUB_RUN_ID", ""),
                     work_steps=tuple(args.work_steps.split(",")) if args.work_steps else health.WORK_STEPS,
                     programs_error=affiliates.load_problem(known_sites={s.domain for s in cfg.sites}),
                     revenue=_revenue_states(cfg))
    health.write(h, args.health_out)
    if args.record:
        number = os.environ.get("GITHUB_RUN_NUMBER")
        record = health.run_record(h, health._read_json(args.record), run_number=int(number) if number and number.isdigit() else None,
                                   url=_env_run_url())
        health.write_record(record, args.record)
    print(health.summarize(h))
    print(f"health: {args.health_out}" + (f" | run record: {args.record}" if args.record else ""))


def _revenue_states(cfg, root: Path = Path("data/associates")) -> dict:
    """Associates revenue state per site and tracking ID from summary.json (ace/associates.py)."""
    from . import associates
    summary = associates.load_summary(root)
    return associates.revenue_states(summary if isinstance(summary, dict) else None, associates.expected_tags(cfg),
                                     verified=cfg.tracking_ids_verified)


def health_json(path: Path):
    try:
        return json.loads(path.read_text()) if path.exists() else None
    except (OSError, ValueError):
        return None


def cmd_alerts(cfg, args) -> None:
    """Compute the alerts into data/alerts.json; with --publish, mirror them as GitHub Issues."""
    import os
    from . import alerts, health
    runs = None
    if args.runs and Path(args.runs).exists() and Path(args.runs).stat().st_size:
        try:
            runs = json.loads(Path(args.runs).read_text())
        except ValueError:
            print(f"{args.runs} is not JSON: schedule checked from the run record only")
    previous = health._read_json(args.alerts_out)
    h = health._read_json(args.health_in)
    push_failed = None
    if args.push_failed:
        workflow = ((h or {}).get("run") or {}).get("workflow") or os.environ.get("GITHUB_WORKFLOW", "run")
        push_failed = alerts.push_failed_alert(workflow, args.push_failed, _env_run_url(), os.environ.get("GITHUB_RUN_ID", ""))
    token, repo = os.environ.get("GITHUB_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY") or cfg.repository
    gh = alerts.GitHub(repo, token) if args.publish and token and repo else None
    issues = None
    if gh is not None:  # the push-failed alerts live in the open issues: the failed run could not push them
        try:
            issues = gh.open_issues()
        except alerts.GitHubError as exc:
            print(f"reading the open alert issues failed ({exc}): push-failed alerts carried over from {args.alerts_out}")
    # A --push-failed run's health only names the workflow: the run's own alerts step already judged it
    # (daily, weekly), and nothing would ever close the Control run's run-*:control alerts.
    found, checked = alerts.compute(cfg, h=None if push_failed else h, last_run=health._read_json(Path("data/last-run.json")),
                                    last_refresh=health._read_json(Path("data/last-refresh.json")), runs=runs, previous=previous,
                                    push_failed=push_failed, open_issues=issues)
    hosts = alerts.hosts_for(cfg)
    found = [alerts.safe_alert(a, hosts) for a in found]
    open_keys = {m.group(1) for i in issues or [] if (m := alerts.MARKER.search(i.get("body") or ""))}
    if issues is not None and any(a.key.startswith("link-loss:") and a.key not in open_keys for a in found):
        try:  # a link-loss issue a person closed is an accepted loss: not reopened
            found = alerts.accepted_losses(found, gh.closed_issues((date.today() - timedelta(days=30)).isoformat()), issues)
        except alerts.GitHubError as exc:
            print(f"reading the closed alert issues failed ({exc}): accepted link losses not applied")
    alerts.write(found, checked, args.alerts_out)
    print(alerts.summarize(found))
    if not args.publish:
        print(f"alerts: {args.alerts_out}  (not published; add --publish)")
        return
    if gh is None:
        print("No GITHUB_TOKEN or repository: alerts not published")
        return
    try:
        result = alerts.publish(found, checked, gh, hosts, webhook=os.environ.get("ALERT_WEBHOOK_URL", ""), issues=issues,
                                raised={push_failed.key} if push_failed else ())
    except alerts.GitHubError as exc:
        raise SystemExit(f"publishing alerts failed: {exc}")
    print(", ".join(f"{len(v)} {k}" for k, v in result.items()))


def _ci_alert_flags(choices) -> None:
    """Flags only `ace health` and `ace alerts` take."""
    h = choices["health"]
    h.add_argument("--step", action="append", help="health: NAME=OUTCOME[:REASON] per workflow step (repeatable)")
    h.add_argument("--workflow", help="health: workflow name (default: $GITHUB_WORKFLOW)")
    h.add_argument("--event", help="health: what started the run (default: $GITHUB_EVENT_NAME)")
    h.add_argument("--work-steps", help="health: comma-separated steps that count as doing work (default: pull,fix,submit,refresh)")
    h.add_argument("--record", type=Path, help="health: also write the run record here (data/last-run.json, data/last-refresh.json)")
    h.add_argument("--health-out", type=Path, default=Path("data/health.json"))
    a = choices["alerts"]
    a.add_argument("--publish", action="store_true", help="alerts: open, update and close GitHub Issues (needs GITHUB_TOKEN)")
    a.add_argument("--runs", help="alerts: JSON of recent workflow runs from `gh api` (optional, for the schedule check)")
    a.add_argument("--health-in", type=Path, default=Path("data/health.json"))
    a.add_argument("--alerts-out", type=Path, default=Path("data/alerts.json"))
    a.add_argument("--push-failed", metavar="ARTIFACT", help="alerts: the run's push failed; its work is kept as this "
                   "workflow artifact (adds a critical push-failed:<workflow>:<run id> alert)")


def cmd_vault(cfg, args) -> None:
    """Copy backups and private analytics to the access-controlled store and prove they restore (ace/vault.py)."""
    from . import vault
    if args.action == "plan":
        plan = vault.untrack_plan()
        print(f"vault: {len(plan['ready'])} private files have a verified copy, {len(plan['blocked'])} do not")
        for rel in plan["blocked"][:20]:
            print(f"  not yet: {rel}")
        return
    store = vault.store_from()
    if store is None:
        raise SystemExit("vault: set ACE_VAULT_URL (gs://<bucket>/<prefix> or file:///<path>)")
    if args.action == "restore":
        if not args.path:
            raise SystemExit("vault restore needs --path")
        for rel in args.path:
            print(f"restored: {vault.restore(store, rel) or rel + ' (not in the manifest)'}")
        return
    rep = (vault.push(store, paths=args.path) if args.action == "push"
           else vault.verify(store, paths=args.path, only_unverified=bool(getattr(args, "new", False))))
    print(rep.line())
    if rep.failed:
        raise SystemExit(1)


def cmd_rollback(cfg, args) -> None:
    """Put a post back as it was before an engine save, from backups/ (dry run unless --apply)."""
    from . import experiment, locks, rollback
    mutation = getattr(args, "mutation", None)
    if mutation and not args.url:  # the mutation id names its URL
        found = experiment.mutations().get(mutation)
        if not found:
            raise SystemExit(f"rollback: no engine save has mutation id {mutation}")
        args.url = found["url"]
    if not args.url:
        raise SystemExit("rollback needs --url or --mutation")
    result = rollback.rollback(cfg, args.url, run=args.run, apply=args.apply, registry=products.REGISTRY,
                               wp_factory=rollback.WordPress, mutation=mutation, locker=locks.locker_from())
    print(f"{result.status}: {result.url} (post {result.post_id or '?'}, run {result.run or '?'}) {result.detail}".rstrip())
    if result.backup:
        print(f"backup: {result.backup}")
    if result.refused:
        raise SystemExit(1)
    if result.status == "save_had_no_effect":  # the undo did not happen: fail before control.yml queues the purge
        raise SystemExit(f"rollback: {result.url}: WordPress kept the post unchanged (a filter or plugin may "
                         "have reverted the save); the change was not undone")
    if result.status == "would_restore":
        print("(dry run: nothing was changed; add --apply)")


def cmd_heal(cfg, args) -> None:
    """Undo engine edits a hard rule in data/lift.json marks as regressions (ace/heal.py)."""
    from . import heal
    import argparse

    def withdraw(urls):  # the same path as the dashboard's "remove box", named as the engine's own call
        actions = cmd_withdraw(cfg, argparse.Namespace(**{**vars(args), "url": urls,
                                                          "requested_by": "ace heal (page left Google's index after the edit)"}))
        return {a.row.page.url: a.status for a in actions or []}
    out = heal.run(cfg, apply=args.apply, limit=args.limit or 3, withdraw=withdraw)
    counts = {}
    for _, status, _ in out:
        counts[status] = counts.get(status, 0) + 1
    print("heal:", ", ".join(f"{v} {k}" for k, v in sorted(counts.items())) or "no regressions to undo")


def cmd_ledger(cfg, args) -> None:
    """Show the edit ledger; with --backfill, first add the edits made before it existed."""
    if args.backfill:
        added = ledger.backfill(ledger.EDITS, Path("reports"), Path("backups"), registry=products.REGISTRY)
        print(f"{len(added)} rows added to {ledger.EDITS}")
    print(ledger.summary(ledger.load(ledger.EDITS)))


def cmd_associates(cfg, args) -> None:
    """Read the Associates exports in data/associates/ into summary.json and print the validation
    report. Per-item exports (product titles) are moved into data/associates/raw/ (not committed)."""
    from . import associates
    if getattr(args, "from_paths", None):
        try:
            staged = associates.stage(args.from_paths, associates.ROOT)
        except FileNotFoundError as exc:
            raise SystemExit(f"associates --from: no such file or folder: {exc}")
        print(f"staged {len(staged)} export(s) into {associates.ROOT} (git-ignored; only summary.json is committed): "
              + (", ".join(staged) or "none of the given files is an export (.csv, .tsv, .txt, .xlsx)"))
    summary = associates.ingest(associates.ROOT)
    print(associates.validation_report(summary))
    states = associates.revenue_states(summary, associates.expected_tags(cfg), verified=cfg.tracking_ids_verified)
    print(f"revenue state on {states['as_of']} (stale after {states['stale_days']} days):")
    for domain, st in states["sites"].items():
        print(f"  {domain}: {st['state']} ({', '.join(f'{t} {v}' for t, v in st['tags'].items()) or 'no tracking ID'})")
    print("tracking IDs registered to the account:")
    for tag, reg in states["registration"].items():
        print(f"  {tag}: {reg['status']} ({reg['source']})")
    from . import reconcile
    print(reconcile.report(reconcile.run(cfg, summary)))
    known = {t for s in cfg.sites for t in s.tags} | ({cfg.default_tag} if cfg.default_tag else set())
    other = sorted(set(summary.get("tags") or {}) - known - {"(all)"})
    if other:
        print(f"not in sites.yaml (left out of earnings per click): {', '.join(other)}")


def cmd_search_health(cfg, args) -> None:
    """Site-level search health, read-only: data/search-health.json (ace/searchhealth.py)."""
    from . import searchhealth
    if not gcp.available():
        raise SystemExit("search-health needs the Google service account: set GSC_SERVICE_ACCOUNT_JSON or GSC_SERVICE_ACCOUNT_FILE (see ace/gcp.py).")
    doc = searchhealth.run(cfg)
    searchhealth.write(doc)
    if doc.get("updates_problems"):
        print("google updates file: " + "; ".join(doc["updates_problems"]))
    print(f"search health: {searchhealth.OUT}")


def cmd_gaps(cfg, args) -> None:
    """Why each live commercial page has no Amazon link: data/monetization-gaps.json (ace/gaps.py). Read-only."""
    from . import gaps, planner
    report = planner.latest_report()
    if report is None or not (report / "pages.csv").exists():
        raise SystemExit("gaps needs a report with pages.csv: run `python -m ace run` first")
    doc = gaps.build(cfg, report)
    gaps.write(doc)
    print(f"{doc['total']} commercial page(s) without an Amazon link ({doc['owner_actions']} need the owner): "
          + ", ".join(f"{k} {v}" for k, v in doc["by_reason"].items()))
    print(f"monetization gaps: {gaps.OUT}")


def cmd_seo_drafts(cfg, args) -> None:
    """Briefs for pages Google or Bing show but few click: data/seo/drafts.csv (ace/seodrafts.py). Read-only."""
    import requests
    from . import planner, seodrafts
    report = planner.latest_report()
    if report is None or not (report / "pages.csv").exists():
        raise SystemExit("seo-drafts needs a report with pages.csv: run `python -m ace run` first")
    agents = {s.domain: s.user_agent for s in cfg.sites}
    http = requests.Session()

    def fetch(url):
        from urllib.parse import urlsplit
        try:
            r = http.get(url, headers={"User-Agent": agents.get(urlsplit(url).hostname or "", "Mozilla/5.0")}, timeout=30)
        except requests.RequestException:
            return None
        return r.text if r.status_code == 200 else None

    rows = seodrafts.merge(seodrafts.build(report, fetch, sites=set(args.site or []) or None, limit=args.limit or 40))
    seodrafts.write(rows)
    print(f"{len(rows)} brief(s), most impressions first: {seodrafts.OUT}")
    for r in rows[:10]:
        print(f"  {r['impressions']:>6} impr {r['clicks']:>4} clicks pos {r['position']:>5} {r['source']:<6} {r['url']}"
              f" (title has top query: {r['title_covers_top_query'] or '?'})")


def cmd_ga4_setup(cfg, args) -> None:
    """Register the event parameters the sites' affiliate_click events send as GA4 custom dimensions
    (ace/ga4setup.py). Dry run unless --apply; only ever creates dimensions."""
    from . import ga4setup
    if not gcp.available():
        raise SystemExit("ga4-setup needs the Google service account: set GSC_SERVICE_ACCOUNT_JSON or GSC_SERVICE_ACCOUNT_FILE (see ace/gcp.py).")
    audit = ga4setup.load_audit()
    if not audit.get("sites"):
        raise SystemExit("ga4-setup reads data/ga4/audit.json: run `python -m ace ga4-audit` first")
    domains = set(args.site or [])
    rows = [r for r in ga4setup.plan(ga4setup.session(), audit) if not domains or r["site"] in domains]
    for r in rows:
        print(f"{r['site']} property {r['property'] or '-'} [{r['state']}] event {','.join(r['event'])} sends "
              f"{','.join(r['sends']) or '-'}; missing {','.join(r['missing']) or 'none'}{'; ' + r['note'] if r['note'] else ''}")
    if not args.apply:
        print(f"dry run: {sum(len(r['missing']) for r in rows if r['state'] == 'missing')} dimension(s) would be created; add --apply")
        return
    done = ga4setup.apply(ga4setup.session(edit=True), rows)
    print(f"created {sum(1 for d in done if d['result'] == 'created')}, denied {sum(1 for d in done if d['result'] == 'denied')}")


def cmd_incident_audit(cfg, args) -> None:
    """Compare dated crawl snapshots and the edit ledger without modifying a website."""
    from . import incident_audit
    from .safeio import write_text
    sites = [s.domain for s in cfg.sites if not args.site or s.domain in args.site]
    if not sites or (args.site and set(args.site) != set(sites)):
        raise SystemExit("incident-audit: unknown site")
    report = incident_audit.build(sites, before=args.before, after=args.after)
    if args.json:
        write_text(args.json, json.dumps(report, indent=1) + "\n")
    print(incident_audit.summary(report))


def cmd_ga4_audit(cfg, args) -> None:
    """Read-only GA4 attribution audit per site: data/ga4/audit.json (ace/ga4audit.py)."""
    from . import ga4audit
    if not gcp.available():
        raise SystemExit("ga4-audit needs the Google service account: set GSC_SERVICE_ACCOUNT_JSON or GSC_SERVICE_ACCOUNT_FILE (see ace/gcp.py).")
    sites = [s for s in cfg.sites if not args.site or s.domain in args.site]
    result = ga4audit.run(cfg, sites=sites)
    for domain, codes in ga4audit.summary(result).items():
        print(f"{domain}: {', '.join(codes) or 'no warning'}")
    print(f"GA4 audit: {ga4audit.AUDIT}")


def _sibling_edits(cfg) -> dict:
    """The other editor's (aeo) saves per site for lift's contamination check; a site whose claims file
    cannot be read is listed as unknown, never read as "no other edits"."""
    edits, unknown = {}, {}
    for site in cfg.sites:
        try:
            st = coord.state(site.domain)
            if st.ok:
                edits[site.domain] = coord.edit_days(st.doc)
            else:
                unknown[site.domain] = st.reason or st.status
        except Exception as exc:  # a read failure is "unknown", never a crash of the lift run
            unknown[site.domain] = type(exc).__name__
    return {"edits": edits, "unknown": unknown}


def cmd_lift(cfg, args) -> None:
    """Measure every ledger edit against the per-page weekly series: data/lift.json; then each
    site's circuit breaker and expansion caps from it: data/guard.json (ace/guard.py)."""
    from . import lift
    result = lift.build(cfg, ledger.load(ledger.EDITS), sibling=_sibling_edits(cfg))
    lift.write(result, lift.LIFT)
    print(lift.summarize(result))
    print(f"lift: {lift.LIFT}")
    previous = guard.load(guard.GUARD) if guard.GUARD.exists() else None
    doc = guard.build(cfg, result, previous)
    guard.write(doc, guard.GUARD)
    print(guard.summarize(doc))
    print(f"guard: {guard.GUARD}")
    _experiment_report(cfg, quiet=True)  # nothing unless the owner started an experiment


def cmd_experiment(cfg, args) -> None:
    """Randomized holdouts (ace/experiment.py). start/stop change only data/experiments.json; report
    evaluates every experiment into data/experiments/results.json; ids lists engine saves' mutation ids."""
    from datetime import date as _date
    from . import experiment
    today = _date.today()
    if args.action == "start":
        sites = args.site or []
        if len(sites) != 1 or not args.fix:
            raise SystemExit("experiment start needs one --site and --fix")
        cfg.site(sites[0])  # an unknown site is an error
        exp = experiment.start(sites[0], args.fix, args.share, today)
        print(f"started {exp['id']}: {args.share:.0%} of pages newly eligible for {args.fix} are held out")
    elif args.action == "stop":
        if not args.id:
            raise SystemExit("experiment stop needs --id")
        print(f"stopped {experiment.stop(args.id, today)['id']}: held-out pages are eligible again from the next run")
    elif args.action == "ids":
        for mid, m in sorted(experiment.mutations().items(), key=lambda kv: (kv[1].get("date", ""), kv[0])):
            if not args.site or m.get("site") in args.site:
                print(f"{mid}  {m.get('date', '')}  {m.get('run', '')}  {m['url']}")
    else:
        _experiment_report(cfg)


def _experiment_report(cfg, quiet: bool = False) -> None:
    from . import data, experiment, value
    if not experiment.load():
        if not quiet:
            print("experiment: none running (start one with: ace experiment start --site D --fix box)")
        return
    from . import reconcile
    epc = value.smoothed_epc(data.load_associates(write=False),
                             {d: sorted(t) for d, t in reconcile.site_tags_for(cfg).items()}, require_complete=True)
    result = experiment.build(ledger.load(ledger.EDITS), _date_today(), sibling_edits=coord.sibling_edits, epc=epc)
    experiment.write(result)
    print(experiment.summarize(result))
    print(f"experiments: {experiment.RESULTS}")


def _date_today():
    from datetime import date as _date
    return _date.today()


def cmd_evidence(cfg, args) -> None:
    """Write the shared URL evidence (data/evidence/urls.csv, sites.json) and ACE's leases."""
    from . import evidence
    rows = _scored(cfg, args)
    # Google does not support IndexNow, so Bing's data/indexnow/*.json state must not block Google
    # index submissions as wait_submitted_unchanged.
    records, sites, mine = evidence.build(cfg, rows, ledger.load(ledger.EDITS))
    evidence.write(records, sites, mine)
    for domain, s in sorted(sites.items()):
        flag = "  SITE-LEVEL: Google indexes almost none of it" if s["index_suppressed"] else ""
        share = f"{s['indexed']}/{s['inspected']} indexed" if s["inspected"] else "not inspected"
        print(f"{domain}: {share}; unindexed with Amazon clicks {s['commercial_unindexed']}, with demand {s['demand_unindexed']}{flag}")
    from collections import Counter
    acts = Counter(r["index_action"] for r in records if r["index_action"])
    print("index actions: " + (", ".join(f"{k} {v}" for k, v in sorted(acts.items())) or "none"))
    print(f"evidence: {evidence.ROOT}/urls.csv ({len(records)} URLs), index-opportunities.csv, {len(mine)} ACE lease(s)")


def cmd_resolve_short(cfg, args) -> None:
    """Resolve the audit's amzn.to / amzn.com / a.co links into data/products/shortlinks.json."""
    audits = sorted(Path("reports").glob("*/audit.json"))
    source = args.out if (args.out / "audit.json").exists() else (audits[-1].parent if audits else None)
    if source is None:
        raise SystemExit("resolve-short needs an audit: run `ace audit` first")
    hrefs = shortlinks.short_hrefs_in_audit(report.load_audit(source)[0], args.site)
    counts = shortlinks.refresh(hrefs)
    print(f"{len(hrefs)} short links in {source}: " + (", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "nothing to check"))


def cmd_plan_new(cfg, args) -> None:
    """Plan product boxes for live pages the reviewed plan does not cover yet: writes
    data/products/plan-auto.json (entries the critic passed are used by the picker)."""
    from . import planner
    reviewed = json.loads(products.PLAN.read_text(encoding="utf-8")) if products.PLAN.exists() else {}
    if args.critic_report:
        args.critic_report.parent.mkdir(parents=True, exist_ok=True)
        args.critic_report.write_text(planner.critic_report(reviewed), encoding="utf-8")
        print(f"critic report on the reviewed plan: {args.critic_report} (plan.json unchanged)")
    folder = planner.latest_report(out=args.out)
    if folder is None:
        raise SystemExit("plan-new: no audit in reports/ (run `python -m ace audit` first)")
    previous = json.loads(planner.PLAN_AUTO.read_text(encoding="utf-8")) if planner.PLAN_AUTO.exists() else {}
    plan = planner.plan_new(cfg, planner.load_pages(folder), reviewed, previous, sites=args.site)
    if args.verify:
        client = amazon.Creators.from_env(marketplace=cfg.marketplace)
        if client is None:
            print("verify skipped: Creators API credentials not set (AMAZON_CREATORS_CREDENTIAL_ID/SECRET)")
            import os
            if os.environ.get("GITHUB_OUTPUT"):  # the run record says the plan went unverified
                with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
                    handle.write("skip=plan written unverified: no Creators API secrets (AMAZON_CREATORS_CREDENTIAL_ID/SECRET)\n")
        else:
            domains = {s.domain for s in cfg.sites}
            tag_for = lambda d: ((cfg.site(d).tags if d in domains else []) or [cfg.default_tag])[0]
            live_boxes = {norm_url(u) for u, r in products.load_registry().items()
                          if not r.get("removed_by_editor") and not r.get("withdrawn_by_plan")}
            try:
                counts = planner.verify(plan, client, tag_for, skip_urls=live_boxes)
            finally:  # the run's Creators calls and breaker, for `ace health` and the breaker alert
                _record_creators(client, "plan-new", args.out)
            print(f"verify: {counts} ({client.calls} Creators API calls)")
    planner.save(plan)
    boxed = [e for e in plan.values() if e["box"]]
    passed = [e for e in boxed if e["critic"]["passed"]]
    print(f"{len(plan)} unreviewed pages planned from {folder}: {len(boxed)} with a box, {len(passed)} passed the critic "
          f"-> {planner.PLAN_AUTO}")
    for e in boxed:
        if not e["critic"]["passed"]:
            print(f"  rejected {e['url']}: {'; '.join(e['critic']['reasons'])}")


def cmd_watchdog(cfg, args) -> None:
    """Print "overdue" when the weekly run has not finished in 8 days (the daily job then starts it)."""
    from . import health
    print("overdue" if health.weekly_overdue(health._read_json(Path("data/last-run.json"))) else "ok")


def cmd_purge(cfg, args) -> None:
    """Purge changed URLs from Cloudflare and verify them on the live page (ace/cdn.py). Without
    --apply it only checks what visitors get now; nothing is purged."""
    from . import cdn
    if args.from_log:  # every page this run saved that visitors did not see yet
        import csv
        if args.from_log.exists():
            with args.from_log.open() as f:
                stale_rows = [r for r in csv.DictReader(f) if r.get("status") == "live_stale_cache"]
            args.url = list(dict.fromkeys((args.url or []) + [r["url"] for r in stale_rows]))
            if args.expect:  # a box taken down must be gone for visitors, not present
                removed = ("box_withdrawn_by_plan", "box_removed")
                args.expect = {**{u: args.expect for u in args.url},
                               **{r["url"]: "!" + args.expect for r in stale_rows if any(k in r.get("changes", "") for k in removed)}}
        if not args.url:
            print(f"purge: nothing stale in {args.from_log}")
            return
    if not args.url:
        raise SystemExit("purge: give at least one --url (or --from-log)")
    by_site: dict = {}
    for url in args.url:
        host = norm_url(url).split("/", 1)[0]
        match = next((s for s in cfg.sites if s.domain == host), None)
        if match is None:
            raise SystemExit(f"purge: {url} is not on a site in sites.yaml")
        by_site.setdefault(match.domain, (match, []))[1].append(url)
    results = []
    token = cdn.token_from_env()
    for site_cfg, urls in by_site.values():
        if not args.apply:
            for url in urls:
                c = cdn.check(url, args.expect.get(url) if isinstance(args.expect, dict) else args.expect)
                state = "shows the change" if c.layer == "fresh" and args.expect else c.layer
                print(f"{url}: HTTP {c.status}, cf-cache-status {c.cf_cache_status or '-'}, "
                      f"origin cache {c.origin_cache or '-'}: {state} (dry run: not purged; add --apply)")
            continue
        if not token:
            print(f"{cdn.TOKEN_ENV} not set: checking without purging")
        zone = site_cfg.cloudflare_zone
        if token and not zone:
            try:
                zone = cdn.Cloudflare(token).zone_id(site_cfg.domain)
            except cdn.CloudflareError as exc:
                print(f"{site_cfg.domain}: {exc}")
        results += cdn.purge_and_verify(urls, args.expect, zone, token, allow_zone_purge=site_cfg.purge_everything_ok)
    for r in results:
        print(f"{r.url}: {'fresh' if r.fresh else 'STALE (' + r.layer + ')'}"
              f"{'' if r.verified else ' (no --expect: content not verified)'}{' - ' + r.detail if r.detail else ''}")
    alerts = cdn.stale_alerts(results)
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps({"results": cdn.as_dicts(results), "alerts": alerts}, indent=1))
    if alerts:
        raise SystemExit(f"purge: {sum(len(a['urls']) for a in alerts)} URL(s) still stale")


def _with_attempt(run: str) -> str:
    """The purge-queue run id for this attempt. A re-run ("Re-run jobs") keeps GITHUB_RUN_ID, so its
    saves would look like re-queued copies of attempt 1's (same run and expect) and never be purged."""
    import os
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "")
    return f"{run}-attempt{attempt}" if run and attempt.isdigit() and int(attempt) > 1 else run


def cmd_purge_queue(cfg, args) -> None:
    """Queue pages for the gateway Worker's purge (data/purge-queue.json): every live_stale_cache or
    live_unverified save in --from-log, and each --url (what to expect from the box registry)."""
    from . import purgequeue
    new = []
    if args.from_log:
        if not args.from_log.exists():
            print(f"purge-queue: no fix log at {args.from_log} (nothing was saved)")
        new += purgequeue.from_log(cfg, args.from_log, run=_with_attempt(args.run or args.from_log.parent.name))
    urls = _single_urls(cfg, args.url)
    registry = products.load_registry() if urls else {}
    for url in urls:
        rec = registry.get(url)
        expect = args.expect if args.expect is not None else (
            "" if rec is None else ("!" if rec.get("removed_by_editor") or rec.get("withdrawn_by_plan") else "") + purgequeue.MARKER)
        new.append(purgequeue.entry(cfg, url, expect, _with_attempt(args.run or args.out.name)))
    added = purgequeue.add(new, args.queue)
    for e in added:
        print(f"queued {e['url']}" + (f" (expect {e['expect']})" if e["expect"] else ""))
    print(f"purge-queue: {len(added)} new of {len(new)} -> {args.queue} (the gateway Worker purges within 10 minutes)")


def cmd_action_pack(cfg, args) -> None:
    """Write data/actionpacks/: copy-paste fixes for sites the fixer cannot reach, and reviewed SEO
    copy from data/seo/copy.csv for every site. Reads the audit in --out, else the newest one."""
    from . import actionpack
    audits = sorted(Path("reports").glob("*/audit.json"))
    source = args.out if (args.out / "audit.json").exists() else (audits[-1].parent if audits else None)
    if source is None:
        raise SystemExit("action-pack: no audit.json in reports/; run `ace audit` (or `ace run`) first")
    pages_by_site, _ = report.load_audit(source)
    rows = _score(cfg, {d: p for d, p in pages_by_site.items() if not args.site or d in args.site}, _load_inputs(cfg))
    index = actionpack.build(cfg, rows, audit=source, only=args.site)
    for s in index["sites"]:
        print(f"{actionpack.OUT}/{s['file']}: {s['findings']} findings on {s['pages_with_findings']} pages, "
              f"{s['seo_copy']} reviewed SEO entries, SEO plugin {s['seo_plugin']}")
    print(f"index: {actionpack.OUT}/index.json")


def cmd_seo_copy(cfg, args) -> None:
    """Put the reviewed titles and descriptions in data/seo/copy.csv live on Yoast sites (ace/seocopy.py)."""
    from . import locks, seocopy
    if getattr(args, "audit_titles", False):  # read-only: the owner decides about each title
        found = seocopy.title_audit()
        path = seocopy.write_title_audit(found, args.out / "seo-title-audit.csv")
        for r in found:
            print(f"{r['date']} {r['url']}\n  {r['old_title']!r} -> {r['new_title']!r}\n  {r['guard']}; {r['now']}")
        print(f"{len(found)} engine title rewrite(s): {path}")
        return
    if args.rollback:
        if not args.url:
            raise SystemExit("seo-copy --rollback needs --url")
        for url in args.url:
            r = seocopy.rollback(cfg, url, apply=args.apply, locker=locks.locker_from())
            print(f"{r.status:18} {url}  ({r.detail})")
        return
    rows = [r for r in seocopy.load(args.copy) if (not args.site or any(d in r["url"] for d in args.site))
            and (not args.url or any(seocopy.norm_url(u) == seocopy.norm_url(r["url"]) for u in args.url))]
    # A URL named on the command line is applied even after a rollback; the weekly run skips those.
    leases, unknown = (None, None) if args.url else _coordination(cfg, args.site)
    results = seocopy.run(cfg, rows, run_id=args.run or date.today().isoformat(), apply=args.apply, named=bool(args.url),
                          leases=leases, coordination=unknown, locker=locks.locker_from(),
                          paused=None if args.url else config.paused(cfg, args.site))
    counts = {}
    for r in results:
        counts[r.status] = counts.get(r.status, 0) + 1
    print("seo-copy:", ", ".join(f"{v} {k}" for k, v in sorted(counts.items())) or "no reviewed rows")
    if args.apply and counts.get("error", 0) + counts.get("stored_differs", 0) > max(1, len(results) // 2):
        raise SystemExit("seo-copy: most saves failed")


def cmd_affiliates(cfg, args) -> None:
    """The owner's other affiliate programs (data/affiliates/programs.yaml, ace/affiliates.py).
    --check: open each program's link and record active/dead in data/affiliates/inventory.json
    (`status`); programs.yaml is the owner's and is never written.
    --discover: write data/affiliates/inventory.json from the audit in --out (else the newest).
    With neither, list the programs and where each may be linked. Never edits a website."""
    from . import affiliates
    try:
        programs = affiliates.load(affiliates.PROGRAMS, known_sites={s.domain for s in cfg.sites})
    except affiliates.ProgramError as exc:
        raise SystemExit(f"{affiliates.PROGRAMS} is not valid:\n  " + "\n  ".join(exc.problems)) from None
    scope = [p for p in programs if not args.site or set(p.sites) & set(args.site)]
    check = None
    if args.check:
        get = affiliates_get(cfg.sites[0].user_agent if cfg.sites else "Mozilla/5.0")
        results = affiliates.check_links(scope, get)
        changed = affiliates.record_status(affiliates.INVENTORY, results)
        for name, r in results.items():
            print(f"{name:16} {r['result']:8} HTTP {r['code'] or '-'} {r['final_host']}" + (" (status changed)" if name in changed else ""))
        old = (affiliates.load_inventory() or {}).get("check") or {}
        check = {"date": affiliates.today(), "results": {**(old.get("results") or {}), **results}}
        programs = affiliates.load(affiliates.PROGRAMS)
    if args.discover:
        audits = sorted(Path("reports").glob("*/audit.json"))
        source = args.out if (args.out / "audit.json").exists() else (audits[-1].parent if audits else None)
        if source is None:
            raise SystemExit("affiliates: no audit.json in reports/; run `ace audit` first")
        try:
            inv = affiliates.discover(cfg, source, programs, sites=args.site, check=check)
        except ValueError as exc:
            raise SystemExit(f"affiliates: {exc}") from None
        linked = sum(p["links"] for p in inv["programs"])
        print(f"{affiliates.INVENTORY}: {linked} program links and {sum(n['links'] for n in inv['networks'])} network links "
              f"on {len(inv['pages'])} pages; {len(inv['mentions'])} pages with a mention to link")
    elif check is not None:
        inv = affiliates.load_inventory()
        if inv is not None:  # keep the inventory's statuses and last check current without a new audit
            status = {p.name: (p.status, p.checked) for p in programs}
            for entry in inv.get("programs", []):
                entry["status"], entry["checked"] = status.get(entry.get("name"), (entry.get("status"), entry.get("checked")))
            inv["check"] = check
            safeio.write_text(affiliates.INVENTORY, json.dumps(inv, indent=1) + "\n")
    if not args.check and not args.discover:
        for p in programs:
            print(f"{p.name:16} {p.status:7} {p.link}\n{'':16} sites: {', '.join(p.sites)}")


def affiliates_get(user_agent: str):
    """GET with redirects followed, as a browser would: what `ace affiliates --check` opens links with."""
    import requests
    session = requests.Session()
    session.headers.update({"User-Agent": user_agent, "Accept-Language": "en-US,en;q=0.9"})
    return lambda url: session.get(url, timeout=25, allow_redirects=True)


def cmd_index_diagnose(cfg, args) -> None:
    from . import indexdiagnose
    indexdiagnose.run(cfg, args)


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="ace", description=__doc__)
    parser.add_argument("--config", default="sites.yaml")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, fn, help_text in [
        ("audit", cmd_audit, "crawl every site and save the raw audit"),
        ("rank", cmd_rank, "score a saved audit and write summary, CSVs and fix drafts"),
        ("run", cmd_run, "audit + rank"),
        ("pull", cmd_pull, "download Search Console, URL inspection, Bing and Analytics data (whatever has credentials)"),
        ("gsc-pull", cmd_gsc_pull, "download Search Console data only (needs a service account)"),
        ("index-diagnose", cmd_index_diagnose, "read-only site-level Google discovery, sitemap, robots, canonical and WAF diagnosis"),
        ("fix", cmd_fix, "apply the safe fixes to WordPress (dry run unless --apply)"),
        ("integrity", cmd_integrity, "check every registered box against WordPress: respect removals, adopt edits, restore boxes lost in rewrites (--restore), report render filters"),
        ("refresh-boxes", cmd_refresh_boxes, "rebuild product boxes whose products went out of stock or changed (dry run unless --apply)"),
        ("expire-boxes", cmd_expire_boxes, "independent API-free product expiry sweep (dry run unless --apply)"),
        ("submit", cmd_submit, "send new and changed pages to search engines via IndexNow (dry run unless --apply)"),
        ("site", cmd_site, "build the static dashboard from the latest report"),
        ("health", cmd_health, "record what this workflow run really did (data/health.json)"),
        ("alerts", cmd_alerts, "compute alerts (data/alerts.json); --publish mirrors them as GitHub Issues"),
        ("heal", cmd_heal, "undo engine edits after which a page left Google's index or turned noindex (dry run unless --apply)"),
        ("rollback", cmd_rollback, "restore a post from its backup, undoing an engine save (dry run unless --apply)"),
        ("experiment", cmd_experiment, "randomized holdouts for a new-content fix: start, stop, report (data/experiments.json)"),
        ("ledger", cmd_ledger, "show the edit ledger (data/edits.csv); --backfill adds edits from fix logs and backups"),
        ("associates", cmd_associates, "read Associates exports into data/associates/summary.json (aggregates only) and validate them"),
        ("evidence", cmd_evidence, "write per-URL evidence for the other engines and ACE's edit leases (data/evidence/)"),
        ("search-health", cmd_search_health, "read-only site-level search health: trend, drop week, Google updates it coincides with, what is ruled out (data/search-health.json)"),
        ("gaps", cmd_gaps, "read-only: why each live commercial page has no Amazon link, and who acts (data/monetization-gaps.json)"),
        ("seo-drafts", cmd_seo_drafts, "read-only: title/description briefs with real queries for pages shown but rarely clicked (data/seo/drafts.csv)"),
        ("ga4-setup", cmd_ga4_setup, "register the affiliate_click parameters as GA4 custom dimensions so Amazon clicks are attributable (dry run unless --apply)"),
        ("incident-audit", cmd_incident_audit, "compare historical crawl and edit evidence without writes"),
        ("ga4-audit", cmd_ga4_audit, "read-only GA4 attribution audit per site: tags, streams, enhanced measurement, Amazon vs other clicks (data/ga4/audit.json)"),
        ("lift", cmd_lift,"measure clicks before and after each ledger edit at 7, 14 and 28 days (data/lift.json)"),
        ("resolve-short", cmd_resolve_short, "resolve amzn.to short links to their product and tracking ID (data/products/shortlinks.json)"),
        ("plan-new", cmd_plan_new, "plan product boxes for pages the reviewed plan does not cover (writes data/products/plan-auto.json)"),
        ("watchdog", cmd_watchdog, "say whether the weekly run is overdue (the daily job starts it when it is)"),
        ("purge", cmd_purge, "purge changed URLs from Cloudflare and verify the live page (dry run unless --apply)"),
        ("action-pack", cmd_action_pack, "write copy-paste fixes for non-WordPress sites and reviewed SEO copy to data/actionpacks/"),
        ("purge-queue", cmd_purge_queue, "queue saved pages for the gateway Worker's Cloudflare purge (data/purge-queue.json)"),
        ("withdraw", cmd_withdraw, "take the engine's product box off a page for good (dry run unless --apply)"),
        ("seo-copy", cmd_seo_copy, "put reviewed titles and meta descriptions from data/seo/copy.csv live on Yoast sites (dry run unless --apply)"),
        ("check-url", cmd_check_url, "exit non-zero unless URL is an https page on a site in sites.yaml"),
        ("vault", cmd_vault, "copy backups/ and private analytics to the access-controlled store (ACE_VAULT_URL); push, verify, restore, plan"),
        ("affiliates", cmd_affiliates, "other affiliate programs: --discover writes data/affiliates/inventory.json, --check tests each program's link"),
    ]:
        p = sub.add_parser(name, help=help_text)
        p.set_defaults(fn=fn)
        p.add_argument("--out", type=Path, default=Path("reports") / date.today().isoformat())
        p.add_argument("--site", action="append", help="limit to this domain (repeatable)")
        p.add_argument("--fixes", type=int, default=25, help="how many fix drafts to write")
        p.add_argument("--days", type=int, default=28, help="Search Console window")
        p.add_argument("--apply", action="store_true", help="fix/submit: really save changes or send URLs")
        p.add_argument("--limit", type=int, help="fix: stop after this many pages")
        p.add_argument("--site-out", type=Path, default=Path("dist"), help="site: folder to write the dashboard to")
        p.add_argument("--mirror", nargs="*", help="site: extra folders to receive a copy of the dashboard")
        p.add_argument("--only-with-login", action="store_true", help="fix: skip sites that have no WP_AUTH_<DOMAIN> variable")
        p.add_argument("--pause", type=float, default=0.5, help="fix: seconds to wait after each save (raise it for a slow site)")
        p.add_argument("--max-minutes", type=float, help="fix/refresh-boxes: stop taking new pages after this long, so the run can still commit")
        p.add_argument("--rebuild-boxes", action="store_true", help="fix: also rebuild product boxes that are already live")
        p.add_argument("--sources", help="pull: comma-separated subset of gsc,bing,ga4,inspect (default: all)")
        p.add_argument("--confirm-only", action="store_true", help="refresh-boxes: only renew Amazon's confirmation of unchanged boxes; save nothing")
        p.add_argument("--restore", action="store_true", help="integrity: put back boxes lost in another writer's rewrite (with --apply)")
    ia = sub.choices["incident-audit"]
    ia.add_argument("--before", help="baseline audit date, YYYY-MM-DD")
    ia.add_argument("--after", help="comparison audit date, YYYY-MM-DD (default latest)")
    ia.add_argument("--json", type=Path, help="optional local JSON diagnostic output")
    _ci_alert_flags(sub.choices)
    diag = sub.choices["index-diagnose"]
    diag.add_argument("--offline", action="store_true", help="read only existing GSC snapshots; no network")
    diag.add_argument("--sample", type=int, default=8, help="maximum live page probes per site (1..25)")
    diag.add_argument("--gsc-sample", type=int, default=3, help="fresh URL Inspection calls per site (0..10)")
    diag.add_argument("--cf-hours", type=int, default=24, help="Cloudflare event window in hours (1..168)")
    for name in ("audit", "run"):
        sub.choices[name].add_argument("--full-crawl", action="store_true", help=f"{name}: fetch every page, not only the ones that may have changed")
    rollback_parser = sub.choices["rollback"]
    rollback_parser.add_argument("--url", help="rollback: the post's public URL")
    rollback_parser.add_argument("--mutation", help="rollback: undo exactly this save (its mutation id, ace experiment ids)")
    rollback_parser.add_argument("--run", help="rollback: the run (report folder name) whose save to undo; default: the latest")
    sub.choices["associates"].add_argument("--from", dest="from_paths", action="append", type=Path, default=[],
                                           help="associates: an export file, a folder of them or a .zip from Associates Central to stage first (repeatable)")
    sub.choices["ledger"].add_argument("--backfill", action="store_true", help="add rows from reports/*/fix-log.csv and backups/")
    plan_new = sub.choices["plan-new"]
    plan_new.add_argument("--verify", action="store_true", help="plan-new: check with the Creators API (when credentials exist) that a product passes")
    plan_new.add_argument("--critic-report", type=Path, help="plan-new: also write the critic's review of the reviewed plan to this Markdown file")
    purge = sub.choices["purge"]
    purge.add_argument("--url", action="append", help="purge: a changed URL (repeatable)")
    purge.add_argument("--expect", help="purge: text the fresh page contains, e.g. the box's data-asins value")
    purge.add_argument("--json", type=Path, help="purge: also write the results and alerts to this file")
    purge.add_argument("--from-log", type=Path, help="purge: also purge every live_stale_cache page in this fix-log.csv")
    exp = sub.choices["experiment"]
    exp.add_argument("action", choices=("start", "stop", "report", "ids"), help="experiment: what to do")
    exp.add_argument("--fix", choices=("box", "affiliate_links"), help="experiment start: the fix to hold out")
    exp.add_argument("--share", type=float, default=0.2, help="experiment start: share of eligible pages held out (at most 0.5)")
    exp.add_argument("--id", help="experiment stop: the experiment id")
    seo = sub.choices["seo-copy"]
    seo.add_argument("--copy", type=Path, default=Path("data/seo/copy.csv"), help="seo-copy: the reviewed copy file")
    seo.add_argument("--rollback", action="store_true", help="seo-copy: restore the newest backup for --url")
    seo.add_argument("--audit-titles", action="store_true",
                     help="seo-copy: list the engine's title rewrites and which a YMYL/product page would now refuse (read-only)")
    seo.add_argument("--run", help="seo-copy: run id for backups and the ledger (default: today)")
    for name in ("fix", "submit", "withdraw", "purge-queue", "seo-copy"):
        sub.choices[name].add_argument("--url", action="append", help=f"{name}: only this page (repeatable)")
    sub.choices["withdraw"].add_argument("--requested-by", help="withdraw: who asked (default: $ACE_REQUESTED_BY)")
    queue = sub.choices["purge-queue"]
    queue.add_argument("--from-log", type=Path, help="purge-queue: queue every save in this fix-log")
    queue.add_argument("--expect", help="purge-queue: marker for --url pages (default: from the box registry)")
    queue.add_argument("--run", help="purge-queue: the run these saves belong to (default: the log's folder name)")
    queue.add_argument("--queue", type=Path, default=Path("data/purge-queue.json"))
    sub.choices["check-url"].add_argument("target", metavar="URL")
    vault_parser = sub.choices["vault"]
    vault_parser.add_argument("action", choices=["push", "verify", "restore", "plan"])
    vault_parser.add_argument("--path", action="append", help="vault: only this repository path (repeatable)")
    vault_parser.add_argument("--new", action="store_true", help="vault verify: check only entries without a verified date")
    affiliates_parser = sub.choices["affiliates"]
    affiliates_parser.add_argument("--discover", action="store_true", help="affiliates: write data/affiliates/inventory.json from the audit")
    affiliates_parser.add_argument("--check", action="store_true", help="affiliates: open each program's link; record active/dead in data/affiliates/inventory.json")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)  # progress shows up live in CI logs
    args.fn(config.load(args.config), args)


if __name__ == "__main__":
    main()
