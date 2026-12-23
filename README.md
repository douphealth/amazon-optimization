# Amazon Commission Engine

An autonomous affiliate engine for a portfolio of WordPress sites. Every week it crawls every URL in
each site's sitemaps, reads every Amazon and partner-program link, joins that with Search Console,
Bing and Analytics data, and ranks the pages by the commission they lose. It then applies the fixes
switched on in `sites.yaml` through the WordPress REST API: real-product Amazon boxes, tracking-ID and
`rel` fixes, disclosures, and links to the owner's other affiliate programs. Every save is backed up,
verified on the live page, logged in the edit ledger, purged from the CDN and submitted to IndexNow,
and can be undone from the dashboard. Every day it re-checks each live box against Amazon.

**Owner? Start with [docs/START-HERE.md](docs/START-HERE.md)**: the dashboard, what runs on its own,
the buttons, the alerts and the few things only you can do.

## What one run produces

`python -m ace run` writes to `reports/<date>/`:

| File | What it is |
|---|---|
| `summary.md` | Portfolio table, what changed since the last run, per-site problems, the ranked work queue, title-rewrite candidates, indexation signals |
| `pages.csv` | One row per page: Amazon link counts, how deep the first link sits, tags, issues, score |
| `links.csv` | One row per Amazon link: product ID, tracking ID, link type, product name |
| `fixes/<site>/<page>.html` | Paste-ready "quick picks" box for pages whose links sit too deep |
| `indexnow-log.csv` | What `ace submit` sent to search engines, per site |

## Dashboard

`python -m ace site` turns the latest report into a static dashboard: one page of HTML, one
stylesheet, one script, `data.json` and `links.json`. No framework and no files loaded from other
servers. Light and dark themes; works on a phone.

For a fast first screen, `data.json` holds only what the Command Center needs to start drawing (sites,
weekly search clicks, alerts, findings, the monetization summary). The big sections (pages, the edit ledger, fix log, lift,
product boxes, notes, monetization leaders, the pages behind each alert) are `data-<section>.<hash>.json` files, named in
`data.json` → `parts`, that a view fetches the first time it needs them (with a loading card, and a
"Try again" card if a fetch fails). The script and stylesheet are named by their content
(`app.<hash>.js`), so the sign-in middleware lets a signed-in browser keep them for a year; HTML and
every JSON file are never stored. Every response carries a Content-Security-Policy with no inline
script (`CSP` in `ace/site.py` and `functions/_middleware.js`).

| View | What it shows |
|---|---|
| Command Center | The start page: search clicks for the last four weeks against the four before, week by week, with the sites behind the change; the headline numbers; what to do next, most urgent first; whether the engine is running; pages with room to grow; every site in one table |
| Today | What needs you, what the engine is handling, and the pages worth work today |
| Monetization | Readiness score and what it is made of, revenue levers, tracking checks, click measurement per site, a scenario calculator |
| Overview | Totals with the change since the previous report (trend lines once three reports exist), what changed, the pages sending most people to Amazon, affiliate programs, one card per site |
| Work queue | Pages where measured demand meets a gap in Amazon links, highest priority first. Tick pages off as you handle them (kept in your browser); pages the engine fixed are ticked for you |
| Findings | Every check across all sites: pages affected, change since the last report, sites affected, and whether the engine fixes it on its own, could but is switched off, or leaves it to you |
| Pages | Every audited page: search, one-click filters per finding, sort by any column, export or copy the filtered list |
| Site | Where the first Amazon link sits, findings with their change, tracking IDs in use, submissions, the pages to work on first, changes the engine made |
| Activity | Engine runs (live from GitHub), page changes in plain words (live, or saved but not visible) and submissions to search engines |
| Results | Clicks before and after each edit: pages that gained, pages that lost, and those with too little data to call |
| Notes | The full report and the files in `docs/` |
| Controls | Links into this repository on GitHub: run the engine, edit `sites.yaml`, add a product box, upload data, manage secrets, browse past reports |

Selecting any page opens its detail panel: numbers, each finding with what to do and who handles
it, the product box written or drafted for it, and every Amazon link in the article with its
tracking ID. `Ctrl K` (or `/`) opens a search over pages, sites, findings and actions.

The dashboard is read-only. It cannot hold logins, so every action opens the real control in
GitHub; `repository` in `sites.yaml` tells it where that is. The run status is the one live call it
makes, to GitHub's public API, and it only works while the repository is public.

Optional signals appear once the engine writes their files, and the dashboard looks exactly as
before while they are absent: open alerts (`data/alerts.json`: grouped by kind under "Do this next" on
the Command Center, with every page behind them under Findings; alerts the engine resolves itself are
marked "Engine handles it"), what the last run really did (`data/health.json`: steps that ran, were skipped or
failed, the Amazon breaker, stale sources), clicks before and after each edit (`data/lift.json`: the
Results view, an "After the edit" column in Activity, and pages that lost clicks go back to the top of
the Work queue; an edit already undone or a page since redirected no longer counts as a loss), every live save including the daily box refresh
(`data/edits.csv`), boxes an editor removed (never re-added), each site's OneLink state and Amazon
widgets (information only) and action packs (`data/actionpacks/`). One card that cannot be drawn shows
an inline error; the rest of the view still renders.

Every build checks `data.json` first (`validate()` in `ace/dashdata.py`): required sections and
types, a size budget for all of the data (warning above 1.5 MB, failure above 5 MB) and no Amazon product content
(no image URLs, no price next to a product ID, no product name stored beside an ASIN). A failed
check stops the build before anything is written, so the host keeps the last good deployment.
`.github/workflows/dashboard.yml` builds it and runs the browser smoke test on every push.

`package.json` exists only so a static host such as Cloudflare Pages can build it: the build command
is `npm run build`, and the site is written exclusively to `dist/`. Set the hosting output
directory to `dist`; never publish the repository root (it contains operational files). The build reads
files in the repository only; it never crawls. Every push, including the weekly audit's, republishes
it. The pages ask search engines not to index them.

### Signing in

| Address | Sign-in |
|---|---|
| `https://commission-engine.<workers subdomain>.workers.dev` | Email code: enter an allowed address, Cloudflare emails a 6-digit code, you stay signed in for 30 days |
| https://amazon-optimization.pages.dev | Sends you to the email-code address (no password box). Only the email-code address reads the dashboard here, with the `DASHBOARD_PASSWORD` secret |

The email-code address is a Cloudflare Worker (`infra/gateway/worker.js`) behind Cloudflare Access.
It checks Access's signed sign-in token itself as well, then fetches the dashboard with the
password, so the password never reaches the browser. It serves the dashboard read-only (GET and HEAD)
plus the remote control under `/api/` (see Remote control). Deploy or update
it with `python infra/deploy_gateway.py --owner-emails` (needs `CF_API_TOKEN` with Access, Workers
Scripts and Workers KV Storage edit on the account, and `DASHBOARD_PASSWORD`). If the password secret on the Pages project
changes, run it again with the new one. Allowed addresses: Zero Trust > Access > Applications >
Commission Engine dashboard > Policies. The exact address is printed by the deploy script and shown
under Workers & Pages > commission-engine.

The Pages project's `GATEWAY_URL` variable (the email-code address) is what makes the pages.dev
address forward there instead of asking for a password. Remove it and that address asks for the
password again.

## Remote control

The email-code address (the gateway Worker) is also the dashboard's remote control. Signed in
there, the dashboard can start the engine's actions and show what ran; served straight from
amazon-optimization.pages.dev there is no `/api/`, so it stays read-only and the buttons are off.

| Action | What runs (`.github/workflows/control.yml`) |
|---|---|
| `run-weekly` | starts the weekly audit now (unless one is running or queued) |
| `refresh-boxes` | starts the daily box check now (same) |
| `plan-new` | `ace plan-new --verify` |
| `rebuild-box` (page) | `ace fix --apply --url URL`: that page only; its registered box is rebuilt now |
| `remove-box` (page) | `ace withdraw --url URL --apply`: the reviewed plan gets `box: false, withdrawn: true` ("removed from the dashboard by the owner"; the signed-in address is never written), then the engine's box is taken down and never placed again |
| `undo-change` (page) | `ace rollback --url URL --apply`: back to before the engine's latest save |
| `purge-page` (page) | queues the page for the Worker's next cache purge (within 10 minutes) |
| `resubmit-page` (page) | `ace submit --apply --url URL`: IndexNow, even when unchanged |

Each control run queues the pages it saved for the cache purge, records `data/last-control.json`
(and `data/control-health.json`, so the weekly and daily health the alerts read is left alone) and
pushes with `tools/push.sh`. A page the owner named that cannot be done (no WordPress login, not in
WordPress, would shrink the post, not submittable) fails the run with the reason. Each request has its
own concurrency group (`control-<action>-<url>`), so distinct requests never cancel each other and an
identical one waits behind it (GitHub keeps only the newest waiting run of a group). It may run beside
the weekly or daily run (which share `wordpress-writes`): every WordPress write takes the page's lock
first (`ace/locks.py`, fail-closed), so the two never overwrite each other's save.

**API** (only on the gateway, only with a valid Access sign-in):

- `GET /api/status` -> `{"ok": true, "user", "can_act", "runs": [...], "purge": {"checked", "purged", "fresh", "stale"}}`:
  the latest 20 runs of the weekly, daily, control, tests and dashboard workflows (a control run
  carries its `action` and `target` page) and the last cache purge (with `expired`, queued pages too
  old to purge, and `dead_letter`/`dead`, pages given up on, when there are any); also `dispatches`
  (the last control dispatches: action, target, idempotency key, time) and `catch_up_failed` (schedule
  catch-ups the gateway gave up on, with the reason).
