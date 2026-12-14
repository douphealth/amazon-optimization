# Release 2026-12-14: growth diagnostics

Branch `ace-p12-growth`. Everything here reads; nothing in this release writes to a site or to GA4 unless the
owner runs a command with `--apply`.

## What changed

| Command / part | What it does | Live result (2026-12-14) |
|---|---|---|
| `ace search-health` (weekly) | Each site's weekly Google trend over 16 months, the week a drop started, the Google updates it coincides with (`data/google-updates.yaml`), what is ruled out (robots, home page inspection, sitemaps). Alerts `search-drop:<site>`, `search-demand` | plantastichaven fell from 74 clicks a week to 9–18 from the week of 2026-11-16, during the November 2026 core update (dates from secondary sources); the engine's first edits there were 11-26. gearuptofit, frenchyfab and mysticaldigits all lost demand in the same week, 2026-04-27. Robots and home pages pass on all nine sites |
| Lift attribution | Amazon links lost after the engine's save had left them in place, with no engine save in the loss window, are another editor's change: `external` + `removed_by`, never a regression, breaker or heal. Alert `sibling-removed:<site>` | All 47 mysticaldigits `amazon_links_gone` entries were another editor's: 36 by Code Snippet #432 "MD Amazon quick-picks scope 2026-12-10", which strips `div.ace-quick-picks` at render on every post except 4576 and 1197 (the stored posts still hold the box), 11 by aeo saves. The mysticaldigits breaker counts 2 pages instead of 44 |
| `ace gaps` (weekly) | One reason per live commercial page without an Amazon link, and who acts. Today card | 81 pages: 53 behind the owner's pause on gearuptofit and AMFS, 16 plan no-box decisions, 4 not WordPress, 2 noindex, 2 breaker, 2 no product, 1 box not rendered, 1 removed by another editor |
| `ace ga4-setup` (dry run unless `--apply`) | Registers the parameters the sites' own `affiliate_click` sends as GA4 custom dimensions | 10 dimensions missing on 5 properties; without them every affiliate click reads "(not set)" |
| `infra/snippets/ace-affiliate-click.{js,php}` | Staged consent-respecting `affiliate_click` emitter for sites with none (plantastichaven, efficientgptprompts) | Not installed |
| `ace associates --from` | Stages downloaded exports (file, folder, zip) into the git-ignored folder, then ingests | No exports provided yet |
| `ace seo-drafts` (weekly) | Briefs for the crawl's low-CTR pages: live title, top queries per engine, empty reviewer columns | 27 briefs; top Google one: plantastichaven `/house-plants-in-fish-tank/`, 481 impressions, 0 clicks, whose top queries ("difference between fish tank and houseplant") belong to `/houseplant-vs-fish-tank/` |

## Owner decisions

1. GA4: approve `python -m ace ga4-setup --apply` (creates 10 custom dimensions; registration is not retroactive).
2. mysticaldigits: keep or deactivate Code Snippet #432 (it removes the engine's box on all but two posts).
3. Install the click snippet on plantastichaven and efficientgptprompts.
4. Upload Associates exports with `ace associates --from <file>` in a session.
5. gearuptofit and AMFS: the pause hides 53 commercial pages from monetization.

## Rollback

Revert the merge commit. Generated files (`data/search-health.json`, `data/monetization-gaps.json`,
`data/seo/drafts.csv`) are rewritten by the next weekly run; `data/lift.json` and `data/guard.json` are rebuilt
by `ace lift`.
