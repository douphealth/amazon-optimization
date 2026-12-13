# Release 2026-12-13: blockers, honest verdicts, crawl coverage, dispatch reconciliation, four workspaces

Branch `ace-p10-final` from `main` at `b915e48` (on top of #27 and #28). The numbers below were measured on
2026-12-13 in the session container, against the repository's own `data/` and `reports/`. A target that
is not met says so.

## Status

| Area | Defect (reproduced) | Fix | Regression test (fails on old code) | Blocked on |
|---|---|---|---|---|
| Revenue | `revenue_alerts()` returned nothing when no Associates report was imported, so missing revenue was silent | `revenue-data` warning stays open and lists every site as **missing**; an unreadable summary is named | test_revenue_ga4_audit_dec9 (blocker + broken summary) | **owner: Associates exports** |
| Lift | a nonsignificant window was called `no_change` | `inconclusive` unless the 90% interval sits inside ±25% (TOST); 95% intervals on every window | test_inconclusive_dec13 (5) | – |
| Lift | many edits tested, no multiple-testing control | Benjamini–Hochberg FDR across every tested edit; a win or loss that does not survive becomes inconclusive (`raw_status`, `fdr_q` kept); hard rules never downgraded | test_inconclusive_dec13 | – |
| Experiments | nonsignificant read as no change | same rule: equivalence or inconclusive, Welch 95% interval per page | test_inconclusive_dec13 | – |
| Lift / alerts | Puma Deviate Elite 4: two crawls read the page as empty; `lift.json` (built 5 min before the empty-read guard landed) kept "lost all Amazon links" open, and the alert pointed at a rollback that would remove the box | daily run re-judges edits (`ace lift`) before alerts and commits `lift.json`/`guard.json`; alert asks for a live check and a dry run first | test_stale_verdict_dec13 (3) | – |
| Crawl | URLs past `max_urls` and pages of a child sitemap that failed to load were left out silently and then alerted as **dropped** | `reports/<day>/crawl-coverage.json`; skipped URLs never dropped; a site with a failed child sitemap is not judged (alert kept); `crawl-coverage:<site>` names what was not checked | test_crawl_coverage_dec13 (5) | – |
| Gateway | a dispatch timeout / 5xx was marked failed with "Nothing was started; try again", so a retry could start a second run | held as `unknown` for 10 min; a repeat reconciles against GitHub's control runs (found: returned, not re-dispatched; not listed within 60 s: wait; runs unreadable: nothing started; none after 60 s: one dispatch) | worker.test.mjs P10 block (10 new checks) | **owner: `python infra/deploy_gateway.py`** |
| Ranking | measured cohort uplift used at its point estimate | lower 95% bound (control-adjusted where adjusted); compliance first; inconclusive cohorts leave the prior | test_conservative_value_dec13 (3) | – |
| Dashboard | nine destinations; `data.json` 178 KB | four workspaces (Command Center, Opportunities, Autopilot, Results), every old deep link kept; route data loaded lazily | dashboard_smoke.cjs desktop 1280×900 + mobile 375×812; test_dashboard.py | – |

## Benchmarks (before = `main` b915e48, after = this branch)

| Measure | Before | After |
|---|---|---|
| Python tests | 1,790 passed | 1,810 passed, `data/` untouched |
| Gateway Node checks | 22 + 605 | 22 + 615 |
| Initial `data.json` | 178,426 B (29,786 gzip) | 75,896 B (14,149 gzip); first load still 5 requests; default view fetches no part |
| Lift on real data: edits `no_change` | 24 | 0 (all 24 were underpowered 7-day windows; now pending on their longer windows) |
| Lift: improved / regression / hard rules | 1 / 3 / 3 | 1 / 3 / 3 |
| Puma Deviate Elite 4 verdict | open "regression" issue #12 from stale `lift.json` | `insufficient_data` on rebuild (no hard rule) |
| Lift build time | 0.7 s | 0.8 s |

## Targets

| Target | Result |
|---|---|
| 100% eligible revenue coverage | **not met**: `data/associates/` holds no export; now an explicit standing blocker, never a silent zero |
| Zero expired product content | met by the existing deadline fallback (#27/#28); not re-measured live in this release |
| Zero duplicate mutations | gateway: ambiguous dispatches reconciled; WordPress writes: locks + journal (18/18 intents with outcomes on the 2026-12-12 run). Residual: two isolates reading KV at the same instant (documented in worker.js) |
| 100% reversible writes | unchanged from #27 (backup before every save, journal) |
| Initial dashboard JSON < 100 KB | **met**: 75,896 B |

## Rollback

```
git revert -m 1 <merge commit>          # whole release
git revert <commit>                     # one change; each commit stands alone
```
The gateway change only takes effect after `python infra/deploy_gateway.py`; to roll it back, redeploy the
previous `infra/gateway/worker.js`. The daily `ace lift` step is `continue-on-error`; removing it restores
the old weekly-only rebuild.

## Owner-only actions

1. Associates: download the Earnings and Orders reports (last 30 days, every tracking ID) into
   `data/associates/`, then `python -m ace associates`.
2. Gateway: `python infra/deploy_gateway.py` (after merge; the reconciliation reads `control.yml` runs).
3. Dropped pages (131): mysticaldigits 80 (61 served noindex while Yoast says index; 75 lost their
   in-content Amazon links), gearuptofit 34 (31 noindex set by per-post Yoast saves on 2026-12-09
   07:35–11:08 UTC, not by ACE or aeo; 2 in the theme prune list; `/review/adidas-adizero-boston-13/`
   indexable but missing from the sitemap), gearuptogrow 12, frenchyfab 2, micegoneguide 2 (one with
   conflicting robots tags), AMFS 1. None has search or Amazon clicks in 90 days. Confirm intent per page;
   nothing was changed.
4. Close issue #12 (Puma) once the next daily run has rebuilt `lift.json`, or leave it: it closes itself.
