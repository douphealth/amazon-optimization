"""Write the audit to disk: audit.json (reloadable), CSVs for spreadsheets, summary.md for humans."""
from __future__ import annotations

import csv
import json
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from statistics import median
from urllib.parse import urlsplit

from . import __version__, changes, data, onelink
from .config import Config
from .crawl import ANALYTICS_ONLY
from .data import TagStats
from .page import Link, Page
from .score import Row

ISSUE_TEXT = {
    "no_amazon_links": "no Amazon link in the article",
    "first_link_very_late": "first Amazon link is in the bottom half",
    "first_link_late": "first Amazon link is 30-50% down",
    "untagged_link": "Amazon link with no tracking tag (earns nothing)",
    "foreign_tag": "Amazon link with someone else's tag",
    "other_site_tag": "uses a tracking ID that is not this site's (clicks cannot be attributed to it)",
    "short_link": "amzn.to short link (tag cannot be checked)",
    "missing_rel_sponsored": "Amazon link without rel=sponsored/nofollow",
    "affiliate_link_missing_sponsored": "affiliate link (another program or network) without rel=sponsored",
    "affiliate_mention_unlinked": "names one of the owner's affiliate programs without linking it",
    "affiliate_foreign_id": "links one of the owner's affiliate programs with someone else's affiliate ID",
    "no_disclosure": "Amazon links but no affiliate disclosure statement anywhere on the page",
    "experience_claim": "claims first-hand testing (\"we tested\", \"our testers\"): keep it only where the testing happened",
    "search_links_only": "only Amazon search links, no product links",
    "cloaked_links": "redirect-style links (/go/, /recommends/)",
    "blocked_product": "links to a product listed as wrong or gone in sites.yaml",
    "native_ads_foreign_tag": "Native Shopping Ads widget with no tracking ID or one outside the owner's account (commission at risk)",
    "native_ads_other_site_tag": "Native Shopping Ads widget with another of the owner's tracking IDs (credited to that ID in Associates reports; no commission lost)",
    "onelink_config_mismatch": "loads onejs ad instances, none of them the OneLink ad instance sites.yaml records",
    "amazon_script_unfilled": "an Amazon script setting is still a template placeholder, or a widget has no tracking ID",
    "amazon_widget_legacy": "loads a legacy Amazon widget (Native Shopping Ads / link enhancement): not OneLink",
    "earning_page_noindexed": "produces Amazon clicks but is set to noindex, so search engines will drop it",
    "low_serp_ctr": "Google shows it but few people click (title/description)",
    "low_bing_ctr": "Bing shows it but few people click (title/description)",
    "demand_page_not_in_google": "has search demand (visits, Amazon clicks or 20+ Bing impressions) but is not in Google's index",
    "not_in_google": "not in Google's index (URL Inspection)",
    "google_verdict_outdated": "Google's verdict is out of date: the page was noindex, missing, redirecting or erroring when Google last crawled it",
    "google_canonical_mismatch": "Google indexed a different URL as the canonical for this page",
    "bing_crawl_error": "Bing could not crawl it (error, timeout or blocked)",
    "no_meta_description": "no meta description",
    "noindex": "noindex",
    "canonical_elsewhere": "canonical points to another URL",
    "redirects": "sitemap URL redirects somewhere else",
    "thin_content": "under 300 words of article text",
    "near_duplicate": "shares half or more of its text with another page on the site",
    "duplicate_title": "same title as another page on the site",
    "short_link_untagged": "amzn.to short link that leads to Amazon with no tracking tag (earns nothing)",
    "short_link_foreign_tag": "amzn.to short link whose tracking ID is not this site's",
}
# Indexation checks get their own section, so the work queue only names money problems.
INDEXATION = {"redirects", "thin_content", "near_duplicate", "duplicate_title", "noindex", "canonical_elsewhere",
              "not_in_google", "google_canonical_mismatch", "bing_crawl_error", "google_verdict_outdated"}


