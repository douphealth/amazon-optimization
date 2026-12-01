# Implementation plan, 2026-11-30 (Phase 1: read-only audit)

Five read-only auditors covered the brief: product resolution, attribution, fixer hardening,
OneLink/alerting/CI and dashboard integration. Every claim below was checked against the code
(file:line) or the latest data (reports/2026-11-28, data/). This plan drives Phase 2.

## What the audit found that changes the priorities

1. **CI has never done real work.** The weekly workflow has never fired on its schedule: runs #1-#6
   were all manual, and today's 05:17 UTC run was not created. The Creators API, Search Console,
   Bing, IndexNow and WordPress secrets are absent in Actions, so every step skips and still ends
   green. `data/last-run.json` says `pull: success` while `data/pull-status.json` says
   `skipped: no credentials`. All box placement so far came from working sessions. Nothing
   reports a missed schedule or a run that did nothing.
2. **The push loop can lose work silently.** It exits 0 after four failed pull/push attempts,
   which would drop the commit, the backups and the registry entries. Nothing merges
   `boxes.json` at the git level, and adjacent additions conflict.
3. **`fix_rel` can corrupt HTML** (reproduced): a `>` inside a quoted attribute, `data-href`,
   an unquoted existing `rel`, self-closing anchors and anchors inside comments are mishandled.
   Today there are 0 open rel/disclosure findings on the WordPress sites, so the hardening is
   preventive.
4. **Backups would leak Amazon content.** When a box is rebuilt, the pre-edit backup contains
   the old box, with Amazon display names and image URLs, and the workflows commit `backups/`.
   This breaks the "no Amazon content in the repo" invariant on the first daily rebuild. It has
   not happened yet: 0 of 994 backups contain a product box.
5. **OneLink detection is wrong.** `page.py:28` matches the Native Shopping Ads loader. The true
   count is 0 of 9 sites with OneLink; the 3 FrenchyFab "OneLink" pages are false positives,
   and they also hide FrenchyFab's "No OneLink" warning.
6. **The verification step is weaker than described.** It fetches a cache-busted URL and
   compares issue codes, not the actual change. It does not check what visitors get, and it does
   not notice an old box still showing.
7. **Lift per URL is not measurable yet.** No per-URL daily series is stored for any source.
   Fix logs have no dates and overwrite per URL. Only GearUpToFit records Amazon clicks in GA4
   (35 pages, 104 clicks in 28 days); Plantastic Haven holds 188 of about 218 portfolio Google
   clicks. A per-URL ">25% drop" rule would fire falsely 21-33% of the time at these volumes.

## Brief corrections (numbers checked against the data)

- "64+ search-only pages" is 61 in the 2026-11-28 report. Of those, 41 already have
  Creators-verified product boxes and 20 do not: 15 because the plan says no box, 5 for other
  reasons.
- "46+ late/unnamed-link pages" is 53 late. 30 are boxed and 23 remain. Unnamed links do not
  matter to the Creators-API box, which names products from Amazon data.
- amzn.to: 16 links on 5 GearUpToFit pages, 0 elsewhere.
- OneLink: 0 of 9 sites (see point 5 above).
- The calculator-page purge in `docs/remaining-findings.md` is stale: the edge already serves
  the 2026-11-28 box.
- "All six WordPress sites use Yoast": there are 8 WordPress sites, and Mice Gone Guide uses
  Squirrly SEO.
- Associates EPC is already wired into `score.py`. The gaps are that there is no data
  (`data/associates/` is empty) and three bugs: $0-earning tags count as average, there is no
  minimum sample, and pseudo-tags are counted.
- `fix-log.csv` is not shared between the two workflows: weekly writes `reports/<date>/` and
  daily writes `reports/refresh-<date>/`. The files they share are `boxes.json` and `backups/`.
  The two workflows already share a concurrency group. The real cross-machine writers are the
  working sessions and the silent push loop.
- No LLM key exists anywhere in CI, so the planner for new pages must be deterministic, with an
  optional LLM path only.
- The repository is public, so alert issues would be public: they may hold only public URLs,
  counts and secret *names*.

## Plan (priority = impact x confidence / risk)

