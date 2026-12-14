# P12: incident and revenue integrity

## Changes
- Persist per-URL hard-rule incidents in the existing guard state after a two-page wave. Aged-out
  edit windows, empty reports, missing pages, failed or old inspections and rollback records alone
  cannot reopen expansion. Current hard-rule results override apparently healthy observations.
- Release a hard incident only after a newer non-empty successful dated crawl; link-loss requires
  a positive link count, and index-loss additionally requires a fresh PASS inspection with a Google
  crawl after detection. This proves the specific hard-rule predicate cleared, not that every
  historic product link or prior ranking was restored.
- Keep existing compliance, expiry cleanup and rollback routes available. Manual page-specific
  operator actions and explicit guard-off configuration retain their existing contract.
- Treat future guard, GSC and GA4 timestamps as invalid/stale; never turn missing, partial, shared,
  non-finite or zero-click revenue coverage into an attributable site EPC. Honor a valid dated
  owner tracking-ID confirmation even when a report filename alone does not establish registration.
- No new dependencies, storage services, API credentials, product data, or website mutations.

## Deployment and incident operations
This release uses the current guard JSON file, which existing workflows already publish. The
first successful lift of the new code latches any currently qualifying hard-rule wave. An incident
may stay open when a URL was deliberately pruned; review the actual page, ledger, cache and search
evidence before deciding whether to restore it. Do not disable the guard to manufacture recovery.
A separate reviewed adjudication path is required for intentionally retired pages that cannot
satisfy positive recovery evidence.

A successful CI run is not proof of production: deploy only after the combined release tests pass,
then check the latest guard, live public HTML, URL Inspection and the matching deployment revision.
No private Associates export is required by these tests. Use the existing vault and export ingestion
procedure only after confirming the private data path; do not commit real reports to this public
repository.

Rollback: revert this release's source changes, preserving the existing guard, evidence and edit
ledger. The prior release does not enforce the incident latch, so suspend optional expansion while
a rollback is active. No database migration or destructive website change is included.
