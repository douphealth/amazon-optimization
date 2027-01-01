"""Apply the safe, mechanical fixes to WordPress and confirm each one on the live page.

What it will do, and nothing else:
  tags        add the site's tracking ID to untagged Amazon links; replace other IDs of the same account
  rel         add rel="sponsored nofollow" to Amazon links that lack it
  disclosure  add the "As an Amazon Associate" line to posts that have Amazon links and no disclosure
  blocked     point links to products listed in sites.yaml `blocked_asins` at an Amazon search
  box         add a product box near the top of pages that get Google traffic but link late
  affiliate_links  link the first unlinked mention of each of the owner's other affiliate programs
              allowed on the site (data/affiliates/programs.yaml, ace/affiliates.py; at most 3 programs
              per post), and add a general affiliate statement when the post has none
  affiliate_rel  add rel="sponsored nofollow noopener" to other affiliate program and network links
              (ClickBank hoplinks included) that lack "sponsored"
  affiliate_retired  (runs with affiliate_links) take the owner's own links to a program the owner
              retired (programs.yaml `status: retired`) out of the post: the <a> is unwrapped, its
              text kept exactly; someone else's link to the program and a plain link to its site stay;
              a core button keeps its <a> without the link; a link in a block another plugin owns,
              or one the owner put back with `ace rollback`, stays
  expand_short  (optional, not in auto_fix) replace a resolved amzn.to link with the full Amazon link
              carrying the same tracking ID, only when that ID is the site's own (ace/shortlinks.py)

Safety: dry run unless apply=True; only the post body is edited; the previous body is saved to
backups/ and WordPress keeps it as a revision; every save keeps the post's modified date through the
AEO helper, or waits where the helper cannot keep it (none of these fixes is a content change; see
ace/quiet.py, which also caps box refreshes per site and day), except deadline work (product content
Amazon's 24-hour rule forces, a box taken down, compliance fixes), which goes out and reports the moved
date; a post is skipped if the edit would shrink it by
more than 10%; after saving, the page visitors get is fetched again and re-audited (and a
cache-busted copy when visitors do not see the change yet: see ace/verification.py). Backups never
hold the engine's product box (Amazon names and images), only a marker with its ASINs; what was
saved is fingerprinted in data/products/saved-fingerprints.json for `ace rollback`. Every save is
appended to the edit ledger (data/edits.csv, see ace/ledger.py).
"""
from __future__ import annotations

import csv
import os
import re
import time
from contextlib import contextmanager
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from . import affiliates, crawl, experiment, fixes, guard as sitegate, htmlscan, integrity, journal, ledger, locks, products, quiet, safeio, saves, shortlinks, transform, verification
from .config import Config, norm_url
from .page import AFFILIATE_NOTICE
from .score import Row, has_demand, index_blocker, page_issues
from .wp import KeepModifiedUnavailable, NoAccess, WordPress, auth_for

FIXES = ("tags", "rel", "disclosure", "blocked", "box", "affiliate_links", "affiliate_rel")
# What a single-page dashboard action (remove-box: ace withdraw; rebuild-box: ace fix --url) may
# change: the box and the Amazon disclosure it may leave behind. Affiliate edits stay in the weekly run.
BOX_FIXES = frozenset({"box", "disclosure"})
# The audit issues each fix is expected to clear on the live page (defined in ace/dashdata.py so
# ace/site.py stays stdlib-only and re-exported here).
from .dashdata import CLEARS, NOT_PLACED
# Fixes that run whenever another one is in sites.yaml auto_fix (and when listed themselves).
RIDES_WITH = {"affiliate_retired": "affiliate_links"}


@dataclass
class Action:
    row: Row
    fixes: list[str]
    status: str = "planned"
    detail: str = ""
    post_id: int | None = None
    remaining: list[str] = field(default_factory=list)
    products: list = field(default_factory=list)  # what the product box holds, when it was built
    linked: list = field(default_factory=list)    # affiliate programs whose mention was linked (Program)
    unlinked: list = field(default_factory=list)  # retired programs whose owner links were taken out (Program)
    programs: list | None = field(default=None, repr=False)  # the affiliate programs plan() used
    skip: set = field(default_factory=set)        # programs never to link again on this page (opt-outs)
    kept: set = field(default_factory=set)        # retired programs whose removal the owner rolled back here
    value: object = None                          # value.Value: expected incremental clicks/profit per minute
    new: set = field(default_factory=set)         # fixes that put new content on the page (NEW_CONTENT): the site guard may hold them
    held: list = field(default_factory=list)      # "fix:status" the site guard held back this run (ace/guard.py)


COMPLIANCE = {"rel", "disclosure", "blocked", "affiliate_rel", "affiliate_retired"}
# The change counts compliance fixes make (transform_post): saves that carry one never wait for the helper.
COMPLIANCE_KEYS = ("rel_added", "disclosure_added", "blocked_links_repointed", "affiliate_rel_added",
                   "affiliate_links_removed")


def _deadline_fix(fix: str, box_deadline: bool) -> bool:
    """Work no lease, pause or unknown coordination may hold: a compliance fix (the Associates operating
    agreement), or the box when Amazon's 24-hour limit forces it now or the owner withdrew it (`ace withdraw`).
    Everything else is optional and waits."""
    return fix in COMPLIANCE or (fix == "box" and box_deadline)


# New automatic content: a product box placed on a page without one, an affiliate link inserted. The
HELD_LOCKED = "held_locked_by_another_engine"      # ace/locks.py: another engine holds the page's lock
LINKS_AT_RISK = "aborted_would_lose_affiliate_links"  # link_losses: an unexplained loss or re-tag of the article's Amazon links
HELD_COORDINATION = "held_coordination_unknown"  # ace/coord.py: the AEO engine's state for the site is unknown
HELD_LEASED = "held_leased_by_another_engine"    # data/evidence/leases or an AEO save in the last 3 days (ace/coord.py)
HELD_PAUSED = "held_edits_paused"  # sites.yaml edits_paused: the owner gave the site's posts to another engine for now
TAG_UNCONFIRMED = "held_tracking_id_unconfirmed"  # the tags fix: the target ID is not confirmed as registered
ROUTED_INDEX = "routed_to_index_engine"  # no new box: the page cannot be indexed as it stands (score.index_blocker)
CHANGED_DURING_RUN = "skipped_post_changed_during_run"  # the body changed between our read and our save
CONCURRENT_EDIT_RESTORED = "restored_concurrent_edit"  # a newer edit landed between our re-read and our save: put back
JOURNAL_HELD = "held_write_journal_unresolved"  # an earlier write to this post has no known outcome yet
# site guard (data/guard.json) may pause or cap these; never a compliance fix or the upkeep of a box.
NEW_CONTENT = {"box", "affiliate_links"}


def priority(action) -> tuple:
    """Sort key: compliance fixes first, then expected incremental value per minute (ace/value.py),
    then score and visitors (ties, and actions planned without a value)."""
    per_minute = action.value.per_minute if getattr(action, "value", None) is not None else 0.0
    return (not set(action.fixes) & COMPLIANCE, -per_minute, -(action.row.score or 0), -(action.row.visits or 0))


def annotate(actions, rows, lift_path=None, epc: dict | None = None, cfg=None) -> None:
    """Give each action its expected value (ace/value.py) from the rows, data/lift.json and, with `cfg`,
    the current Associates earnings per click (dollars only where revenue is measured)."""
    import json
    from pathlib import Path
    from . import value
    path = Path(lift_path or "data/lift.json")
    try:
        lift = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    except ValueError:
        lift = None
    uplift, risk = value.evidence(lift)
    from . import data as _data
    telemetry = {d: _data.amazon_click_telemetry(d) for d in {a.row.site.domain for a in actions}}
    rates = value.site_rates(rows, telemetry)
    if epc is None and cfg is not None:
        from . import data
        try:
            from . import reconcile
            epc = value.smoothed_epc(data.load_associates(write=False),
                                     {d: sorted(t) for d, t in reconcile.site_tags_for(cfg).items()},
                                     require_complete=True)
        except Exception as exc:  # the ordering must never fail on an unreadable export: clicks are the unit then
            print(f"Associates EPC not used ({exc}): actions are ranked by expected clicks")
            epc = None
    weights = value.epc_weights(epc or {})
    for a in actions:
        d = a.row.site.domain
        a.value = value.estimate(a.row, a.fixes, rates.get(d, 0.0), (epc or {}).get(d), uplift, risk,
                                 telemetry=telemetry.get(d, "missing"), weight=weights.get(d, 1.0))