- `POST /api/action` with `Content-Type: application/json`, `X-Ace-Action: 1` and the gateway's own
  `Origin`, body `{"action": A, "url": page}` -> `202 {"ok": true, "dispatched", "url", "duplicate", "dispatch", "runs_url"}`,
  or `400/403/422/429/502 {"ok": false, "error": "<plain words>"}`. Only the actions above; a page must
  be `https://` on a site in `SITE_DOMAINS`; at most 6 actions per person per 10 minutes. "dispatched"
  means GitHub accepted the request, not that the run will start or succeed. One dispatch per
  idempotency key: an optional `Idempotency-Key` header (kept a day), else the action and page for 2
  minutes; a repeat gets the first answer with `"duplicate": true` and dispatches nothing.

**Cache purge.** Every 10 minutes the Worker reads `data/purge-queue.json` from the repository
(`ace/purgequeue.py`: one entry per page, newest save wins, last 2,500 kept; dropping any is said
on stderr) and purges the 30 oldest new entries by URL, in one Cloudflare call per zone (zone id from
`sites.yaml` `cloudflare_zone`, else looked up and cached). It then fetches the first 8 of them as a
visitor would until the marker is there (the box; for added affiliate links the first program's ID
with the link's closing quote, such as `via=alexios70"`; for a removed box, until the box is gone),
up to three tries with backoff; the other 22 count as cleared without a check. A purge Cloudflare
refuses is tried again on the next run. A weekly run's ~1,000 saves clear in about 6 hours. The result shows in
`/api/status`. No Cloudflare token is kept in GitHub any more; `ace purge --apply` still works by hand.

**Setup**: `python infra/deploy_gateway.py --owner-emails` with, besides `CF_API_TOKEN` and
`DASHBOARD_PASSWORD`, `GATEWAY_GITHUB_TOKEN` (a fine-grained token on this repository: Actions read
and write, Contents read) and `GATEWAY_CF_PURGE_TOKEN` (Zone > Cache Purge and Zone > Zone Read on
the sites' zones). It binds the KV namespace `ace-gateway` (rate limits, purge state),
`GITHUB_REPO`, `SITE_DOMAINS` (from `sites.yaml`) and the 10-minute cron. A secret whose variable is
empty is left as it is on the Worker; without `GATEWAY_GITHUB_TOKEN` ever set the buttons stay off.

## What it checks on every page

- No Amazon link at all, or the first link sits in the bottom half of the article
- Links with no tracking tag (earn nothing), with a foreign tag, or with a tracking ID that isn't the site's
- `amzn.to` short links, and, once `ace resolve-short` has followed them, short links that lead to
  Amazon with no tracking ID (`short_link_untagged`) or with an ID that is not the site's (`short_link_foreign_tag`)
- Pages that only use Amazon search links instead of product links
- Missing `rel="sponsored"`, noindex, wrong canonical, missing meta description
- Each site's OneLink state: OneLink recorded in `sites.yaml`, an ad-instance script nobody recorded,
  a different ad instance than `sites.yaml` records, legacy Amazon widgets (Native Shopping Ads, link
  enhancement), Amazon scripts left half set up (template placeholders, no tracking ID), and widgets
  whose tracking ID is not the site's
- With Search Console data: pages Google shows on page 1 that almost nobody clicks
- With Google Analytics data: the pages that actually produce Amazon clicks, and whether each is
  indexable, in a sitemap and well linked
- Pages with Amazon links and no affiliate statement of any kind, and sites where the exact
  Amazon Associates statement appears nowhere
- Links to the owner's other affiliate programs and to affiliate networks (ClickBank, Impact,
  ShareASale and others) without `rel="sponsored"`, and pages that name one of the owner's
  programs without linking it where the program may be linked (see Other affiliate programs)
- Indexation signals per sitemap: thin pages, pages that share half or more of their text with
  another page (templated or programmatic content), duplicate titles, redirects in the sitemap
- Every run after the first: what changed since the previous report, including pages that
  lost their Amazon links

## Latest run: 2026-11-26

2,384 pages on 9 sites, 3,161 Amazon links. Full detail in `reports/2026-11-26/summary.md`.

| Priority | Finding | Fix |
|---|---|---|
| 1 | **GearUpToFit gets no Google traffic but is still the main source of Amazon clicks.** Google Analytics shows 638 organic-search visits in 14 days (from engines other than Google) and 63 of the portfolio's 66 recorded Amazon clicks. Google itself has crawled the site and indexed 1 page of 702. Three review pages that produce Amazon clicks had been set to noindex by the prune list in the child theme's `functions.php` | Fixed 2026-11-26: the three posts were released and are indexable, in the sitemap and submitted. See `docs/gearuptofit-indexation.md`. Do not noindex `watch-match` |
| 2 | **Every WordPress site except Plantastic Haven rewrites Amazon links when the page is rendered.** Code snippets named "Hermes Portfolio Amazon Product Box OS v1" force a tracking ID on every Amazon link and "PGCC Amazon disclosure" adds a disclosure. Editing a post body there does not change the tracking ID on the live page (verified on one Mystical Digits post) | Change tracking IDs in those snippets, not in posts. On GearUpToFit, Mice Gone Guide and Efficient GPT Prompts the snippet is set to the bare `papalex-20` |
| 3 | **582 live links use the bare `papalex-20` ID**: 512 on GearUpToFit `watch-match` pages and 57 on Efficient GPT Prompts. Their clicks can't be told apart in Associates reports | `watch-match` is a separate app; Efficient GPT Prompts needs its own tracking ID created in Associates Central first |
| 4 | **Outdoor Misting has one untagged Amazon link** (`/comparing-outdoor-cooling-technologies/`, product B0BFGL8FBZ) and no affiliate statement on that page. The site is not WordPress, so the fixer cannot reach it | Add a tracking ID and a disclosure in the site's own code |
| 5 | **Plantastic Haven: about 40 pages have their first Amazon link in the bottom half**, 53 have none, 24 use only search links | Hand-written boxes went live on the four pages with the most Google traffic on 2026-11-26 (see below) |
| 6 | **No site loads Amazon OneLink**, so non-US visitors land on amazon.com | Corrected 2026-12-09: OneLink is set up in Associates Central and needs no script, so the pages cannot show it. Set it up there and record it under `onelink:` in `sites.yaml` (see "OneLink, cache purge and the Action Pack") |

**Correction (2026-11-26):** earlier reports said 165 GearUpToFit posts had no Amazon disclosure. That was a
false alarm. The check looked only for the exact words "As an Amazon Associate"; those pages carry
plain-language affiliate disclosures near the top. The check now accepts such statements, and 2 pages
in the whole portfolio remain flagged. Because the check changed, the "-165" in that report's change
table reflects the corrected check, not a fix.

Two domains from Search Console were dropped from `sites.yaml`: `shocksensors.com` is a parked
page and `webmarketingbooks.com` now shows an unrelated business.

## The fixer

`python -m ace fix` plans edits from today's audit (`reports/<today>/audit.json`; run `ace audit` or
`ace run` first the same day, or pass `--out reports/<date>`) and shows what it would change.
`python -m ace fix --apply` saves them through the WordPress REST API. `ace submit` without `--url` reads the same file.

- It edits only the post body, keeps a copy in `backups/<site>/<post id>-<date>.html` (committed, by the weekly run too), relies on WordPress
  revisions for rollback, and re-audits the live page after every save.
- Anchors are read with a tolerant tag scanner (`ace/htmlscan.py`): quoted `>`, `data-href`, unquoted or
  duplicate `rel`, self-closing anchors, comments, scripts and shortcode attributes are handled, and blocks
  other plugins own (`wp:vendor/name`) are left alone (`skipped_dynamic_block`).
- A backup never holds the engine's product box (Amazon names and images): it is replaced by
  `<!-- ace-box asins="A,B" removed-from-backup -->`. What each save stored is fingerprinted in
  `data/products/saved-fingerprints.json`.
- Verification checks the page visitors get (for a box: its `data-asins`), then a cache-busted copy:
  `live_stale_cache` means only the busted copy shows the change, `live_unverified` that it could not be checked
  (the page did not load, or a rebuild with the same products leaves nothing on the page to tell the copies apart).
- `python -m ace rollback --mutation ID [--apply]` undoes exactly one save by its mutation id
  (`ace experiment ids` lists them), even when one run saved a post twice; the same refusals apply.
- `python -m ace rollback --url URL [--run DATE] [--apply]` restores the backup (without the box; the engine
  places a fresh one). Dry run by default; it refuses when the backup is missing, the post ID differs, or the
  post was edited after the engine's save.
- `auto_fix` in `sites.yaml` lists the fixes it may make. Today that is `rel`, `blocked`, `box`,
  `disclosure` (only pages the render-time disclosure snippet does not cover), `affiliate_links` and
  `affiliate_rel` (see Other affiliate programs). `tags` is off: by decision on 2026-11-26 the
  render-time snippet owns tracking IDs, and this engine owns boxes, link attributes and blocked products.
- Product boxes are described below. A hand-written box in `boxes/<domain>/<url-slug>.html`
  overrides the generated one and can name its own spot with a first line such as
  `<!-- place-after: </nav> -->`; the engine never replaces or removes a hand-written box.
- Logins are WordPress Application Passwords in environment variables named `WP_AUTH_<DOMAIN>`
  (for example `WP_AUTH_PLANTASTICHAVEN_COM="user:xxxx xxxx xxxx xxxx xxxx xxxx"`). Never commit them.
- Every save is appended to the edit ledger `data/edits.csv` (`date,site,url,post_id,change,asins,run,detail`,
  one row per kind of change, never rewritten), the dated history lift is measured against.
  `python -m ace ledger --backfill` adds the edits made before the ledger existed, from every
  `reports/*/fix-log.csv` and the `backups/` file names, skipping rows already there.
