/* ACE affiliate click event (GA4). Staged: install only on a site whose tag sends no affiliate_click of its
 * own (ace ga4-audit: affiliate_events empty), or clicks count twice. Today: plantastichaven.com,
 * efficientgptprompts.com.
 *
 * One `affiliate_click` per click on an Amazon link (amazon.*, amzn.to/eu/asia, a.co): affiliate_host,
 * affiliate_url (origin + path, no query: the product, never the visitor), merchant, placement (ace_box
 * inside an engine box, else inline), asin and tag. It sends through the page's own gtag, so the site's
 * Consent Mode decides what GA4 stores; without gtag it does nothing. No cookie, no storage, no network
 * call of its own, never delays or changes the click. `ace ga4-setup --apply` registers the parameters
 * GA4 needs to report them; `ace pull` then counts Amazon clicks from affiliate_host.
 *
 * Install (WordPress): a front-end footer snippet in Code Snippets/WPCode wrapping this file in
 * <script>…</script>, or the ace-affiliate-click.php beside it. Rollback: deactivate the snippet. */
(function () {
  if (window.__aceAffiliateClick) return;
  window.__aceAffiliateClick = true;
  var AMAZON = /(^|\.)amazon\.[a-z.]{2,8}$|^amzn\.(to|eu|asia)$|^a\.co$/i;
  var ASIN = /\/(?:dp|gp\/product|gp\/aw\/d|exec\/obidos\/asin)\/([A-Z0-9]{10})(?:[/?]|$)/i;
  document.addEventListener("click", function (e) {
    var a = e.target && e.target.closest ? e.target.closest("a[href]") : null;
    if (!a || typeof window.gtag !== "function") return;
    var u;
    try { u = new URL(a.href, location.href); } catch (err) { return; }
    var host = u.hostname.replace(/^www\./i, "").toLowerCase();
    if (!AMAZON.test(host)) return;
    var m = ASIN.exec(u.pathname);
    window.gtag("event", "affiliate_click", {
      affiliate_host: host,
      affiliate_url: (u.origin + u.pathname).slice(0, 100),
      merchant: "amazon",
      placement: a.closest("[data-ace-box]") ? "ace_box" : "inline",
      asin: m ? m[1].toUpperCase() : "",
      tag: (u.searchParams.get("tag") || "").slice(0, 40),
      transport_type: "beacon"
    });
  }, true);
})();
