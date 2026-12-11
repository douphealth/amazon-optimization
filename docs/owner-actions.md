# Owner actions: what only the owner can do

Everything else is automated. These steps need the owner's own logins; this session's GitHub
access is not allowed to change repository settings or Actions secrets.

## 1. Add the repository secrets (5 minutes, once)

The weekly run pulls Search Console, Bing and Analytics data, applies the switched-on fixes and
submits changed pages only when these secrets exist. They are skipped, not failed, until then.

GitHub > douphealth/amazon-optimization > Settings > Secrets and variables > Actions > New
repository secret:

| Secret | Switches on |
|---|---|
| `GSC_SERVICE_ACCOUNT_JSON` | Search Console (pages, queries, daily trend, sitemaps, URL Inspection) and Google Analytics |
| `BING_API_KEY` | Bing Webmaster clicks, impressions, queries and crawl errors |
| `INDEXNOW_KEY` | Submitting new and changed pages to Bing and the other IndexNow engines |
| `WP_AUTH_<DOMAIN>`, the domain upper-cased with dots as underscores, one per WordPress site: `WP_AUTH_PLANTASTICHAVEN_COM`, `WP_AUTH_GEARUPTOFIT_COM`, `WP_AUTH_MICEGONEGUIDE_COM`, `WP_AUTH_GEARUPTOGROW_COM`, `WP_AUTH_AFFILIATEMARKETINGFORSUCCESS_COM`, `WP_AUTH_FRENCHYFAB_COM`, `WP_AUTH_MYSTICALDIGITS_COM`, `WP_AUTH_EFFICIENTGPTPROMPTS_COM`. Value: `username:xxxx xxxx xxxx xxxx xxxx xxxx` (a WordPress Application Password) | The fixes switched on in `sites.yaml`, every Monday |
| `AMAZON_CREATORS_CREDENTIAL_ID`, `AMAZON_CREATORS_CREDENTIAL_SECRET` | Real-product boxes: placed every Monday, checked and kept current every day |
| `CF_PURGE_TOKEN` (optional; Cloudflare API token with Zone > Cache Purge and Zone > Zone Read) | `ace purge --apply` by hand only. The workflows no longer purge: the gateway Worker does, with its own copy of the token (`GATEWAY_CF_PURGE_TOKEN` when deploying it, see README > Remote control) |

Optional: `ALERT_WEBHOOK_URL` (a Slack, Discord or similar incoming-webhook address) also sends each
new, changed or cleared alert there. Alerts are GitHub issues labelled `ace-alert` either way; the
workflows use their own `GITHUB_TOKEN` for them, so no token needs adding. Until the secrets above
exist, expect open alerts saying the runs did nothing and the data is stale: that is the truth.

The exact values were prepared in a private file in the working session, with a one-command upload
(`gh secret set -f ... -R douphealth/amazon-optimization`). This session's GitHub access cannot
write Actions secrets: the connection blocks it on purpose.

## 2. Let the engine read two Analytics properties

The live tags on these sites send data to properties the service account cannot read:

| Site | Tag on the site | What to do |
|---|---|---|
| FrenchyFab | `G-K8XBLM8WGT` | In Google Analytics, find the property whose web stream has this measurement ID, then Admin > Property access management > add the service account as Viewer |
| Efficient GPT Prompts | `G-1JL0RGYKZ4` | Same |

The service account's email is in the Search Console key (`client_email`). The next run finds the
right property by itself; no change to `sites.yaml` is needed.

## 3. Put the Analytics tag on Plantastic Haven

The site loads no Google Analytics tag, so its visits and Amazon clicks go unrecorded (22 sessions
in four weeks against 209 search clicks). WordPress admin > Settings > Header and Footer Scripts >
Scripts in header, paste:

```
<script async src="https://www.googletagmanager.com/gtag/js?id=G-NP9KW420V3"></script>
<script>
  window.dataLayer = window.dataLayer || [];
  function gtag(){dataLayer.push(arguments);}
  gtag('js', new Date());
  gtag('config', 'G-NP9KW420V3');
</script>
```

`G-NP9KW420V3` is the measurement ID of Plantastic Haven's Analytics property (378647208). Then
purge the LiteSpeed and Seraphinite caches so cached pages pick it up. The engine could not do this
safely itself: no WordPress API exposes the header-scripts setting, and switching on the inactive
snippet plugins could re-run old stored code.

## 4. Dashboard sign-in: done, two optional clean-ups

Email-code sign-in is live at the `commission-engine` Worker's workers.dev address (Cloudflare >
Workers & Pages > commission-engine; the deploy script prints it): enter your email,
Cloudflare emails a 6-digit code, and the browser stays signed in for 30 days. It runs on the
Cloudflare account that holds your Zero Trust team, reuses its One-time PIN login, and allows the
address your existing Access policy already allows. To allow another address: Zero Trust > Access >
Applications > Commission Engine dashboard > Policies > Owner email addresses.

