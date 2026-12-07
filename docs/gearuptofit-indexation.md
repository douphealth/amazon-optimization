# GearUpToFit: no Google traffic, but still the main source of Amazon clicks

Status on 2026-11-26. GearUpToFit holds 2,012 of the portfolio's Amazon links.

## The picture changed once Google Analytics was connected (2026-11-26)

| Fact (Nov 12-25, 14 days) | Source |
|---|---|
| 638 organic-search visits, 430 of them engaged. Search Console shows 0 Google clicks in the same period, so these come from other search engines. Which ones is not yet known | Google Analytics vs Search Console |
| 63 of the 66 Amazon clicks Analytics recorded across the portfolio came from GearUpToFit | Google Analytics outbound-click events |
| The clicks come from buying guides: kids' smartwatches (9), dumbbells (6), supination shoes, muscle supplements and treadmills (4 each), plus the shoe-finder app (14 across its pages) | Same; full list in `reports/2026-11-26/summary.md` |
| 6,033 "direct" visits with a 6% engagement rate. That pattern is typical of bots, not readers | Google Analytics |
| Google's Page indexing report: 1 page indexed, 701 not. 366 "Crawled - currently not indexed", 279 "Discovered - currently not indexed", 46 noindex, 5 not found, 5 redirect, 0 server errors | Screenshot from the site owner, report dated 2026-11-16 |

**What this means.** Google has crawled the site and chosen not to index it; nothing is blocking its
crawler. That is an automated quality judgement and will not be fixed quickly. But the site still
earns: other search engines send it about 45 visits a day, and those visitors click through to Amazon.
The priority is to protect and grow that traffic, not to make risky changes in the hope of moving Google.

**Decisions**

- `watch-match` is not being noindexed. A noindex tag applies to every search engine, so it would
  also remove those pages from the engines that do send visitors.
- Any future prune must check Analytics for visits and Amazon clicks first, not only Search Console.

## Pages wrongly kept out of search engines

**76 published posts carry `noindex` although they are not in the September prune list.** They
include current buying guides and product reviews (Brooks Ghost 17, Saucony Ride 19, Apple Watch
Series 10, Pixel Watch 3, best treadmills for home, best running shoes for beginners and for flat
feet). 42 of them carry Amazon links, 302 links in total. The full list is in
`docs/gearuptofit-noindexed-outside-prune.csv`.

Three of them, plus one shoe-finder page, produced Amazon clicks in the last 14 days:

| Page | Amazon clicks |
|---|---|
| /review/best-treadmills-for-home/ | 4 |
| /review/best-compression-boots/ (this one is in the prune list) | 3 |
| /review/best-running-shoes-for-heavy-runners/ | 1 |
| /shoe-finder/shoes/topo-ultrafly-6/ | 4 |

### Which layer decides (corrected 2026-11-26)

An earlier version of this note blamed a Cloudflare Worker. That was wrong. All 85 Workers on the
account were downloaded and read: none sets noindex on post pages, and the sitemap Worker simply
mirrors WordPress's own post sitemaps.

**The rule lives in the child theme, `wp-content/themes/twentyten-child/functions.php`**, in the
block that starts "Prune: noindex,follow for zero-value posts (added 2026-09-24)". It holds 848 post
IDs in `gutf_prune_noindex_ids()` and applies them to Yoast's robots array, to core `wp_robots`, and
to the sitemap exclusion filter. Its own change log reads:

- 2026-09-24: 783 posts with 0 clicks and under 50 impressions on Bing and Google over 16 months.
- 2026-10-04 to 2026-11-15: individual posts released by `release_pages.py`.
- 2026-11-19: "added 90 IDs with zero Bing impressions, prune phase 2", by `prune_add.py`.

All 76 posts in `docs/gearuptofit-noindexed-outside-prune.csv` are in that list, including the
three earning review pages. The list is maintained by scripts in a local project folder
(`backups/2026-10-12/owner/release_pages.py`), so it should be changed with those scripts, not by
hand-editing the theme file, or the two will drift apart.

