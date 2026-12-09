# URL evidence contract

ACE, the Index Engine, AEO optimisation and the Backlink Command Center work on the same nine sites.
They share facts through one file instead of each crawling the sites again, and they avoid editing
the same page at the same time through leases. Code: `ace/evidence.py`; written weekly by
`ace evidence`, after `ace lift` and before `ace fix`.

## data/evidence/urls.csv (ACE writes; everyone reads)

One row per audited URL, sorted by site and URL. Empty cell = not measured (never zero).

| Column | Meaning | Source |
|---|---|---|
| url, site | page and its domain | ACE crawl (`reports/<date>/audit.json`) |
| status, noindex, canonical | HTTP status, robots noindex, declared canonical as the crawl saw them | crawl |
| noindex_intended | 1 when `noindex_ok` in sites.yaml declares the noindex deliberate | sites.yaml |
| google_verdict, google_coverage, google_canonical, last_crawl, inspected | URL Inspection result and the day it was taken | `data/gsc/<site>/index.csv` |
| gsc_clicks, gsc_impressions, gsc_position | Search Console, last 28 days | `data/gsc` |
| bing_clicks, bing_impressions | Bing Webmaster, last 28 days | `data/bing` |
| ga4_sessions, amazon_clicks | organic landing sessions and outbound Amazon clicks (GA4) | `data/ga4` |
| has_box | the page carries an ACE product box | crawl |
| last_mutation, last_change | day and kind of the latest engine edit | `data/edits.csv` |
| lease_engine, lease_until, lease_scope | who holds the page now (another engine's lease wins over ACE's) | leases below |
| index_tier, index_priority | `commercial` (unindexed, already sends Amazon clicks; on a site whose Amazon clicks GA4 does not measure, a page with demand and Amazon links or a box) or `demand` (unindexed, visits or impressions); priority 1 = first | computed |
| amazon_telemetry | `measured` when the site's GA4 reports outbound Amazon clicks, else `unmeasured` (a 0 there is not a real 0) | `data/ga4` |
| est_amazon_clicks_28d | measured clicks, or the site's smoothed click rate × visits; an estimate, never earnings | `ace/value.py` |
| index_action, index_reason | what may be done for an index candidate (table below), and why | computed |

A page is an index candidate only when it answers 200, is not noindex, is not canonicalised to
another URL and Google's verdict is not PASS. Commercial pages rank above demand pages; within a tier,
more estimated Amazon clicks, then visits, then impressions.

| index_action | when | what it means |
|---|---|---|
| `inspect` | no URL inspection, or older than 28 days | inspect before anything else |
| `submit` | unknown or only discovered, and changed since it was last sent | one submission |
| `wait_submitted_unchanged` | already sent with the same content fingerprint | never resubmit an unchanged page |
| `improve_content` | crawled, not indexed | Google saw it and declined it: resubmitting will not help |
| `hold_site_suppressed` | the site's indexed share is near zero | no per-URL requests; diagnose the site |
| `review_noindex` | noindex the site's rules do not intend, on a page with demand or Amazon links | a person decides; no engine removes noindex |

## data/evidence/index-opportunities.csv (ACE writes; the Index Engine reads)

The index candidates and `review_noindex` pages of urls.csv, ranked by `rank` (1 = most estimated Amazon
clicks first). Columns: rank, url, site, index_tier, est_amazon_clicks_28d, amazon_clicks,
amazon_telemetry, index_action, index_reason, google_coverage, inspected, noindex, noindex_intended, has_box,
submitted_unchanged, lease_engine, lease_until. It is the queue an indexing tool works through; it never asks for
a resubmission of an unchanged page.

## data/evidence/sites.json

Per site: pages, inspected, indexed, `indexed_share`, counts of commercial and demand candidates,
their Amazon clicks, the top 50 of the index-priority list, and `index_suppressed`: at least 50
pages inspected and under 5% indexed. A suppressed site has a site-level cause (quality, manual
action, a crawl or render pattern); submitting URLs one by one will not fix it, so the Index Engine
should treat the flag as "diagnose the site first".