| # | Subsystem | Files | What | Acceptance tests |
|---|---|---|---|---|
| P0-1 | Truthful runs, alerts, safe pushes | `.github/workflows/*`, `ace/health.py`, `ace/alerts.py`, `tools/push.sh`, `.gitattributes` | Run records state what actually ran (pull skipped is not success); daily run record; deduplicated GitHub Issue alerts (label `ace-alert`, one per condition, auto-closed when clear) for: the run did nothing or data is stale, breaker tripped, a site lost >10% of Amazon links on common URLs, an earning page turned noindex (with an allowlist), organic GA4 visits are 0 against >=30 search clicks, schedule missed. Push helper that rebases, merges `boxes.json` by key, retries, and **fails the job** and uploads an artifact if it cannot push. `issues: write` added to permissions | `test_alerts_*` (dedup, auto-close, public-safe body), `test_health_*` (skipped vs success), `test_registry_merge_*`, workflow lint test (permissions, concurrency, push helper) |
| P0-2 | Transform hardening and backups | `ace/transform.py`, `ace/fixer.py` | Tolerant tag parser for anchors (quoted `>`, `data-href`, unquoted `rel`, self-closing, skip comments/script/style/textarea/shortcode attributes); disclosure duplicate check matches the live AFFILIATE_NOTICE; real Gutenberg detection; backups store the engine box as a marker with its ASINs, not Amazon content; verification of the actual change on the URL visitors get (box ASINs present), with a cache-busted fallback; `ace rollback` from backups | `test_rel_*` corpus (every reproduced case), idempotency (second run gives zero diff), `test_backup_has_no_amazon_content`, `test_verify_checks_the_change` |
| P0-3 | Edit ledger | `ace/ledger.py`, `ace/fixer.py` hook | Append-only `data/edits.csv` (date, site, url, post_id, change, asins); backfill from fix logs and backups; registry gets `placed` vs `checked` | `test_ledger_append_only`, `test_backfill` |
| P1-1 | Short links | `ace/shortlinks.py`, `ace/products.py` | Resolve amzn.to by redirect chain (timeout, max hops, skip when blocked), cache `data/products/shortlinks.json` (ASIN and tag only); the box uses the article's own product behind a short link; tag audit of short links | `test_shortlink_*` (chain, loop, timeout, blocked, non-Amazon target) |
| P1-2 | Planner and critic for new pages | `ace/planner.py`, `ace/products.py` | Deterministic planner from the page's own search phrases, anchors, H1/title and GSC queries plus a reviewed lexicon; critic rejects medical, superlative and low-intent entries; writes the reviewable `data/products/plan-auto.json`; auto_entry fixes (model numbers, numeric terms exact) | `test_planner_*`, `test_critic_rejects_*` |
| P1-3 | OneLink and Native Shopping Ads | `ace/page.py`, `sites.yaml`, `ace/score.py` | Correct OneLink detection (adInstanceId); per-site `onelink` config (ad instance, regional tags, verified date); readiness finding (info); NSA tracking IDs audited | `test_onelink_*` |
| P1-4 | Dashboard robustness and new signals | `ace/dashboard/app.js`, `ace/site.py`, `package.json`, `tests.yml` | Defaults for every optional `D.*` section; render isolation (one bad card does not blank the view); `validate()` in the build (bad data fails the Pages build, so the last good deployment stays); show alerts, regressions, edits/lift, editor-removed boxes, daily refresh activity, OneLink status; CI runs the browser smoke test | `test_validate_*`, smoke test in CI |
| P2-1 | Attribution and lift | `ace/lift.py`, `ace/associates.py`, `ace/gsc.py`, `ace/bing.py`, `ace/score.py` | Per-URL weekly series (GSC page x week, Bing per-page weekly kept); lift at 7/14/28 days after each ledger edit with data-lag-aware "pending", minimum-sample rules and an exact test; site/cohort-level 25% rule; Associates ingestion hardened (layout detection, duplicate exports, Total rows, metadata, validation) and EPC bugs fixed | `test_lift_*`, `test_associates_*` |
| P2-2 | Cache purge | `ace/cdn.py` | Purge by URL with live edge verification, retry, optional zone purge (off by default), alert when still stale; LiteSpeed/Seraphinite origin caches distinguished | `test_purge_*` (mocked API) |
| P2-3 | Action Pack | `ace/actionpack.py` | Read-only copy-paste pack for non-WordPress sites (Outdoor Misting) and SEO title/description copy from a human-written `data/seo/copy.csv` | `test_action_pack_*` |

## Secrets and owner actions

- **Already defined, missing in Actions** (the reason CI does nothing): `AMAZON_CREATORS_CREDENTIAL_ID`,
  `AMAZON_CREATORS_CREDENTIAL_SECRET`, `GSC_SERVICE_ACCOUNT_JSON`, `BING_API_KEY`, `INDEXNOW_KEY`,
  `WP_AUTH_<DOMAIN>` (for example `WP_AUTH_PLANTASTICHAVEN_COM`). They are all in the prepared private secrets file with a one-command upload.
- **New, optional:** `CF_PURGE_TOKEN` (Zone Cache Purge + Zone Read) for P2-2; `ALERT_WEBHOOK_URL`
  for push alerts.
- **Owner data:** Associates exports, per-site OneLink ad instance and regional tags, GA4 access
  for FrenchyFab and Efficient GPT Prompts.