- Site circuit breakers and bounded expansion (`ace/guard.py`, `data/guard.json`, written by `ace lift`).
  A site's breaker opens when 2 or more of its pages broke a hard rule (lost Google's index, turned
  noindex, lost their Amazon links) after engine edits of the last 28 days, or when a cohort of its
  edits is a `regression` against matched controls (see Lift after edits). While it is open the
  fixer places no new product box and inserts no affiliate link on that site (fix-log status
  `held_site_guard_open`); compliance fixes (rel, disclosure, blocked, affiliate rel, retired
  programs), boxes already live being kept current or withdrawn, hand-written boxes, `ace heal` and
  `ace rollback` are never paused. It closes on the first `ace lift` that finds neither sign.
  New boxes and new affiliate links also go on at most 10 new pages per site and run (highest
  priority first; the rest `left_for_next_run_expansion_cap`) until the site's `box_added` or
  `affiliate_link_added` cohort has a control-adjusted verdict of `no_change` or `improved`.
  `guard: off` under a site in `sites.yaml` switches both off for that site (the owner's override).
  A single page fixed by name (`ace fix --url`, the dashboard's rebuild-box) is not held.
- `expand_short` (not in `auto_fix`; add it to switch it on) replaces a resolved `amzn.to` link with
  `https://www.amazon.com/dp/<ASIN>?tag=<the same tag>`, only when that tag is one of the site's own
  `tags`. Any other short link is left as it is; a tracking ID is never changed.

Changes made to live sites so far (`reports/2026-11-26/fix-log.csv`):

| Date | Page | Change | Result on the live page |
|---|---|---|---|
| 2026-11-26 | plantastichaven.com/dripping-water-in-philodendron-plants/ | Product box after the quick answer | Live |
| 2026-11-26 | plantastichaven.com/how-cold-can-philodendron-tolerate/ | Product box after the quick answer | Live |
| 2026-11-26 | plantastichaven.com/string-of-pearls-plant-care/ | Product box before the first heading (the page had no Amazon links) | Live |
| 2026-11-26 | plantastichaven.com/plants-that-look-like-spider-plants/ | Product box after the at-a-glance list | Live |
| 2026-11-26 | 12 plantastichaven.com pages (listed in the fix log) | 22 links to a product that now shows plant food repointed to an Amazon search for potting mix | Live on all 12 |
| 2026-11-26 | plantastichaven.com/dripping-water-in-philodendron-plants/ | FAQ block moved out of the table of contents, where an earlier edit had put it inside a link | Live |
| 2026-11-26 | plantastichaven.com/string-of-pearls-plant-care/ | Title changed to match the search it shows for | Live (title and heading) |
| 2026-11-26 | plantastichaven.com/how-to-start-a-philodendron/ | Heading changed to match the search it shows for | Heading live; the search title needs pasting into Yoast |
| 2026-11-26 | gearuptofit.com: three review pages (treadmills, compression boots, shoes for heavy runners) | Released from the theme's prune list | Live: indexable, in the sitemap, submitted |
| 2026-11-26 | mysticaldigits.com/challenge-numbers-overcome/ | Tracking ID in the post body changed to `papalex-md-20` | No effect: a render-time layer still outputs `papalex-20` |

## Product boxes: real Amazon products, placed and kept current

With the Creators API secrets set, the engine chooses real products for each page and places a box
near the top of the article, then checks it every day.

**Which pages.** `data/products/plan.json` holds a reviewed decision for every live page (2,393 on
2026-11-28; 1,434 get a box): whether a reader of that page would plausibly buy something tied to
its subject, and if so up to three product types, each a search phrase, the words a correct
product's title must contain, words that rule a product out, and a one-line factual role. It was
written by 12 planners and checked line by line by 12 independent critics (no box on legal, hub,
software-only or tenuous pages; no medical claims; no superlatives). Pages published later are
planned by `python -m ace plan-new` (`ace/planner.py`, no LLM): from the page's own Amazon
searches, link text and headings, its title ("Best ...", "... Review", "X vs Y", "Model (2026)",
model numbers kept whole), its Search Console and Bing queries, and the hand-reviewed noun list in
`data/products/lexicon.yaml`. A critic rejects medical wording, superlatives, price claims,
low-intent pages (legal, about, archives, hubs, calculators, news), software-only types and
meaningless required words. The result, `data/products/plan-auto.json`, is for review; the picker
uses `plan.json` first, then the plan-auto entries the critic passed, then a title plan only if the
critic passes it too. `--critic-report FILE` runs the same critic over `plan.json` and lists what it
flags without changing it (`docs/plan-critic-2026-11-30.md`). Pages that already link Amazon
products late in the article get a box of their own products. A page Amazon had no qualifying
product for (or that holds a hand-written box, which the engine never sits beside) is written to `data/products/no-product.json` (only on an applied run, never during an
Amazon outage) and is not planned, fetched or searched for a box again for 28 days, unless its
title changes; its other fixes still run.

**Which products.** `ace/products.py`, through `ace/amazon.py` (Creators API; PA-API 5 was shut off
on 2026-05-15): the page's main product type first (a review's product leads its box; a "best X"
page keeps its own X products), then one product per further type, then the page's other linked
products. The page's own products are confirmed live (still sold, image loads). A searched product
counts only if its title has every required word and no excluded one, it is in stock, its image
loads and it is not in `blocked_asins`; among those, Amazon's relevance order decides, nudged by
sales rank and the buy box. No confirmed product, no box.

**The box.** Image, short clean name, the role line, a "Check price on Amazon" button and the
Associates disclosure above the first link. Inline styles only (Classic Editor), no prices,
availability or ratings (so no "as of" date/time stamp is needed and nothing goes stale), links exactly as Amazon returns them for the site's tracking ID (`default_tag` for sites
without one), `rel="sponsored nofollow noopener"`. Names are plain text because some themes turn
every text link to Amazon into a button; on those sites the button takes the theme's own style.

**Kept current.** `data/products/boxes.json` lists every live box (ASINs and fingerprints only: no
Amazon content in the repo). `.github/workflows/daily-boxes.yml` runs `ace refresh-boxes` every
day: a box whose product went out of stock, lost or changed its image, changed its name or got
blocked is rebuilt by the same rules, or removed if nothing qualifies. A box an editor deleted is
never put back. After three failed calls the run stops calling Amazon. `ace fix --rebuild-boxes`
re-renders every live box (for a design change). Each entry records `placed` (the day the live box
first went up, kept when it is rebuilt), `checked` (the last day the engine confirmed or rebuilt it)
and `confirmed_at` (when the product content it shows was fetched from Amazon).

