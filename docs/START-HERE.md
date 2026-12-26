# Start here: using the Commission Engine

The engine runs by itself. This page is everything you need to use it day to day.

## 1. Open the dashboard

Open the gateway address (the `GATEWAY` constant at the top of `ace/dashboard/app.js`, also shown
under Cloudflare > Workers & Pages > commission-engine). Enter your email, type the 6-digit code
Cloudflare sends you, and you stay signed in for 30 days. Only the addresses allowed in Cloudflare
Zero Trust > Access > Applications > Commission Engine dashboard can sign in.

The `amazon-optimization.pages.dev` address forwards you to the same sign-in.

**Install it as an app**: on a phone, open the gateway address and choose *Add to Home Screen*
(Safari: Share > Add to Home Screen; Chrome: menu > Install app). On a computer, Chrome and Edge show
an install icon in the address bar. It then opens in its own window with the Commission Engine icon.

## 2. What runs on its own

| When (UTC) | What | Where you see it |
|---|---|---|
| Every day, 03:41 | **Box check**: every live product box is checked against Amazon; boxes whose product sold out, lost its image or changed are rebuilt. Amazon asks that product data be at most a day old | Activity |
| Every Monday, 05:17 | **Full run**: crawl all 9 sites, pull Search Console, Bing and Analytics, rank pages, place new product boxes, fix `rel` and blocked-product links (tracking IDs are left to the site's render-time snippet; see sites.yaml), add disclosures and partner-program links (AMFS, EGP), submit changed pages to IndexNow | Overview, Activity |
| Every 10 minutes | **Cache purge**: every page the engine saved is cleared from Cloudflare's cache and checked live, so visitors see the change | Activity > cache card |
| 1 hour after a missed slot | **Catch-up**: GitHub often starts scheduled runs hours late; the gateway starts the run itself, and GitHub's own late run then skips | Activity (run named "(catch-up)") |

Every change is backed up first, verified on the live page, written to the edit ledger
(`data/edits.csv`) and can be undone from the dashboard. A run that cannot save its work keeps it as
a downloadable artifact and opens an alert.

## 3. The buttons

Page buttons are in each page's drawer (Pages view, click a row); engine buttons are under Controls.

| Button | What happens |
|---|---|
| Run engine now | The full Monday run, now (30 to 60 minutes) |
| Check boxes now | The daily box check, now (10 to 20 minutes) |
| Plan new pages | Picks products for pages with no box plan yet; boxes go live on the next run |
| Rebuild box | Fresh products in this page's box, now (backed up first) |
| Remove box | Takes this page's box down for good; it is never placed again |
| Undo last change | Puts back the page as it was before the engine's latest save |
| Clear page cache | Visitors get the newest version of the page |
| Resubmit to Bing | Sends the page to Bing and the other IndexNow engines again |

Buttons appear only on the signed-in gateway address. Each one starts a GitHub Actions run
(Controls shows it until it finishes).

## 4. Alerts

Anything that needs a person becomes a GitHub issue labelled `ace-alert` (and a message to
`ALERT_WEBHOOK_URL` if you set one), and shows under "Do this next" on the Command Center. Alerts close themselves when
the problem is gone, except "the run could not push its work", which tells you exactly what to do
and closes when you close it.

| Severity | Meaning |
|---|---|
| critical | Money or pages at risk now: a page turned noindex, Amazon links lost, a run's work not saved |
| warning | Something stopped working: a schedule missed, a data source stale, Analytics not readable |
| info | Worth knowing, nothing to do: a run started late |

## 5. A five-minute weekly routine

1. Monday afternoon: open the Command Center. Read the trend, then work down "Do this next".
2. Work queue: the pages with the most to gain, highest first. Tick them off as you handle them.
3. Activity: check that the Monday run and the daily box checks succeeded.
4. If a page looks wrong after an engine change: open it in Pages and press **Undo last change**.

## 6. Things only you can do

These need your own logins; the engine cannot do them. The current list, with exact steps, is in
[owner-actions.md](owner-actions.md). As of 2026-12-01:

- **Make the repository private**: GitHub > Settings > General > Change visibility. Nothing else
  needs changing first.
- **Efficient GPT Prompts Analytics**: the site's tag is `G-1JL0RGYKZ4`, but the Analytics property
  the engine reads (546666742) only receives `G-0ZX6CKJQNF`, so it records no visits. Switch the
  site's tag to `G-0ZX6CKJQNF`, or give the engine's service account access to the property that
  owns `G-1JL0RGYKZ4` and put that property's ID in `sites.yaml` (`ga4_properties`).
- **MarketMuse**: decided 2026-12-02: retired (its link lands on siteimprove.com's "MarketMuse is
  now part of Siteimprove" page). The next Monday run takes your MarketMuse links out of the posts
  (7 links on 4 pages in the last inventory) and keeps the link text.
- **More programs**: NeuronWriter, Kinsta and QuillBot were added on 2026-12-02 with your links; the
  next Monday run links them where articles already mention them. Grammarly is not added: you
  report its program no longer works. Surfer SEO: send your affiliate link if you have one.
- **Narrower tokens** for the gateway Worker (its GitHub and Cloudflare tokens are broad).
- **Amazon Associates CSV exports** and **OneLink** settings, for earnings and international links.
