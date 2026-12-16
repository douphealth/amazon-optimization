# Review-first rollout

**Do not switch production to this schedule until a display-time fallback is tested.**
The scheduled code stops editing posts. This avoids mass substitutions, but WordPress articles,
cached HTML, excerpts, feeds, AMP and other channels can still contain previously saved product
names, images or links. A successful API check is NOT proof of what visitors see. Neither a
date bump nor hiding content with client-side CSS solves that problem.

## Before the first change

1. Inspect the active Actions schedules, branch, in-flight jobs, owner pauses and actual source
   deadlines. Preview from an isolated checkout with `python -m ace expire-boxes` (never `--apply`).
   Do not assume a draft branch changed a running job. An already checked-out job keeps its code.
2. Stage a server-side fallback at the origin or edge, with normal authentication and site caching
   intact. Replace only the engine's advertising blocks with plain, independently composed links
   and a disclosure, or suppress the blocks. Test representative HTML before and after the
   deadline, including cache HITs, anonymous requests, feeds, alternate domains and mobile variants.
   Do not mask an expired block for crawlers only. If coverage cannot be proved, do not treat it
   as a solution for expired content. Keep owner oversight until this prerequisite is met.
3. In a trusted workspace with existing Creators API access, run
   `python -m ace verify-products --max-minutes 60`. This contacts Amazon and verifies image
   availability, but uses no WordPress credentials or save requests. Compare
   `data/products/deadline-health.json` with `data/products/boxes.json`. Check candidate, verified,
   due, reason and unresolved counts. A red result requires intervention, not an automatic retry
   or a fresh timestamp. Do not copy Amazon data, API responses, passwords or tokens into Git.
4. Only after owner review, change over the workflows together. Confirm no old run can still write.
   Review the first daily and six-hour jobs, including the actual resulting commit. An alert is not
   an automatic takedown. Keep any unverified display suppressed until the source, rendered value,
   page identity and remaining cache life can be verified together.
5. For rollback, disable page publishing and preserve display suppression. Revert code as a
   reviewed change; never replay backups or restore legacy bulk schedules as an emergency response.

## What runs

- Weekly crawl, measurement, product planning, draft titles, a shortlist and IndexNow **preview**.
  Run `python -m ace review --out reports/YYYY-MM-DD` on a folder with pages.csv for an offline
  shortlist. It requires a recent report, measured demand, an actionable issue and a closed site
  guard. At most one page per site, three total. A held or empty list is a valid result.
- Product checks read each eligible tracking-ID/ASIN pair once per run in groups of ten,
  oldest first, up to 120 logical batches. Existing API quota, backoff and breaker still apply.
  No API request for a box checked less than eight hours ago. Only exact displayed-name and image
  fingerprints plus a matching current destination, fresh product data, available offer and
  reachable image allow the **source** timestamp to advance. Missing API data, missing permissions,
  malformed records, changed content, mismatched registrations and outages are not confirmation.
  Legacy boxes have no saved fingerprint of the full destination, so only ASIN, marketplace and
  tracking-ID identity can be checked for those links. `legacy_link_fingerprint_missing` reports
  matches with that limitation. New boxes also record an exact destination fingerprint. Neither
  case confirms the live page. No content date is accepted as evidence from the rendered HTML.
  A logical batch is not an HTTP request count: retries and token refreshes may cost more.
- The legacy scheduled writers are refused by the CLI and no longer receive WordPress credentials.
  Automatic site edits and automatic IndexNow submissions are off. Analytics reads, repository
  report commits and existing status alerts continue. Do not supply private data in report fields.

## Emergency display fallback, not an installed service

[The optional HTML filter](../infra/snippets/ace-expiry.mjs) has no fetch handler, bindings,
production route or deployment command. On an explicitly selected article route it strips **all**
recognizable ACE product cards, not just expired cards. This trades rich cards for a deterministic
fallback without touching WordPress revisions or timestamps. It leaves original article copy and
other markup alone. It never trusts a date on the page or calls Amazon in a visitor request.

In an existing, owner-approved Cloudflare Worker **on staging first**, keep authentication and
routing in place. For a public GET article route only, call `fullArticle(request)`, pass its result to
the existing origin fetch, then call `suppressBlocks(request, originResponse, approvedTags)` as the
last HTML transformation. `approvedTags` is a trusted host-to-US-tracking-ID map; do not derive it
from the request body or post markup. Omitting the map leaves a disclosure but no product links.
An exact host match and valid ASIN list are required to render independent, disclosed links.
Confirm each site's ID is authorized; the module never substitutes a shared default.

- Validate the original page and the transformed HTML, including a cached origin response, before
  widening a route. Do not add a competing broad Worker route. Check that the CDN cannot bypass
  the filter or serve its old compressed copy after an error. For emergency HTML the response is
  intentionally not browser-cacheable; the origin can still be cached. Measure the impact.
- This module **does not** handle feeds, JSON endpoints, emails, stripped ACE markers, unrelated
  advertising blocks, alternate hosts, downstream caches or already-open pages. Ensure those do
  not publish stale product data separately. Once the source and end-user delivery path are
  verifiably safe, remove the filter only on a tested route.
- Run `workerd test tests/expiry.capnp` with Cloudflare's local Workers runtime. The fixture
  includes mixed content, bad IDs, missing/foreign tags, incomplete responses, cache headers
  and CSP preservation. There are no production services in the fixture.

## Single-page procedure

1. Review the exact public URL, source, editor intent, disclosure, links, rollback material and live
   page. Do not infer demand, earnings or personal testing from generic copy. Honor owner pauses.
2. Leave `ACE_ENABLE_SINGLE_WRITES` unset by default. To enable the **option** for a reviewed
   one-page Control action, the owner sets that repository variable to `1`. Revoke it again
   after the change. The default Control lock branch is shared across the portfolio. Keep all
   clients on the same durable lock store. Never rotate or clear it to evade a hold. A local
   lock file cannot coordinate independent machines, is for isolated testing only and is
   refused at the WordPress POST boundary.
3. A WP action must address one canonical HTTPS article and match the actual published post.
   One portfolio-wide slot per rolling 24 hours; one edit per URL per 28 days. These are operator
   safeguards, **not Google thresholds**. A failed or uncertain send consumes its slot. There is
   no blind retry or bypass via the old unlocked switch. A same-request restoration of a newer
   human revision is restricted to that one target. Manual undo also uses the budget.
4. Inspect the backup, journal, ledger and public result. If a reader sees stale content, examine
   cache coverage rather than replaying the save. Verify equivalent pages, not only a status code.
   Manual IndexNow requests are separate, per-URL and do not send to Google.
5. Compare at 7, 14 and 28 days against comparable unedited pages, with consistent search queries
   and positions. Check actual Search Console clicks, tracked outbound events and reconciled
   Associates earnings separately. Unknown is not zero. AI citations require direct observations
   of named queries; movement in clicks is neither a citation count nor evidence of causality.

See [Amazon Associates policies](https://affiliate-program.amazon.com/help/operating/policies),
[Google spam policies](https://developers.google.com/search/docs/essentials/spam-policies) and
[high-quality review guidance](https://developers.google.com/search/docs/specialty/ecommerce/write-high-quality-reviews).
No batch size, implementation or workflow can guarantee rankings, citations or earnings.