**How long Amazon data is kept** (`ace/amazon.py`, one named constant per rule). The Creators API
[caching table](https://affiliate-program.amazon.com/creatorsapi/docs/en-us/concepts/best-programming-practices)
allows Offers and BrowseNodeInfo for 1 hour and every other resource (ItemInfo, Images,
DetailPageURL) for 1 day; the [Associates Program Policies](https://affiliate-program.amazon.com/help/operating/policies)
allow ASINs indefinitely, an image *link* (never the image) for 24 hours and other product content
for 24 hours, after which it must be refreshed and re-displayed. Pricing or availability shown from
the API would need a date/time stamp beside it; the boxes show neither.

| Data | Kept for | Constant |
|---|---|---|
| ASINs (the box registry, plan, ledger) | indefinitely | `ASIN_TTL = None` |
| offersV2 (availability, buy box) | 1 hour | `OFFERS_TTL` |
| browseNodeInfo (nodes, sales rank) | 1 hour | `BROWSE_NODE_INFO_TTL` |
| itemInfo (title, brand, features) | 1 day | `ITEM_INFO_TTL` |
| images (links only) | 1 day | `IMAGES_TTL` |
| detailPageURL (Amazon's tagged link) | 1 day | `DETAIL_PAGE_URL_TTL` |
| search answers, ASINs Amazon did not return | 1 hour | `SEARCH_TTL`, `MISSING_TTL` |
| a box's name and image on a live page | 24 hours since fetched | `PRODUCT_CONTENT_MAX_AGE` |

The file cache (`data/amazon/cache/`, never committed) times each part of an item separately and
asks Amazon only for the parts that are out of date. The daily refresh confirms every box with data
fetched in that run.

**Expired content.** A box the daily refresh cannot confirm (no credentials, an outage, the circuit
breaker open) is asked about once more after `FALLBACK_RETRY_WAIT` (5 minutes, the grace period).
If it still cannot be confirmed and its content would pass the 24-hour limit before the next daily
check, it is swapped for the fallback box: the same Associates disclosure and one plain tagged link
per ASIN (`https://www.amazon.com/dp/<ASIN>/?tag=<site tag>`, a self-made link with the tracking ID,
built from the ASIN alone), with no product name, image, price or rating. The swap is an ordinary
dry-run-by-default box edit: backup, fix-log, ledger row `box_fallback`, purge entry, and `fallback`
in the registry. The next check Amazon answers rebuilds the full box by the usual rules. An image
server that does not answer is not an outage of product data: the box stays and is checked again.

**Short links.** `python -m ace resolve-short` (weekly, after the crawl) follows each `amzn.to`,
`amzn.com` and `a.co` link's redirects by hand (at most 6 hops, 10 s each) up to the first Amazon
address, without loading Amazon's page, and keeps only its ASIN, tag, final host and check date in
`data/products/shortlinks.json`. Links are checked again after 30 days. If Amazon refuses the
runner (403, 429, 503) the run stops and keeps the earlier answers. The product behind a short link
counts as the article's own product when its box is built.

Secrets: `AMAZON_CREATORS_CREDENTIAL_ID` and `AMAZON_CREATORS_CREDENTIAL_SECRET` (Associates
Central > Tools > Creators API; credential version 3.1 for amazon.com). Amazon allows the API
only to accounts with 10 qualifying sales in the last 30 days; new credentials get 1 call a second.

## Run it

```bash
pip install -r requirements.txt pytest   # pytest only for the last line
python -m ace run                      # crawl + score + fix drafts, 1-3 minutes
python -m ace run --site plantastichaven.com
python -m ace rank --out reports/2026-11-26   # re-score a saved crawl after adding data (2 seconds)
python -m ace fix --apply             # save the safe fixes to WordPress
python -m ace submit --apply          # tell Bing and other engines about new and changed pages
python -m ace resolve-short           # where each amzn.to link leads (product and tracking ID)
python -m ace ledger --backfill       # add past edits to data/edits.csv from fix logs and backups
python -m ace lift                    # clicks before/after each edit at 7, 14, 28 days (data/lift.json)
python -m ace evidence                # per-URL evidence and edit leases for the other engines (data/evidence/)
python -m ace associates              # read Associates exports into data/associates/summary.json
python -m ace associates --from ~/Downloads/report.zip   # stage downloaded exports (file, folder or .zip) first; raw rows stay git-ignored
python -m ace ga4-audit               # read-only GA4 attribution audit per site (data/ga4/audit.json)
python -m ace ga4-setup [--apply]     # register affiliate_click parameters as GA4 custom dimensions (dry run unless --apply)
python -m ace site                    # build the dashboard into dist/
python -m ace alerts                  # what needs a person, into data/alerts.json (--publish: GitHub issues)
python -m ace plan-new                # plan boxes for pages plan.json does not cover (data/products/plan-auto.json)
python -m pytest -q
```

## Data it uses

`python -m ace pull` downloads everything below straight from the official APIs. There is no row
cap that matters and no third-party connector: each source is pulled in full every run.

| Source | What it gives the engine | Files | Credential |
|---|---|---|---|
| Search Console API | Every page with impressions (clicks, impressions, position), its top 10 queries, the site's daily trend for 90 days | `data/gsc/<domain>/pages.csv`, `queries.csv`, `daily.csv`, `meta.json` | `GSC_SERVICE_ACCOUNT_JSON` |
| Search Console URL Inspection | Google's own verdict for every indexable page: indexed or not, and why (crawled not indexed, discovered not indexed, unknown to Google...), last crawl, the canonical Google chose | `data/gsc/<domain>/index.csv` | same |
| Bing Webmaster API | Daily clicks and impressions (complete), clicks per page and per query (weekly, Bing omits small rows), top queries per page, crawl stats, URLs Bing could not crawl | `data/bing/<domain>/*.csv`, `meta.json` | `BING_API_KEY` |
| Google Analytics Data API | Organic sessions per landing page, Amazon clicks per page (outbound `click` events to Amazon), traffic sources, daily sessions | `data/ga4/<domain>/*.csv`, `meta.json` | `GSC_SERVICE_ACCOUNT_JSON` |
| Per-page weekly series (for lift) | Search Console clicks/impressions/position per page and ISO week, Bing's weekly page rows (all of them, not only the last four), GA4 Amazon clicks and organic landing sessions per page and ISO week; complete weeks only, older weeks kept (up to two years) | `data/{gsc,bing,ga4}/<domain>/page_weekly.csv`, range in `meta.json` | same as each source |
| Index history | Each change of Google's URL Inspection verdict for a page, dated | `data/gsc/<domain>/index_history.csv` | `GSC_SERVICE_ACCOUNT_JSON` |
| Amazon Associates (optional) | Earnings per click by tracking ID, used to weight sites; revenue state per site and tracking ID | exports dropped in `data/associates/` (download by hand); aggregates kept in `summary.json` | none |
| GA4 click attribution setup (`ace ga4-setup`, dry run unless `--apply`) | Per property: which parameters the site's own `affiliate_click` sends (`affiliate_host`, `affiliate_url`, `merchant`, `placement`) and which are not registered as event-scoped custom dimensions, so every value reads "(not set)" and Amazon clicks cannot be attributed; `--apply` only creates those dimensions (never deletes or renames, stops on a property it may not edit, respects GA4's 50-dimension limit). For sites with no affiliate event of their own, `infra/snippets/ace-affiliate-click.php` (staged, installed only with the owner's approval) sends one through the page's gtag, so Consent Mode applies | stdout; the dimensions in GA4 | `GSC_SERVICE_ACCOUNT_JSON` (Editor on the property for `--apply`) |
| GA4 attribution audit (`ace ga4-audit`, read only) | Per site: property readable?, tags on the live home page vs the property's streams (duplicates), enhanced-measurement switches and whether `click`/`scroll` events arrive, Amazon vs other outbound clicks, custom affiliate events and whether they can be attributed to Amazon, possible double counting, the owner's fix per finding | `data/ga4/audit.json` (shown on each site's Analytics card) | `GSC_SERVICE_ACCOUNT_JSON` (or `_FILE`) |

Setup, once:

1. **Google.** One service account reads Search Console and Analytics. Add its email as a *Full*
   user on each Search Console property (URL Inspection needs Full, not Restricted) and as a
   *Viewer* on each Analytics property listed under `ga4_properties` in `sites.yaml`. Put the JSON
   key in the `GSC_SERVICE_ACCOUNT_JSON` repository secret. Details: `ace/gcp.py`.
2. **Bing.** Bing Webmaster Tools > Settings > API access > API key, into the `BING_API_KEY`
   repository secret. Every site must be verified in that Bing account.

How the numbers are used:

- Search demand is Google and Bing together. For several of these sites Bing, Yahoo, DuckDuckGo
  and Ecosia (all Bing's index) send almost all organic visits, so ranking pages by Google alone
  would hide where the money comes from.
- Bing reports pages and queries in weekly buckets labelled by the week's last day; the engine sums
  the last four. Site totals and the trend come from Bing's daily figures, which are complete.
- URL Inspection allows 2,000 checks per property per day. Each run re-checks pages older than
  7 days, most valuable first, so a weekly run covers every page.
- Analytics: when a site lists several properties, the first that records visits for that hostname
  is used, so visits are never counted twice. The dashboard warns when a property records no visits
  or far fewer organic visits than the search engines report sending (a missing or blocked tag).
- Amazon clicks are GA4 `click` events (enhanced measurement, outbound clicks) whose link domain is
  Amazon's. The sites' own `affiliate_click` events cover every network and usually carry no link
  domain, so they are counted apart and never added to `click`. `python -m ace ga4-audit` (read
  only) checks, per site, which of these GA4 actually records and why not (enhanced measurement off,
  a tag loaded only after interaction, two tags, custom parameters not registered), and writes the
  owner's fix per finding to `data/ga4/audit.json`; the dashboard shows them on each site's Analytics
  card. The live home page is read with base64 `data:` scripts decoded (LiteSpeed/WP Rocket put the
  gtag config there). Tag Manager containers are read from googletagmanager.com when it answers.

Associates exports: what the owner downloads, and where it goes.

1. Associates Central > Reports. Set the date range to the **last 30 days** (at least the days since
   the previous export; overlapping exports are de-duplicated, never double counted) and download:
   - **Tracking ID Summary** (one row per tracking ID: clicks, items ordered/shipped, revenue, ad
     fees / earnings). This is the report the engine needs: clicks and earnings from one report and
     period, per tracking ID, so it gives each site's earnings per click.
   - optionally the **Earnings** (fee-earnings) and **Orders** reports: per item, with the tracking
     ID in a column. They add items shipped and ordered; they name products, so the loader moves them
     into `data/associates/raw/` (git-ignored).
   - optionally **Daily Trends** per tracking ID (clicks and items ordered per day). Clicks alone give
     no earnings: a tracking ID with only this report stays `missing`, never $0.
2. Format: CSV (Amazon may save it as `.txt`), TSV or Excel `.xlsx`. XML is not read. Keep the title
   line Amazon puts above the header ("... from 2026-11-09 to 2026-12-06"): it dates the report; without
   it the file name must carry the dates.
3. Put the files in `data/associates/` (the tracking-ID summary can be uploaded through GitHub; drop
   per-item exports into a local checkout) and run `python -m ace associates` (every `ace rank` does
   it too). It writes `data/associates/summary.json` (sums per tracking ID and period only, with a
   validation report: rows skipped and why, duplicate days, overlapping periods) and prints each
   site's revenue state, whether each tracking ID is confirmed as registered to the account (an ID an
   export lists is; `tracking_ids_verified` in `sites.yaml` records one the owner saw in Associates
   Central > Manage Tracking IDs), and the GA4 reconciliation below.
4. GA4 against Associates (`ace/reconcile.py`, written to `data/associates/reconcile.json`): for every
   Associates period that reports clicks, the same days' outbound Amazon clicks from GA4
   (`data/ga4/<domain>/daily.csv` `amazon_clicks`, pulled from the GA4 pull after 2026-12-11), per group
   of sites joined by a tracking ID they share (configured or seen live: `papalex-20` on GearUpToFit,
   Plantastic Haven and Mystical Digits pages joins them with the two default-tag sites). Ratio
   Associates / GA4: `consistent` between 0.5 and 3, `associates_low` (links may carry an ID Amazon
   does not credit), `ga4_low` (click tracking missing), `too_few_clicks` (under 20 both sides). A
   tracking ID with no report for the period makes it `incomplete`, and a site without outbound-click
   tracking or a missing GA4 day makes it `ga4_unavailable`: never 0. Earnings, returns and EPC per
   Associates click and per GA4 click are given only when the period's earnings cover every ID of the
   group. Nothing is split between sites or attributed to a page; a tracking ID on several sites
   counts in no site's own EPC (only once in the portfolio's).

Export formats checked against the parser's documented layouts and synthetic fixtures
(`tests/fixtures/associates/`, `tests/test_revenue_ga4_audit_dec9.py`), not against a real download:
Associates' help pages ("How to Download Reports") could not be opened from the build sandbox, and a
search summary of them names Excel (.xlsx), CSV (saved as .txt) and XML downloads. Column names in the
current Associates Central export are therefore **unverified**: run `ace associates` on the first real
download and check its validation report (a file it cannot read says `not read` with the reason).

Revenue state, per tracking ID and per site (`associates.revenue_states`), judged on the day it is used:

| State | Meaning | Score weight | Revenue / EPC |
|---|---|---|---|
| `missing` | no export reports earnings for the tracking ID (none imported, clicks only, unreadable) | neutral 1.0 | not measured |
| `stale` | the newest day an export covers is more than **10 days** old (or undated) | neutral 1.0 | not measured ("stale: re-export") |
| `measured_zero` | a current export shows $0 (or less) earned | its EPC, 0 | $0 measured |
| `measured` | a current export shows earnings above $0 | its EPC | measured |

10 days is the threshold every other source uses (`STALE_DAYS`): exporting before each weekly run
keeps data current; a monthly export goes stale. A site is `measured` when a current tag of it
earned, `measured_zero` when its current tags all show $0, `stale` when only old data exists,
`missing` otherwise (`complete: false` lists tags still missing). In the score, a tracking ID's
earnings per click counts once it has 50 clicks and a current state, with clicks and earnings from
the same report; only tags in `sites.yaml` (and `default_tag`) count. The states show in
`data/health.json` (`revenue`), on each site's page and the Monetization view of the dashboard, in
the summary report's tracking-ID table, and, once anything has been imported, as the `revenue-data`
alert while a site is `missing` (info) or `stale` (warning). A measured $0 raises no alert.

Files can still be dropped in by hand (Search Console's Pages export as `data/gsc/<domain>/pages.csv`,
`page,amazon_clicks` and `page,sessions` CSVs in `data/ga4/<domain>/`); the next pull replaces them.

## Other affiliate programs

Besides Amazon, the owner earns through 15 other programs (Originality.ai, Writesonic, Frase,
Copy.ai, Pictory, SpreadSimple, Bramework, WordPress.com, Blogify, WPX Hosting, Jasper, Elfsight,
and since 2026-12-02 NeuronWriter, Kinsta and QuillBot), and MarketMuse is retired.
`data/affiliates/programs.yaml` lists each one, reviewed by hand: its exact affiliate link (as it
already appears on the owner's live pages, or as the owner supplied it and it was verified to land
on the program's site; never invent one), a case-sensitive regex of how articles name it, the sites
it may be linked on (Affiliate Marketing for Success for all; Efficient GPT Prompts for the AI
writing and content tools; never the plant, pet, fitness, pest or numerology sites), and optionally
`status: paused` or `status: retired` (the owner's choice). Only the owner edits that file: whether
each link still works (`active` or `dead`, and the day checked) is written by the weekly check to
`data/affiliates/inventory.json` (`status`), which the engine reads; a pause or retirement in
`programs.yaml` always wins. `ace/affiliates.py` loads and validates it: the link's host must be the
program's domain (or its `tracking_host`, e.g. QuillBot's `quillbot.sjv.io`), the link must carry
the program's ID parameter (`id_param`) or, without one, a path that identifies the owner
(NeuronWriter's `/ar/...`, QuillBot's `/qWXYBL`: an href is the owner's when its host and path are
the link's, someone else's when the path differs but starts the same way, or is any other path on
the tracking host), and the brand regex must compile.

Decisions of 2026-12-02: **MarketMuse** is retired (its link now lands on siteimprove.com's
"MarketMuse is now part of Siteimprove" page); **NeuronWriter**, **Kinsta** and **QuillBot** were
added with the owner's links; **Grammarly** is not added (the owner reports its program no longer
works).

| What | How |
|---|---|
| Audit | Every crawled page records its non-Amazon affiliate links (`{program, href, rel_ok}`; the owner's programs by domain and ID, and the networks by tracking host: Impact, ShareASale, Awin, CJ, Rakuten, ClickBank, Skimlinks, Sovrn, PartnerStack, AvantLink, FlexOffers, Refersion, Digistore24, eBay, Walmart, Target, Best Buy) and the programs whose mention the fixer would link. A link to one of the owner's programs carrying someone else's ID is recorded with `id_ok: false`, does not count as the owner's link and is never rewritten. No article text. Findings: `affiliate_link_missing_sponsored`, `affiliate_mention_unlinked`, `affiliate_foreign_id`. |
| `affiliate_links` fix | For each active program allowed on the site that the post does not link yet, the first mention in paragraph, list-item or table-cell text becomes `<a href="LINK" rel="sponsored nofollow noopener" target="_blank">`. In a classic post without `<p>`, the blank-line-separated text runs count as paragraphs (as WordPress's wpautop renders them). Never in headings, links, comments, scripts, styles, code, shortcodes (an enclosing shortcode's whole content included), HTML character references, the engine's box or blocks another plugin owns; at most 3 of the site's programs per post; a second run adds nothing. A bare "Jasper" (also a crystal) never matches. When it links anything, a general statement goes at the top unless one already opens the post before the first new link ("contains affiliate links" / "may earn a commission" wording; Amazon-only wording and the product box do not count): "This article contains affiliate links. If you buy through them, {site} may earn a commission at no extra cost to you." Verified on the live page (a new link inside another link or a button is refused as `affiliate_link_inside_another_link_or_button`); ledger change `affiliate_link_added`, naming the programs. Only the weekly `ace fix` makes it: remove-box and rebuild-box change the box (and the Amazon disclosure) only. |
| Opt-outs | A link the engine added that is gone from the post (an editor removed it, or `ace rollback` undid that save) is recorded in `data/affiliates/skip.json` as `{url, program}`; that program is never linked on that page again, and the audit stops reporting its mention there. |
| Retired programs | `status: retired` in `programs.yaml`: the program is never linked again, its link is not checked, and the weekly `ace fix` (with `affiliate_links` in `auto_fix`) takes the owner's own links to it (the owner's ID, or a path program's link) out of the posts on the program's sites, pages found by the audit and the inventory, then confirmed in the post body: the `<a>` is unwrapped and its text kept exactly. Someone else's link to the program and a plain link to its site stay. Same safe write path as every fix: backup, fingerprint, live check that visitors no longer get the link (`retired_affiliate_link_still_live` otherwise), ledger change `affiliate_link_removed` (never a lift regression), purge-queue marker `!` plus the link. A link only a render layer adds (the post body has none) is reported as `retired_link_added_at_render` and never fought. A core button block keeps its `<a>` and loses only the link; a link inside a block another plugin owns is left for the owner (`retired_link_in_plugin_block`). After `ace rollback` of such a removal the links stay on that page for good (`skip.json`, `retired_link_kept_after_rollback`). |
| `affiliate_rel` fix | Program and network links (ClickBank hoplinks included) without `sponsored` get `sponsored nofollow noopener` merged into their `rel`. Ledger change `affiliate_rel_added`. |
| `ace affiliates --discover` | `data/affiliates/inventory.json` from the latest audit: per program and network, links, pages, sites, IDs seen, links missing `sponsored`, pages with a mention to link. |
| `ace affiliates --check` | Opens each program's link: HTTP 200 on the program's domain is `active`, anything else `dead` (a bot wall, 401/403/429, leaves the status as it is; `paused` and `retired` are never opened; a link on a tracking host must still end on the program's domain). Writes the result to `inventory.json`, never to `programs.yaml`. A dead program gets no new links. A failure of this weekly step is recorded in `data/health.json` (raising the run-failed alert), and a `programs.yaml` that does not load is written there as `affiliate_programs_error`. |

ClickBank hoplinks (gearuptofit.com, mysticaldigits.com) are audited and get `rel` only; the engine
never places new ones. The dashboard shows an "Affiliate programs" card under Overview and each
page's affiliate links in its detail panel.

## Weekly automation

`.github/workflows/weekly-audit.yml` runs every Monday, in this order:

1. `ace audit`: crawl and audit every site (read-only). Incremental: only pages whose sitemap lastmod
   moved, new pages and a rotating quarter are fetched; a template change seen on unchanged pages
   fetches every page (`ace/crawlcache.py`, fingerprints in the Actions cache; `--full-crawl` for all).
2. `ace resolve-short`: follow each amzn.to short link's redirects (outbound requests to the
   short-link hosts; stores only product ID, tracking ID and store).
3. `ace affiliates --discover --check`: inventory the owner's other affiliate programs from the audit
   (`data/affiliates/inventory.json`) and open each program's link once; a link that no longer works
   turns the program `dead` in the inventory's `status` (see Other affiliate programs).
4. `ace pull`: Search Console, Bing and Analytics (each source is skipped while its secret is missing).
   Then `ace search-health`: each site's weekly Google trend over 16 months, the week a drop started, the
   confirmed Google updates it coincides with (`data/google-updates.yaml`) and what is ruled out (robots,
   home page inspection, sitemaps): `data/search-health.json`, alerts `search-drop:<site>` and `search-demand`.
   Bing (one call a second, throttled per account) runs beside the Google sources, and URL inspection
   checks four properties at once under a 480-a-minute cap per property. A full pull with every page
   of every site inspected took 7 min 20 s on 2026-12-04, against 26 min for the one-at-a-time version.
   Data files are replaced in one step (`ace/safeio.py`), so a cancelled run never leaves half a file.
5. `ace rank`: score pages and write the report.
6. `ace action-pack`: refresh copy-paste packs (`data/actionpacks/`) for non-WordPress sites and reviewed SEO copy.
7. `ace lift`: clicks before and after each edit (see below), then each site's circuit breaker and
   expansion caps (`data/guard.json`, see The fixer).
8. `ace evidence`: writes what ACE knows per URL for the other engines and its edit leases
   (`data/evidence/`, contract in `docs/evidence-contract.md`): status, noindex, canonical, Google's
   verdict and last crawl, Search Console, Bing, GA4 and Amazon clicks, the last engine edit, the
   lease on the page and its index priority (unindexed pages that already send Amazon clicks first;
   `sites.json` flags a site Google indexes almost none of, where per-URL submission will not help).
   The fix, refresh-boxes and seo-copy steps make no optional edit on a page another engine has leased
   (`held_leased_by_another_engine`; since 2026-12-17 the daily box refresh reads the leases too: the
   audit found 16 gearuptofit.com posts saved by both engines within 3 days after 12-11, all from the
   daily box refresh, which did not read the AEO claims). Only deadline work goes out on a leased page,
   under the shared URL lock and after a re-read of the post: compliance fixes (rel, disclosure, blocked,
   affiliate rel, retired program links), a box Amazon's 24-hour limit forces (the fallback box, or a
   rebuild of a box showing a product that is gone, blocked or changed) and the owner's `ace withdraw`.
   The AEO engine's own claims (`data/coord/<domain>.json` in douphealth/aeo-optimization, rewritten
   daily) add leases: a `meta_trim` edit leases the page's title and description (seo-copy holds it),
   any other edit its content and links (the fixer holds it) for 3 days. Fail closed (`ace/coord.py`):
   when a site's file is unreadable, not valid `portfolio-coord/1` for that domain, or more than 2 days
   old, every page on the site counts as leased: the fixer saves only deadline work there (as above; the
   rest is `held_coordination_unknown` in the fix log), seo-copy saves nothing there, and the run log says why.
   Before every save the fixer re-reads the post and saves only if its body is still the one it read
   (`skipped_post_changed_during_run` otherwise), with or without the shared lock store (`ACE_LOCKS_URL`).
   It also compares the article's Amazon links before and after the edit (the engine's own box left
   out of both sides) and saves nothing (`aborted_would_lose_affiliate_links`, a blocking status) when
   a link or an ASIN would go, or a link would gain a tracking ID the site does not own (or none).
   Allowed: links added, a short link expanded, a re-tag to the site's own ID, and a blocked product's
   link turned into a search by the `blocked` fix. Replayed on 388 consecutive backup pairs it flagged
   none; it caught all 717 one-link removals made from those backups.
   A new product box goes only where Google can index the page as it stands: an unintended noindex
   (not matched by `noindex_ok`) or a canonical naming another URL routes the page to the Index Engine
   instead (`routed_to_index_engine`; `review_noindex` / `review_canonical` in
   `data/evidence/index-opportunities.csv`). Compliance fixes still run; a box already there stays.
   The `tags` fix re-tags links only to a tracking ID confirmed as registered to the account: listed in
   an imported Associates export, or recorded by the owner under `tracking_ids_verified` in
   `sites.yaml` (`held_tracking_id_unconfirmed` otherwise; `tracking_ids` in `data/health.json`).
9. `ace plan-new --verify`: plan product boxes for new pages; with the Creators API secrets,
   `--verify` calls the Creators API to check that real products pass each entry's checks.
10. `ace fix --apply`: writes to live posts (see Safety); new boxes and affiliate links only as
    `data/guard.json` allows.
11. `ace purge-queue --from-log`: queues every page this run saved in `data/purge-queue.json` (also
    the ones a visitor fetch already showed fresh: other edge servers can keep the old page for hours); the gateway Worker purges them from Cloudflare within about
    10 minutes of the commit and checks they now see the change (see Remote control).
12. `ace heal --apply`: undoes engine edits after which a page left Google's index or turned noindex
    (`data/lift.json` hard rules), at most 3 pages a run: a product box is withdrawn for good, added
    affiliate links are rolled back. Its fix log (`reports/heal-<date>/`) is queued for the purge like the fix step's.
13. `ace seo-copy --apply`: saves the reviewed titles and meta descriptions in `data/seo/copy.csv` on
    Yoast sites (backup, ledger row `seo_copy`, purge entry); rows already live are left alone.
    After edits complete, `ace evidence` and `ace lift` refresh leases, lift, and site guards immediately.
14. `ace gaps` (read-only): one reason per live commercial page with no Amazon link, first that holds:
    a box another editor or a site filter took down, a stored box the live page does not show, not
    WordPress, noindex, the owner's pause, an open breaker, no product, the plan's no-box decision, a
    failed critic, queued, not planned; with who acts on it (`data/monetization-gaps.json`, Today page).
    `ace seo-drafts` (reads the live pages only): a brief per page the crawl flags `low_serp_ctr` or
    `low_bing_ctr`, with its live title and description, its top queries per engine and whether the
    title carries the top query; empty new_title / new_meta_description / reviewed_by for a reviewer
    (`data/seo/drafts.csv`; a reviewer's columns survive the weekly refresh). Pages already in
    `data/seo/copy.csv` or rolled back are left out.
    `ace submit --apply`: sends new and changed URLs to IndexNow.
15. `ace health`: records what each step really did.
16. `ace alerts --publish`: opens, updates and closes GitHub issues.
17. `ace vault push` and `ace vault verify --new`: copy backups and private analytics to the access-controlled
    store and prove each new copy restores (only once the `ACE_VAULT_URL` secret is set; deletes nothing).
18. Commit and push (`tools/push.sh`).

The fixer only touches sites whose `WP_AUTH_<DOMAIN>` repository secret is set; with no secrets it
changes nothing. `.github/workflows/daily-boxes.yml` also runs `ace refresh-boxes --apply` every day,
followed by the same purge-queue step. `.github/workflows/control.yml` runs one action at a time
for the dashboard's buttons (see Remote control).
`docs/experiments.md` records each live change with its baseline. `.github/workflows/tests.yml`
runs the unit tests and the Node sign-in tests on every push.

### Lift after edits

`ace lift` (weekly, after the pull and the rank) measures every ledger edit at 7, 14 and 28 days:
whole weeks after the edit's week against the same number of weeks before it, from the weekly
series above. A window stays `pending` until the slowest source covers it (Search Console ends three
days back, GA4 two, Bing at its last full week). It tests GA4 Amazon clicks when the page had at
least 8 in the before window, else Google + Bing clicks (8), else impressions (30); with less it is
`insufficient_data`. A one-sided exact test (Poisson rate ratio) at p < 0.05 marks `regression` or
`improved`. Regardless of statistics, an edit is a `regression` when the page turned noindex, lost
Google's PASS verdict or lost all its Amazon links afterwards. Groups of edits (site x change type)
apply a 25% rule, only once their before window holds 175 events. Regressions open one
`regression:<site>` alert each (URLs and counts only). Details: `ace/lift.py`.

Matched controls separate an edit from a site-wide swing (a season, a Google update, a crawl wave).
For each window, the controls are pages on the same site with no engine edit from the before
window's first day to the after window's last (daily box refreshes do not count), whose count of the
same metric in the before window is half to twice the edited page's. With at least 10 of them, a
single edit is tested against its before count moved by their ratio, and a cohort's 25% rule applies
to its adjusted ratio (its ratio / its members' controls' ratio, a difference-in-differences on the
log scale) once members with controls hold 80% of its before count: the window says
`control: "matched"`, with `control_pages`, `control_ratio`, `adjusted_ratio` and the unadjusted
`raw_status`. With fewer, the window is decided as before and says `control: "none"`. On the data
of 2026-12-09 every after window was still pending; 20 of 39 cohorts already had controls for some
pending window, and 6 had them for 80% of their before count (most sites' visited pages have all
been edited, so their controls are few).

Overdispersion. Page counts move far more from week to week than independent events would
(impressions come in clusters), so the exact test alone called ordinary swings significant: applied to
pages the engine never edited, with a fake edit date, it flagged 43-62% as regressions and 14-27% as
improvements (2026-12-09 data). Each site's dispersion per metric and window length is now read off its
own history (every pair of adjacent windows of every untouched page; Pearson's estimate, around "no
change", or around the site's ratio when controls are matched), and both counts are divided by it before
the test (quasi-Poisson). On the same placebo: 0-5% regressions, 0-4% improvements. A site with under 30
such pairs uses the portfolio's estimate. A fall to zero alone is not evidence (8.6-12% of untouched
pages with 30+ impressions had none in the next window): a page Google dropped is the `lost_index` rule.

### Randomized holdout experiments

Lift is observational: pages picked for an edit are rarely average ones. For a causal read, the owner
starts an experiment: `python -m ace experiment start --site D --fix box --share 0.2` (only `box` and
`affiliate_links`, the fixes that add new content; compliance fixes are never withheld; share at most
0.5). From the next run, each page newly eligible for that fix is assigned, by a secret salt drawn at the
start, to `treat` (fixed as usual) or `holdout` (the fix withheld), and its first exposure is appended to
`data/experiments/exposures.csv`. `ace lift` (and `ace experiment report`) then writes
`data/experiments/results.json`: GA4 Amazon clicks over the 4 whole weeks after each page's first
exposure minus the 4 before, treat minus holdout per page (intention to treat), a seeded permutation
p-value, and est. incremental clicks and, where a current Associates report gives the site an EPC, est.
commission (never earnings). Pages another engine, an outside editor or a different engine edit touched
in their window are left out; when contamination differs between arms by over 10 points the result is
`contaminated`. Sites whose GA4 does not measure Amazon clicks get `no_telemetry`. `ace experiment
stop --id ID` ends it; held-out pages become eligible on the next run. No experiment runs by default.

### Run records, health and alerts

A green step is not proof of work: a step with no credentials skips and still ends green. After the
WordPress steps each run calls `ace health`, which writes:

| File | What it says |
|---|---|
| `data/health.json` | Each step as `ran`, `skipped: <why>` or `failed: <why>` (a pull that skipped every source is `skipped`, whatever its exit code), `did_work` (false when every data and fix step skipped), whether the Amazon circuit breaker tripped, the run's Creators API calls (from `data/amazon-breaker.json`, written by `ace fix` and `ace refresh-boxes`), the stale data sources and, in `site_guard_open`, each site whose circuit breaker is open (`data/guard.json`) with its reasons |
| `data/last-run.json` | The weekly run record the dashboard reads; a skipped step says `skipped: <why>`, never `success`. `last_scheduled` is the last run started by the schedule |
| `data/last-refresh.json` | The same record for the daily box refresh |

`ace alerts --publish` then writes `data/alerts.json` and keeps one GitHub issue (label `ace-alert`,
the condition's key in a hidden comment) per open condition: the run did nothing, a step failed, the
Amazon breaker tripped, data is stale (skipped in the last pull or older than 10 days), a site lost
more than 10% of its Amazon links on the pages both of the latest two reports crawled, a page with
Amazon links turned noindex (paths listed in a site's `noindex_ok` regex in `sites.yaml` are
exempt), Analytics records about zero organic visits against 30 or more search clicks, Associates
earnings are missing or stale for a site once exports have been imported (`revenue-data`), or the weekly
audit missed its schedule (none in 8 days; the daily refresh checks this too). An issue is rewritten
when its condition changes and closed when a run that could check it finds it clear. The repository
is public, so issues hold only the sites' public URLs, counts and secret *names*; other links and
anything shaped like a credential are removed before publishing. With the optional
`ALERT_WEBHOOK_URL` secret each change is also POSTed there as `{"text": ..., "changes": [...]}`.
Locally, `python -m ace alerts` only writes the JSON.

### Pushing without losing work

Both workflows commit through `tools/push.sh MESSAGE PATH...`: it rebases onto the remote branch,
retries with backoff and **exits non-zero** if it cannot push, so the job fails and the backups and
`data/products/boxes.json` are kept as a workflow artifact instead of being dropped. The artifact
holds the run's commit as `unpushed.bundle`: restore it with `git fetch unpushed.bundle HEAD:restore
&& git checkout restore && PUSH_REPLAY=1 PUSH_BRANCH=main tools/push.sh "restore" data reports backups`,
which rebases it onto main through the merge drivers below (`PUSH_REPLAY` keeps main's newer copy of
every other conflicted file, such as run records, health, alerts, `data/gsc/...`, `data/lift.json` or a
same-day report, and main's fix-log row unless only the restored run saved that page, so an old
`data/last-run.json` does not make the weekly run look overdue and a later run does not block the restore). Never copy the artifact's data files over a
checkout: they are whole-file snapshots and would drop what later runs pushed.
`data/products/boxes.json` is merged by page URL (`ace/registry_merge.py`: union of both sides, the
newer `checked`/`run` wins for the same page, `removed_by_editor` is never dropped), through the
`ace-registry` merge driver named in `.gitattributes`. Git does not store driver settings, so
`tools/push.sh` and the workflows register it; in a working copy, once:

```bash
git config merge.ace-registry.name "product-box registry merge by URL"
git config merge.ace-registry.driver "python -m ace.registry_merge %O %A %B"
```

`data/affiliates/inventory.json` is rebuilt by every weekly run, so on a conflict this run's copy
wins; the affiliate opt-outs in `data/affiliates/skip.json` are merged by page and program
(`python -m ace.affiliates merge`). No run writes `data/affiliates/programs.yaml`, so the owner's
edits to it never conflict with a run. The push-failed artifacts include `data/affiliates/`.

## OneLink, cache purge and the Action Pack

**OneLink** (`ace/onelink.py`) is detect-and-report only: the render-time snippets own every
Amazon script and no website is changed. What Amazon documents (these pages could not be fetched
from the engine's session, which cannot reach Amazon's hosts; they were read through search-index
excerpts, so re-check them in Associates Central):
[OneLink setup](https://affiliate-program.amazon.com/help/node/topic/G62UTXAN2H3MRGJL) is done in
Associates Central (Tools > OneLink: link the stores, pick a default tracking ID for each), or a US
store ID can be [configured to earn globally](https://affiliate-program.amazon.com/resource-center/onelink/),
and OneLink ["does not require any specific changes on your site"](https://affiliate-program.amazon.com/resource-center/onelink-launch).
The ad-instance loader `z-na.amazon-adsystem.com/widgets/onejs?MarketPlace=US&adInstanceId=...` is
Amazon's current script form ([oneTag](https://affiliate-program.amazon.com/help/node/topic/GZ2P5RSW6AMWWKTM));
Native Shopping Ads has an Amazon [deprecation notice](https://affiliate-program.amazon.com/help/node/topic/G5X698A7EQ8DURAB)
(its dates were not readable). The audit sorts each site into one state, worst first:

| State | What the pages show | Owner action |
|---|---|---|
| `broken` (`amazon_script_unfilled`) | an `amzn_assoc_*` value or `adInstanceId` that is still a template placeholder (`{{link_id}}`, `%ID%`, `YOUR_...`), or a widget with no `amzn_assoc_tracking_id` | remove the snippet, or fill it in from Associates Central |
| `legacy` (`amazon_widget_legacy`) | `amzn_assoc_*` settings, the `widgets/q?...Operation=GetScript&ID=OneJS` loader or the onejs loader without `adInstanceId` (Native Shopping Ads, `link_enhancement_widget`) | remove the widget from the snippet; it is not OneLink |
| `onelink` | `sites.yaml` records OneLink as set up (`global_earning: true` or `regional_tags`) | re-check Associates Central now and then, update `verified` |
| `script_unrecorded` (`onelink_not_recorded`) | an ad-instance script, no `onelink:` entry | check the ad instance is yours, record it |
| `none` (`onelink_not_set_up`, "OneLink not confirmed") | nothing, and nothing in `sites.yaml` | set OneLink up in Associates Central, record it |

A page that loads ad instances other than the recorded `ad_instance_id` is `onelink_config_mismatch`;
widget tracking IDs are audited like link tags (`native_ads_foreign_tag`, `native_ads_other_site_tag`).
Only real `<script>` elements count, never code samples in the article. pages.csv carries
`legacy_widgets` and `script_problems` per page; the dashboard's OneLink card shows the state.

What the owner provides in `sites.yaml`, per site, from Associates Central > Tools > OneLink:
`global_earning: true` if the store ID earns globally, otherwise `regional_tags` (each linked store's
country code and default tracking ID, e.g. `{GB: <id>-21, DE: <id>-21, CA: <id>-20}`);
`ad_instance_id` only if a page loads the onejs script with one; and `verified` (the day it was
checked). The entry is checked for format; an entry that does not say how OneLink is set up is
`onelink_config_invalid`.

**Cache purge** (`ace/cdn.py`): `python -m ace purge --url URL --expect 'data-asins="..."' --apply`
purges the URL from Cloudflare, then fetches it as a visitor would (no cache-buster) until the
expected text shows, with backoff. A page still stale is reported by layer: Cloudflare's edge, the
site's own page cache (LiteSpeed and similar report a HIT) or the origin itself. Only with
`purge_everything_ok: true` on the site does it purge the whole zone, once. Without `--apply` it
only checks. Needs `CF_PURGE_TOKEN` (Zone > Cache Purge, plus Zone > Zone Read unless the site sets
`cloudflare_zone`). The workflows no longer call it: they queue saved pages in
`data/purge-queue.json` and the gateway Worker purges and checks them (see Remote control).
`cdn.after_save()` and `cdn.stale_alerts()` are not wired into a workflow.

**Action Pack** (`ace/actionpack.py`): `python -m ace action-pack` reads the latest audit and
writes `data/actionpacks/<domain>.md` plus `index.json`. For sites with `wordpress: false` it lists
every open finding per page with the exact fix to paste (tagged link, `rel`, disclosure, where the
box goes). Replacement links use the site's own tracking ID, or `default_tag` only when the site
sets `default_tag_ok: true`. For every site it shows SEO titles and descriptions from
`data/seo/copy.csv` (`url,new_title,new_meta_description,reviewed_by`), written and reviewed by a
person, next to the current ones, the top queries and the site's SEO plugin. On Yoast sites
`ace seo-copy --apply` saves reviewed rows itself; the pack covers the other plugins (Mice Gone Guide
runs Squirrly) and titles a render-time snippet overrides. The pack holds no secrets and no Amazon
product text.

**SEO copy** (`ace/seocopy.py`): a row in `data/seo/copy.csv` goes live only with `reviewed_by`
filled and only on a site whose REST index lists `yoast/v1`. Checks before saving: title 20-70 and
description 70-170 characters, no Yoast `%%` variables, no escaped-unicode residue (`55u201360u00b0F`
was live in one Plantastic Haven description), no line breaks. A page whose live `<title>` does not
start like the title Yoast renders is `overridden` (a snippet sets it; nothing is saved).
GearUpToFit trims long titles and adds `| GearUpToFit` itself, so its rows carry no brand. After
the save the old values are in `backups/<domain>/<id>-seo-<run>.json`, the ledger row lets
`ace lift` measure the change, and the page is queued for the purge.

## What has and hasn't been tested

| Part | Status |
|---|---|
| Crawl, link audit, scoring, near-duplicate detection, reports, fix drafts | Run live on all 9 sites on 2026-11-25, 2026-11-26 and 2026-11-27; 45 unit tests pass |
| Fixer: product boxes | Applied to 4 live Plantastic Haven posts and confirmed on the rendered pages |
| Fixer: blocked-product links | Applied to 12 live Plantastic Haven posts and confirmed on the rendered pages |
| Search-engine submission (`ace submit`) | 2,386 pages sent for all 9 sites on 2026-11-26 and accepted; a repeat run sends only changed pages |
| Fixer: tracking IDs | Saved once on a live post; the save worked but a render-time layer overrode it |
| Fixer: rel and disclosure edits | Unit-tested and dry-run against live content. Not applied to a live site |
| Change tracking between reports | Unit-tested, and run live once (no changes between the two days) |
| Search Console API pull, URL Inspection, Bing Webmaster pull, Analytics pull (`ace pull`) | Run live for all 9 sites on 2026-11-27 with the real credentials; unit-tested against fake APIs |
| Associates import (`ace associates`) | Unit-tested with the four report layouts (CSV, TSV, XLSX, UTF-16, Total rows, duplicates, overlaps) and end to end on synthetic exports (revenue states through weights, EPC, dashboard, health and alerts). Not yet run on a real Associates export |
| GA4 attribution audit (`ace ga4-audit`) | Run live 2026-12-09 on all nine sites (`data/ga4/audit.json`); unit-tested with canned Admin/Data API answers |
| Weekly series, index history, lift (`ace lift`) | Unit-tested against fake APIs and series; run on the real ledger (every edit pending until the first pull with credentials writes the weekly series) |
| GitHub Actions: tests | Passed on GitHub on 2026-11-26 |
| GitHub Actions: weekly audit | Ran on GitHub on 2026-11-26: all 2,384 pages loaded, report committed in about 100 seconds. The fixer step ran with no login secrets, so it changed nothing there |

Not included: checking whether linked products are still in stock. Amazon answers automated
requests with a robot check, so a reliable check needs Amazon's own product API.

## Monetization

The dashboard's Monetization view (`#/money`, built by `ace/intelligence.py` into
`data.json` → `intelligence`) ranks revenue levers from the latest audit. It reads only files
the build already has and never edits a site.

- **CTR calibration.** Targets come from this portfolio's own page-level CTR per source
  (Google from the report's `gsc_*` columns, Bing from `bing_*`) and position bucket. Each
  bucket's observed CTR is shrunk toward the default curve (`score.expected_ctr`, 1,000
  pseudo-impressions) and capped at its 95% upper bound, so a target never exceeds what the
  evidence supports. Buckets under 1,000 impressions or 10 clicks are marked thin; a bucket
  with no observations sets no target. The table is shown under "CTR calibration".
- **Exclusions.** Pages with `noindex`, `canonical_elsewhere`, `redirects` or `http_*` are not
  SEO recovery work. A site's `noindex_ok` only says noindex is acceptable on those paths (the
  `noindex` code already excludes such pages, and `earning_page_noindexed` is not raised for
  them). `skip_fix` app paths stay CTR and indexation work, marked "edit outside WordPress".
- **Tracking findings.** Loss codes (`untagged_link`, `foreign_tag`, `native_ads_foreign_tag`,
  `short_link_untagged`, `affiliate_foreign_id`: no ID or another account's) count the page's
  measured GA4 Amazon clicks as "at stake". Attribution codes (`other_site_tag`,
  `native_ads_other_site_tag`, `short_link_foreign_tag`, `onelink_config_mismatch`: credited to
  another tracking ID) never count clicks or revenue at stake, nor do `amazon_widget_legacy` and
  `amazon_script_unfilled` (a widget to remove or finish). The dashboard re-derives a stored
  `native_ads_foreign_tag` from the row's `native_ads_tags` with the current rules
  (`site.rescore_stored`), so an older report does not call an owned widget ID a loss.
- **Unknown is not zero.** Each pillar and lever shows "measured of total" pages; a page without
  the metric is left out of both. Missing values show as "Not measured".
- **Freshness and GA4 coverage.** Per source (Search Console, Bing, GA4, URL inspection, audit,
  Associates): the newest data date, its age and whether it is stale (over 10 days) or the last
  pull (`data/pull-status.json`) had a problem. Per site: GA4 property, pages with sessions and
  whether any Amazon click event was ever recorded. A site with sessions and no Amazon event
  anywhere is "event tracking not measured", not a conversion failure. A site with an open
  `ga4-organic` alert, a GA health warning or `"flags": ["ga_unreliable"]` in
  `data/ga4/<site>/meta.json` is "GA unknown".
- **Ranking.** Opportunities sort by expected affiliate clicks, then by the lever's own value.
  Per lever: CTR = extra search clicks × the site's measured Amazon clicks per session; tracking
  = measured GA4 Amazon clicks on the page (loss findings only); commercial = page demand
  (search clicks or sessions) × the site's rate; indexation and outbound = not modeled (ranked by
  Bing clicks and landing sessions). Without trusted GA4 events the rate is unknown. A page needs
  100 impressions from a source (`MIN_PAGE_IMPRESSIONS`) at positions 1-12 for a CTR target.
  Revenue is filled in only from measured Associates earnings per click (`ace associates` →
  `data/associates/summary.json`), and only when clicks and earnings come from the same
  Associates report, and only from tags whose revenue state is current (`measured` or
  `measured_zero`; `missing` and `stale` give no EPC); negative net earnings give no EPC. Without it
  revenue is "Not measured - import Associates reports". Each site's state is listed beside it.
- **Confidence.** From the sample: CTR uses the page's impressions (under 300 low, 300-999
  medium, 1,000+ high); indexation, outbound and commercial use their own demand thresholds in
  `ace/intelligence.py`. Then one step down for each of: a stale (over 10 days, judged per site
  for Search Console, Bing, GA4 and URL inspection) or degraded source, an input of the
  opportunity that is not measured, a thin calibration bucket. Effort and risk are fixed per
  lever (`LEVERS`): tracking small/medium, CTR small/low, indexation medium/low, outbound
  medium/low, commercial medium/medium. Each opportunity notes what is measured and what is
  modeled.