def save_audit(out: Path, pages_by_site: dict[str, list[Page]], sitemaps: dict[str, dict[str, list[str]]]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    payload = {
        "pages": {d: [asdict(p) for p in pages] for d, pages in pages_by_site.items()},
        "sitemaps": sitemaps,
    }
    (out / "audit.json").write_text(json.dumps(payload))


COVERAGE_FILE = "crawl-coverage.json"


def save_coverage(out: Path, coverage: dict[str, dict]) -> None:
    """<out>/crawl-coverage.json: per site, the sitemap URLs the crawl did not reach (past max_urls) and the
    child sitemaps that failed to load. Committed with the report so alerts can tell "not crawled" from "gone"."""
    out.mkdir(parents=True, exist_ok=True)
    (out / COVERAGE_FILE).write_text(json.dumps(coverage, indent=1, sort_keys=True))


def load_coverage(out: Path) -> dict[str, dict] | None:
    """The report's crawl coverage, or None when it has none (a report from before it existed, or unreadable)."""
    try:
        doc = json.loads((Path(out) / COVERAGE_FILE).read_text())
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def load_audit(out: Path) -> tuple[dict[str, list[Page]], dict[str, dict[str, list[str]]]]:
    payload = json.loads((out / "audit.json").read_text())
    pages_by_site = {}
    for domain, pages in payload["pages"].items():
        pages_by_site[domain] = [
            Page(**{**p, "links": [Link(**l) for l in p["links"]], **_legacy_onelink(p)}) for p in pages
        ]
    return pages_by_site, payload["sitemaps"]


def _legacy_onelink(p: dict) -> dict:
    """Audits saved before 2026-11-30 set `onelink` for any onejs loader, including the Native
    Shopping Ads widget, so the flag cannot be trusted there: read it as "not OneLink" until the
    next crawl sets both fields properly."""
    return {} if "native_ads" in p else {"onelink": False}


def _pct(value: float | None) -> str:
    return "" if value is None else f"{value:.0%}"


def write_csvs(out: Path, rows: list[Row]) -> None:
    with (out / "pages.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow([
            "site", "url", "status", "words", "commercial_intent", "amazon_links", "product_links",
            "search_links", "short_links", "first_link_depth", "tags", "disclosure", "gsc_clicks",
            "gsc_impressions", "gsc_position", "ga_sessions", "ga_amazon_clicks", "score", "near_duplicate_group", "issues",
            "bing_clicks", "bing_impressions", "bing_position", "google_verdict", "google_index", "google_last_crawl",
            # OneLink / Native Shopping Ads as the crawl saw them: the dashboard reads them here, since
            # audit.json is not kept in the repository
            "onelink", "onelink_ids", "native_ads", "native_ads_tags", "legacy_widgets", "script_problems",
        ])
        for r in rows:
            p, links = r.page, r.page.content_links
            w.writerow([
                r.site.domain, p.url, p.status, p.words, int(p.commercial), len(links),
                sum(l.kind == "product" for l in links), sum(l.kind == "search" for l in links),
                sum(l.kind == "short" for l in p.links), p.first_link_depth if links else "",
                " ".join(sorted({l.tag for l in p.links if l.tag})), int(p.disclosure),
                r.gsc.clicks if r.gsc else "", r.gsc.impressions if r.gsc else "",
                round(r.gsc.position, 1) if r.gsc else "", r.sessions or "", r.amazon_clicks or "", r.score, r.cluster_size or "", " ".join(r.issues),
                r.bing.clicks if r.bing else "", r.bing.impressions if r.bing else "", round(r.bing.position, 1) if r.bing and r.bing.position else "",
                (r.index or {}).get("verdict", ""), (r.index or {}).get("coverage", ""), (r.index or {}).get("last_crawl", ""),
                int(p.onelink), " ".join(p.onelink_ids or ([p.onelink_id] if p.onelink_id else [])),
                int(p.native_ads), " ".join(t for t in p.native_ads_tags if t),
                " ".join(p.legacy_widgets), " ".join(p.script_problems),
            ])
    with (out / "links.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["site", "page", "href", "kind", "tag", "asin", "rel_ok", "in_site_chrome", "name"])
        for r in rows:
            for l in r.page.links:
                w.writerow([r.site.domain, r.page.url, l.href, l.kind, l.tag, l.asin, int(l.rel_ok), int(l.in_chrome), l.name])


def _site_block(cfg: Config, rows: list[Row], sitemaps: dict[str, dict[str, list[str]]], gsc_meta: dict[str, dict]) -> list[str]:
    lines = [
        "| Site | Pages crawled | Loaded OK | Pages with Amazon links | Amazon links | Typical first-link depth | Pages Google showed | Google clicks | Bing clicks (pages) | In Google's index |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    details = []
    for site in cfg.sites:
        rs = [r for r in rows if r.site.domain == site.domain]
        if not rs:
            lines.append(f"| {site.name} | 0 (no sitemap found) | | | | | | | | |")
            continue
        ok = [r for r in rs if r.page.status == 200]
        with_links = [r for r in ok if r.page.content_links]
        depths = [r.page.first_link_depth for r in with_links if r.page.first_link_depth is not None]
        gsc_rows = [r for r in rs if r.gsc]
        has_gsc = site.domain in gsc_meta
        lines.append(
            f"| {site.name} | {len(rs)} | {len(ok)} | {len(with_links)} | "
            f"{sum(len(r.page.content_links) for r in ok)} | {_pct(median(depths)) if depths else 'n/a'} | "
            f"{len(gsc_rows) if has_gsc else 'no data'} | "
            f"{int(sum(r.gsc.clicks for r in gsc_rows)) if has_gsc else 'no data'} | "
            f"{int(sum(r.bing.clicks for r in rs if r.bing)) if any(r.bing for r in rs) else 'no data'} | "
            f"{_index_share(ok)} |"
        )
        counts = Counter(i for r in rs for i in r.issues)
        tags = Counter(l.tag or "(none)" for r in ok for l in r.page.links if l.kind != "short")
        dupes = sum(1 for srcs in sitemaps.get(site.domain, {}).values() if len(srcs) > 1)
        block = [f"### {site.name} ({site.domain})"]
        if len(ok) < 0.5 * len(rs):
            block.append(f"- **Only {len(ok)} of {len(rs)} pages loaded. The crawl was probably blocked, so treat this site's numbers as unreliable.**")
        if tags:
            block.append("- Tracking IDs in use: " + ", ".join(f"`{t}` ({n} links)" for t, n in tags.most_common()))
        for code, n in counts.most_common():
            if code in ISSUE_TEXT and code not in INDEXATION:
                block.append(f"- {n} pages: {ISSUE_TEXT[code]}")
            elif code.startswith("http_"):
                block.append(f"- {n} crawled URLs (from the sitemaps or Analytics landing pages) returned {code.removeprefix('http_')}")
        if dupes:
            block.append(f"- {dupes} URLs are listed in more than one sitemap")
        if with_links and not any(r.page.disclosure for r in ok):
            block.append("- The exact statement \"As an Amazon Associate I earn from qualifying purchases\" was not found on any page. Amazon requires it somewhere on the site")
        # OneLink is the ad instance sites.yaml records; other ad instances may be Native Shopping Ads units
        block += onelink.summary_lines(onelink.site_findings(cfg, {site.domain: [r.page for r in rs]}))
        if len(block) > 1:
            details.extend(block + [""])
    return lines + [""] + details


def _index_share(rows: list[Row]) -> str:
    inspected = [r for r in rows if r.index and r.index.get("verdict") not in ("", "ERROR")]
    if not inspected:
        return "not inspected"
    return f"{sum(r.index['verdict'] == 'PASS' for r in inspected)} of {len(inspected)} inspected"


def _coverage_block(cfg: Config, rows: list[Row]) -> list[str]:
    """Google's verdict per page (URL Inspection), counted by state, per site."""
    states = Counter(r.index["coverage"] for r in rows if r.index and r.index.get("coverage"))
    if not states:
        return []
    names = [s for s, _ in states.most_common()]
    lines = ["## Google index status (URL Inspection)", "",
             "| Site | " + " | ".join(names) + " |", "|---|" + "---|" * len(names)]
    for site in cfg.sites:
        c = Counter(r.index["coverage"] for r in rows if r.site.domain == site.domain and r.index and r.index.get("coverage"))
        if c:
            lines.append(f"| {site.name} | " + " | ".join(str(c.get(n, "")) for n in names) + " |")
    return lines + [""]


def _indexation_block(cfg: Config, rows: list[Row], sitemaps: dict[str, dict[str, list[str]]], gsc_meta: dict[str, dict]) -> list[str]:
    lines = [
        "## Indexation signals", "",
        "Google tends to stop indexing sites where many pages are thin or near-copies of each other. "
        "One row per sitemap, so programmatic sections show up separately.", "",
        "| Site | Sitemap | Pages | Thin | Near-duplicates | Largest duplicate group | Duplicate titles | Redirect / noindex / other canonical | Pages Google showed |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for site in cfg.sites:
        groups: dict[str, list[Row]] = {}
        for r in rows:
            if r.site.domain == site.domain and r.page.status == 200:
                src = (sitemaps.get(site.domain, {}).get(r.page.url) or ["?"])[0]
                groups.setdefault(urlsplit(src).path.lstrip("/") or src, []).append(r)
        for name, rs in groups.items():
            def n(code: str) -> int:
                return sum(code in r.issues for r in rs)
            shown = sum(1 for r in rs if r.gsc) if site.domain in gsc_meta else "no data"
            lines.append(
                f"| {site.name} | `{name}` | {len(rs)} | {n('thin_content')} | {n('near_duplicate')} | "
                f"{max((r.cluster_size for r in rs), default=0) or ''} | {n('duplicate_title')} | "
                f"{n('redirects') + n('noindex') + n('canonical_elsewhere')} | {shown} |"
            )
    return lines + [""]


def write_summary(
    out: Path, cfg: Config, rows: list[Row], sitemaps: dict[str, dict[str, list[str]]],
    gsc_meta: dict[str, dict], tag_stats: dict[str, TagStats], top: int = 30,
    previous: Path | None = None,
) -> None:
    (out / "meta.json").write_text(json.dumps({"engine": __version__, "checks": sorted(ISSUE_TEXT)}))
    lines = [f"# Amazon commission audit: {out.name}", ""]
    lines += ["## Portfolio", ""] + _site_block(cfg, rows, sitemaps, gsc_meta)
    if previous:
        lines += changes.section(previous, rows, sorted(ISSUE_TEXT), ISSUE_TEXT)

    if tag_stats:
        lines += ["## Earnings per click by tracking ID (Associates report)", "",
                  "| Tracking ID | Revenue state | Clicks | Items | Earnings | Earnings per click |", "|---|---|---|---|---|---|"]
        for tag, s in sorted(tag_stats.items(), key=lambda kv: -kv[1].earnings):
            known = s.state not in ("missing",)  # a missing earnings figure is not $0
            epc = f"${s.epc:.3f}" if s.epc is not None and known and s.same_report else "n/a"
            earned = f"${s.earnings:.2f}" if known else "not measured"
            lines.append(f"| `{tag}` | {(s.state or 'measured').replace('_', ' ')} | {int(s.clicks)} | {int(s.items)} | {earned} | {epc} |")
        lines.append("")

    earners = sorted((r for r in rows if r.amazon_clicks), key=lambda r: -r.amazon_clicks)
    if earners:
        lines += ["## Pages that produce Amazon clicks (Google Analytics, all traffic sources)", "",
                  "| Page | Amazon clicks | Indexable | In a sitemap | Amazon links | First link | Problems |", "|---|---|---|---|---|---|---|"]
        for r in earners[:40]:
            listed = ANALYTICS_ONLY not in (sitemaps.get(r.site.domain, {}).get(r.page.url) or [])
            problems = "; ".join(ISSUE_TEXT[c] for c in r.issues if c in ISSUE_TEXT and c not in INDEXATION - {"noindex", "canonical_elsewhere"}) or "none"
            lines.append(
                f"| {r.page.url} | {int(r.amazon_clicks)} | {'no' if r.page.noindex else 'yes'} | {'yes' if listed else 'no'} | "
                f"{len(r.page.content_links)} | {_pct(r.page.first_link_depth) if r.page.content_links else 'none'} | {problems} |"
            )
        lines.append("")

    ranked = sorted((r for r in rows if r.score > 0), key=lambda r: -r.score)[:top]
    lines += ["## Work queue: pages losing the most Amazon clicks", ""]
    if ranked:
        lines += ["| # | Page | Visits | Google impressions | Position | First link | Problem | Score |",
                  "|---|---|---|---|---|---|---|---|"]
        for i, r in enumerate(ranked, 1):
            problems = "; ".join(ISSUE_TEXT[c] for c in r.issues if c in ISSUE_TEXT and c not in INDEXATION) or "links are placed well"
            depth = _pct(r.page.first_link_depth) if r.page.content_links else "none"
            lines.append(
                f"| {i} | {r.page.url} | {int(r.visits)} | {int(r.gsc.impressions) if r.gsc else ''} | "
                f"{format(r.gsc.position, '.1f') if r.gsc else ''} | {depth} | {problems} | {r.score} |"
            )
    else:
        lines.append("No page has Search Console data yet. Add `data/gsc/<domain>/pages.csv` (see README).")
    lines.append("")

    ctr = sorted((r for r in rows if "low_serp_ctr" in r.issues), key=lambda r: -r.missed_serp_clicks)[:15]
    if ctr:
        lines += ["## Title and description rewrites: shown on page 1 but rarely clicked", "",
                  "| Page | Impressions | Position | Clicks | Current title |", "|---|---|---|---|---|"]
        for r in ctr:
            lines.append(f"| {r.page.url} | {int(r.gsc.impressions)} | {r.gsc.position:.1f} | {int(r.gsc.clicks)} | {r.page.title} |")
        lines.append("")

    lines += _coverage_block(cfg, rows)
    lines += _indexation_block(cfg, rows, sitemaps, gsc_meta)
    lines += ["## Data used", ""]
    for site in cfg.sites:
        meta = gsc_meta.get(site.domain)
        if meta:
            lines.append(f"- {site.domain}: Search Console {meta.get('start', '?')} to {meta.get('end', '?')} ({meta.get('property') or meta.get('note', 'full export')})")
        bmeta = data.load_bing(site.domain)[1]
        if bmeta.get("start"):
            lines.append(f"- {site.domain}: Bing {bmeta['start']} to {bmeta['end']} ({bmeta.get('site_url', '')})")
    lines += [
        "- Sites not listed above have no Search Console file, so their pages are audited but not ranked.",
        "- Scores are a heuristic (see `ace/score.py`): expected click-through rates by position are an assumption.",
        "",
    ]
    (out / "summary.md").write_text("\n".join(lines))