**Fixed on 2026-11-26.** Post IDs 92024 (best treadmills for home), 91836 (best running shoes for
heavy runners) and 90633 (best compression boots) were removed from the list in the theme editor,
with a dated line added to the block's change log. The list now holds 845 IDs. The change, as a
diff to reverse, is in `backups/2026-11-26/gearuptofit-theme-functions.diff`. Add the three IDs to the release records in the project folder so the prune
scripts do not put them back.

Result, checked on the live site: all three pages serve `index, follow` with a canonical tag to
desktop and mobile, `sitemap-posts.xml` lists them (501 URLs), and they were submitted through
IndexNow. Pages still on the list (for example Brooks Ghost 17) are unchanged.

Making a robots change visible takes three cache steps, in this order:

1. Delete the pages from the Seraphinite Accelerator cache (Manage > Operate > Specified URLs > Delete cache).
2. Purge the same URLs from Cloudflare.
3. Purge `sitemap-posts.xml` and the two origin post sitemaps from Cloudflare.

Before any further prune phase, check Google Analytics as well as Bing and Search Console: a page can
show zero search impressions and still be one visitors reach and buy from. One shoe-finder page
(`/shoe-finder/shoes/topo-ultrafly-6/`) still earns Amazon clicks while noindexed; it belongs to the
shoe-finder app, not WordPress.

