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
| index_tier, index_priority | `commercial` (unindexed, already sends Amazon clicks) or `demand` (unindexed, visits or impressions); priority 1 = submit or fix first | computed |

A page is an index candidate only when it answers 200, is not noindex, is not canonicalised to
another URL and Google's verdict is not PASS. Commercial pages rank above demand pages; within a tier,
more Amazon clicks, then visits, then impressions.

## data/evidence/sites.json

Per site: pages, inspected, indexed, `indexed_share`, counts of commercial and demand candidates,
their Amazon clicks, the top 50 of the index-priority list, and `index_suppressed`: at least 100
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

## Not yet connected

The Index Engine, AEO optimisation and the Backlink Command Center do not yet read `urls.csv` or
write a lease file; until they do, ACE cannot see their edits. Each needs (1) to read `urls.csv`
instead of crawling, and (2) to write `data/evidence/leases/<engine>.json` before it edits a page.