def plan(cfg: Config, rows: list[Row], sites: list[str] | None = None, picker=None, programs=None,
         only=None, inventory=None, leases: dict | None = None, guard=None, experiments: list | None = None,
         exposures: list | None = None, no_product: dict | None = None,
         coordination: dict[str, str] | None = None, *, cap_in_run: bool = False,
         registered: set[str] | None = None, paused: dict[str, str] | None = None) -> list[Action]:
    """Decide which fixes each audited page needs. Reads only the audit (and the product plan),
    not WordPress or Amazon.

    Affiliate links are planned for pages whose site has active programs allowed on it and whose
    audit found a mention to link; affiliate rel for pages with an affiliate link lacking "sponsored";
    affiliate_retired for pages on a retired program's sites that carry the owner's link to it, as the
    audit saw the page or the affiliate inventory lists it (`inventory`, default
    data/affiliates/inventory.json). The fixer reads the post body before it changes anything.

    With a product picker (Creators API credentials set), a page gets a product box when its
    product plan says so, when it links Amazon products late in the article, or when it already
    carries a generated box (kept current: dead products replaced, old text boxes upgraded).

    `only`: when given, only these fixes are planned (an allow-list on top of cfg.auto_fix).

    `leases` ({url: lease}, default data/evidence/leases/*.json of the other engines, see
    ace/evidence.py): a page another engine is changing or measuring gets no optional save until the lease
    ends (HELD_LEASED; audit 2026-12-17: 16 gearuptofit.com posts were saved by both engines within 3 days
    after 12-11, 15 of them by ACE after AEO, all daily box refreshes). Deadline work never waits for a
    lease (`_deadline_fix`): compliance fixes (COMPLIANCE: the Associates operating agreement), a box
    Amazon's 24-hour limit on product content forces now (the fallback box, picker.deadline) and the
    owner's `ace withdraw`. They still take the shared URL lock and re-read the post before saving.

    `guard`: data/guard.json (ace/guard.py): new boxes and affiliate links are held on a site whose
    breaker is open, and capped per run while their cohort has no control-adjusted verdict.

    `coordination` ({domain: why}, ace/coord.py `unknown_sites`): sites whose coordination state with
    the AEO engine is unknown (its file missing, invalid or stale). Every page there is treated as
    leased: everything but deadline work (as for a lease) is held with HELD_COORDINATION. Fail closed.

    `paused` ({domain: why}, config.paused): sites where the owner paused this engine's optional
    edits (`edits_paused` in sites.yaml). The same rule: deadline work only, the rest held with HELD_PAUSED.

    `registered`: the tracking IDs confirmed as registered to the account (associates.registered_tags;
    default: from data/associates/summary.json and sites.yaml tracking_ids_verified). The `tags` fix
    re-tags links only to a confirmed ID; otherwise it is held with TAG_UNCONFIRMED."""
    from . import evidence
    leases = evidence.load_leases() if leases is None else leases
    # Randomized holdouts (ace/experiment.py): none unless the owner started an experiment.
    from datetime import date as _date
    experiments = experiment.running(experiment.load(), _date.today()) if experiments is None else experiments
    exposures = [] if exposures is None else exposures
    held_out = 0
    # Pages the box step recently found no product for (products.NO_PRODUCT): not searched again yet.
    no_product = (products.load_no_product() if picker is not None else {}) if no_product is None else no_product
    today = _date.today().isoformat()
    no_product_skipped = 0
    leased = 0
    routed: Counter = Counter()
    tag_held: list = []
    programs = affiliates.usable_programs() if programs is None else programs
    inv = affiliates.load_inventory() if inventory is None else inventory
    listed = affiliates.retired_pages(inv, programs) if any(p.status == "retired" for p in programs) else {}
    render_removed = {norm_url(u): set(names) for u, names in ((inv or {}).get("removed_at_render") or {}).items()
                      if isinstance(names, list) and names}
    actions = []
    for row in rows:
        if row.page.status != 200 or row.page.error or (sites and row.site.domain not in sites) or not row.site.wordpress:
            continue
        if row.page.final_url and norm_url(row.page.final_url) != norm_url(row.page.url):
            continue  # a redirect: WordPress has no post at the old URL; the target is planned under its own
        if row.site.skip_fix and re.search(row.site.skip_fix, urlsplit(row.page.url).path):
            continue
        issues, wanted = set(row.issues), []
        if row.site.tags and issues & CLEARS["tags"] and ("tags" in cfg.auto_fix or (only and "tags" in only)):
            if registered is None:
                from . import associates
                registered = associates.registered_tags(associates.load_summary(), cfg)
            unconfirmed = [t for t in row.site.tags if t not in registered]
            if unconfirmed:  # a link moved to an ID Amazon may not credit would lose its commission
                tag_held.append((row, unconfirmed))
            else:
                wanted.append("tags")
        for name in ("rel", "disclosure", "blocked"):
            if issues & CLEARS[name]:
                wanted.append(name)
        if "short_link" in issues:
            wanted.append("expand_short")  # only when listed in auto_fix (it is not by default)
        if (issues & CLEARS["affiliate_links"] and any(p.allowed_on(row.site.domain) for p in programs)
                and not affiliates.utility_page(row.page.url)):
            mentions = set(getattr(row.page, "mentions", None) or [])
            blocked_render = render_removed.get(norm_url(row.page.url), set())
            if not mentions or not mentions <= blocked_render:
                wanted.append("affiliate_links")
        if issues & CLEARS["affiliate_rel"]:
            wanted.append("affiliate_rel")
        if listed.get(norm_url(row.page.url)) or affiliates.retired_links(
                (l.get("href", "") for l in row.page.affiliate_links or []), programs, row.site.domain):
            wanted.append("affiliate_retired")
        clicks = row.visits  # real visitors from any source, not only Google
        late = issues & {"first_link_late", "first_link_very_late"}
        # A new box only where it can be seen: an unindexed page nobody visits earns nothing from one,
        # and every box costs a daily Creators API check. Existing and hand-made boxes are unaffected.
        wanted_demand = not cfg.box_needs_demand or has_demand(row)
        new_box = False  # a generated box on a page that has none: new content (a hand-written box is the owner's)
        if fixes.curated(row):
            wanted.append("box")
        elif picker is not None:
            own = any(l.kind == "product" for l in row.page.content_links)
            fresh = row.page.url not in picker.known  # registered boxes are kept current by refresh-boxes
            if picker.withdrawn(row.page.url) and row.page.url in picker.registered:
                wanted.append("box")  # the plan took this box back: the box step removes the engine's box
            elif fresh and products.no_product_hold(no_product, row.page.url, row.page.h1 or row.page.title, today):
                no_product_skipped += 1
            elif fresh and (row.page.has_box or (wanted_demand and (picker.wants_box(row.page.url, row.page.h1 or row.page.title)
                                                                    or (late and own and clicks >= cfg.box_min_clicks)))):
                wanted.append("box")
                new_box = not row.page.has_box
        elif late and wanted_demand and clicks >= cfg.box_min_clicks and fixes.box(row, cfg.blocked_asins, cfg.account_tag_prefix):
            wanted.append("box")
            new_box = not row.page.has_box
        wanted = [f for f in wanted if (f in cfg.auto_fix or RIDES_WITH.get(f) in cfg.auto_fix) and (only is None or f in only)]
        lease = leases.get(norm_url(row.page.url))
        # Amazon's 24-hour product content compliance degradation (fallback box) must not wait on leases.
        # ... nor may a rebuild that rule forces now (picker.deadline: the box shows a product that is gone,
        # blocked, renamed or has a broken image). The shared URL lock and the re-read still guard the save.
        is_fallback = picker is not None and (row.page.url in getattr(picker, "fallback", {})
                                              or row.page.url in (getattr(picker, "deadline", None) or ()))
        # The owner's `ace withdraw`: the plan took the engine's box back, and the box step takes it down.
        withdrawn = (picker is not None and row.page.url in (getattr(picker, "registered", None) or ())
                     and bool(getattr(picker, "withdrawn", lambda u: False)(row.page.url)))
        must = lambda f: _deadline_fix(f, is_fallback or withdrawn)
        held_lease: list[str] = []
        if lease and (evidence.blocks(lease, "content") or evidence.blocks(lease, "links")):
            # Only optional work waits for another engine's lease; deadline work never does.
            held_lease = [f for f in wanted if not must(f)]
            wanted = [f for f in wanted if must(f)]
            leased += bool(held_lease)
            if held_lease and not wanted:
                actions.append(Action(row=row, fixes=[], programs=programs, held=[f"{f}:{HELD_LEASED}" for f in held_lease],
                                      status=HELD_LEASED, detail=f"leased by {lease.get('engine', '?')} until "
                                      f"{lease.get('until', '?')}: {lease.get('reason', '')}".rstrip(": ")))
                continue
        held_index = []
        if new_box and "box" in wanted:  # a box earns from search only where Google can index the page
            blocker = index_blocker(row)
            if blocker:
                wanted.remove("box")
                new_box = False
                held_index = [f"box:{ROUTED_INDEX}"]
                routed[blocker] += 1
                if not wanted:
                    actions.append(Action(row=row, fixes=[], programs=programs, held=held_index, status=ROUTED_INDEX,
                                          detail=f"{blocker}: see data/evidence/index-opportunities.csv"))
                    continue
        held_pause = []
        if paused and row.site.domain in paused:  # the owner's pause: compliance and Amazon's deadline only
            held_pause = [f for f in wanted if not must(f)]
            wanted = [f for f in wanted if must(f)]
            held_index += [f"{f}:{HELD_PAUSED}" for f in held_pause]
            if held_pause and not wanted:
                actions.append(Action(row=row, fixes=[], programs=programs, held=held_index, status=HELD_PAUSED,
                                      detail=paused[row.site.domain]))
                continue
        held_coord = []
        if coordination and row.site.domain in coordination:  # unknown is not "no claims": every page is leased
            held_coord = [f for f in wanted if not must(f)]
            wanted = [f for f in wanted if must(f)]
            if held_coord and not wanted:
                actions.append(Action(row=row, fixes=[], programs=programs, held=[f"{f}:{HELD_COORDINATION}" for f in held_coord],
                                      status=HELD_COORDINATION, detail=coordination[row.site.domain]))
                continue
        if wanted:
            new = {f for f in wanted if f == "affiliate_links" or (f == "box" and new_box)}
            actions.append(Action(row=row, fixes=wanted, programs=programs, new=new,
                                  held=[f"{f}:{HELD_LEASED}" for f in held_lease] + held_index
                                  + [f"{f}:{HELD_COORDINATION}" for f in held_coord]))
    annotate(actions, rows, cfg=cfg)
    actions.sort(key=priority)
    if guard is not None:  # site circuit breakers and bounded expansion, in this priority order
        sitegate.hold(actions, guard, cap=not cap_in_run)
    # Assign randomized holdouts AFTER open/no-evidence guard checks so unexecutable sites never pollute exposures.
    if experiments:
        kept_actions = []
        for a in actions:
            if a.fixes and a.new:
                before = len(a.fixes)
                a.fixes, seen = experiment.split(experiments, a.row.site.domain, a.row.page.url, a.fixes, set(a.new))
                a.new &= set(a.fixes)
                exposures.extend(seen)
                held_out += len(a.fixes) < before
                if not a.fixes and not a.held:
                    continue
            kept_actions.append(a)
        actions = kept_actions
    if held_out:
        print(f"{held_out} page(s) held out by a running experiment (data/experiments.json)")
    if no_product_skipped:
        print(f"{no_product_skipped} page(s) skipped: no product found, or a hand-written box, in the last {products.NO_PRODUCT_DAYS} days "
              f"and their title is unchanged ({products.NO_PRODUCT})")
    for domain, why in sorted((coordination or {}).items()):
        held_n = sum(1 for a in actions if a.row.site.domain == domain and any(h.endswith(HELD_COORDINATION) for h in a.held))
        print(f"coordination unknown on {domain} ({why}): {held_n} page(s) held (compliance fixes, boxes Amazon's "
              "24-hour limit forces and withdrawn boxes still go out)")
    for domain, why in sorted((paused or {}).items()):
        held_n = sum(1 for a in actions if a.row.site.domain == domain and any(h.endswith(HELD_PAUSED) for h in a.held))
        print(f"{domain}: {why}: {held_n} page(s) held (compliance fixes, boxes Amazon's 24-hour limit forces and "
              "withdrawn boxes still go out)")
    if tag_held:
        ids = sorted({t for _, ts in tag_held for t in ts})
        print(f"{len(tag_held)} page(s): tracking IDs left as they are, {', '.join(ids)} not confirmed as registered "
              f"(import an Associates export that lists it, or record it under tracking_ids_verified in sites.yaml)")
    if routed:
        print(f"{sum(routed.values())} page(s) get no new box: Google cannot index them as they stand "
              f"({', '.join(f'{k} {v}' for k, v in sorted(routed.items()))}); routed to the Index Engine")
    if leased:
        print(f"{leased} page(s) leased by another engine (data/evidence/leases, AEO saves): held until the lease ends")
    return actions