- **Measuring outcomes.** Each opportunity shows the lift engine's (`ace/lift.py`,
  `data/lift.json`) status for past engine edits on that page; each lever names the lift metric
  and 7/14/28-day windows to judge it with.
- **Scenario calculator.** Your own click-rate and EPC assumptions applied to the modeled extra
  search clicks. Its result is a modeled scenario, not a forecast or measured revenue.

## How the score works

`score = reachable clicks × monetization gap × value weight` (see `ace/score.py`). Reachable
clicks is the larger of real Google clicks and impressions × a typical click-through rate for the
page's position. Those typical rates are an assumption, set in one table at the top of the file.
The score orders the work; it is not a revenue forecast.

## Safety

- Quiet saves (`ace/quiet.py`, since 2026-12-17). No engine edit is a content change, so none may move
  WordPress's modified date: every fixer and seo-copy save carries the AEO engine helper's
  `keep_modified` (douphealth/aeo-optimization `infra/wordpress/aeo-engine-helper.php`, asked once per
  site and run at `/wp-json/aeo/v1/ping`). Where the helper does not offer it, the save waits
  (`held_keep_modified_unavailable`) and the run says so (`reports/<run>/keep-modified.json`, the
  `keep-modified:<site>` alert); a date that moves anyway stops the site's other saves for the run. Only
  deadline work is saved without it, and the moved date is counted and reported: a box Amazon's 24-hour
  limit forces (fallback, forced rebuild), a box taken down (no product left, `ace withdraw`) and
  compliance fixes (rel, disclosure, blocked or retired links). Where the helper exists those still ask
  it to keep the date, also after a save moved it. Box saves are capped at 5% of a site's pages a day
  (1% while a Google core or spam update rolls out; an update with no end holds at most 30 days after
  its start unless the AEO engine's list says it still rolls). A stale box keeps its old `confirmed_at` until a rebuild saves, so a held rebuild
  still reaches the expiry sweep. Undo commands keep the date where they can
  and are never held. Box refresh saves are capped at 5% of a site's pages a day (1% while a Google
  core or spam update rolls out and for 10 days after it ends, from the AEO engine's
  `data/google/updates.json` and `data/google-updates.yaml`), counted from the edit ledger; refreshes
  Amazon's 24-hour rule forces (a product gone, changed, blocked) are never capped but count
  (`held_daily_refresh_cap`). seo-copy never puts its query-led title on a YMYL (health, safety, weight
  loss, nutrition, money, legal) or product page (the AEO engine's tier_a rule, plus buyer's guides,
  pros and cons and spelled-out top lists); there only the
  description goes. `ace seo-copy --audit-titles` lists the engine's earlier title rewrites
  (`docs/query-led-titles-2026-12-17.csv`); it reverts nothing.

