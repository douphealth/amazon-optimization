# Experiments

Each change to a live page is logged here with its baseline, so the next reports can show
whether it worked. Baseline Search Console numbers are for 2026-11-11 to 2026-11-24 (14 days).

## 2026-11-26: product boxes near the top (Plantastic Haven)

| Page | Google clicks | Impressions | Position | First Amazon link before | After |
|---|---|---|---|---|---|
| /how-cold-can-philodendron-tolerate/ | 10 | 518 | 4.0 | 79% down | 2% down |
| /dripping-water-in-philodendron-plants/ | 8 | 391 | 4.8 | 57% down | 6% down |
| /plants-that-look-like-spider-plants/ | 20 | 915 | 10.8 | 73% down | 14% down |
| /string-of-pearls-plant-care/ | 0 | 512 | 10.7 | no Amazon links | 5% down |

- **Measure:** Amazon Associates > Reports, tracking ID `papalex-ph-20`, clicks per day.
- **Baseline to record:** `papalex-ph-20` clicks for Nov 1-25 (not yet available to this repo; put the
  Tracking ID Summary export in `data/associates/`).
- **Review on:** 2026-12-10, two weeks of data.
- **Success:** at least 2x the daily clicks on `papalex-ph-20`. **Failure:** under 1.3x, which would
  mean placement is not the constraint and traffic is.
- **Note:** Black Friday and Cyber Monday fall inside the window and lift clicks on their own, so
  compare against the same days if last year's export is available.

## 2026-11-26: wrong-product links repointed (Plantastic Haven)

22 links on 12 pages pointed at product B084KRDD5F, which now shows Miracle-Gro Indoor Plant Food
instead of potting mix. They now open an Amazon search for the product the link text names.
No traffic effect expected; the gain is that a click lands on the right product.

## 2026-11-26: table of contents repaired (Plantastic Haven)

On /dripping-water-in-philodendron-plants/ a three-question FAQ block had been inserted inside the
last table-of-contents link. It was moved to just below the table of contents. Words and tags are
unchanged. Watch the page's position (4.8) in the next Search Console pull.

## 2026-11-26: titles matched to the searches Google shows them for (Plantastic Haven)

| Page | Query (impressions, position, clicks in 14 days) | Old title | New title |
|---|---|---|---|
| /string-of-pearls-plant-care/ | "string of pearls indoor care" (465, 8.9, 0) | String of Pearls Plant Care: The Complete Guide to Growing Curio Rowleyanus Indoors | String of Pearls Indoor Care: Light, Watering, Soil & Fixes |
| /how-to-start-a-philodendron/ | "how to grow philodendron" (440, 8.7, 0) | How to Start a Philodendron: Beginner Setup and Early Care Guide | How to Grow a Philodendron: Beginner Setup, Light, Soil & Watering |

- String of pearls: the page title and the on-page heading both changed.
- Philodendron: only the on-page heading changed. Its search title is a custom value stored in
  Yoast, which the WordPress API cannot write. Paste the new title into Yoast's "SEO title" field.
- The philodendron page also shows for "when to plant philodendron" (316 impressions). The article
  does not answer that, so the title does not promise it. Adding a sourced paragraph on timing
  would be the way to earn that query.
- URLs did not change. **Review on:** 2026-12-17. **Success:** click-through rate above 2% at a
  similar position. **Roll back if:** the page's average position falls by more than 5 places.

## 2026-11-26: three earning pages released from the GearUpToFit prune list

| Page | Amazon clicks, Nov 12-25 | Before | After |
|---|---|---|---|
| /review/best-treadmills-for-home/ | 4 | noindex, not in sitemap | index, in sitemap, submitted |
| /review/best-compression-boots/ | 3 | noindex, not in sitemap | index, in sitemap, submitted |
| /review/best-running-shoes-for-heavy-runners/ | 1 | noindex, not in sitemap | index, in sitemap, submitted |

**Review on:** 2026-12-17, with the Analytics landing-page data. **Success:** the pages keep or grow
their visits and Amazon clicks. Nothing to roll back unless the prune scripts re-add the IDs.

## 2026-11-26: first IndexNow submission for all nine sites

2,386 indexable pages submitted. **Watch:** organic-search visits from engines other than Google in
Analytics over the next four weeks, per site. Baseline (Nov 12-25): GearUpToFit 638, Mice Gone Guide
245, FrenchyFab 99, Affiliate Marketing for Success 69, GearUpToGrow 12, Mystical Digits 8.

## Baseline: Amazon Associates before the product-box rollout (owner's dashboard, 2026-11-25)

From the owner's Amazon Associates dashboard screenshot (all tracking IDs combined, "last updated
Nov 25 2026"). These are the numbers the product-box rollout of 2026-11-28 to 2026-11-30 (1,058
boxes on 8 sites) is measured against:

| Measure | Value |
|---|---|
| Clicks, last 30 days | 556 |
| Commissions, last 30 days | $15.81 |
| Bounties, last 30 days | $0.25 |
| This month (to 25 Nov): clicks | 458 |
| This month: items ordered / shipped | 17 / 17 |
| This month: earnings | $8.91 |
| This month: conversion | 3.71% |

Compare the same dashboard on 2026-12-28 (30 days after the rollout). Per-site attribution needs the
tracking-ID summary export (Associates Central > Reports > Tracking ID Summary, CSV) dropped into
`data/associates/` (the engine keeps only per-tag totals).
