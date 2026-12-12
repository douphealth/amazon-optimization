# Release 2026-12-12: revenue truth, measurement, lift integrity, gateway dispatch

Branch `ace-p9-revenue-os` from `main` at `df7664d`. Every number below was measured on 2026-12-11/12
in the session container against the repository's own `data/` and `reports/`. Goals that are not
met are marked as goals, not achievements.

## Status

| Area | Defect | Fixed | Verified (test fails on old code, passes now) | Blocked on |
|---|---|---|---|---|
| Revenue | refund signs (`$-1.20`, `−$1.20`, `$(1.20)`, `1.20-`) read positive | yes | 4 of 6 notations failed before | – |
| Revenue | non-US `-21`/`-22` IDs and lowercase `(gbp)` headers summed as USD | yes | yes | – |
| Revenue | report words in a file name read as the tracking ID | yes | yes | – |
| Revenue | missing earnings/returns column read as measured $0 | yes | yes | – |
| Revenue | an older preferred export beat a newer one | yes | yes | – |
| Revenue | an old good month hid a current $0 (state judged on all time) | yes (last 30 days) | yes | – |
| Revenue | re-import dropped what each export could say | yes | yes | – |
| Revenue | an ID given only by a file name counted as registered | yes | guard (old code also passed) | – |
| Revenue | net refunds gave negative ranking weights | yes (floor 0) | yes | – |
| Revenue | shared-tag / partial EPC labelled "Measured" | yes (pooled / partial) | yes | – |
| Revenue | real revenue per site | – | – | **owner: Associates exports** (`data/associates/` holds none) |
| GA4 | `www.amazon.com` never matched GA4 FULL_REGEXP | yes | yes | – |
| GA4 | frenchyfab `ff_affiliate_click` never counted | yes | yes | – |
| GA4 | 6 s timer / inline 3 s loaders not seen | yes | yes | – |
| GA4 | consent-gated tag (mysticaldigits) blamed on another property | yes | yes | owner: Consent Mode in CookieYes |
| GA4 | `'gtag/js?id='+id` loader invisible (plantastichaven) | yes | yes | – |
| GA4 | GA4 `click` hits and `gcs` consent values | – | – | not verifiable here: the proxy blocks google-analytics.com |
| Lift | "no_change" on windows that could not detect a 25% move | yes (MDE, 80% power) | yes | – |
| Lift | 25% moves called without significance | yes (p < .05, control-adjusted) | yes | – |
| Lift | AEO edits inside the windows ignored | yes (confounded) | yes | – |
| Alerts | earning pages leaving the crawl (X-Robots-Tag) never alerted | yes (`dropped:<site>`) | new | owner: confirm pruning or `noindex_ok` |
| Trace | fix-log rows not tied to a run | yes (`run` column) | new | – |
| Gateway | duplicate dispatch, shared control group, catch-up/purge marked done unverified, KV read failure as empty, silent queue truncation | yes (823d499) | 71 new Node checks + 4 pytest | **owner: `python infra/deploy_gateway.py`** |
| Tests | a test run rewrote `data/amazon-breaker.json` | yes | session check fails the run if tracked state changes | – |

## Benchmarks (measured, before = `main` df7664d, after = this branch)

| Measure | Before | After | Note |
|---|---|---|---|
| Python tests | 1,720 passed, and the run modified `data/amazon-breaker.json` | 1,766 passed, data/ untouched | full suite, ~110 s |
| Node gateway checks | 22 + 534 | 22 + 605 | `node infra/gateway/worker.test.mjs` |
| Node middleware | pass | pass | `node tests/middleware.test.mjs` |
| Playwright dashboard smoke | – | pass | `tests/dashboard_smoke.cjs`, Playwright 1.63 |
| Dashboard build | 0.95–1.28 s | 1.04–1.13 s | `ace site`, 3 runs each |
| `data.json` (first payload) | 170,191 B (28,711 gzip) | same | goal < 250 KB: **met before this release** |
| All dashboard JSON | 2,914,275 B in 11 files | same | lazy parts unchanged |
| First-load requests | – | 7 (415,649 B uncompressed) | local `http.server` |
| Duplicate fetches over 12 views | – | 0 | goal "80% fewer redundant requests": nothing redundant to remove |
| Request p95 | – | 402 ms | local single-threaded server; **not** a production figure; goal p95 < 200 ms unmeasured in production |
| `lift.build` on real data | 0.8 s | 0.9 s | 2,371 ledger rows |

### Lift on real data (today = 2026-12-11)

| | Before | After |
|---|---|---|
| Edits confounded by AEO saves | not checked | 338 (all 9 sites' claims read) |
| no_change | 24 | 15 |
| improved | 1 | 0 |
| regression (hard rules) | 3 | 3 |
| insufficient_data | 2,028 | 2,038 |
| Cohorts (all pending) | 39 | 31 |

Only 18 of 2,371 edits have a decided verdict. Insufficient data is not success: the engine cannot
show yet that its edits raise Amazon clicks or revenue.

### Dropped earning pages (2026-12-10 report)

150 pages with Amazon links in a report of the last 7 days were missing from the latest crawl on 6
sites (gearuptofit 34, mysticaldigits 80, gearuptogrow 12, frenchyfab 2, micegoneguide 2,
affiliatemarketingforsuccess 1). Live on 2026-12-11, 22 of 23 sampled answered 200 with
`noindex, follow` (meta tag, also as an X-Robots-Tag header on most sites) and 1 answered 301. Nothing was changed.

## Migration

No data migration. New fields are additive and older files keep reading:
- `data/associates/summary.json` records gain `fields` / `tag_from`; records without them count every column (as before).
- `fix-log.csv` gains a trailing `run` column; older rows read with an empty run.
- `data/lift.json` gains `contamination`, per-window `mde` / `p_adjusted`, per-edit `confounded`.
- Regenerate after merge: `python -m ace lift` (reads aeo claims), then `python -m ace site`.

## Rollback

```
git revert -m 1 <merge commit of this PR>     # whole release
git revert 823d499                             # gateway only (then redeploy the previous worker.js)
python -m ace lift                             # rebuild lift.json with the restored rules
```
The Worker is unchanged until the owner deploys it; reverting before that needs no deploy.

## Owner-only actions

1. Export Amazon Associates reports (tracking summary or earnings, per US tracking ID) into `data/associates/`; until then every site's revenue is `missing`, never $0.
2. Deploy the gateway: `python infra/deploy_gateway.py`.
3. Decide the 150 dropped pages: confirm the pruning (add paths to `noindex_ok`) or restore indexability.
4. Turn on Google Consent Mode v2 in CookieYes (mysticaldigits, micegoneguide, AMFS, frenchyfab) and remove the 6 s gtag delay on AMFS; remove frenchyfab's second GA4 property `G-YV1B96PPY2` if unused.
5. Keep `edits_paused` on gearuptofit.com and affiliatemarketingforsuccess.com until the indexation review is done.
