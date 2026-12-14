<?php
/*
 * ACE affiliate click event (GA4), WordPress footer snippet (Code Snippets / WPCode, front end only).
 * Prints infra/snippets/ace-affiliate-click.js; see that file for what it sends and where to install it.
 * Staged: install only with the owner's approval and only on a site with no affiliate_click emitter of
 * its own. Rollback: deactivate the snippet.
 */
add_action( 'wp_footer', function () {
	if ( is_admin() || wp_doing_ajax() || is_feed() ) {
		return;
	}
	?>
<script id="ace-affiliate-click">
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
</script>
	<?php
}, 99 );
