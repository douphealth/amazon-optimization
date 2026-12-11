<?php
/**
 * Template for displaying the footer
 *
 * Closes #main / #wrapper (which the old template left open) and prints the
 * site-wide GearUpToFit shell footer (.gsh-*), mirroring the homepage footer
 * so every URL on the site shares one footer.
 *
 * @package WordPress
 * @subpackage Twenty_Ten
 * @since Twenty Ten 1.0
 */

$gsh_cols = array(
	'Tools' => array(
		'/shoe-finder/'      => 'Shoe Finder',
		'/watch-match/'      => 'Watch Match',
		'/calculators/'      => 'Calculators',
		'/fitness-plan/'     => '8-Week Plan',
		'/supplement-match/' => 'Supplement Match',
	),
	'Guides' => array(
		'/review/best-running-shoes/'                     => 'Best Running Shoes',
		'/review/best-daily-running-shoes/'               => 'Best Daily Trainers',
		'/review/best-running-shoes-for-women/'           => 'Best Shoes for Women',
		'/review/most-comfortable-shoes/'                 => 'Most Comfortable',
		'/running/how-to-choose-the-right-running-shoes/' => 'How to Choose',
	),
	'Topics' => array(
		'/running/'   => 'Running',
		'/reviews/'   => 'Reviews',
		'/nutrition/' => 'Nutrition',
		'/health/'    => 'Health',
	),
	'About' => array(
		'/about-us/'             => 'About us',
		'/review-methodology/'   => 'Methodology',
		'/affiliate-disclosure/' => 'Affiliate disclosure',
		'/contact/'              => 'Contact',
	),
);
$gsh_logo = 'https://gearuptofit.com/wp-content/uploads/2023/03/cropped-Grey-Black-Illustration-Gym-Fitness-Logo.png';
?>
	</div><!-- #main -->
</div><!-- #wrapper -->

<?php
/* ---------------------------------------------------------------------------
 * Author / E-E-A-T profile card.
 * This used to be built client-side by the edge script hermes-post-shell-edge-js.
 * That script is no longer injected, so the card disappeared from every post; it is
 * rendered server-side here instead, which also puts it in the HTML for crawlers.
 * Class names match hermes-post-shell-edge-css so the existing styling still applies.
 * ------------------------------------------------------------------------- */
if ( is_singular( 'post' ) ) :
	$gsh_author_id  = (int) get_post_field( 'post_author', get_the_ID() );
	$gsh_author     = get_the_author_meta( 'display_name', $gsh_author_id );
	$gsh_author_url = get_author_posts_url( $gsh_author_id );
	$gsh_photo      = 'https://gearuptofit.com/wp-content/uploads/2026/06/alexios-papaioannou-gearuptofit-founder.webp';
	$gsh_words      = str_word_count( wp_strip_all_tags( get_post_field( 'post_content', get_the_ID() ) ) );
	$gsh_read       = max( 3, (int) round( $gsh_words / 220 ) );
	$gsh_type       = ( false !== strpos( get_permalink(), '/review/' ) ) ? 'Independent product review' : 'Editorial guide';
	?>