def amazon_inventory(html: str) -> tuple[int, Counter, Counter]:
    """(Amazon links, product ASINs, tracking IDs) of every Amazon link in `html`, short links included."""
    n, asins, tags = 0, Counter[str](), Counter[str]()
    for tag in htmlscan.start_tags(html, "a"):
        found = transform._amazon_link(tag, allow_short=True)
        if not found:
            continue
        link = found[1]
        n += 1
        if link.asin:
            asins[link.asin.upper()] += 1
        if link.kind != "short":
            tags[link.tag] += 1
    return n, asins, tags


def link_losses(before: str, after: str, fixes, allowed_tags: set[str], blocked: dict | None = None) -> list[str]:
    """What an edit would do to the article's Amazon links that no planned fix explains (the engine's
    own box is left out of both sides by the caller). Allowed: links added; a blocked product's link
    turned into a search ("blocked"); a short link expanded; a link re-tagged to one of the site's own
    tracking IDs. Anything else (a link gone, an ASIN gone, a tag the site does not own, an untagged
    link) is returned as a reason, and the edit is not saved."""
    n0, asins0, tags0 = amazon_inventory(before)
    n1, asins1, tags1 = amazon_inventory(after)
    out = []
    if n1 < n0:
        out.append(f"remove {n0 - n1} of {n0} Amazon link(s)")
    gone = asins0 - asins1
    unexplained = [a for a in gone if not ("blocked" in fixes and a in {k.upper() for k in (blocked or {})})]
    if unexplained:
        out.append("drop ASIN(s) " + ", ".join(sorted(unexplained)[:5]))
    foreign = sorted(t for t in (tags1 - tags0) if t not in allowed_tags)
    if foreign:
        out.append("introduce tracking ID(s) " + ", ".join(repr(t) for t in foreign))
    return out


def _needs_disclosure(html: str) -> bool:
    """True when the post links Amazon and no affiliate statement a reader can see remains."""
    links = any(transform._amazon_link(tag, allow_short=True) for tag in htmlscan.start_tags(html, "a"))
    return links and not AFFILIATE_NOTICE.search(htmlscan.visible_text(html))


# Why a planned box was not placed (imported from ace/dashdata.py as NOT_PLACED).
_PROBE_BOX = f'<div class="{transform.BOX_CLASS}"></div>'


def _not_placed(html: str, probe: bool = False) -> dict[str, int]:
    """{reason: 1} when a box cannot go into this post: it already holds a box the engine does not
    own (a hand-written one), or it has no safe place for one (no intro paragraph before the first H2,
    or that spot is inside a comment). `probe`: test the post with an empty box first, so the caller
    can skip the product search; {} when a box would fit or the engine's own box is already there."""
    if transform.find_box(html):
        return {}
    if transform.BOX_CLASS in html:
        return {"hand_box_present": 1}
    if probe and transform.insert_box(html, _PROBE_BOX)[1]:
        return {}
    return {"box_no_safe_place": 1}


