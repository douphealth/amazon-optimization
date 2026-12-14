# P0: read-only index diagnosis

Run from the repository root:

    python -m ace index-diagnose --site gearuptofit.com --site affiliatemarketingforsuccess.com --out reports/index-diagnose

For a credential-free, network-free baseline:

    python -m ace index-diagnose --site gearuptofit.com --site affiliatemarketingforsuccess.com --offline --out reports/index-diagnose-offline

The report is index-diagnose.json in the selected output directory. It does not update the existing GSC snapshots, edit the ledger, call WordPress, submit URLs, purge caches, or change configuration. --apply is explicitly rejected.

Inputs:
- Existing GSC service account: GSC_SERVICE_ACCOUNT_JSON or GSC_SERVICE_ACCOUNT_FILE. Reuses webmasters.readonly scope. Lists actual accessible properties, reads sitemap status and checks up to 3 sampled URLs per site by default (set --gsc-sample 0 to use no inspection quota). These are Google's indexed-version records, not Search Console's live rendering test.
- Optional CF_ANALYTICS_READ_TOKEN: zone-scoped Cloudflare Zone Read and Analytics Read. It is not the purge token. Firewall events use a bounded, potentially sampled GraphQL query and current Google common-crawler IP ranges plus user-agent matching. No raw event IPs, cookies, headers or credentials are recorded. An unavailable query or zero observed mitigations is not evidence that the site has never blocked Googlebot.
- Public HTTP GETs: exact apex/www scope, bounded redirects, body limits and sitemap count limits. HTML head and HTTP noindex/canonical signals; Googlebot robots rule approximation for ordinary paths (not a replacement for Google's parser/live test); compares exact URL variants rather than ACE's deliberately loose join key. Sitemap inventory is partial when any input fails or limits are reached. A URL absent from sitemap is not necessarily deleted.
- Stored inspection records and search traffic remain separately identified snapshots; no claim that all records are current posts. Unknown is not a robots block. Sitemap acceptance is not evidence of indexing.

Review order: property mismatch, live sitemap failure/coverage, current noindex/robots/canonical/fetch signals, verified crawler mitigations, then Search Console Crawl Stats, Manual Actions, Security Issues, origin logs and content/internal linking. No automatic changes are made. Keep existing edit pauses.

Official references:
- https://developers.google.com/webmaster-tools/v1/urlInspection.index/inspect
- https://developers.google.com/crawling/docs/crawlers-fetchers/verify-google-requests
- https://developers.cloudflare.com/analytics/graphql-api/tutorials/querying-firewall-events/

Rollback: revert the feature commit (or discard the unmerged branch). Reports are additive local outputs only.