<section class="gutf-eeat-profile-card" aria-label="Author profile, editorial process, and article review details">
	<div class="gutf-eeat-premium-bg" aria-hidden="true"></div>
	<div class="gutf-eeat-author-main">
		<p class="gutf-eeat-profile-kicker">Written, reviewed, and maintained by</p>
		<div class="gutf-eeat-author-lockup">
			<img class="gutf-eeat-author-photo" src="<?php echo esc_url( $gsh_photo ); ?>" alt="<?php echo esc_attr( $gsh_author . ', founder and editor-in-chief of GearUpToFit' ); ?>" width="92" height="92" loading="lazy" decoding="async">
			<div>
				<h2><a href="<?php echo esc_url( $gsh_author_url ); ?>" rel="author"><?php echo esc_html( $gsh_author ); ?></a></h2>
				<p class="gutf-eeat-role">Founder &amp; editor-in-chief of GearUpToFit</p>
			</div>
		</div>
		<p class="gutf-eeat-bio">Alexios leads GearUpToFit&#8217;s running-shoe reviews, fitness-technology coverage, training guides, calculators, and nutrition explainers with a practical, evidence-aware editorial process. The goal is simple: help readers compare options clearly, understand tradeoffs, and make safer decisions for real training needs.</p>
		<div class="gutf-eeat-proof-row" aria-label="Editorial trust signals">
			<span><b>Reader-supported</b><small>No paid placement overrides recommendations</small></span>
			<span><b>Evidence-aware</b><small>Claims checked against reputable sources</small></span>
			<span><b>Maintained</b><small>Updated when product or safety context changes</small></span>
		</div>
	</div>
	<div class="gutf-eeat-side">
		<div class="gutf-eeat-info-card gutf-eeat-promise">
			<h3>Editorial promise</h3>
			<p>Recommendations are judged by usefulness, fit, safety, source quality, product availability, and clear disclosure of tradeoffs &mdash; not by commission size.</p>
		</div>
		<div class="gutf-eeat-info-card gutf-eeat-details">
			<h3>Article details</h3>
			<dl>
				<div><dt>Review type</dt><dd data-eeat-type><?php echo esc_html( $gsh_type ); ?></dd></div>
				<div><dt>Updated</dt><dd data-eeat-updated><time datetime="<?php echo esc_attr( get_the_modified_date( 'c' ) ); ?>"><?php echo esc_html( get_the_modified_date( 'M j, Y' ) ); ?></time></dd></div>
				<div><dt>Reading time</dt><dd data-eeat-readtime><?php echo esc_html( $gsh_read ); ?> min read</dd></div>
				<div><dt>Originally published</dt><dd data-eeat-published><time datetime="<?php echo esc_attr( get_the_date( 'c' ) ); ?>"><?php echo esc_html( get_the_date( 'M j, Y' ) ); ?></time></dd></div>
			</dl>
		</div>
		<div class="gutf-eeat-checklist" aria-label="What was checked">
			<h3>What this page checks</h3>
			<ul>
				<li>Product fit and real-use tradeoffs</li>
				<li>Manufacturer specs and current availability</li>
				<li>Reader safety, disclaimers, and affiliate transparency</li>
			</ul>
		</div>
		<nav class="gutf-eeat-profile-links" aria-label="Author and editorial links">
			<a class="gutf-eeat-primary" href="<?php echo esc_url( $gsh_author_url ); ?>">All posts by <?php echo esc_html( current( explode( ' ', $gsh_author ) ) ); ?></a>
			<a href="<?php echo esc_url( home_url( '/editorial-standards/' ) ); ?>">Editorial standards</a>
			<a href="<?php echo esc_url( home_url( '/affiliate-disclosure/' ) ); ?>">Affiliate disclosure</a>
			<a href="<?php echo esc_url( home_url( '/about-us/' ) ); ?>">About GearUpToFit</a>
		</nav>
	</div>
</section>
<?php endif; ?>

<footer class="gsh-ft" role="contentinfo">
	<div class="gsh-wrap">
		<div class="gsh-ft-mark" aria-hidden="true">GEARUPTOFIT</div>
		<div class="gsh-ft-g">
			<div class="gsh-ft-brand">
				<a class="gsh-brand" href="<?php echo esc_url( home_url( '/' ) ); ?>">
					<span class="gsh-logo"><img src="<?php echo esc_url( $gsh_logo ); ?>" alt="GearUpToFit" width="38" height="38" loading="lazy" decoding="async"></span>
					<span class="gsh-bt">GEARUPTOFIT</span>
				</a>
				<p>Independent running gear reviews, fitness calculators and training guides. Evidence-aware, trade-offs named, zero paid placements.</p>
				<p class="gsh-ft-alt"><a href="<?php echo esc_url( home_url( '/llms.txt' ) ); ?>">llms.txt</a> &middot; <a href="<?php echo esc_url( home_url( '/sitemap_index.xml' ) ); ?>">sitemap.xml</a></p>
			</div>
			<?php foreach ( $gsh_cols as $gsh_title => $gsh_items ) : ?>
			<div>
				<h2><?php echo esc_html( $gsh_title ); ?></h2>
				<ul>
					<?php foreach ( $gsh_items as $gsh_href => $gsh_label ) : ?>
					<li><a href="<?php echo esc_url( home_url( $gsh_href ) ); ?>"><?php echo esc_html( $gsh_label ); ?></a></li>
					<?php endforeach; ?>
				</ul>
			</div>
			<?php endforeach; ?>
		</div>
		<div class="gsh-ft-b">
			<span>&copy; <?php echo esc_html( gmdate( 'Y' ) ); ?> GearUpToFit &middot; Evidence-aware reviews, no paid placements</span>
			<span class="gsh-ok"><i></i>All systems &middot; indexing clean</span>
		</div>
	</div>
</footer>

