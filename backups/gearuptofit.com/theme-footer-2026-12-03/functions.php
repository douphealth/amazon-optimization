<?php
add_action('init', function() {
    foreach ([WP_CONTENT_DIR.'/cache/phastpress', WP_CONTENT_DIR.'/uploads/phastpress', WP_CONTENT_DIR.'/phastpress'] as $d) {
        if (!file_exists($d)) { wp_mkdir_p($d); @chmod($d, 0755); }
    }
}, 0);

add_shortcode('wpbread', function(){return '';});
add_shortcode('last_modified_date', function(){return '';});
add_shortcode('reading_time', function(){return '';});
add_shortcode('post_categories', function(){return '';});
add_shortcode('author_avatar', function(){return '';});
add_shortcode('affiliate_disclosure', function(){return '';});

add_action('wp_head', function() {
?>
<style id="sota-premium">
.sota-root{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Oxygen,Ubuntu,Cantarell,sans-serif;max-width:728px;margin:2.5rem auto 1.5rem;padding:0 1rem}
.sota-card{background:#fff;border-radius:20px;padding:2rem 2rem 1.5rem;box-shadow:0 1px 2px rgba(0,0,0,.04),0 8px 24px rgba(0,0,0,.06);border:1px solid #f0f0f0}
.sota-author-row{display:flex;align-items:center;gap:.75rem;margin-bottom:1rem}
.sota-avatar{width:44px;height:44px;border-radius:50%;object-fit:cover;border:2px solid #fff;box-shadow:0 0 0 2px #e8e8e8,0 4px 12px rgba(0,0,0,.08);flex-shrink:0}
.sota-author-info{display:flex;flex-direction:column}
.sota-author-name{font-size:15px;font-weight:600;color:#111;letter-spacing:-.01em;line-height:1.3}
.sota-meta-line{display:flex;align-items:center;gap:6px;font-size:13px;color:#888}
.sota-meta-dot{color:#ddd;font-size:10px}
.sota-divider{height:1px;background:linear-gradient(to right,transparent,#eee 10%,#eee 90%,transparent);margin:.85rem 0}
.sota-bread{font-size:13px;color:#999;margin-bottom:.85rem;display:flex;align-items:center;gap:4px;flex-wrap:wrap}
.sota-bread a{color:#666;text-decoration:none;transition:color .15s}
.sota-bread a:hover{color:#111}
.sota-bread .breadcrumb_last{color:#333;font-weight:500}
.sota-bread-sep{color:#ddd;font-size:10px}
.sota-badges{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.sota-time{font-size:12px;font-weight:600;color:#7c3aed;background:#f5f3ff;padding:4px 12px;border-radius:20px;letter-spacing:-.01em}
.sota-cat{font-size:12px;font-weight:500;color:#555;background:#f5f5f5;padding:4px 12px;border-radius:20px;text-decoration:none;transition:all .15s}
.sota-cat:hover{background:#eee;color:#111}
.sota-updated{font-size:12px;color:#aaa;margin-left:4px}
.sota-disclosure{background:#fafaf9;border:1px solid #f0eee6;border-radius:14px;padding:14px 18px;margin:2rem auto;max-width:728px;font-size:13px;color:#666;line-height:1.5;display:flex;align-items:flex-start;gap:10px}
.sota-disclosure-icon{font-size:16px;flex-shrink:0;margin-top:1px}
.sota-disclosure strong{color:#444}
@media(max-width:640px){
.sota-root{margin:1.5rem auto 1rem;padding:0 .75rem}
.sota-card{padding:1.25rem 1rem 1rem;border-radius:16px}
.sota-avatar{width:36px;height:36px}
.sota-author-name{font-size:14px}
.sota-meta-line{font-size:12px}
.sota-bread{font-size:12px}
.sota-time{font-size:11px;padding:3px 10px}
.sota-cat{font-size:11px;padding:3px 10px}
.sota-updated{font-size:11px}
.sota-disclosure{padding:12px 14px;font-size:12px;border-radius:12px;margin:1.5rem .5rem}
}
.sota-root{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Oxygen,Ubuntu,Cantarell,sans-serif;max-width:728px;margin:2.5rem auto 1.5rem;padding:0 1rem}
/* HOMEPAGE FULL-WIDTH FIX */
body.home #container,body.home #main,body.home #wrapper,body.home .site-wrapper{float:none!important;margin:0!important;width:100%!important;max-width:100%!important;padding:0!important}
body.home #content{margin:0!important;padding:0!important;width:100%!important;max-width:100%!important}
body.home #primary,body.home #secondary{display:none!important}body.home .entry-title{display:none!important}body.home .entry-content #post-90993{padding:0!important}
body.home .g-wrap{margin:0 auto;padding:0 24px;max-width:1200px;width:100%;box-sizing:border-box}
body.home .g-hero .g-wrap{max-width:1200px}
@media(max-width:640px){body.home .g-wrap{padding:0 16px}}
</style>
<?php
    if (!is_singular('post')) return;
    
    $author = esc_html(get_the_author());
    $avatar = get_avatar(get_the_author_meta('ID'), 44, '', $author, array('class' => 'sota-avatar'));
    $date = get_the_date('M j, Y');
    $time = get_the_time('g:i A');
    $modified = get_the_modified_date('M j, Y');
    $mins = max(1, ceil(str_word_count(wp_strip_all_tags(get_post_field('post_content', get_the_ID()))) / 200));
    
    $cats = '';
    foreach (get_the_category() as $c) {
        $cats .= '<a href="'.esc_url(get_category_link($c->term_id)).'" class="sota-cat">'.esc_html($c->name).'</a> ';
    }
    
    $bread = '';
    if (function_exists('yoast_breadcrumb')) { ob_start(); yoast_breadcrumb(); $bread = ob_get_clean(); }
    
    $h = '<div class="sota-root"><div class="sota-card">';
    $h .= '<div class="sota-author-row">'.$avatar.'<div class="sota-author-info"><span class="sota-author-name">'.$author.'</span><span class="sota-meta-line"><span>'.$date.'</span><span class="sota-meta-dot">&#183;</span><span>'.$time.'</span></span></div></div>';
    if ($bread) {
        $h .= '<div class="sota-bread">'.$bread.'</div>';
    }
    $h .= '<div class="sota-divider"></div>';
    $h .= '<div class="sota-badges"><span class="sota-time">&#8987; '.$mins.' min read</span>'.$cats.'<span class="sota-updated">&#8635; Updated '.$modified.'</span></div></div></div>';
    
    $hj = json_encode($h);
    $dj = json_encode('<div class="sota-disclosure"><span class="sota-disclosure-icon">&#9432;</span><div><strong>Affiliate Disclosure:</strong> We independently review everything we recommend. When you buy through our links, we may earn a commission.</div></div>');
    
    echo '<script id="sota-inject">
document.addEventListener("DOMContentLoaded",function(){
if(document.querySelector(".sota-root"))return;
var c=document.querySelector(".elementor-widget-theme-post-content,.entry-content");
if(!c)return;
var p=c.parentNode;
var e=document.querySelector(".elementor-widget-post-info");
if(e&&e.parentNode){e.style.display="none";}
var a=document.createElement("div");a.innerHTML='.$hj.';
p.insertBefore(a,c);
var b=document.createElement("div");b.innerHTML='.$dj.';
p.insertBefore(b,c.nextSibling);
});
</script>';
});


// Move AEGIS author bio to top of content
add_action('wp_footer', function() {
    if (!is_singular('post')) return;
    ?>
<script>
document.addEventListener('DOMContentLoaded', function() {
    var aegis = document.querySelector('.aegis-root');
    var content = document.querySelector('.elementor-widget-theme-post-content .elementor-widget-container');
    if (aegis && content && content.contains(aegis)) {
        content.insertBefore(aegis, content.firstChild);
    }
});
</script>
<?php
}, 999);


/**
 * Remove the two duplicate author blocks from single posts.
 *
 * A single post was rendering three author profiles stacked at the end:
 *   1. <aside class="guf-eeat"> - "editorial trust layer", appended by a the_content
 *      filter (it is NOT in the stored post content, so it cannot be edited away)
 *   2. <div id="entry-author-info"> - Twenty Ten's own author box from loop-single.php
 *   3. <section class="gutf-eeat-profile-card"> - the card footer.php renders
 *
 * The edge script that used to delete 1 and 2 client-side is no longer injected, so
 * they are removed here instead. Only the third one survives.
 */
function gsh_strip_duplicate_author_blocks( $html ) {

	// Only touch pages that actually carry the card we are keeping.
	if ( false === strpos( $html, 'gutf-eeat-profile-card' ) ) {
		return $html;
	}

	// 1. The trust-layer aside. It contains no nested <aside>, so this match is exact.
	$stripped = preg_replace( '#<aside[^>]*class="[^"]*\bguf-eeat\b[^"]*"[^>]*>.*?</aside>#is', '', $html, 1 );
	if ( null !== $stripped ) {
		$html = $stripped;
	}

	// 2. Twenty Ten's author box. It has nested <div>s, so walk to the matching close
	//    tag rather than trying to express that in a regex.
	$start = strpos( $html, '<div id="entry-author-info"' );
	if ( false !== $start ) {
		$depth  = 0;
		$offset = $start;
		$len    = strlen( $html );
		while ( $offset < $len ) {
			$open  = strpos( $html, '<div', $offset );
			$close = strpos( $html, '</div>', $offset );
			if ( false === $close ) {
				break;
			}
			if ( false !== $open && $open < $close ) {
				++$depth;
				$offset = $open + 4;
				continue;
			}
			--$depth;
			$offset = $close + 6;
			if ( 0 === $depth ) {
				$html = substr( $html, 0, $start ) . substr( $html, $offset );
				break;
			}
		}
	}

	return $html;
}

add_action(
	'template_redirect',
	function () {
		if ( is_admin() || is_feed() || is_robots() || ! is_singular( 'post' ) ) {
			return;
		}
		if ( defined( 'DOING_AJAX' ) && DOING_AJAX ) {
			return;
		}
		ob_start( 'gsh_strip_duplicate_author_blocks' );
	},
	0
);


/**
 * Prune: noindex,follow for zero-value posts (added 2026-09-24).
 *
 * 783 posts with 0 clicks and under 50 impressions on Bing and Google over 16 months,
 * published before 2026-05-27. Calculators and protected pages are excluded.
 * Evidence: backups/2026-09-24/prune_noindex_list.json in the local project folder.
 * 2026-10-04: un-pruned 13 IDs that ChatGPT cites or Bing ranks, list in backups/2026-10-04/unprune_candidates.json.
 * 2026-10-14: released ID 84919 from the prune after clean-up, by backups/2026-10-12/owner/release_pages.py.
 * 2026-10-14: released ID 90630 from the prune after clean-up, by backups/2026-10-12/owner/release_pages.py.
 * 2026-10-14: released IDs 88020, 90539, 90639 from the prune after clean-up, by backups/2026-10-12/owner/release_pages.py.
 * 2026-11-13: released IDs 40884, 42687, 44205, 48678 from the prune after clean-up, by backups/2026-10-12/owner/release_pages.py.
 * 2026-11-15: released IDs 39625, 46001, 68676 from the prune after clean-up, by backups/2026-10-12/owner/release_pages.py.
 * 2026-11-19: added 90 IDs with zero Bing impressions, prune phase 2, by backups/2026-11-19/owner/prune_add.py.
 * 2026-11-26: released IDs 90633, 91836, 92024 from the prune: Google Analytics recorded Amazon clicks from these pages on Nov 12-25. Edited in the theme editor; add them to the release records in the project folder.
 * Rollback: delete this whole block.
 */
function gutf_prune_noindex_ids() {
	static $ids = null;
	if ( null === $ids ) {
		$ids = array_flip( array(
			6, 35, 1131, 1146, 1187, 1191, 1217, 1223, 1278, 1302, 1304, 1306, 1310, 1367,
			1397, 1457, 1496, 1538, 1603, 1720, 1777, 1810, 1880, 1885, 1909, 2037, 2076, 2113,
			2258, 2288, 2336, 2477, 2681, 2813, 2984, 3209, 3230, 3236, 3694, 3710, 3924, 3935,
			3936, 4669, 5883, 5896, 5902, 5983, 5990, 6024, 6062, 6101, 6135, 6152, 6312, 6343,
			6375, 6412, 6481, 6608, 6719, 6784, 6797, 6805, 6807, 6921, 6927, 7007, 7075, 7198,
			7324, 7338, 7390, 7540, 7574, 7600, 7723, 7740, 7952, 8067, 8540, 8957, 9092, 9202,
			9250, 9286, 9357, 9606, 10678, 11225, 11434, 11453, 11816, 11823, 15704, 16351, 16422, 17580,
			18119, 19285, 19501, 21813, 22395, 22459, 22556, 22986, 23096, 23428, 23614, 25443, 26252, 26763,
			27001, 27258, 28983, 29338, 29354, 29702, 29710, 29817, 29860, 30206, 30315, 30477, 30652, 30660,
			30925, 31124, 31137, 31276, 31375, 31603, 31691, 31810, 31814, 31838, 31863, 31979, 32070, 32077,
			32271, 32274, 35530, 35547, 35587, 35616, 35650, 36156, 36182, 36851, 36855, 36862, 36878, 36882,
			36891, 36929, 37430, 37484, 37496, 37500, 37503, 37505, 37508, 37545, 37550, 37558, 37628, 37673,
			37690, 37972, 37974, 37976, 37977, 37994, 37995, 37998, 38001, 38494, 38541, 38570, 38580, 38601,
			38611, 38640, 38677, 38717, 38739, 38750, 38769, 38803, 38945, 38948, 39003, 39107, 39137, 39159,
			39204, 39234, 39243, 39378, 39434, 39473, 39515, 39589, 39658, 39677, 39732, 39754, 39791, 39841,
			39872, 39876, 39882, 39885, 39888, 39891, 40017, 40053, 40539, 40546, 40566, 40594, 40597, 40600,
			40626, 40640, 40649, 40662, 40680, 40721, 40904, 40925, 40937, 40999, 41041, 41077, 41128, 41132,
			41151, 41180, 41185, 41603, 42636, 42642, 42667, 42674, 42717, 43656, 43663, 43672, 43684, 44140,
			44173, 44193, 44200, 44228, 44240, 44247, 44262, 44282, 44298, 44311, 44329, 44354, 44370, 44386,
			44435, 44630, 44670, 44701, 44755, 44774, 44779, 44803, 44813, 44832, 44845, 44924, 44935, 44945,
			44980, 44999, 45013, 45081, 45095, 45232, 45241, 45244, 45249, 45301, 45317, 45330, 45354, 45379,
			45382, 45385, 45419, 45429, 45448, 45467, 45472, 45478, 45517, 45536, 45552, 45556, 45581, 45600,
			45602, 45606, 45609, 45697, 45718, 45734, 45845, 45875, 45878, 45902, 45919, 45933, 45945, 45956,
			45963, 45985, 46031, 46048, 46065, 46083, 46105, 46153, 46167, 46374, 46378, 46417, 46433, 46448,
			46461, 46475, 46521, 46715, 46778, 46840, 46996, 47002, 47079, 47093, 47397, 47665, 47981, 48069,
			48098, 48102, 48257, 48267, 48271, 48272, 48276, 48280, 48283, 48289, 48310, 48353, 48358, 48369,
			48374, 48376, 48462, 48469, 48585, 48589, 48597, 48664, 48665, 48666, 48667, 48669, 48670, 48671,
			48673, 48674, 48675, 48676, 48677, 48679, 48680, 48683, 48684, 48685, 48686, 48687, 48688, 48689,
			48690, 48691, 48692, 48694, 48744, 48902, 48912, 48916, 48928, 48929, 50982, 50997, 51001, 51016,
			51020, 51320, 51328, 51430, 51443, 51449, 51459, 51640, 51651, 51669, 51740, 51820, 51846, 51881,
			51939, 52026, 52117, 52123, 52132, 52133, 52186, 52219, 52573, 52609, 52638, 52715, 52801, 52810,
			52818, 52829, 52858, 52880, 52881, 52897, 52979, 52986, 53115, 53141, 53159, 53216, 53227, 53413,
			53425, 53430, 53455, 54098, 54180, 54204, 54330, 54395, 54635, 55355, 55362, 55365, 55380, 55381,
			55404, 55407, 55408, 55422, 55423, 55428, 55768, 55873, 55893, 55937, 56085, 56156, 56378, 56393,
			56749, 57025, 57093, 57107, 57126, 57224, 57867, 58193, 60101, 60128, 60165, 60199, 61093, 61780,
			61824, 61884, 62126, 62323, 62768, 62811, 62914, 63195, 63202, 63226, 63320, 63535, 63554, 63558,
			63578, 63587, 63681, 63759, 63866, 63913, 63938, 64169, 64176, 64308, 64394, 64443, 64491, 64546,
			64744, 64772, 64826, 64904, 64931, 64943, 64975, 64995, 65015, 65060, 65170, 65216, 65331, 65457,
			65459, 65460, 65461, 65462, 65467, 65468, 66462, 66473, 66509, 66525, 66526, 66534, 66535, 66541,
			66542, 66549, 66556, 66575, 66576, 66581, 66582, 66587, 66588, 66595, 66601, 66602, 66780, 66781,
			66788, 66790, 66795, 66796, 66802, 66810, 66811, 66819, 66826, 66834, 66845, 66848, 66943, 66946,
			66950, 66951, 66959, 67181, 67426, 67436, 67439, 67440, 67442, 67443, 67446, 67448, 67450, 67452,
			67454, 67459, 67460, 67461, 67462, 67637, 67638, 67640, 67795, 67806, 68193, 68199, 68378, 68614,
			68636, 68647, 68670, 68730, 68738, 68756, 68759, 68762, 68765, 68768, 68771, 68777, 68780, 68783,
			68786, 68789, 68792, 68795, 68798, 68801, 68807, 68810, 68813, 68816, 68819, 68822, 68825, 68844,
			69707, 69967, 70213, 70323, 70330, 70471, 70511, 70633, 70705, 70713, 70733, 71010, 71018, 71039,
			71321, 71338, 71347, 71368, 71379, 71524, 71580, 71617, 71644, 71656, 71706, 71733, 71740, 71758,
			71768, 71787, 71797, 71805, 71820, 71829, 71893, 71927, 72127, 72141, 72153, 72245, 72380, 72526,
			72554, 72561, 72735, 72760, 72892, 72917, 72973, 72986, 72994, 73010, 73037, 73059, 73068, 73086,
			73095, 73104, 73113, 73130, 73139, 73148, 73157, 73169, 73315, 73323, 73331, 73502, 73714, 73743,
			73752, 73947, 73970, 73984, 75726, 75983, 76053, 76098, 76133, 76136, 76139, 76142, 76145, 76182,
			76369, 76698, 76708, 76718, 76746, 76767, 76777, 76827, 76887, 76891, 76897, 76905, 76909, 76937,
			76944, 76986, 76993, 77006, 77013, 77019, 77101, 77109, 77115, 77286, 77303, 77312, 77352, 78426,
			78445, 78456, 78709, 79317, 79576, 79642, 79743, 80444, 82772, 85503, 86746, 86753, 90553, 90623,
			90625, 1751, 2392, 67447, 73122, 67435, 70621, 71101, 52739, 8965, 54103, 92790, 92818,
			67458, 64343, 42381, 42375, 73957, 45577, 72545, 91525, 64918, 23958, 7149, 6597, 46823, 48663,
			47400, 10339, 6201, 37978, 76686, 41159, 46803, 7435, 7620, 7529, 54387, 86660, 92030, 82557,
			79793, 79909, 64254, 87992, 68685, 64586, 64837, 63711, 64533, 86782, 85509, 92779,
			70900, 87222, 91246, 97203, 78746, 91828, 79552, 80881, 44792, 64269, 87224, 36888, 9512, 91261,
			1300, 76930, 44721, 78715, 76913, 76958, 78701, 76951, 52869, 82907, 44134, 45066, 73734, 23094,
			52847, 47466, 46498, 52907, 48264, 68624, 46189, 31820
		) );
	}
	return $ids;
}

function gutf_is_pruned_post() {
	return is_singular( 'post' ) && isset( gutf_prune_noindex_ids()[ (int) get_queried_object_id() ] );
}

// Yoast builds its robots meta from this array.
add_filter(
	'wpseo_robots_array',
	function ( $robots ) {
		if ( gutf_is_pruned_post() ) {
			$robots['index']  = 'noindex';
			$robots['follow'] = 'follow';
		}
		return $robots;
	},
	PHP_INT_MAX
);

// Core wp_robots. Yoast also hooks this at PHP_INT_MAX; this runs after it because the theme loads later.
add_filter(
	'wp_robots',
	function ( $robots ) {
		if ( gutf_is_pruned_post() ) {
			unset( $robots['index'] );
			$robots['noindex'] = true;
			$robots['follow']  = true;
		}
		return $robots;
	},
	PHP_INT_MAX
);

// Keep pruned posts out of the Yoast post sitemaps (the edge /sitemap-posts.xml is built from them).
add_filter(
	'wpseo_exclude_from_sitemap_by_post_ids',
	function ( $ids ) {
		return array_merge( (array) $ids, array_keys( gutf_prune_noindex_ids() ) );
	}
);