## data/evidence/leases/<engine>.json (each engine writes only its own file)

```json
{"engine": "aeo", "updated": "2026-12-09", "leases": [
 {"url": "https://example.com/page/", "until": "2026-12-23", "scope": ["content"], "reason": "faq rewrite"}
]}
```

- `scope`: any of `content` (post body), `meta` (title, description), `links` (affiliate or internal
  links), `index` (robots, canonical, sitemap, submission). No scope = all four.
- A lease ends on `until`; expired leases are ignored, so a crashed engine never blocks a page for good.
- One file per engine: no two writers on one file, no merge conflicts.
- ACE writes `leases/ace.json`: every URL it edited in the last 28 days (the longest lift window),
  so its effect is measured without another engine's change mixed in. The daily box price/stock
  refresh is maintenance and takes no lease.

What ACE does with other engines' leases:

| Lease scope | `ace fix` | `ace seo-copy` |
|---|---|---|
| content or links | compliance fixes only (missing rel, disclosure, blocked or retired links) | runs |
| meta | runs | skips the row unless named with `--url` |

Compliance fixes never wait: they keep the site inside the Associates operating agreement.

## Shared write locks (ace/locks.py): taken before a write, not reported after it

Leases above say who changed a page in the last weeks. A lock says who is changing it now, and only
one engine can hold it for a scope. Every engine that writes a page should, before the write:

1. `acquire(url, scopes, revision, key)`: one record per URL (domain + sha1 of the normalised URL)
   in a compare-and-swap store. The store is `github://douphealth/amazon-optimization@locks`, one JSON
   file per URL under `locks/`, updated through the contents API with the blob sha. A stale sha fails
   (409/422), so of two engines racing exactly one wins.
   - Refused while an unexpired holder shares a scope.
   - Holders of other scopes stay.
   - Locks expire after 30 minutes.
   - The same idempotency `key` returns the same token.
2. Re-read the post and write only if its body still hashes to `revision` (no one-off change by a
   person or plugin is overwritten).
3. `check(lock)` right before the write; record the token (the fencing token only grows per URL).
4. `release(lock)` after the write (by token; a stale token releases nothing).

The record:

```json
{"url": "https://example.com/page/", "fence": 42, "holders": [
 {"engine": "aeo", "scopes": ["content"], "token": 42, "key": "2026-12-09:7101", "revision": "<sha1>",
  "acquired": "2026-12-09T03:12:47Z", "expires": "2026-12-09T03:42:47Z"}]}
```

ACE takes locks when `ACE_LOCKS_URL` is set (`github://<owner>/<repo>@<branch>` with `ACE_LOCKS_TOKEN`
or the workflow's `GITHUB_TOKEN`; or `file:///<dir>` on one machine). An unreachable store means no
lock and no write (`held_locked_by_another_engine`), never a write without a lock.

## Sibling records ACE reads (ace/coord.py)

The AEO engine publishes `data/coord/<domain>.json` (portfolio-coord/1) and
`data/search/<domain>/gsc_index.csv` in douphealth/aeo-optimization. ACE uses them in two ways:

- **URL inspection:** an inspection aeo made after ACE's counts as ACE's. For the next weekly pull
  that is 522 of 2,712 due URLs (measured 2026-12-09), which are not inspected again.
- **Fixes:** a post aeo saved in the last 3 days is leased to it (content, links), so new
  monetization waits and only compliance fixes run.

## Not yet connected

- The Index Engine keeps its state on the owner's PC (SQLite) and publishes nothing readable. Until
  it publishes a coord file and takes the shared lock before `WPClient.update`, ACE cannot see its
  writes.
- The AEO engine reads ACE's `data/edits.csv` and holds for 3 days after ACE's saves, but does not
  yet take the shared lock.
- The Backlink Command Center never writes to WordPress (only GET `/wp-json/wp/v2/search`), so it
  needs no lock.