def transform_post(cfg: Config, action: Action, raw: str, picker=None, programs=None) -> tuple[str, Counter]:
    """Run the planned edits over a post body."""
    site, counts, html = action.row.site, Counter(), raw
    if programs is None:
        programs = action.programs if action.programs is not None else affiliates.usable_programs()
    site_tag = site.tags[0] if site.tags else ""
    if "expand_short" in action.fixes:
        html, counts["short_links_expanded"], counts["short_links_left"] = shortlinks.expand(
            html, site.tags, cfg.marketplace, prefix=cfg.account_tag_prefix, stats=counts)
    if "blocked" in action.fixes:
        html, counts["blocked_links_repointed"], counts["blocked_links_left_for_review"] = (
            transform.replace_blocked(html, cfg.blocked_asins, cfg.marketplace, site_tag or cfg.default_tag, stats=counts))
    if "tags" in action.fixes and site_tag:
        html, counts["tags_fixed"] = transform.fix_tags(html, site_tag, site.tags, cfg.account_tag_prefix, stats=counts)
    if "rel" in action.fixes:
        html, counts["rel_added"] = transform.fix_rel(html, stats=counts)
    if "box" in action.fixes:
        curated = fixes.curated(action.row)
        if picker is not None and action.row.page.url in getattr(picker, "fallback", {}):
            # Expiry work has priority over curated replacements; never add a box on this path.
            if 'data-ace-box="' in transform.find_box(html):
                html, counts["box_fallback"] = transform.replace_box(html, picker.fallback[action.row.page.url])
            else:
                counts["box_removed_by_editor_left_out"] = 1
        elif curated:
            html, counts["box_added"] = transform.insert_box(html, curated)
            counts.update({} if counts["box_added"] else _not_placed(html))
        elif picker is not None and not (site_tag or cfg.default_tag):
            counts["no_tracking_id"] = 1  # never place an untagged box
        elif picker is not None:
            # The article's own products, not the ones the engine's box already shows (those are re-picked).
            url, title = action.row.page.url, action.row.page.h1 or action.row.page.title
            current = transform.find_box(html)
            withdrawn = picker.withdrawn(url)
            editor_removed = url in picker.left_out or (url in picker.registered and not transform.find_box(html, any_box=True))
            # A page with no engine box where none can go: say why, and spend no product searches on it.
            unplaceable = {} if current or editor_removed or withdrawn else _not_placed(html, probe=True)
            box, chosen = ("", []) if editor_removed or withdrawn or unplaceable else picker.box(
                url, products.own_asins(transform.remove_box(html)[0]), site_tag or cfg.default_tag, site.name, title)
            if withdrawn:
                if current and 'data-ace-box="' in current:  # only ever the engine's own product box
                    html, _ = transform.remove_box(html)
                    counts["box_withdrawn_by_plan"] = 1
                chosen, box = [], ""
            elif editor_removed:
                counts["box_removed_by_editor_left_out"] = 1  # someone took the box out: respect that
                chosen, box = [], ""
                picker.left_out.add(url)
            elif unplaceable:
                counts.update(unplaceable)
                chosen, box = [], ""
            elif picker.failed:
                counts["amazon_unavailable_left_as_is"] = 1  # never trade a good box for one built during an outage
            elif box and current:
                html, counts["box_updated"] = transform.replace_box(html, box)
                action.products = chosen
            elif box and not transform.find_box(html, any_box=True):
                html, counts["box_added"] = transform.insert_box(html, box)
                action.products = chosen if counts["box_added"] else []
                counts.update({} if counts["box_added"] else _not_placed(html))
            elif not box and current and 'data-ace-box="' in current:
                html, _ = transform.remove_box(html)  # every product is gone: no box beats dead links
                counts["box_removed_no_product"] = 1
            elif not box and current:
                counts["old_box_kept_no_product"] = 1  # an old box also links Amazon searches: keep it
            elif not box and picker.wants_box(url, title):
                counts["no_matching_product"] = 1
        else:
            box = fixes.box(action.row, cfg.blocked_asins, cfg.account_tag_prefix) or ""
            html, counts["box_added"] = transform.insert_box(html, box)
            counts.update({} if counts["box_added"] or not box else _not_placed(html))
    if (counts["box_removed_no_product"] or counts["box_withdrawn_by_plan"]) and "disclosure" not in action.fixes and _needs_disclosure(html):
        # The removed box carried the page's only Amazon disclosure, and the post still links Amazon.
        if "disclosure" in cfg.auto_fix:
            action.fixes.append("disclosure")
        else:
            counts["disclosure_needed"] = 1
    if "disclosure" in action.fixes:
        html, counts["disclosure_added"] = transform.add_disclosure(html, site.name)
    if "affiliate_retired" in action.fixes:
        html, action.unlinked, counts["affiliate_links_removed"] = affiliates.unlink_retired(
            html, programs, site.domain, skip=action.kept, stats=counts)
    if "affiliate_links" in action.fixes:
        html, action.linked = affiliates.link_mentions(html, programs, site.domain, skip=action.skip)
        counts["affiliate_links_added"] = len(action.linked)
        if action.linked:  # a post that now carries affiliate links says so, once, before the first of them
            html, added = transform.add_affiliate_disclosure(html, site.name, before=affiliates.first_added(html, action.linked))
            counts["disclosure_added"] += added
    if "affiliate_rel" in action.fixes:
        html, counts["affiliate_rel_added"] = transform.fix_affiliate_rel(html, programs, stats=counts)
    return html, +counts