<script id="gsh-shell-js">
(function () {
	'use strict';
	var nav = document.getElementById('gshNav');
	var burger = document.getElementById('gshBurger');
	var links = document.getElementById('gshLinks');

	/* Scroll state on the floating nav. A single class toggle is cheap enough to run
	   inline; rAF batching would stall while the tab is hidden. */
	if (nav) {
		var onScroll = function () {
			var y = window.pageYOffset || document.documentElement.scrollTop || 0;
			nav.classList.toggle('is-scrolled', y > 40);
		};
		window.addEventListener('scroll', onScroll, { passive: true });
		window.addEventListener('resize', onScroll, { passive: true });
		onScroll();
	}

	/* Mobile drawer. */
	if (nav && burger) {
		var setOpen = function (open) {
			nav.classList.toggle('is-open', open);
			burger.setAttribute('aria-expanded', open ? 'true' : 'false');
			burger.setAttribute('aria-label', open ? 'Close menu' : 'Open menu');
		};
		burger.addEventListener('click', function (e) {
			e.stopPropagation();
			setOpen(!nav.classList.contains('is-open'));
		});
		document.addEventListener('click', function (e) {
			if (nav.classList.contains('is-open') && !nav.contains(e.target)) { setOpen(false); }
		});
		document.addEventListener('keydown', function (e) {
			if (e.key === 'Escape' && nav.classList.contains('is-open')) { setOpen(false); burger.focus(); }
		});
		if (links) {
			links.addEventListener('click', function (e) {
				if (e.target && e.target.closest('a')) { setOpen(false); }
			});
		}
		window.addEventListener('resize', function () {
			if (window.innerWidth > 1024 && nav.classList.contains('is-open')) { setOpen(false); }
		}, { passive: true });
	}

	/* Retire the legacy footer/header chrome from the DOM, not just from view. */
	var LEGACY = '.hermes-hub-footer,.hermes-post-footer-spacer,#footer-widget-area,.footer-widget-area,#footer,#colophon,#site-generator,#site-info,style#hermes-hub-footer-css,script#hermes-hub-footer-placement-js';
	var sweeps = 0;
	var sweep = function () {
		var found = document.querySelectorAll(LEGACY);
		for (var i = 0; i < found.length; i++) {
			if (found[i] && found[i].parentNode) { found[i].parentNode.removeChild(found[i]); }
		}
		/* Some posts have a video embed nested inside a heading, which pins the player
		   to the heading's width and puts a block element inside inline content.
		   Lift it out and drop it in after the heading. */
		var buried = document.querySelectorAll('.entry-content h1 .youtube-embed, .entry-content h2 .youtube-embed, .entry-content h3 .youtube-embed, .entry-content h4 .youtube-embed, .entry-content h1 iframe, .entry-content h2 iframe, .entry-content h3 iframe, .entry-content h4 iframe');
		for (var v = 0; v < buried.length; v++) {
			var node = buried[v].closest('.youtube-embed') || buried[v];
			var heading = node.closest('h1, h2, h3, h4');
			if (heading && heading.parentNode) { heading.parentNode.insertBefore(node, heading.nextSibling); }
		}

		/* Give wide content tables their own horizontal scroller. */
		var tables = document.querySelectorAll('#content table:not([data-gsh-wrapped])');
		for (var t = 0; t < tables.length; t++) {
			var tb = tables[t];
			tb.setAttribute('data-gsh-wrapped', '1');
			if (tb.parentNode && tb.parentNode.classList && tb.parentNode.classList.contains('gsh-tablescroll')) { continue; }
			if (tb.closest('.gutf-table-wrap,.gsh-tablescroll,[style*="overflow"]')) { continue; }
			var box = document.createElement('div');
			box.className = 'gsh-tablescroll';
			tb.parentNode.insertBefore(box, tb);
			box.appendChild(tb);
		}
		sweeps++;
	};
	if (document.readyState === 'loading') {
		document.addEventListener('DOMContentLoaded', sweep);
	} else {
		sweep();
	}
	var timer = window.setInterval(function () {
		sweep();
		if (sweeps > 14) { window.clearInterval(timer); }
	}, 400);
})();
</script>

<!-- Google Tag Manager (noscript) -->
<noscript><iframe src="https://www.googletagmanager.com/ns.html?id=GTM-PFNB895"
height="0" width="0" style="display:none;visibility:hidden"></iframe></noscript>
<!-- End Google Tag Manager (noscript) -->

<script type="text/javascript">
    amzn_assoc_ad_type = "link_enhancement_widget";
    amzn_assoc_tracking_id = "papalex-gutf-20";
    amzn_assoc_linkid = "{{link_id}}";
    amzn_assoc_placement = "";
    amzn_assoc_marketplace = "amazon";
    amzn_assoc_region = "US";
</script>
<script src="//ws-na.amazon-adsystem.com/widgets/q?ServiceVersion=20070822&Operation=GetScript&ID=OneJS&WS=1&MarketPlace=US"></script>

<script src="https://js.linkz.ai/?key=62ac40611eee919257a2aea2"></script>
</body>
</html>