The Pages project (https://amazon-optimization.pages.dev) stays the dashboard's origin. Opening it
sends you to the email-code page; it never shows a password box (its `GATEWAY_URL` variable). The Pages project lives on a different Cloudflare account from the Zero Trust team,
and Cloudflare would not link the repository to a second account, so the email-code address is a
Worker in front of it (`infra/gateway/worker.js`, deployed by `infra/deploy_gateway.py`).

Optional, only you can do these (this session was not allowed to delete them):

1. The eight deployments made before the password was added are still reachable at their own
   addresses (`<id>.amazon-optimization.pages.dev`). Cloudflare (the account with the Pages project)
   > Workers & Pages > amazon-optimization > Deployments > for each deployment older than the
   password commit: ... > Delete deployment.
2. If you change the `DASHBOARD_PASSWORD` secret on the Pages project, run
   `python infra/deploy_gateway.py --owner-emails` again with the new password (and `CF_API_TOKEN`
   with Access, Workers Scripts and Workers KV Storage edit on the account), or the email-code
   address answers "update the DASHBOARD_PASSWORD secret".

`infra/setup_access.py` (protecting the Pages address directly with Access) stays for the day the
Pages project and the Zero Trust team are on the same account.

## 5. Make the repository private

The repository holds Search Console queries, Analytics numbers and every page's index status. While
it is public, anyone can read them. GitHub > douphealth/amazon-optimization > Settings > General >
Danger Zone > Change repository visibility > Private. Nothing else needs to change: the weekly run
and the Cloudflare Pages deployment keep working, and the dashboard then shows the last run from the
record each run commits (`data/last-run.json`) instead of asking GitHub live. To undo, change it
back to Public in the same place.

## 6. Associates exports and tracking IDs (unblocks every revenue figure)

`data/health.json` shows revenue `missing` for all 9 sites and every tracking ID `unconfirmed`: no
Associates export has been imported. Amazon offers no API for these reports, so only the owner can
download them.

1. Associates Central > Reports > download, for the last 60 days, in US dollars (amazon.com):
   **Tracking ID Summary** (clicks, items, earnings per tracking ID) and **Earnings** (adds returns).
   Keep Amazon's title line with the dates.
2. Put the files in `data/associates/` and run `python -m ace associates`. Read its output: the
   validation report (a file whose rows do not add up to its Total row, or in another currency, is
   refused, and says so), each site's revenue state, which tracking IDs are confirmed, and the GA4
   reconciliation per group of sites.
3. Associates Central > Manage Tracking IDs: for each of `papalex-20`, `papalex-gutf-20`,
   `papalex-ph-20`, `papalex-mgg-20`, `papalex-gutg-20`, `papalex-amfs-20`, `papalex-ff-20`,
   `papalex-md-20` that is listed, add it to `tracking_ids_verified` in `sites.yaml` with today's date.
   An ID that is not listed there is not credited by Amazon: tell the engine's maintainer before
   anything else, because live links use it.

## 7. GearUpToFit: remove the legacy Amazon widget from the child theme footer (done 2026-12-11)

**Done 2026-12-11, on the owner's go-ahead.** The block below was deleted through the Theme File Editor's own
save request (`edit-theme-plugin-file`). Before the save, the whole file was copied to
`backups/gearuptofit.com/theme-footer-2026-12-11/footer.php` (12,168 characters). WordPress reported
"File edited successfully". Read back from the editor, the file is exactly the backup minus this block
(416 characters, 0 `amzn_assoc`, no `GetScript`). Cache-busted live pages showed 0 `amzn_assoc`, GTM
present, a complete `</html>`, and their `papalex-gutf-20` product links unchanged. Seraphinite
Accelerator's "Revalidate cache" (All) was then started, so cached copies are replaced in the background.
Rollback: paste that backup back into the same editor, then press Seraphinite's "Revalidate cache" again.


482 GearUpToFit pages load Amazon's `link_enhancement_widget` (the legacy Native Shopping Ads /
link-enhancement loader) with `amzn_assoc_linkid = "{{link_id}}"`, a template placeholder that was
never filled in. It is hard-coded in `twentyten-child/footer.php` (found 2026-12-03; its tracking ID
was corrected to `papalex-gutf-20` then). Amazon has published a deprecation notice for Native
Shopping Ads. No GearUpToFit page has an untagged Amazon link (2026-12-10 audit), so nothing relies on
the widget to tag links. It is not OneLink.

Change, in wp-admin > Appearance > Theme File Editor > Twenty Ten Child > `footer.php`: delete exactly
this block and nothing else:

```html
<script type="text/javascript">
    amzn_assoc_ad_type = "link_enhancement_widget";
    amzn_assoc_tracking_id = "papalex-gutf-20";
    amzn_assoc_linkid = "{{link_id}}";
    amzn_assoc_placement = "";
    amzn_assoc_marketplace = "amazon";
    amzn_assoc_region = "US";
</script>
<script src="//ws-na.amazon-adsystem.com/widgets/q?ServiceVersion=20070822&Operation=GetScript&ID=OneJS&WS=1&MarketPlace=US"></script>
```

Before: copy the whole file into `backups/gearuptofit.com/theme-footer-<date>/footer.php`.
After: clear the Seraphinite Accelerator cache, then check one page, for example
`curl -s "https://gearuptofit.com/review/best-treadmills-for-home/?v=$RANDOM" | grep -c amzn_assoc`
must print 0, and the next weekly audit must show 0 pages with `amazon_widget_legacy` and
`amazon_script_unfilled` on GearUpToFit. Rollback: paste the backup back in the same editor.

OneLink: if you want links to earn in other Amazon stores, set OneLink up in Associates Central >
Tools > OneLink and record it under `onelink:` in `sites.yaml` (`global_earning` or `regional_tags`,
and `verified`). The engine only checks it; nothing on the site changes.