def run(
    cfg: Config, rows: list[Row], out: Path, apply: bool = False, sites: list[str] | None = None,
    limit: int | None = None, backups: Path = Path("backups"), pause: float = 0.5,
    require_login: bool = False,
    wp_factory=WordPress, verify=verification.live_page, log=print, picker=None, registry: Path | None = None,
    max_minutes: float | None = None, fingerprints: Path | None = None, edits: Path | None = None,
    programs=None, skip: Path | None = None, only=None, inventory=None, guard=None, leases: dict | None = None,
    locker=None, experiments: list | None = None, experiments_log: Path | None = None,
    coordination: dict[str, str] | None = None, journal_path: Path | None = None,
    paused: dict[str, str] | None = None, refresh: "quiet.RefreshPolicy | None" = None,
) -> list[Action]:
    """Plan, apply and verify the fixes. With `edits` (the ledger, data/edits.csv), every save is
    appended to it, one row per kind of change. `programs`: the affiliate programs (default:
    data/affiliates/programs.yaml). `skip`: the affiliate opt-outs (default: affiliates/skip.json
    beside the ledger). A program link the ledger says the engine added and the post no longer has
    (an editor took it out, or a rollback undid it) is recorded there and never linked again.
    `only`: an allow-list of fixes (single-page actions pass BOX_FIXES). `inventory`: the affiliate
    inventory plan() reads (default data/affiliates/inventory.json). `guard`: data/guard.json for plan().
    `refresh` (ace/quiet.py RefreshPolicy): the day's cap on box refresh saves per site; a refresh Amazon's
    24-hour rule forces (picker.fallback, picker.deadline) is never capped but counts. None: no cap (a page
    the owner named). Every save asks to keep the modified date (ace/quiet.py)."""
    programs = affiliates.usable_programs() if programs is None else programs
    skip = skip or (edits.parent / "affiliates" / "skip.json" if edits is not None else None)
    history: list | None = None  # the ledger's rows, read once, when a page needs them
    exposed: list = []
    plan_rows = [r for r in rows if auth_for(r.site.domain)] if require_login else rows
    actions = plan(cfg, plan_rows, sites, picker, programs, only=only, inventory=inventory, guard=guard, leases=leases,
                   experiments=experiments, exposures=exposed, coordination=coordination, cap_in_run=True, paused=paused,
                   no_product=(products.load_no_product(registry.parent / products.NO_PRODUCT.name)
                               if registry is not None and picker is not None else None))
    if apply and exposed:  # first exposure per page and experiment, intention to treat
        from datetime import date as _date
        experiment.record(exposed, _date.today(), out.name, experiments_log or experiment.EXPOSURES)
    if limit:
        # Count `limit` against active (executable) actions so already-held pages never crowd them out.
        kept_lim, active_seen = [], 0
        for a in actions:
            if not a.fixes:
                kept_lim.append(a)
            elif active_seen < limit:
                kept_lim.append(a)
                active_seen += 1
        actions = kept_lim
    # A fragile server gets its edits spread over several runs. The cap counts real saves (or, in a
    # dry run, would-be saves): pages that turn out to need nothing must not use it up every run.
    per_site: Counter = Counter()
    expansion_used: Counter = Counter()
    expansion_limit = int((guard or {}).get("expansion_cap") or sitegate.EXPANSION_CAP)
    clients: dict[str, WordPress] = {}
    locked_sites: set[str] = set()
    refused: dict[str, str] = {}  # site -> how it refused the login or the save (wp.NoAccess)
    errors_in_a_row: Counter = Counter()
    # 0 (or less) minutes left means no time: start no page. None means no budget.
    deadline = time.monotonic() + max_minutes * 60 if max_minutes is not None else None
    fingerprint_file = fingerprints or backups.parent / saves.SAVED
    if apply:  # a damaged fingerprint file stops the run before its first live save, not after it
        saves.check(fingerprint_file)
    untracked = False  # the fingerprint file became unreadable mid-run: make no further saves
    # The write journal (ace/journal.py): data/write-journal.jsonl beside backups/.
    journal_file = journal_path or backups.parent / journal.JOURNAL
    reconciled: set[str] = set()  # sites whose pending intents this run has resolved
    journal_hold: set = set()     # (site, post id) whose earlier write is unresolved or diverged
    no_store = locks.write_blocked(apply, locker)
    if no_store:
        log(f"LIVE WRITES HELD: {locks.NO_STORE_DETAIL}")
    logged: set[str] = set()  # pages whose fix-log row this run wrote as soon as the save went live
    dates: dict[str, dict] = {}  # per site: can saves keep the modified date (ace/quiet.py), and what happened
    movers_file = backups.parent / quiet.MOVERS   # posts whose date moved although the helper kept it elsewhere
    movers = quiet.load_movers(movers_file)
    for action in actions:
        site, url = action.row.site, action.row.page.url
        if not action.fixes:  # all held by the site guard (plan): its status says why
            continue
        if guard is not None:  # enforce EXPANSION_CAP on real/would-be saves so unplaceable pages never starve slots
            for fix in [f for f in action.fixes if f in action.new]:
                if sitegate.expansion_capped(guard, site, fix) and expansion_used[(site.domain, fix)] >= expansion_limit:
                    action.fixes.remove(fix)
                    action.new.discard(fix)
                    action.held.append(f"{fix}:{sitegate.HELD_CAP}")
            if not action.fixes:
                action.status = sitegate.HELD_CAP
                continue
        if untracked:
            action.status = "left_for_next_run_fingerprints_unreadable"
            continue
        # A box going to the fallback (its Amazon content is past or at its 24-hour limit) is a deadline,
        # not an expansion: a fragile server's per-run cap spreads other edits, never this one.
        deadline_work = picker is not None and url in (getattr(picker, "fallback", None) or {})
        # A box refresh (the page shows a box already): at most the day's cap per site, unless Amazon's
        # 24-hour rule forces it now (ace/quiet.py). Forced ones still count against the cap.
        refresh_box = refresh is not None and "box" in action.fixes and "box" not in action.new and action.row.page.has_box
        forced = deadline_work or (picker is not None and url in (getattr(picker, "deadline", None) or ()))
        # Undoing the engine's own recent fallback is not a new change: outside the cap, still counted (the
        # lease check above already applied: picker.undo never jumps a lease the way picker.deadline does).
        undoing = picker is not None and url in (getattr(picker, "undo", None) or ())
        if refresh_box and not forced and not undoing and not refresh.allows(site.domain):
            action.fixes.remove("box")
            action.held.append(f"box:{quiet.HELD_REFRESH_CAP}")
            refresh_box = False
            if not action.fixes:
                action.status, action.detail = quiet.HELD_REFRESH_CAP, refresh.why(site.domain)
                continue
        if site.max_fixes_per_run and per_site[site.domain] >= site.max_fixes_per_run and not deadline_work:
            action.status = "left_for_next_run_site_limit"
            continue
        if deadline is not None and time.monotonic() >= deadline:
            action.status = "left_for_next_run_time_budget"  # stop cleanly so the run can still commit its work
            continue
        if site.domain in locked_sites:
            action.status = "no_access" if errors_in_a_row[site.domain] < 5 else "site_unavailable"
            if site.domain in refused:
                action.detail = f"not tried: the site already refused this run ({refused[site.domain]})"
            continue
        wp = clients.setdefault(site.domain, wp_factory(site.domain, site.user_agent))
        if apply and not no_store and site.domain not in reconciled:
            reconciled.add(site.domain)
            journal_hold |= _reconcile_journal(journal_file, site.domain, wp, log)
        try:
            post = wp.find(url, action.row.page.h1 or action.row.page.title)
            if post is None:
                action.status = "not_in_wordpress"
                continue
            action.post_id = post["id"]
            mine = programs if action.programs is None else action.programs
            if "affiliate_links" in action.fixes and skip is not None:
                action.skip |= affiliates.skipped(url, skip)
                if history is None:
                    history = ledger.load(edits) if edits is not None else []
                gone = [n for n in affiliates.removed_links(history, url, post["raw"], mine) if n not in action.skip]
                if gone:  # someone took out a link the engine added: never put it back
                    action.skip |= set(gone)
                    if apply:
                        affiliates.add_skip(skip, url, gone, "engine link removed from the post")
                    log(f"[{site.domain}] {url}: affiliate link{'s' if len(gone) > 1 else ''} to {', '.join(gone)} removed since "
                        "the engine added it: not linked again")
            if "affiliate_links" in action.fixes and not affiliates.would_link(post["raw"], mine, site.domain, skip=action.skip):
                # The live page names a program, but the post body holds no mention the fix may link
                # (it sits in a shortcode, a block another plugin owns ...), or only programs opted out
                # on this page: drop the fix, say so.
                action.fixes.remove("affiliate_links")
                if not action.fixes:
                    opted_out = action.skip and affiliates.would_link(post["raw"], mine, site.domain)
                    shown = {l.get("program") for l in (action.row.page.affiliate_links or [])}
                    gone = sorted(affiliates.linked_programs(post["raw"], mine, site.domain) - shown)
                    if opted_out:
                        action.status = "affiliate_links_opted_out_on_page"
                    elif gone:  # the post links them, the page a reader gets does not: a render layer removes them
                        action.status, action.detail = affiliates.RENDER_REMOVED, "programs: " + ", ".join(gone)
                    else:
                        action.status = "no_linkable_mention_in_post_body"
                    continue
            if "affiliate_retired" in action.fixes and skip is not None:
                action.kept = affiliates.retired_kept(url, skip)  # the owner rolled a removal back here: leave it
            left: Counter = Counter()
            if "affiliate_retired" in action.fixes and not affiliates.unlink_retired(
                    post["raw"], mine, site.domain, skip=action.kept, stats=left)[2]:
                # The post body holds no owner link to a retired program the fix may take out. When the
                # page a reader gets still shows one, a render layer (a plugin, a snippet) adds it: say
                # so, never fight it. Links in a block another plugin owns, and links the owner put
                # back with a rollback, are left for the owner.
                action.fixes.remove("affiliate_retired")
                if not action.fixes:
                    kept = [p.name for p in affiliates.unlink_retired(post["raw"], mine, site.domain)[1]]
                    shown = [n for n in affiliates.retired_links((l.get("href", "") for l in action.row.page.affiliate_links or []),
                                                                 mine, site.domain) if n not in action.kept]
                    if left["retired_left_in_plugin_block"]:
                        action.status = affiliates.RETIRED_IN_PLUGIN_BLOCK
                        action.detail = f"retired_left_in_plugin_block={left['retired_left_in_plugin_block']}"
                    elif kept:
                        action.status, action.detail = affiliates.RETIRED_KEPT, "programs: " + ", ".join(kept)
                    elif shown:
                        action.status, action.detail = affiliates.RETIRED_AT_RENDER, "programs: " + ", ".join(shown)
                    else:
                        action.status = "no_retired_link_in_post_body"
                    continue
            new, counts = transform_post(cfg, action, post["raw"], picker)
            action.detail = ", ".join(f"{k}={v}" for k, v in counts.items())
            missed = next((k for k in ("no_matching_product", "old_box_kept_no_product", "hand_box_present", "box_no_safe_place")
                           if counts.get(k)), None)
            if apply and missed and registry is not None:  # not searched again for a while (products.NO_PRODUCT)
                from datetime import date as _date
                products.record_no_product(registry.parent / products.NO_PRODUCT.name, url,
                                           action.row.page.h1 or action.row.page.title, missed, _date.today().isoformat())
            if action.products:  # the audit trail: which products the box holds and where each came from
                action.detail += " | " + "; ".join(f"{p.item.asin} ({p.source})" for p in action.products)
            elif counts.get("box_fallback"):  # the same products, now as plain tagged links
                action.detail += " | " + "; ".join(f"{a} (fallback)" for a in products.box_asins(transform.find_box(new)))
            if action.unlinked:  # which retired programs' links were taken out (before "programs: ", read last)
                action.detail += " | retired: " + ", ".join(p.name for p in action.unlinked)
            if action.linked:  # and which affiliate programs were linked
                action.detail += " | programs: " + ", ".join(p.name for p in action.linked)
            if new == post["raw"]:
                action.status = next((NOT_PLACED[k] for k in NOT_PLACED if counts.get(k)), "nothing_to_change_in_post_body")
                if apply and action.products and registry is not None and transform.find_box(new):
                    record_box(registry, action, out.name)  # a box that is already current
                elif apply and registry is not None and counts.get("box_removed_by_editor_left_out"):
                    _mark_removed_by_editor(registry, url, out.name, wp, post)  # nothing to save, but the removal is recorded
                elif apply and registry is not None and url in getattr(picker, "fallback", {}) and \
                        products.is_fallback(transform.find_box(new)):
                    _mark_fallback(registry, url, out.name)  # already showing the fallback box: record it
                continue
            # The guard protects the article: the engine's own box (added, replaced or taken down)
            # is left out of both sides, so withdrawing a box from a short post is not a "shrink".
            article_before = transform.remove_box(post["raw"])[0]
            if action.unlinked:  # an unwrapped link loses no text: compare with those links unwrapped on both sides
                article_before = affiliates.unlink_retired(article_before, mine, site.domain, skip=action.kept)[0]
            article_after = transform.remove_box(new)[0]
            if len(article_after) < 0.9 * len(article_before):
                action.status = "aborted_would_shrink_post"
                continue
            allowed = set(site.tags or []) | ({cfg.default_tag} if cfg.default_tag else set())
            lost = link_losses(article_before, article_after, action.fixes, allowed, cfg.blocked_asins)
            if lost:  # the article's own Amazon links are never lost or re-tagged as a side effect
                action.status, action.detail = LINKS_AT_RISK, "; ".join(lost)
                log(f"[{site.domain}] {url}: not saved, the edit would {action.detail}")
                continue
            if not apply:
                action.status = "would_change"
                per_site[site.domain] += 1
                if refresh is not None and _box_changed(counts):  # as the ledger counts it (quiet.REFRESH_CHANGES)
                    refresh.took(site.domain)
                if guard is not None:
                    if "box" in action.new and counts.get("box_added"):
                        expansion_used[(site.domain, "box")] += 1
                    if "affiliate_links" in action.new and counts.get("affiliate_links_added"):
                        expansion_used[(site.domain, "affiliate_links")] += 1
                continue
            if no_store:  # fail closed: a live write needs the shared lock store (ace/locks.py)
                action.status, action.detail = locks.HELD_NO_STORE, locks.NO_STORE_DETAIL
                continue
            if (site.domain, post["id"]) in journal_hold:
                action.status = JOURNAL_HELD
                action.detail = "an earlier write to this post has no known outcome, or the post diverged since: see the write journal"
                continue
            keep = _keep_date(wp, site.domain, dates)
            # Never a moving date for a change that is not a content change, except deadline work: product
            # content that must come down or be replaced now (Amazon's 24-hour rule: fallback, forced rebuild; a
            # box taken down: no product left, `ace withdraw`) and compliance fixes. Those go out without the
            # helper; the run counts and reports the moved date.
            must_go = forced or any(counts.get(k) for k in TAKEDOWN_KEYS + COMPLIANCE_KEYS)
            post_hold = "" if must_go else quiet.mover_hold(movers, site.domain, post["id"])
            if post_hold:  # this post's date moved under the helper: only deadline work saves it for now
                action.status, action.detail = quiet.HELD_KEEP_MODIFIED, post_hold
                continue
            if keep is False:
                if not must_go:
                    action.status, action.detail = quiet.HELD_KEEP_MODIFIED, dates[site.domain]["reason"]
                    dates[site.domain]["deferred"] += 1
                    continue
                keep = bool(dates[site.domain].get("helper"))  # a date moved earlier: still ask the helper to keep it
            lock = None
            if locker is not None:  # the shared URL lock (ace/locks.py): taken before the write, checked right before it
                lock = locker.acquire(url, ["content", "links"], revision=locks.revision(post["raw"]), key=f"{out.name}:{post['id']}")
                if not lock.ok:
                    action.status, action.detail = HELD_LOCKED, lock.detail
                    continue
            try:
                # Optimistic concurrency, with or without the lock store: re-read the post and save only if
                # its body is still the one this run read (a person, a plugin or another engine may have
                # saved it meanwhile). Never overwrite a concurrent edit; the page is tried again next run.
                if hasattr(wp, "find_by_id"):
                    try:
                        again = wp.find_by_id(post["id"], url, kind=post.get("kind")) or {}
                    except TypeError:  # test stubs with (post_id, url) only
                        again = wp.find_by_id(post["id"], url) or {}
                else:
                    again = wp.find(url) or {}
                if locks.revision(again.get("raw", "")) != locks.revision(post["raw"]):
                    action.status, action.detail = CHANGED_DURING_RUN, "the post changed after it was read; next run"
                    continue
                if lock is not None and not locker.check(lock):
                    action.status, action.detail = HELD_LOCKED, "lost the lock before saving"
                    continue
                backup = _backup_file(backups / site.domain, post["id"], out.name, transform.backup_copy(post["raw"]))
                eid = journal.intent(journal_file, run=out.name, site=site.domain, url=url, post_id=post["id"],
                                     kind=post["kind"], before=locks.revision(post["raw"]), after=locks.revision(new))
                after = None  # the modified date WordPress reports for this save (never the previous save's)
                try:
                    try:
                        stored = _save(wp, post, new, keep)
                    except KeepModifiedUnavailable as exc:  # the helper went away mid-run: nothing was sent
                        dates[site.domain].update(state="unavailable", reason=str(exc))
                        if not must_go:
                            raise
                        keep = False  # Amazon's deadline does not wait for the helper: save, the date moves
                        stored = _save(wp, post, new, keep)
                    after = getattr(wp, "last_modified", None)
                except KeepModifiedUnavailable as exc:
                    journal.outcome(journal_file, eid, "refused", detail="keep_modified unavailable: nothing sent")
                    dates[site.domain]["deferred"] += 1
                    action.status, action.detail = quiet.HELD_KEEP_MODIFIED, str(exc)
                    continue
                except NoAccess as exc:
                    journal.outcome(journal_file, eid, "refused", detail="no write access"
                                    + (f" ({exc.code})" if getattr(exc, "code", "") else ""))
                    raise
                except Exception as exc:  # a timeout or 5xx can arrive after WordPress applied the save
                    try:
                        again_after = _reread_applied(wp, post, url, new, exc)
                        stored, after = again_after["raw"], again_after.get("modified")
                    except Exception:
                        journal.outcome(journal_file, eid, "failed", detail=f"{type(exc).__name__}")
                        raise
                    log(f"[{site.domain}] {url}: the save answered {type(exc).__name__}, but the post holds the new body: recorded as saved")
                clobbered = _intervening_edit(wp, post, stored) if stored != post["raw"] else None
                if clobbered is not None:  # our save overwrote a newer edit: put that edit back, ours waits
                    restored = _save(wp, post, clobbered, keep)
                    journal.outcome(journal_file, eid, "restored_concurrent_edit", locks.revision(restored),
                                    "a newer edit landed between the re-read and the save; it was put back")
                    action.status = CONCURRENT_EDIT_RESTORED
                    action.detail = "someone saved the post between the re-read and our save: their edit was put back; next run"
                    log(f"[{site.domain}] {url}: {action.detail}")
                    continue
                journal.outcome(journal_file, eid, "saved" if stored != post["raw"] else "no_effect", locks.revision(stored))
                if stored != post["raw"]:
                    _check_date(dates, site.domain, url, again.get("modified") or post.get("modified"), after, keep, log,
                                mover=(movers_file, post["id"], out.name), rewritten=stored != new)
            finally:
                if lock is not None:
                    locker.release(lock)
            if lock is not None:
                action.detail += f" | lock token {lock.token}"
            if stored == post["raw"]:
                action.status = "save_had_no_effect"
                continue
            per_site[site.domain] += 1
            if refresh is not None and _box_changed(counts):  # as the ledger counts it (quiet.REFRESH_CHANGES)
                refresh.took(site.domain)
            if guard is not None:
                if "box" in action.new and counts.get("box_added"):
                    expansion_used[(site.domain, "box")] += 1
                if "affiliate_links" in action.new and counts.get("affiliate_links_added"):
                    expansion_used[(site.domain, "affiliate_links")] += 1
        except NoAccess as exc:
            locked_sites.add(site.domain)
            refused[site.domain] = str(exc)
            action.status, action.detail = "no_access", str(exc)
            log(f"[{site.domain}] no write access: {exc}")
            continue
        except Exception as exc:  # one bad post must not stop the run
            action.status, action.detail = "error", f"{type(exc).__name__}: {exc}"[:200]
            errors_in_a_row[site.domain] += 1
            if errors_in_a_row[site.domain] >= 5:  # the site is down or refusing: stop hammering it
                locked_sites.add(site.domain)
                log(f"[{site.domain}] 5 errors in a row, skipping the rest of this site: {action.detail}")
            continue
        errors_in_a_row[site.domain] = 0
        # The save is live: log it now, so a run killed before its end still queues the page for the cache purge.
        action.status = verification.UNVERIFIED
        try:
            logged |= write_log(out, [action])
        except OSError as exc:  # the final write_log tries again
            log(f"[{site.domain}] could not write the fix log: {exc}")
        # What the engine saved, so a rollback can tell whether someone edited the post since.
        try:
            saves.record(fingerprint_file, url, site.domain, post["id"], out.name, stored, str(backup), before=post["raw"])
        except saves.Unreadable as exc:  # damaged since the run started: this save is live but has no fingerprint
            untracked = True
            log(f"[{site.domain}] {url}: saved, but not recorded for rollback, and no further saves this run: {exc}")
        time.sleep(site.fix_pause or pause)
        # Only a box that went live can clear what a box clears: one that was planned but not placed
        # (no product, no safe place, no tracking ID, Amazon down) or taken down clears none of it, and
        # box_problems checks a box taken down is gone.
        box_live = counts["box_added"] or counts["box_updated"]
        targeted = set().union(*(CLEARS[f] for f in action.fixes if f != "box" or box_live))
        want, gone = verification.box_expectations(post["raw"], stored)
        links = [p.link for p in action.linked]

        def still_failing(live, html):
            return (sorted(targeted & set(page_issues(live, site, cfg)[0])) + verification.box_problems(live, html, want, gone)
                    + verification.affiliate_problems(live, html, links)
                    + verification.retired_problems(live, html, action.unlinked, site.domain))

        action.status, action.remaining = verification.verify(url, site, verify, still_failing)
        if edits is not None and ledger.saved(action.status):
            try:
                ledger.record(edits, ledger.rows_for(site.domain, url, action.post_id, action.status, action.detail, out.name,
                                                     asins=[p.item.asin for p in action.products], remaining=action.remaining))
            except OSError as exc:  # the save itself happened: never stop the run over the ledger
                log(f"[{site.domain}] could not append to the edit ledger: {exc}")
        if action.products and registry is not None:
            record_box(registry, action, out.name)
        elif registry is not None and "box_removed_by_editor_left_out" in action.detail:
            _mark_removed_by_editor(registry, url, out.name, wp, post)
        elif registry is not None and "box_fallback" in action.detail and ledger.saved(action.status):
            _mark_fallback(registry, url, out.name)
        elif registry is not None and "box_withdrawn_by_plan" in action.detail:
            with locked(registry):
                reg = products.load_registry(registry)
                if url in reg:
                    reg[url]["withdrawn_by_plan"] = out.name  # kept as a record; refresh and placement skip it
                    products.save_registry(reg, registry)
        elif registry is not None and "box_removed_no_product" in action.detail:
            with locked(registry):
                reg = products.load_registry(registry)
                if reg.pop(url, None) is not None:
                    products.save_registry(reg, registry)
    write_log(out, actions, overwrite=logged)
    if apply and dates:
        for domain, st in sorted(dates.items()):
            if st["state"] != "ok":
                log(f"::warning::{domain}: {st['deferred']} save(s) deferred, {st['moved']} moved the modified date: {st['reason']}")
        try:
            quiet.write_state(out, out.name, dates)
        except OSError as exc:
            log(f"could not write {out / quiet.STATE}: {exc}")
    return actions