Left over and safe to remove: the two code snippets named "PGCC gearuptofit prune noindex
2026-09-18" (#556 and #557). They are marked active but have no effect; 63 posts on their list are
served as indexable. A trashed, inactive snippet "ACE temporary read-only robots diagnostic" (#564)
from this investigation can be emptied from the snippet trash.

## What is confirmed

| Fact | Source |
|---|---|
| Search Console > Manual actions: "No issues detected" | Site owner, 2026-11-26 |
| US ranking keywords: between 5 and 30 every month from May 2025 to March 2026, none better than position 31. A brief rise to about 100 in April-May 2026 (still none in the top 30), then 37 (June), 7 (July), 0 (August to November) | DataforSEO history, 2026-11-25 |
| Google impressions Nov 12-25: 19 in total, 0 clicks. 9 of them were someone searching `site:gearuptofit.com` | Search Console via Supermetrics, 2026-11-26 |
| A `site:gearuptofit.com` search returns the homepage only | Live Google result, 2026-11-25 |
| Google downloaded `sitemap_index.xml` on 2026-11-26 with no errors or warnings (1,262 URLs submitted) | Search Console sitemaps report |
| Pages load (HTTP 200), canonicals point to themselves, no noindex tag or header, robots.txt allows crawling | Crawl of all 801 sitemap URLs |
| Googlebot's user agent is served byte-for-byte the same HTML as a browser on 6 sampled URLs | Direct comparison, 2026-11-26. A check from Google's own IP range is not possible from here |
| 839 of the site's 1,350 posts were set to noindex on 2026-09-18 (posts with no clicks and under 50 impressions in 16 months) | Active code snippet "PGCC gearuptofit prune noindex" |
| `watch-match` is the largest section: 273 of 801 indexable URLs. 259 of its 272 crawled pages share half or more of their text with another page (two template groups of 177 and 78) | Engine audit, `reports/2026-11-26/summary.md` |
| The 498 remaining posts are not templated: 8 flagged, typical overlap with the closest other post 6% | Engine audit |

## What this rules out

- A crawl block, a stray noindex, a canonical error or a broken sitemap. None exists.
- Serving different content to Google by user agent.

## Plan

1. Done 2026-11-26: the three earning posts were released from the theme's prune list.
2. Done 2026-11-26: the IndexNow key file was fixed and 804 pages were submitted (see `docs/indexnow.md`).
3. **Find out which search engines send the 638 visits.** The Analytics pull for this is scheduled.
4. **Feed Analytics into every weekly run** (`data/ga4/<domain>/`), so the engine ranks and protects
   pages by real visitors, and add an Analytics check to the prune scripts.
5. **Leave Google recovery as a slow track.** No bulk rewrites or re-dating of posts.

## Update 2026-12-04: when it happened and what is still exposed

| Fact | Source |
|---|---|
| Google impressions ran 400-800 a week from January to March 2026, rose to 2,832 and 1,886 in the weeks of 13 and 20 April, then fell to 172 (27 April) and 10-18 a week from mid-May. They have not recovered | Search Console API, daily rows 2025-08-11 to 2026-12-04 |
| 518 pages earned impressions in Q1 2026 and 473 in 6-26 April (mostly `/review/`). From 11 May to 30 November only 22 pages did, mostly the homepage | Search Console API, by page |
| The April rise was WordPress posts, not app pages: `/review/` 12,643 impressions over 190 pages | Same |
| URL Inspection of the 542 sitemap URLs: 1 indexed (the homepage), 103 "Crawled - currently not indexed", 426 "URL is unknown to Google". Google crawled about 120 of them in all of 2026 | `data/gsc/gearuptofit.com/index.csv` |
| No crawl block: all 542 sitemap URLs return 200 with a self-canonical and no noindex; Googlebot gets the same HTML as a browser on 25 sampled pages; Cloudflare security is "essentially off" and Bot Fight Mode is off | Live checks, 2026-12-04 |
| Internal links reach 439 of the 542 within 3 clicks of the homepage and 505 within 4. Median response 0.39 s | Raw-HTML crawl from the homepage |
| `www` and `origin` redirect to the main site; `cdn`, `cdn-0`, `cdn-1` and `ftp` return 404. No duplicate copy of the site is served | Live checks |
| No 2026 publishing burst: the bursts were July 2023 (221 posts) and February 2024 (274). Every one of the 1,350 published posts was modified between September and December 2026 | WordPress REST API |
| No review or rating markup (no structured-data spam risk) | JSON-LD on sampled review pages |

**Still exposed, and the likeliest remaining contributors** (both hypotheses; Google does not say
why it demotes a site):

1. **About 60 subdomains.** Around 35 are AI tool and quiz apps on Cloudflare Pages behind the
   proxy (foam-roller finders, protein and vitamin quizzes, coaches, calculators); 11 of the 14
   sampled serve indexable pages, some nearly empty (`quiz`, `36-hour-fasting`, `foam-roller-finder`,
   `coach`). About 11 more point to Swipe Pages, Meiro and MiniCourseGenerator. Google Analytics
   recorded 0 sessions on any subdomain in 180 days. *Correction 2026-12-04:* that may only mean
   those apps carry no Analytics tag, so it is not evidence that they get no visitors. Only `body-transformation` is noindexed today (by the `gutf-host-control` Worker).
2. **Experience claims.** 323 posts make 550 first-person testing claims ("we tested", "hands-on",
   "we ran"), 108 of them reviews; 2,484 "a study…" claims, many unlinked; 153 posts say "Nature
   Journal". On a health site these are the signals Google's quality systems weigh. If the testing
   did not happen, the claims also break this project's own rule.

**Applied 2026-12-04 (owner-approved):** Cloudflare response-header rule on the gearuptofit.com zone
(Rules > Transform Rules > Modify Response Header, description starting "ACE 2026-12-04"):
expression `(http.host ne "gearuptofit.com" and http.host ne "www.gearuptofit.com")`, sets
`X-Robots-Tag: noindex`. Verified live: 8 app subdomains, `cdn`, `ftp` and `origin` send it; the
homepage, posts, `sitemap_index.xml` and `www` do not. Undo: delete that rule. It also covers app
subdomains created later; to index one, add `and http.host ne "<host>"` to the expression.
Not covered (DNS only, not proxied by Cloudflare): the Swipe Pages, Meiro and MiniCourseGenerator
hosts (`quiz`, `36-hour-fasting`, `couch-to-5k`, `diet`, `hiit`, `lander`, `nutrition`, `offer`,
`recipe`, `walking`, `health-fitness-calculators`, `health`). Unpublish them in those tools, or
delete their DNS records if unused. *Decision 2026-12-04:* not switched to proxied. Swipe Pages,
Meiro and MiniCourseGenerator issue and renew their own certificates for custom domains, and that
needs the record DNS-only. Proxying could break those pages weeks later at renewal, after any
automatic check had passed. These hosts carry funnels (`offer`, `lander`), so the risk is not worth
it for a speculative index benefit.

**Done 2026-12-04: invented experience claims removed (owner: "I didn't test them").**
The owner confirmed no product was tested, so every first-person claim of testing, using or
experience was rewritten or removed, along with what it invented: mileage, results, testers, labs,
client trials and coaching numbers.
- Pass 1 (product testing and use): 239 posts, 535 blocks.
- Pass 2 (any first-person testing, coaching-result or experience claim): 345 posts, 616 blocks.
- 54 titles, excerpts and Yoast SEO fields: "Tested", "Hands-on", "Lab Tested" and "50+ miles" are gone.

Method:
- An extractor finds candidate HTML blocks and JSON-LD strings.
- A model rewrites each block under fixed rules: delete the invented experience, never add facts or
  numbers, and keep links and HTML byte-identical.
- An automatic validator rejects any change that adds numbers, alters links or tags, or leaves a
  claim phrase.
- Every post was re-fetched just before saving, backed up to
  `backups/gearuptofit.com/<id>-claims[2|3]-2026-12-04.json.gz`, and given a `claims_rewritten`
  ledger row. WordPress stored every save exactly as sent.
- After saving, the Seraphinite cache was deleted and Cloudflare purged for those URLs.

Live check: no first-person claim phrase remains on any changed page, except linked titles of other
publications' articles in "Sources & Citations" cards (e.g. ZDNet's "I tested the best smartwatches
in 2026"). Those are correctly attributed and were kept.
Third-party product attributes ("third-party tested" supplements) were kept.
Undo: `scripts/claims_rollback.py all|<id>…` (newest pass first), then clear Seraphinite and purge
Cloudflare.

**Site pages (same day).** Five standalone pages were built on the invented testing and every review
links to them for trust:
- `/review-methodology/` ("How We Test", 50-mile test thresholds)
- `/review-methodology/testing-log/` ("Verified Field Data")
- `/editorial-standards/` ("Product Testing")
- `/affiliate-disclosure/`
- `/fitness-and-health-calculators/`

They now describe the real method: manufacturer specifications, published independent reviews and
third-party test data, with "We do not test products in person" stated outright. 75 edits; three
titles changed ("How We Review…", "Evidence Log — What Each Review Is Based On", "Editorial Standards
& Review Process"). URLs are unchanged. Backups: `<id>-claims4-2026-12-04.json.gz`. Verified live: 0
claims on all five.

**Unsourced expert quotes (applied 2026-12-07, on the owner's instruction).** 397 quote blocks in 222
posts credited named experts and "readers" with no linked source (the same "Dr. Sarah Chen" appeared
with different job titles; some names belong to real people). 338 were rewritten to keep the general
advice in the article's own voice, without the name, the quotation marks or the invented statistics;
59 (first-person anecdotes and testimonials) were removed. Quotes that link to their source were
kept. WordPress stored all 222 saves exactly as sent. Live check after clearing Seraphinite and
Cloudflare: old quote gone and new text present on 221 pages; the remaining post (70633,
`/weight-loss/how-to-get-rid-of-a-pooch-stomach-2/`) 301-redirects to another post, so visitors never
see it. A fresh scan of every published post finds 7 matches: 6 kept on purpose (sourced or not a
quote) and 1 false match on an em dash. Backups: `<id>-claims3-2026-12-07.json.gz`; ledger run
`claims3-2026-12-07`.

**The audit now watches for this.** `experience_claim` (ace/page.py) counts first-person testing
claims in a page's own text, outside links and quotations, on every site each week. Crawl of
2026-12-04 after the rewrite:

| Site | Pages with claims |
|---|---|
| gearuptofit.com | 1 of 580 (the methodology page, since fixed) |
| mysticaldigits.com | 31 of 474 |
| affiliatemarketingforsuccess.com | about 20 of 120 |
| outdoormisting.com | 1 |
| efficientgptprompts.com | 1 |
| plantastichaven.com, micegoneguide.com, gearuptogrow.com, frenchyfab.com | 0 |

Expect no quick change in Google either way: a site-level quality demotion is reassessed over
months. Bing and other engines (about 10,800 organic sessions in 180 days) remain the traffic to
protect, so nothing here touches the main site's indexability.