- The audit is read-only. These commands write to a live site or its CDN, and only with `--apply`
  (without it each is a dry run):
  - `ace fix --apply` saves post bodies, only the fixes named in `auto_fix` (weekly, unattended),
    including links to the owner's other affiliate programs, only from `data/affiliates/programs.yaml`;
    new boxes and affiliate links pause on a site whose circuit breaker is open and go on at most
    10 new pages per site and run until measured against matched controls (`data/guard.json`),
    and fail closed: no new box or link while `data/guard.json` is missing, over 8 days old, came
    from a failed `ace lift`, has no entry for the site, or the site's Search Console pull is over
    10 days old or its Analytics click telemetry is missing or stale (compliance repairs and the
    upkeep of live boxes still run);
  - `ace refresh-boxes --apply` rebuilds or removes live product boxes (daily, unattended);
  - `ace rollback --apply` restores a post body from `backups/`;
  - `ace withdraw --apply` takes the engine's product box off a page and marks it withdrawn in the plan;
  - `ace seo-copy --apply` saves reviewed Yoast titles and meta descriptions from `data/seo/copy.csv`
    (weekly, unattended; `--rollback --url <page> --apply` restores the backup);
  - `ace purge --apply` purges URLs (or, with `purge_everything_ok`, the whole zone) from Cloudflare.
  The gateway Worker purges queued URLs (never a whole zone) and only on the sites in `SITE_DOMAINS`;
  its `/api/action` only starts `control.yml`, which checks the page with `ace check-url` first.
  `ace submit --apply` changes no site but sends URLs to IndexNow; `ace resolve-short`,
  `ace affiliates --check` and `ace plan-new --verify` only read (amzn.to redirects, each program's
  affiliate link once a week, the Creators API).
- Fix drafts reuse only products already linked on that page, with that page's own tracking ID.
- This repository holds Search Console data and a list of each site's weaknesses, so it is best
  kept private. Never commit a service-account key.