TAKEDOWN_KEYS = ("box_fallback", "box_removed_no_product", "box_withdrawn_by_plan")
# Every box save the ledger counts against the day's refresh cap (quiet.REFRESH_CHANGES), counted the same in the run.
BOX_CHANGE_KEYS = ("box_added", "box_updated", "box_fallback", "box_removed_no_product", "box_withdrawn_by_plan")


def _box_changed(counts) -> bool:
    return any(counts.get(k) for k in BOX_CHANGE_KEYS)


def _keep_date(wp, domain: str, dates: dict) -> bool | None:
    """Whether this site's saves keep the modified date: True (the AEO helper offers keep_modified), False
    (it does not, or a save moved the date anyway: saves wait), None for a client that cannot tell (a test
    double without `keeps_modified`: it saves as before)."""
    st = dates.get(domain)
    if st is None:
        probe = getattr(wp, "keeps_modified", None)
        if probe is None:
            return None
        try:
            ok, why = bool(probe()), ""
        except Exception as exc:  # unknown is not "available": the saves wait
            ok, why = False, f"the helper's ping failed ({type(exc).__name__})"
        st = dates[domain] = {"state": "ok" if ok else "unavailable", "helper": ok, "deferred": 0, "kept": 0, "moved": 0,
                              "reason": "" if ok else why or (
                                  "the AEO engine helper (GET /wp-json/aeo/v1/ping) does not offer keep_modified here: "
                                  "optional box and link saves wait until it does (install or switch the helper on "
                                  "with the AEO engine), so the modified date never moves for them")}
    return st["state"] == "ok"


def _save(wp, post: dict, content: str, keep: bool | None) -> str:
    if keep is None:
        return wp.save(post["kind"], post["id"], content)
    return wp.save(post["kind"], post["id"], content, keep_modified=keep)


def _check_date(dates: dict, domain: str, url: str, before: str | None, after: str | None, keep: bool | None, log,
                mover: tuple | None = None, rewritten: bool = False) -> None:
    """Count whether the save kept the modified date (`after`: the date WordPress reported for this save,
    or the re-read's after a save that raised but applied). A date that moved although the helper was asked
    to keep it stops the site's saves for the rest of the run (the helper is not doing what it says), unless
    the helper already kept quiet.PROVEN_KEEPS dates this run and at most one post per quiet.MOVER_RATE kept
    dates was blamed so far: then that post is the fault, it waits quiet.MOVER_DAYS (`mover`: the file, the
    post id, the run) and the site's saves go on. `rewritten`: WordPress stored another body than the one sent
    (a plugin rewrote this post on the save): up to quiet.REWRITE_MAX such posts are blamed alone at any count."""
    st = dates.get(domain)
    if st is None or keep is None:
        return
    if keep and (not before or not after or after == before):
        st["kept"] += 1
        return
    st["moved"] += 1
    blamed = int(st.get("post_moves") or 0)
    allowed = max(1, st["kept"] // quiet.MOVER_RATE) if st["kept"] >= quiet.PROVEN_KEEPS else 0
    if rewritten:
        allowed = max(allowed, quiet.REWRITE_MAX)
    if keep and mover is not None and blamed < allowed:
        path, post_id, run = mover
        st["post_moved"], st["post_moves"] = url, blamed + 1
        try:
            quiet.add_mover(path, domain, post_id, url, run, before, after)
            recorded = f"its optional saves wait {quiet.MOVER_DAYS} days"
        except OSError as exc:  # unrecorded: the site stops as before rather than risk the post again
            recorded = ""
            log(f"could not record {url} in {path}: {exc}")
        if recorded:
            why = ("a plugin rewrote the post on this save (WordPress stored another body than the one sent)" if rewritten
                   else f"the helper kept it on {st['kept']} saves this run")
            log(f"::warning::[{domain}] {url}: WordPress moved its modified date from {before} to {after}; {why}: this post "
                f"alone is the fault, {recorded}; the site's other saves go on")
            return
    if keep:
        st.update(state="date_moved", reason=f"the helper was asked to keep the modified date of {url}, and WordPress "
                                             f"moved it from {before} to {after}: no more saves here this run")
        log(f"::warning::[{domain}] {url}: {st['reason']}")
    else:
        log(f"[{domain}] {url}: deadline work saved without the helper (Amazon's 24-hour rule, a box removal or a "
            "compliance fix): the modified date moved")


def _stored_despite(wp, post: dict, url: str, new: str, exc: Exception) -> str:
    """After a save that raised (timeout, 5xx), re-read the post: the body WordPress stored when it
    is the one sent (the save applied), else `exc` is raised again. A failed re-read raises `exc` too."""
    return _reread_applied(wp, post, url, new, exc)["raw"]


def _reread_applied(wp, post: dict, url: str, new: str, exc: Exception) -> dict:
    """_stored_despite, with the whole re-read post (its `modified` is the date the applied save left)."""
    try:
        again = wp.find_by_id(post["id"], url)
    except Exception:
        again = None
    if again is None or saves.fingerprint(again["raw"]) != saves.fingerprint(new):
        raise exc
    return again


def intervening_edit(revisions: list[dict], base: str, stored: str) -> str | None:
    """From the post's revisions (newest first), the body of an edit that landed between the body this
    run read (`base`) and its own save (`stored`), or None. Proven only by the order base -> other -> ours:
    our revision is the newest, the one right before it is neither ours nor the base, and the base itself
    appears further back. Anything less (no revisions, ours not the newest, the base not found) is not
    proof, and nothing is restored."""
    if not revisions or revisions[0].get("raw") != stored:
        return None  # ours is not the newest (someone saved after us, or revisions are off): leave it
    rest = revisions[1:]
    if not rest or rest[0].get("raw") in (base, stored):
        return None  # the save followed the body it read: no edit in between
    if not any(r.get("raw") == base for r in rest[1:]):
        return None  # the base is not among the revisions: the order cannot be shown
    return rest[0]["raw"]


def _intervening_edit(wp, post: dict, stored: str) -> str | None:
    if not hasattr(wp, "revisions"):
        return None
    try:
        revs = wp.revisions(post["kind"], post["id"])
    except Exception:  # the check is extra protection: a failed read leaves the save as it is
        return None
    return intervening_edit(revs, post["raw"], stored)


def _reconcile_journal(path: Path, domain: str, wp, log) -> set:
    """Resolve the site's writes that have an intent and no outcome (ace/journal.py)."""
    def read(rec):
        found = wp.find_by_id(rec["post_id"], rec["url"], kind=rec.get("kind")) if hasattr(wp, "find_by_id") else wp.find(rec["url"])
        return None if found is None else found["raw"]
    try:
        resolved, hold = journal.reconcile(path, domain, read, locks.revision)
    except OSError as exc:
        log(f"[{domain}] the write journal could not be read: {exc}")
        return set()
    for r in resolved:
        log(f"[{domain}] write journal: {r['url']} (run {r['run']}): {r['status']}")
    return hold


def _backup_file(folder: Path, post_id: int, run: str, copy: str) -> Path:
    """Write the backup of the body about to be saved and return its path: <id>-<run>.html, or
    <id>-<run>-<n>.html when a repeated run finds a different body (an editor changed the post
    since the run's first save), so every save can be undone on its own. A repeat that finds the
    same body reuses the existing copy (the oldest one is kept)."""
    folder.mkdir(parents=True, exist_ok=True)
    n = 1
    while True:
        path = folder / (f"{post_id}-{run}.html" if n == 1 else f"{post_id}-{run}-{n}.html")
        if not path.exists():
            path.write_text(copy, encoding="utf-8")
            return path
        if path.read_text(encoding="utf-8") == copy:
            return path
        n += 1


@contextmanager
def locked(path: Path):
    """Hold an exclusive lock beside `path` while reading and rewriting it (parallel runs)."""
    with safeio.file_lock(path):
        yield


def _mark_removed_by_editor(registry: Path, url: str, run: str, wp=None, post: dict | None = None) -> None:
    """The engine's registered box is not in the post: decide from the post's revisions whether an
    editor took it out (flag `removed_by_editor`: never put back) or it was lost in someone's rewrite
    of the article (flag `lost_in_rewrite`: integrity puts it back once the post is quiet). Without
    revisions to read (or a client that cannot), the conservative answer stands: removed."""
    kind, info, checked = integrity.REMOVED, {}, False
    if wp is not None and post and post.get("id") and hasattr(wp, "revisions"):
        try:
            kind, info = integrity.removal_kind(wp.revisions(post.get("kind", "posts"), int(post["id"]),
                                                             integrity.REVISIONS_TO_SCAN))
            checked = True
        except Exception:  # revisions unreadable now: record nothing, the next run looks again
            return
    if kind == integrity.UNKNOWN:
        return
    with locked(registry):
        reg = products.load_registry(registry)
        rec = reg.get(url)
        if rec is None or rec.get("removed_by_editor") or rec.get("lost_in_rewrite"):
            return
        if kind == integrity.LOST:
            rec["lost_in_rewrite"] = {"day": run, **{k: info[k] for k in ("revision", "author", "at") if k in info}}
        else:
            rec["removed_by_editor"] = run
            if checked:
                rec["removal_checked"] = run
        products.save_registry(reg, registry)


def _mark_fallback(registry: Path, url: str, run: str) -> None:
    """The box now shows the fallback (no product content): refresh-boxes restores it on its next
    successful check. `placed` and the ASINs stay; `fallback` holds the run that degraded it."""
    with locked(registry):
        reg = products.load_registry(registry)
        if url in reg:
            reg[url]["fallback"] = run
            products.save_registry(reg, registry)


def record_box(path: Path, action: Action, run: str) -> None:
    """Remember a live product box, so the daily refresh knows what to keep current."""
    with locked(path):
        _record_box(path, action, run)


def _record_box(path: Path, action: Action, run: str) -> None:
    reg = products.load_registry(path)
    previous = reg.get(action.row.page.url) or {}
    day = ledger.today()
    fetched = [p.item.fetched_at for p in action.products if getattr(p.item, "fetched_at", 0)]
    reg[action.row.page.url] = {
        "site": action.row.site.domain, "post_id": action.post_id, "run": run,
        # placed: the day this box first went live (kept on later rebuilds); checked: the last day the engine confirmed it
        "placed": previous.get("placed") or day, "checked": day,
        # confirmed_at: when the product content it shows was fetched from Amazon (the oldest of its products)
        "confirmed_at": ledger.stamp(min(fetched)) if fetched else ledger.stamp(),
        "title": action.row.page.h1 or action.row.page.title,
        "asins": [p.item.asin for p in action.products], "sources": [p.source for p in action.products],
        # the plan's role text (the engine's own words), for the fallback box's link labels
        "roles": [p.role for p in action.products],
        # fingerprints, not Amazon's text or image URLs: the public repo keeps no product content
        "name_fp": [products.fingerprint(p.name) for p in action.products],
        "image_fp": [products.fingerprint(p.item.image) for p in action.products],
    }
    if previous.get("excluded_asins"):  # products another editor took out stay out on every rebuild
        reg[action.row.page.url]["excluded_asins"] = previous["excluded_asins"]
    products.save_registry(reg, path)


# run: the GitHub Actions run (GITHUB_RUN_ID, plus the attempt when re-run) that wrote the row, or
# "local": every mutation is traceable to the run that made it. Rows written before Dec 12 have none.
LOG_FIELDS = ["site", "url", "post_id", "fixes", "status", "changes", "still_failing_on_live_page", "run"]


def run_label() -> str:
    run, attempt = os.environ.get("GITHUB_RUN_ID", ""), os.environ.get("GITHUB_RUN_ATTEMPT", "")
    return f"{run}.{attempt}" if run and attempt and attempt != "1" else (run or "local")


def write_log(out: Path, actions: list[Action], overwrite: set[str] = frozenset()) -> set[str]:
    """Write fix-log.csv, keeping earlier rows from the same report. A later run that finds
    nothing left to do on a page must not erase the record that the page was fixed. `overwrite`:
    URLs whose row this run wrote itself (as each save went live), replaced by its final status.
    Returns the URLs whose row was written."""
    out.mkdir(parents=True, exist_ok=True)
    with locked(out / "fix-log.csv"):
        return _write_log(out, actions, overwrite)


def _write_log(out: Path, actions: list[Action], overwrite: set[str] = frozenset()) -> set[str]:
    path = out / "fix-log.csv"
    rows: dict[str, dict] = {}
    written: set[str] = set()
    run = run_label()
    if path.exists():
        with path.open(encoding="utf-8") as f:
            rows = {r["url"]: r for r in csv.DictReader(f)}
    for a in actions:
        new = dict(zip(LOG_FIELDS, [a.row.site.domain, a.row.page.url, a.post_id or "", " ".join(a.fixes), a.status, a.detail,
                                    " ".join(a.remaining), run]))
        old = rows.get(new["url"])
        # An earlier save's row gives way only to a row that records a save too (a later save of the
        # page into the same report must replace it, or the purge queue expects the old box).
        if old and old["status"] in verification.SAVED and a.status not in verification.SAVED and new["url"] not in overwrite:
            continue
        rows[new["url"]] = new
        written.add(new["url"])
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")  # replaced in one step: a killed run never leaves half a log
    try:
        with tmp.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=LOG_FIELDS, restval="", extrasaction="ignore")
            w.writeheader()
            w.writerows(rows.values())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return written


def summarize(actions: list[Action]) -> str:
    table = Counter((a.row.site.domain, a.status) for a in actions)
    lines = [f"{site:36} {status:34} {n}" for (site, status), n in sorted(table.items())]
    held = Counter((a.row.site.domain, h) for a in actions for h in a.held)  # by the site guard (ace/guard.py)
    lines += [f"{site:36} held {h:29} {n}" for (site, h), n in sorted(held.items())]
    return "\n".join(lines) or "nothing to fix"
