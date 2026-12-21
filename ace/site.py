"""Build the dashboard: a static single-page app plus one data file, for Cloudflare Pages or any host.

    python -m ace site --site-out dist

The build only reads files already in the repository (reports/, docs/, data/). It never crawls or
contacts a website, so it is fast and cannot fail on network errors. Standard library only.

Output: index.html, app.<hash>.css, app.<hash>.js and theme.<hash>.js (copied from ace/dashboard/,
named by their content so a browser may keep them), data.json, its parts, links.json and queries.json
(built here). data.json holds what the first screen needs; the big sections (pages, the edit ledger,
fix log, lift, product boxes, notes, ...) are data-<section>.<hash>.json files that the dashboard loads
when a view needs them. links.json and queries.json are loaded only when a page is opened.
"""
from __future__ import annotations

import csv
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from statistics import median
from urllib.parse import urlsplit

from .dashdata import CLEARS, NOT_PLACED, DataError, validate  # noqa: F401  (site.validate is the build's data check)
from .config import norm_url
from . import dashdata, intelligence, onelink
from .score import noindex_intended
from .report import INDEXATION, ISSUE_TEXT

ASSETS = Path(__file__).parent / "dashboard"

# Sections of the dashboard data that stay out of data.json, so the first screen loads fast on a phone
# (data.json stays under FIRST_LOAD_BUDGET bytes on the committed report). Each goes to its own file,
# named in data.json's "parts", and the dashboard fetches it when a view needs it (app.js NEEDS/WORK).
# "intelligence" is everything Monetization reads but its page lists; "leaders" is intelligence.leaders;
# "site_detail" is {domain: the SITE_DETAIL fields of that site} (only the site view and Overview read them);
# "alert_detail" is the full text of each alert, in order (data.json keeps its first paragraph).
PARTS = ("pages", "edits", "fixes", "lift", "product_boxes", "box_plan", "box_blocked", "affiliates", "notes",
         "intelligence", "leaders", "site_detail", "alert_detail")
SITE_DETAIL = ("prev", "tags_seen", "trend", "history", "ga_audit", "ga_sources", "sitemaps", "bing_crawl", "coverage")
FIRST_LOAD_BUDGET = 100_000
# Assets named by their content (app.<8 hex>.js): the host may let browsers keep these for a year.
HASHED = ("app.js", "app.css", "theme.js")
IMMUTABLE = "private, max-age=31536000, immutable"
# The same policy is set by functions/_middleware.js (tests/test_dashboard_split.py checks they match).
# The page talks to its own address and to the GitHub API (engine runs) only.
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: https:; "
       "connect-src 'self' https://api.github.com; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")

# How serious each finding is, and what to do about it. Shown beside every flagged page.
SEVERITY = {
    "untagged_link": "critical", "foreign_tag": "critical", "earning_page_noindexed": "critical",
    "blocked_product": "serious", "no_disclosure": "serious", "first_link_very_late": "serious",
    "other_site_tag": "warning", "first_link_late": "warning", "search_links_only": "warning",
    "short_link": "warning", "missing_rel_sponsored": "warning", "cloaked_links": "warning",
    "low_serp_ctr": "warning", "no_meta_description": "warning",
    "demand_page_not_in_google": "serious", "low_bing_ctr": "warning", "not_in_google": "warning",
    "google_canonical_mismatch": "warning", "bing_crawl_error": "warning", "google_verdict_outdated": "warning",
    "short_link_untagged": "critical", "short_link_foreign_tag": "warning",
    "native_ads_foreign_tag": "critical", "native_ads_other_site_tag": "warning", "onelink_config_mismatch": "warning",
    "amazon_script_unfilled": "warning", "amazon_widget_legacy": "warning",
    "affiliate_link_missing_sponsored": "warning", "affiliate_mention_unlinked": "warning", "affiliate_foreign_id": "warning",
    "experience_claim": "warning",
}
ACTION = {
    "untagged_link": "Add the site's tracking ID to the link. Until then a sale through it earns nothing.",
    "foreign_tag": "Replace the tracking ID: it belongs to another Associates account.",
    "earning_page_noindexed": "Remove the noindex from this page. Visitors buy through it, and search engines are being told to drop it.",
    "blocked_product": "Point the link at a product that is still sold. The fixer does this when `blocked` is in auto_fix.",
    "no_disclosure": "Add an affiliate disclosure near the top of the page.",
    "experience_claim": "Reword it unless the product really was tested: an invented test is a false claim to readers and a quality risk in search.",
    "first_link_very_late": "Add a product box near the top. The fixer does this for pages with visitors.",
    "first_link_late": "Move a product link or box higher in the article.",
    "other_site_tag": "Use this site's own tracking ID so its clicks show up separately in Associates reports.",
    "search_links_only": "Link to specific products as well as Amazon searches.",
    "short_link": "Replace amzn.to links with full Amazon links so the tracking ID can be checked.",
    "missing_rel_sponsored": "Add rel=\"sponsored nofollow\" to the Amazon link.",
    "cloaked_links": "Check that the redirect link makes clear it leads to Amazon.",
    "low_serp_ctr": "Rewrite the title and description to match what people search for.",
    "no_meta_description": "Write a meta description.",
    "no_amazon_links": "Only an issue if this page is about something people buy. If so, add relevant product links.",
    "noindex": "Intended only if the page should stay out of search engines.",
    "canonical_elsewhere": "Check that the canonical URL is the page you want search engines to index.",
    "redirects": "Remove or update this URL in the sitemap.",
    "thin_content": "Expand the page or leave it out of the sitemap.",
    "near_duplicate": "Differentiate the page or consolidate it with its near-copies.",
    "duplicate_title": "Give the page its own title.",
    "demand_page_not_in_google": "People already reach this page from Bing or elsewhere; Google has not indexed it. Strengthen it, link to it from indexed pages, then request indexing in Search Console.",
    "not_in_google": "Google has not indexed this page. See the reason in the page panel; improve or consolidate the page, or link to it from pages Google has indexed.",
    "google_canonical_mismatch": "Google treats another URL as the main version of this page. Make the canonical, internal links and sitemap agree on one URL.",
    "google_verdict_outdated": "The page is indexable now. Ask Google to look again: Search Console > URL Inspection > Request indexing.",
    "bing_crawl_error": "Bing could not fetch this page. Open it, fix the error, then resubmit it in Bing Webmaster Tools.",
    "low_bing_ctr": "Rewrite the title and description so Bing searchers choose it.",
    "short_link_untagged": "The amzn.to link leads to Amazon with no tracking ID: a sale through it earns nothing. Replace it with a full product link carrying the site's tracking ID.",
    "short_link_foreign_tag": "The amzn.to link carries a tracking ID that is not this site's. Replace it with a full product link carrying the site's own tracking ID.",
    "native_ads_foreign_tag": "The Native Shopping Ads widget's tracking ID is empty or belongs to another Associates account, so sales through it may not earn the owner commission. Verify it in Associates Central, then correct it once in the shared widget snippet (render-time code this engine never edits).",
    "native_ads_other_site_tag": "The Native Shopping Ads widget uses another of the owner's tracking IDs, so its clicks are credited to that ID in Associates reports. No commission is lost. Set this site's own ID once in the shared widget snippet (render-time code this engine never edits).",
    "amazon_script_unfilled": "An Amazon script on this page is half set up: a setting is still a template placeholder (e.g. amzn_assoc_linkid = \"{{link_id}}\") or the widget has no tracking ID. Remove it from the shared render-time snippet, or fill it in from Associates Central (render-time code this engine never edits).",
    "amazon_widget_legacy": "A legacy Amazon widget loads here (Native Shopping Ads or the link-enhancement widget, through the old amzn_assoc / OneJS loader). Amazon has published a deprecation notice for Native Shopping Ads and it is not OneLink: remove it from the shared render-time snippet (render-time code this engine never edits).",
    "onelink_config_mismatch": "The page does not load the OneLink ad instance recorded in sites.yaml. Check in Associates Central which ad instance is yours, then fix the script or the sites.yaml entry.",
    "affiliate_link_missing_sponsored": "Add rel=\"sponsored nofollow noopener\" to the affiliate link. The fixer does this when `affiliate_rel` is in auto_fix.",
    "affiliate_foreign_id": "A link to one of the owner's programs carries someone else's ID, so that affiliate earns the commission. Replace it by hand with the owner's link (data/affiliates/programs.yaml); the engine never rewrites it.",
    "affiliate_mention_unlinked": "Link the first mention of the program with the owner's affiliate link (data/affiliates/programs.yaml). The fixer does this when `affiliate_links` is in auto_fix.",
}
# What Google's URL Inspection states mean and what to do. Keys are Search Console's own wording.
COVERAGE_ADVICE = {
    "Submitted and indexed": "In Google's index.",
    "Indexed, not submitted in sitemap": "In Google's index, but missing from the sitemap Search Console reads. Add it.",
    "Crawled - currently not indexed": "Google read the page and chose not to index it. That is a quality or duplication signal: make the page clearly better than similar pages, or merge it into one.",
    "Discovered - currently not indexed": "Google knows the address but has not read the page yet. Usually a sign it does not value the site enough to crawl more: link to the page from indexed pages and cut low-value URLs.",
    "URL is unknown to Google": "Google has never seen this address. Check it is in a sitemap submitted in Search Console and linked from indexed pages.",
    "Duplicate, Google chose different canonical than user": "Google treats another URL as the main version. Make the canonical, internal links and sitemap agree.",
    "Duplicate without user-selected canonical": "Google sees this as a copy of another page and the page names no canonical. Add one, or make the page distinct.",
    "Alternate page with proper canonical tag": "Excluded on purpose: the page points to another canonical URL.",
    "Excluded by ‘noindex’ tag": "The page tells Google not to index it.",
    "Page with redirect": "The address redirects. Keep only the final URL in sitemaps and links.",
    "Soft 404": "Google thinks the page is empty or an error page. Add real content or return a 404/410.",
    "Not found (404)": "The page returns 404. Restore it or redirect it to the closest page.",
    "Blocked by robots.txt": "robots.txt stops Google from reading the page.",
    "Server error (5xx)": "The server returned an error when Google tried to read the page.",
}
SHORT = {
    "untagged_link": "No tracking ID", "foreign_tag": "Another account's ID", "earning_page_noindexed": "Earning but noindexed",
    "blocked_product": "Blocked product", "no_disclosure": "No disclosure", "first_link_very_late": "First link in bottom half",
    "first_link_late": "First link 30-50% down", "other_site_tag": "Other site's ID", "search_links_only": "Search links only",
    "short_link": "amzn.to short link", "missing_rel_sponsored": "No rel=sponsored", "cloaked_links": "Cloaked links",
    "low_serp_ctr": "Low click-through", "no_meta_description": "No meta description",
    "demand_page_not_in_google": "Demand, not in Google", "not_in_google": "Not in Google",
    "google_canonical_mismatch": "Google picked another URL", "bing_crawl_error": "Bing crawl error", "google_verdict_outdated": "Google verdict out of date", "low_bing_ctr": "Low Bing click-through",
    "short_link_untagged": "Short link, no tracking ID", "short_link_foreign_tag": "Short link, other ID",
    "native_ads_foreign_tag": "Ad widget, foreign or no ID", "native_ads_other_site_tag": "Ad widget, other site's ID",
    "onelink_config_mismatch": "OneLink ad instance differs",
    "amazon_script_unfilled": "Amazon script half set up", "amazon_widget_legacy": "Legacy Amazon widget",
    "affiliate_link_missing_sponsored": "Affiliate link, no rel=sponsored", "affiliate_mention_unlinked": "Program named, not linked",
    "affiliate_foreign_id": "Program link, someone else's ID",
    "experience_claim": "Says \"we tested\"",
}
MONEY = {"demand_page_not_in_google",
    
    "untagged_link", "foreign_tag", "other_site_tag", "short_link", "missing_rel_sponsored", "no_disclosure",
    "search_links_only", "cloaked_links", "blocked_product", "earning_page_noindexed", "first_link_very_late",
    "first_link_late", "no_amazon_links", "short_link_untagged", "short_link_foreign_tag",
    "native_ads_foreign_tag", "native_ads_other_site_tag", "onelink_config_mismatch", "affiliate_link_missing_sponsored", "affiliate_mention_unlinked",
    "affiliate_foreign_id", "amazon_script_unfilled", "amazon_widget_legacy",
}

# Findings that cost clicks or commission and call for a change (the neutral "note" ones are left out).
TO_FIX = {c for c in MONEY if SEVERITY.get(c, "info") != "info"}
# Which automatic fix clears each finding. A page with no Amazon link only gets a box when someone
# has written one for it, so that finding is not listed as automatic.
FIX_FOR = {code: name for name, codes in CLEARS.items() for code in codes if code != "no_amazon_links"}
TREND = ("pages", "with_links", "links", "late", "to_fix")

INLINE = [
    (re.compile(r"`([^`]+)`"), r"<code>\1</code>"),
    (re.compile(r"\*\*([^*]+)\*\*"), r"<strong>\1</strong>"),
    (re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)"), r'<a href="\2" target="_blank" rel="noopener">\1</a>'),
    (re.compile(r"(?<![\"'>=])\b(https?://[^\s<|)]+)"), r'<a href="\1" target="_blank" rel="noopener">\1</a>'),
]


def inline(text: str) -> str:
    text = html.escape(text, quote=False)
    for pattern, repl in INLINE:
        text = pattern.sub(repl, text)
    return text


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def markdown(text: str, max_rows: int | None = None) -> str:
    """Render the Markdown subset the reports use: headings, paragraphs, lists, tables, code fences."""
    out: list[str] = []
    lines = text.splitlines()
    i = 0
    item = re.compile(r"\s*(?:[-*]|\d+\.)\s+")
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        if line.startswith("```"):
            j = i + 1
            while j < len(lines) and not lines[j].startswith("```"):
                j += 1
            out.append("<pre><code>" + html.escape("\n".join(lines[i + 1:j])) + "</code></pre>")
            i = j + 1
            continue
        heading = re.match(r"(#{1,4})\s+(.*)", line)
        if heading:
            level = len(heading.group(1))
            slug = re.sub(r"[^a-z0-9]+", "-", heading.group(2).lower()).strip("-")
            out.append(f'<h{level} id="{slug}">{inline(heading.group(2))}</h{level}>')
            i += 1
            continue
        if line.lstrip().startswith("|") and i + 1 < len(lines) and re.match(r"\s*\|[\s:|-]+\|\s*$", lines[i + 1]):
            head = _cells(line)
            j = i + 2
            rows = []
            while j < len(lines) and lines[j].lstrip().startswith("|"):
                rows.append(_cells(lines[j]))
                j += 1
            shown = rows[:max_rows] if max_rows else rows
            body = "".join("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r) + "</tr>" for r in shown)
            out.append(
                '<div class="scroll"><table><thead><tr>' + "".join(f"<th>{inline(c)}</th>" for c in head)
                + f"</tr></thead><tbody>{body}</tbody></table></div>"
            )
            if max_rows and len(rows) > max_rows:
                out.append(f'<p class="muted">Showing {max_rows} of {len(rows)} rows.</p>')
            i = j
            continue
        if item.match(line):
            tag = "ol" if re.match(r"\s*\d+\.", line) else "ul"
            items: list[str] = []
            while i < len(lines) and (item.match(lines[i]) or (lines[i].startswith("  ") and lines[i].strip() and items)):
                if item.match(lines[i]):
                    items.append(item.sub("", lines[i], count=1))
                else:
                    items[-1] += " " + lines[i].strip()
                i += 1
            out.append(f"<{tag}>" + "".join(f"<li>{inline(x)}</li>" for x in items) + f"</{tag}>")
            continue
        para = [line.strip()]
        i += 1
        while i < len(lines) and lines[i].strip() and not re.match(r"(#{1,4}\s|\s*\||```|\s*(?:[-*]|\d+\.)\s+)", lines[i]):
            para.append(lines[i].strip())
            i += 1
        out.append(f"<p>{inline(' '.join(para))}</p>")
    return "\n".join(out)


def _csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _num(value) -> float:
    try:
        return float(value) if value not in (None, "") else 0.0
    except ValueError:
        return 0.0


REPORT_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}")


def report_dirs(root: Path) -> list[Path]:
    """Audit reports, oldest first. Only folders named by date count: the daily box refresh writes
    reports/refresh-<date>/, which must never become "the latest report"."""
    return sorted(d for d in root.iterdir() if d.is_dir() and REPORT_NAME.match(d.name) and (d / "pages.csv").exists()) if root.exists() else []


def refresh_dirs(root: Path) -> list[Path]:
    """Daily box-refresh folders (reports/refresh-<date>/), oldest first. They hold a fix log only.
    Other refresh-* folders (an editor's refresh-content-<date> run) are not the daily refresh."""
    return sorted(d for d in root.glob("refresh-*") if d.is_dir() and DAILY_REFRESH.match(d.name)
                  and (d / "fix-log.csv").exists()) if root.exists() else []


DAILY_REFRESH = re.compile(r"^refresh-\d{4}-\d{2}-\d{2}$")


def control_dirs(root: Path) -> list[Path]:
    """Dashboard-action folders (reports/control-<date>-<run id>/, written by control.yml), oldest
    first. Like the daily refresh, they hold a fix log only."""
    return sorted(d for d in root.glob("control-*") if d.is_dir() and (d / "fix-log.csv").exists()) if root.exists() else []


def repository_public(slug: str) -> bool | None:
    """Whether GitHub shows the repository to anyone (True), hides it (False), or could not say (None).
    Static builds stay offline by default (no live api.github.com call on shared build NAT IPs);
    set ACE_CHECK_REPO_PUBLIC=1 to probe GitHub explicitly."""
    if not slug or os.environ.get("ACE_CHECK_REPO_PUBLIC") != "1":
        return None
    try:
        import requests
        resp = requests.get(f"https://api.github.com/repos/{slug}", headers={"Accept": "application/vnd.github+json"}, timeout=8)
    except Exception:
        return None
    if resp.status_code == 404:
        return False
    if resp.ok:
        return not resp.json().get("private", False)
    return None


def repository_slug(cfg=None) -> str:
    """owner/name of the GitHub repository, for the dashboard's action links."""
    if cfg is not None and getattr(cfg, "repository", ""):
        return cfg.repository
    try:
        url = subprocess.run(["git", "config", "--get", "remote.origin.url"], capture_output=True, text=True, timeout=5).stdout
        m = re.search(r"github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?\s*$", url)
        return m.group(1) if m else ""
    except Exception:
        return ""


def site_stats(rows: list[dict]) -> dict:
    """Roll one site's page rows up into the numbers the dashboard shows."""
    ok = [r for r in rows if r.get("status") == "200"]
    linked = [r for r in ok if _num(r.get("amazon_links")) > 0]
    depths = [_num(r["first_link_depth"]) for r in linked if r.get("first_link_depth") not in (None, "")]
    issues = Counter(code for r in rows for code in (r.get("issues") or "").split())
    return {
        "pages": len(rows), "ok": len(ok), "with_links": len(linked),
        "links": int(sum(_num(r.get("amazon_links")) for r in ok)),
        "early": sum(1 for r in linked if r.get("first_link_depth") not in (None, "") and _num(r["first_link_depth"]) < 0.30),
        "late": sum(1 for r in linked if r.get("first_link_depth") not in (None, "") and _num(r["first_link_depth"]) >= 0.30),
        "median_depth": round(median(depths), 3) if depths else None,
        "noindex": issues.get("noindex", 0),
        "to_fix": sum(1 for r in rows if TO_FIX & set((r.get("issues") or "").split())),
        "ga_clicks": int(sum(_num(r.get("ga_amazon_clicks")) for r in rows)),
        "ga_sessions": int(sum(_num(r.get("ga_sessions")) for r in rows)),
        "gsc_clicks": int(sum(_num(r.get("gsc_clicks")) for r in rows)),
        "gsc_impressions": int(sum(_num(r.get("gsc_impressions")) for r in rows)),
        "gsc_pages": sum(1 for r in rows if r.get("gsc_impressions") not in (None, "")),
        "bing_clicks": int(sum(_num(r.get("bing_clicks")) for r in rows)),
        "bing_impressions": int(sum(_num(r.get("bing_impressions")) for r in rows)),
        "bing_pages": sum(1 for r in rows if r.get("bing_impressions") not in (None, "")),
        "google_inspected": sum(1 for r in ok if r.get("google_verdict") not in (None, "", "ERROR")),
        "google_indexed": sum(1 for r in ok if r.get("google_verdict") == "PASS"),
        "coverage": dict(Counter(r["google_index"] for r in ok if r.get("google_index") and r.get("google_verdict") != "ERROR")),
        "issues": dict(issues),
    }


COLS = [
    "site", "url", "status", "words", "commercial", "links", "product", "search", "depth", "tags",
    "gclicks", "gimpr", "gpos", "sessions", "aclicks", "score", "dup", "issues",
    "bclicks", "bimpr", "bpos", "gverdict", "gidx", "gcrawl",
]


def _page_row(r: dict, site_index: dict[str, int]) -> list:
    def n(key, digits=None):
        v = r.get(key)
        if v in (None, ""):
            return None
        f = _num(v)
        return round(f, digits) if digits else (int(f) if f == int(f) else f)

    return [
        site_index[r["site"]], r["url"], int(_num(r.get("status"))), n("words"), int(_num(r.get("commercial_intent"))),
        n("amazon_links") or 0, n("product_links") or 0, n("search_links") or 0, n("first_link_depth", 3), r.get("tags") or "",
        n("gsc_clicks"), n("gsc_impressions"), n("gsc_position", 1), n("ga_sessions"), n("ga_amazon_clicks"),
        n("score", 2) or 0, n("near_duplicate_group"), r.get("issues") or "",
        n("bing_clicks"), n("bing_impressions"), n("bing_position", 1), r.get("google_verdict") or "", r.get("google_index") or "",
        r.get("google_last_crawl") or "",
    ]


def _pages(n: int) -> str:
    return f"{n} page" if n == 1 else f"{n} pages"


def _have(n: int) -> str:
    return "has" if n == 1 else "have"


def attention(sites: list[dict], pages: list[dict]) -> list[dict]:
    """The short list of things that most deserve a decision, worst first. Every item is counted from data."""
    items: list[dict] = []
    total = Counter(code for r in pages for code in (r.get("issues") or "").split())

    def add(severity, title, detail, issue=None):
        items.append({"severity": severity, "title": title, "detail": detail, "issue": issue})

    if total["earning_page_noindexed"]:
        n = total["earning_page_noindexed"]
        add("critical", f"{n} page{'s' if n != 1 else ''} earning Amazon clicks {'are' if n != 1 else 'is'} hidden from search engines",
            "Visitors buy through these pages, but a noindex tag tells search engines to drop them.", "earning_page_noindexed")
    if total["demand_page_not_in_google"]:
        n = total["demand_page_not_in_google"]
        add("serious", f"{_pages(n)} with search demand {'are' if n != 1 else 'is'} not in Google's index",
            "They get visits, Amazon clicks or at least 20 Bing impressions in four weeks, yet Google has not indexed them (URL Inspection).",
            "demand_page_not_in_google")
    weak = [s for s in sites if s.get("google_inspected", 0) >= 20 and s["google_indexed"] < 0.5 * s["google_inspected"]]
    if weak:
        add("serious", f"Google has indexed under half the pages on {len(weak)} site{'s' if len(weak) != 1 else ''}",
            "; ".join(f"{s['name']} {s['google_indexed']} of {s['google_inspected']}" for s in sorted(weak, key=lambda s: s['google_indexed'] / s['google_inspected']))
            + ". Pages outside the index cannot earn from Google.", "not_in_google")
    for s in sites:
        health = s.get("ga_health")
        if health:
            add("warning", f"{s['name']}: {health['title']}", health["detail"])
    if total["untagged_link"]:
        n = total["untagged_link"]
        add("critical", f"{n} page{'s' if n != 1 else ''} with an Amazon link that has no tracking ID",
            "A sale through an untagged link earns nothing.", "untagged_link")
    if total["foreign_tag"]:
        add("critical", f"{_pages(total['foreign_tag'])} {'links' if total['foreign_tag'] == 1 else 'link'} to Amazon with another account's tracking ID",
            "Commission from these links goes to someone else.", "foreign_tag")
    if total["blocked_product"]:
        add("serious", f"{_pages(total['blocked_product'])} link to a product marked as wrong or gone",
            "The link lands on something other than what the page promises.", "blocked_product")
    if total["no_disclosure"]:
        add("serious", f"{_pages(total['no_disclosure'])} {_have(total['no_disclosure'])} Amazon links and no affiliate disclosure",
            "An affiliate statement is required wherever affiliate links appear.", "no_disclosure")
    if total["other_site_tag"]:
        add("warning", f"{_pages(total['other_site_tag'])} {'uses' if total['other_site_tag'] == 1 else 'use'} a tracking ID that is not {'its' if total['other_site_tag'] == 1 else 'their'} site's",
            "Their clicks cannot be told apart in Amazon Associates reports.", "other_site_tag")
    blind = [s["name"] for s in sites if not s["has_gsc"]]
    if blind:
        add("warning", f"No Search Console data for {len(blind)} site{'s' if len(blind) != 1 else ''}",
            ", ".join(blind) + ". Pages there are audited but cannot be ranked by Google demand.")
    unsent = [s["name"] for s in sites if not s["submitted"]]
    if unsent:
        add("warning", f"{len(unsent)} site{'s' if len(unsent) != 1 else ''} not yet submitted to search engines", ", ".join(unsent) + ".")
    if total["first_link_very_late"]:
        add("warning", f"{_pages(total['first_link_very_late'])} {_have(total['first_link_very_late'])} {'its' if total['first_link_very_late'] == 1 else 'their'} first Amazon link in the bottom half",
            "Most readers leave before reaching it. The fixer adds a box on pages that have visitors.", "first_link_very_late")
    return items


def _daily(path: Path, key: str = "clicks") -> dict[str, float]:
    return {r["date"]: _num(r.get(key)) for r in _csv(path)}


def service_account_email() -> str:
    """The Google service account's email, if a key is available, so warnings can say whom to add."""
    try:
        from . import gcp
        return (gcp.service_account_info() or {}).get("client_email", "")
    except Exception:
        return ""


def search_trend(domain: str, gsc: Path, bing: Path, days: int = 90) -> dict:
    """Daily clicks and impressions from Google and Bing for the last `days` days either has data.
    A day an engine has not reported yet is None, not zero."""
    g, b = _csv(gsc / domain / "daily.csv"), _csv(bing / domain / "daily.csv")
    gd = {r["date"]: r for r in g}
    bd = {r["date"]: r for r in b}
    last = max([*gd, *bd], default=None)
    if not last:
        return {}
    from datetime import date, timedelta
    end = date.fromisoformat(last)
    dates = [(end - timedelta(days=i)).isoformat() for i in range(days - 1, -1, -1)]
    g_end, b_end = max(gd, default=""), max(bd, default="")
    col = lambda src, d, k, end_: (int(_num(src[d][k])) if d in src else (0 if src and d <= end_ else None))
    return {"dates": dates,
            "google": [col(gd, d, "clicks", g_end) for d in dates], "bing": [col(bd, d, "clicks", b_end) for d in dates],
            "google_impr": [col(gd, d, "impressions", g_end) for d in dates], "bing_impr": [col(bd, d, "impressions", b_end) for d in dates]}


def window_total(daily: list[dict], start: str | None, end: str | None, key: str) -> int | None:
    if not start or not end:
        return None
    return int(sum(_num(r.get(key)) for r in daily if start <= r["date"] <= end))


def ga_health(meta: dict | None, search_clicks: int | None, sa_email: str = "") -> dict | None:
    """A warning when Analytics cannot be trusted for this site, naming the cause when it is known:
    no tag on the site, a tag that sends data to a property the service account cannot read, no
    visits recorded, or far fewer organic visits than the search engines report sending."""
    if meta is None:
        return None
    sa_email = sa_email or meta.get("service_account", "")
    who = f" ({sa_email})" if sa_email else ""
    tags = meta.get("tags") or {}
    unreadable = meta.get("unreadable_tags") or []
    # A script-loaded or optimised tag can hide its ID from the HTML, so "no tag" also needs near-zero visits.
    if tags.get("checked") and not tags.get("ga") and not tags.get("gtm") and not tags.get("other") and (meta.get("sessions") or 0) < 100:
        return {"title": "No Analytics tag on the site",
                "detail": f"The homepage loads no Google Analytics or Tag Manager tag, so visits and Amazon clicks go unrecorded. "
                          f"Add the tag for property {meta.get('property') or 'of this site'} in the site's header scripts."}
    if not meta.get("sessions") and unreadable:
        return {"title": "Analytics reads the wrong property",
                "detail": f"The site's tag sends data to {', '.join(unreadable)}, a property the engine cannot read. "
                          f"In Google Analytics, open the property with that measurement ID and add the service account{who} as a Viewer "
                          "under Admin > Property access management. The next run finds it automatically."}
    if not meta.get("sessions"):
        notes = "; ".join(meta.get("notes", [])) or f"property {meta.get('property')} recorded no sessions"
        return {"title": "Analytics records no visits",
                "detail": notes[:1].upper() + notes[1:] + ". Check that the site's Google tag is installed and firing."}
    organic = meta.get("organic_sessions") or 0
    if search_clicks and search_clicks >= 30 and organic < 0.3 * search_clicks:
        return {"title": "Analytics misses most search visits",
                "detail": f"Google and Bing report {search_clicks} clicks in 28 days; Analytics recorded {organic} organic sessions. "
                          "The tag is probably missing on some pages or blocked by the consent banner, so page rankings on this site rely on search data."}
    return None


def queries_by_page(domains: list[str], urls: list[str], gsc: Path, bing: Path) -> dict[str, dict]:
    """{page url: {"g": [[query, clicks, impressions, position], ...], "b": [...]}} for the page panel."""
    keyed = {norm_url(u): u for u in urls}
    merged: dict[tuple, list] = {}
    for d in domains:
        for engine, path in (("g", gsc / d / "queries.csv"), ("b", bing / d / "page_queries.csv")):
            for r in _csv(path):
                url = keyed.get(norm_url(r.get("page", "")))
                if not url:
                    continue
                # Search Console lists #section jump links as separate pages: merge them into the page.
                m = merged.setdefault((url, engine, r["query"]), [0, 0, 0.0])
                clicks, impr, pos = _num(r["clicks"]), _num(r["impressions"]), _num(r.get("position"))
                m[0] += clicks
                m[1] += impr
                m[2] += pos * impr
    out: dict[str, dict] = {}
    for (url, engine, query), (clicks, impr, weighted) in merged.items():
        out.setdefault(url, {}).setdefault(engine, []).append([query, int(clicks), int(impr), round(weighted / impr, 1) if impr else None])
    for engines in out.values():
        for engine, rows in engines.items():
            engines[engine] = sorted(rows, key=lambda r: (-r[1], -r[2]))[:10]
    return out


def schedule(workflow: Path = Path(".github/workflows/weekly-audit.yml")) -> str:
    """The cron line of the scheduled run, e.g. "17 5 * * 1", or "" when there is none."""
    m = re.search(r'cron:\s*"([^"]+)"', workflow.read_text(encoding="utf-8")) if workflow.exists() else None
    return m.group(1) if m else ""


def _product_boxes() -> dict:
    """Live product boxes (data/products/boxes.json): page URL -> product names and where each came from."""
    path = Path("data/products/boxes.json")
    reg = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return {url: {"asins": r.get("asins", []), "sources": r.get("sources", []), "run": r.get("run", ""), "placed": r.get("placed", ""),
                  # the run that swapped it for the fallback box (no names or images), until the refresh restores it
                  **({"fallback": r["fallback"]} if r.get("fallback") else {})}
            for url, r in reg.items() if not r.get("removed_by_editor") and not r.get("withdrawn_by_plan")}


def _box_plan() -> dict:
    """How many pages the product plan gives a box, and each such page's topic. The reviewed plan
    (plan.json) comes first; the planner's critic-passed entries (plan-auto.json) add the pages it
    does not cover, as products.Picker does when it places boxes. A page plan.json covers without a
    box (withdrawn, or box: false) stays out."""
    from . import products
    path = products.PLAN
    plan = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    out = {e["url"]: e.get("topic", "") for e in plan.values() if e.get("box")}
    covered = {norm_url(k) for k in plan} | {norm_url(e.get("url") or k) for k, e in plan.items()}
    for key, e in products.load_auto_plan().items():
        if e.box and norm_url(key) not in covered and norm_url(e.url) not in covered:
            out.setdefault(e.url, e.topic)
    return out


def _box_files(root: Path, urls: set[str], by_site: dict[str, list[dict]]) -> dict[str, str]:
    """{page url: repository path} for the box files under root/<domain>/, matched to audited pages."""
    found: dict[str, str] = {}
    for domain, site_rows in by_site.items():
        folder = root / domain
        if not folder.is_dir():
            continue
        names = {f.stem: f for f in folder.glob("*.html")}
        for r in site_rows:
            slug = urlsplit(r["url"]).path.strip("/").replace("/", "__") or "home"
            if slug in names and r["url"] in urls:
                found[r["url"]] = names[slug].as_posix()
    return found


def _sources(domain: str, gsc: Path, ga4: Path, bing: Path) -> dict:
    """What the dashboard knows about a site's search and analytics data, and how fresh it is."""
    gmeta = json.loads((gsc / domain / "meta.json").read_text(encoding="utf-8")) if (gsc / domain / "meta.json").exists() else None
    bmeta = json.loads((bing / domain / "meta.json").read_text(encoding="utf-8")) if (bing / domain / "meta.json").exists() else None
    ameta = json.loads((ga4 / domain / "meta.json").read_text(encoding="utf-8")) if (ga4 / domain / "meta.json").exists() else None
    gdaily, bdaily = _csv(gsc / domain / "daily.csv"), _csv(bing / domain / "daily.csv")
    inspected = [r.get("inspected", "") for r in _csv(gsc / domain / "index.csv")]
    crawl = _csv(bing / domain / "crawl.csv")
    issues = _csv(bing / domain / "crawl_issues.csv")
    return {
        "has_bing": bmeta is not None and bool(bmeta.get("start")),
        "bing_window": {k: bmeta[k] for k in ("start", "end", "pulled", "page_share_of_clicks") if k in bmeta} if bmeta else None,
        "google_clicks_28": window_total(gdaily, (gmeta or {}).get("start"), (gmeta or {}).get("end"), "clicks") if gdaily else None,
        "google_impr_28": window_total(gdaily, (gmeta or {}).get("start"), (gmeta or {}).get("end"), "impressions") if gdaily else None,
        "bing_clicks_28": window_total(bdaily, (bmeta or {}).get("start"), (bmeta or {}).get("end"), "clicks") if bdaily else None,
        "bing_impr_28": window_total(bdaily, (bmeta or {}).get("start"), (bmeta or {}).get("end"), "impressions") if bdaily else None,
        "bing_crawl": crawl[-1] if crawl else None,
        "bing_crawl_errors": sum(1 for r in issues if set(r.get("issues", "").split()) & {"4xx", "5xx", "timeout", "dns_error", "blocked_by_robots"}),
        "ga": ameta,
        "ga_sources": _csv(ga4 / domain / "sources.csv")[:10],
        "inspected_at": max(inspected) if inspected else None,
        "sitemaps": _csv(gsc / domain / "sitemaps.csv"),
        "trend": search_trend(domain, gsc, bing),
    }


LINK_PRICE = re.compile(r"(?:US\$|C\$|A\$|\$|£|€|¥|\b(?:USD|CAD|GBP|EUR)\s?)\s?\d[\d,]*(?:\.\d+)?", re.I)
LINK_NAME_MAX = 60  # a short label is enough to recognise a link; longer anchor text reads like a listing title


def link_name(name: str) -> str:
    """A link's anchor text fit to publish: prices removed, cut to LINK_NAME_MAX characters."""
    name = " ".join(LINK_PRICE.sub(" ", name or "").split())
    return name if len(name) <= LINK_NAME_MAX else name[:LINK_NAME_MAX - 1].rstrip() + "…"


def links_by_page(report: Path) -> dict[str, list[list]]:
    """{page url: [[href, kind, tracking id, product id, name], ...]} for the page detail panel."""
    out: dict[str, list[list]] = {}
    for r in _csv(report / "links.csv"):
        if r.get("in_site_chrome") == "1":
            continue
        out.setdefault(r["page"], []).append([r["href"], r.get("kind", ""), r.get("tag", ""), r.get("asin", ""), link_name(r.get("name", ""))])
    return out


def _folder_date(folder: Path) -> str:
    m = re.search(r"\d{4}-\d{2}-\d{2}", folder.name)
    return m.group(0) if m else folder.name


def _rolled_back(edits: list[dict]) -> dict[str, str]:
    """{norm_url: date} for pages whose newest edit-ledger row is a rollback. The newest row is the
    latest date, then the later one in the list (load_edits keeps the ledger's order within a day)."""
    newest: dict[str, tuple] = {}
    for i, e in enumerate(edits):
        key = norm_url(e.get("url") or "")
        if key not in newest or (e.get("date") or "", i) >= newest[key][:2]:
            newest[key] = (e.get("date") or "", i, e.get("change"))
    return {k: date for k, (date, _, change) in newest.items() if change == "rollback"}


def _run_order(name: str) -> list:
    """Sort key for same-day folders of one kind: numbers compare as numbers, so run 9 comes before
    run 123456 (control-<date>-<GitHub run id>, ids grow with time)."""
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", name)]


# Same-day order when the ledger cannot tell: the schedules (the daily refresh at 03:41 UTC, the weekly
# run on Mondays at 05:17 UTC), then a dashboard action, which someone starts by hand later.
FIX_SOURCES = ("daily refresh", "weekly", "dashboard action")


def _source_of(folder: Path) -> str:
    """The FIX_SOURCES kind of a report folder, from its name."""
    return ("daily refresh" if DAILY_REFRESH.match(folder.name) else "dashboard action"
            if folder.name.startswith("control-") else "weekly")


def _ledger_order(items: list, folder_of, edits: list[dict] | None) -> list:
    """`items` (sorted oldest first by date, then a fallback rule) with the same-day ones that wrote to
    the edit ledger reordered by when they did: by their last ledger row (`run` = the folder name; the
    save date, then ledger order within a day, as load_edits keeps it). The schedules alone cannot tell
    which same-day run came later (on a Monday the daily refresh runs before the weekly one; catch-up
    runs move either), so the fallback rule (FIX_SOURCES) only orders folders the ledger has no row for."""
    last: dict[str, tuple] = {}
    for i, e in enumerate(edits or []):
        run = e.get("run") or ""
        if run and (e.get("date") or "", i) > last.get(run, ("", -1)):
            last[run] = (e.get("date") or "", i)
    out = list(items)
    for day in {_folder_date(folder_of(it)) for it in out}:
        slots = [i for i, it in enumerate(out) if _folder_date(folder_of(it)) == day and folder_of(it).name in last]
        for i, it in zip(slots, sorted((out[i] for i in slots), key=lambda it: last[folder_of(it).name])):
            out[i] = it
    return out


# Fix-log "changes" keys of a run that only took the engine's box down (every product gone, or the plan
# withdrew it), with the disclosure that may follow: the page lost its box, nothing was fixed on it.
BOX_TAKEN_DOWN_CHANGES = {"box_removed_no_product", "box_withdrawn_by_plan"}
BOX_TAKEN_DOWN = "box_taken_down"


def _took_box_down(changes: str) -> bool:
    keys = set()
    for c in (changes or "").split(" | ")[0].split(","):
        k, _, v = c.partition("=")
        if k.strip() and v.strip() != "0":
            keys.add(k.strip())
    return bool(keys & BOX_TAKEN_DOWN_CHANGES) and keys <= BOX_TAKEN_DOWN_CHANGES | {"disclosure_added"}


def all_fixes(dirs: list[Path], refreshes: list[Path] | None = None, edits: list[dict] | None = None,
              controls: list[Path] | None = None) -> list[dict]:
    """Every page change the engine made, from every report, every daily box refresh and every
    dashboard action (control.yml), newest first; one row per page (its most recent change). With the
    edit ledger (`edits`, as dashdata.load_edits returns it), a page rolled back on or after its most
    recent change is left out, and same-day runs are ordered by when they wrote to it. A change that
    only took the engine's box down has status BOX_TAKEN_DOWN (`saved_status` keeps the fixer's):
    it is the page's newest change, but not a fix."""
    folders = _ledger_order(sorted([(d, "weekly") for d in dirs] + [(d, "daily refresh") for d in refreshes or []]
                                   + [(d, "dashboard action") for d in controls or []],
                                   key=lambda f: (_folder_date(f[0]), FIX_SOURCES.index(f[1]), _run_order(f[0].name))),
                            lambda f: f[0], edits)
    rolled = _rolled_back(edits or [])
    seen, out = set(), []
    for folder, source in reversed(folders):
        for r in _csv(folder / "fix-log.csv"):
            if r.get("status") in ("fixed", "saved_but_live_page_unchanged", "live_stale_cache", "live_unverified") and r["url"] not in seen:
                seen.add(r["url"])
                if rolled.get(norm_url(r["url"]), "") >= _folder_date(folder):
                    continue  # undone by `ace rollback`
                row = {**r, "report": folder.name, "date": _folder_date(folder), "source": source}
                if _took_box_down(r.get("changes", "")):
                    row.update(status=BOX_TAKEN_DOWN, saved_status=r.get("status"))
                out.append(row)
    return out


# A box run that left the post as it was because the engine has no product to put in a box: the
# fix-log "changes" keys it may carry (none at all when the picker returned no box).
NO_PRODUCT_CHANGES = {"no_matching_product", "old_box_kept_no_product"}
NO_PRODUCT, NOT_IN_WORDPRESS = "box_no_product", "not_in_wordpress"


def _box_outcome(r: dict) -> str:
    """Why this fix-log row placed no box, when the next run would not place one either: a
    fixer.NOT_PLACED status, the post missing from WordPress, or a box run that found no product
    (NO_PRODUCT). "" otherwise, e.g. for a page saved, skipped for the site limit or never tried."""
    status = r.get("status") or ""
    if status in NOT_PLACED.values() or status == NOT_IN_WORDPRESS:
        return status
    changes = r.get("changes") or ""
    # " | <asin> (<source>)": the run did pick products (the box was already current), so not NO_PRODUCT.
    if status == "nothing_to_change_in_post_body" and "box" in (r.get("fixes", "box") or "").split() and " | " not in changes:
        keys = {c.split("=")[0].strip() for c in changes.split(",") if c.strip()}
        if keys <= NO_PRODUCT_CHANGES:
            return NO_PRODUCT
    return ""


def box_blocked(folders: list[Path], edits: list[dict] | None = None) -> dict[str, str]:
    """{url: status} for pages whose newest fix-log row says the planned box will not be placed by the
    next run either: fixer.NOT_PLACED (a hand-written box is there, or the intro has no safe spot),
    not_in_wordpress, or box_no_product (the box run left the post unchanged: no product to show).
    Same-day runs are ordered by the edit ledger (`edits`) where it has their rows, as in all_fixes."""
    seen: set[str] = set()
    out: dict[str, str] = {}
    ordered = _ledger_order(sorted(folders, key=lambda d: (_folder_date(d), FIX_SOURCES.index(_source_of(d)), _run_order(d.name))),
                            lambda d: d, edits)
    for folder in reversed(ordered):
        for r in _csv(folder / "fix-log.csv"):
            url = r.get("url") or ""
            if url and url not in seen:
                seen.add(url)
                if why := _box_outcome(r):
                    out[url] = why
    return out


def _trend_total(trends: list[dict], dates: list[str], key: str, stopped_after: int = 10) -> list:
    """The all-sites daily total for one source. A day after a site's last reported value for that
    source is 'not reported yet' (None), not a partial sum: one late site must not read as a drop.
    A site that never reported the source, or whose last value is more than `stopped_after` days
    behind the freshest site's (it stopped reporting; health flags the source as stale), is left out
    of the total altogether, so it neither blanks the chart nor shows as a cliff."""
    from datetime import date as _date
    lasts = [max((d for d, v in zip(tr["dates"], tr[key]) if v is not None), default=None) for tr in trends]
    newest = max((x for x in lasts if x), default=None)

    def current(last):
        if not last:
            return False
        try:
            return (_date.fromisoformat(newest) - _date.fromisoformat(last)).days <= stopped_after
        except ValueError:
            return True
    keep = [(dict(zip(tr["dates"], tr[key])), last) for tr, last in zip(trends, lasts) if current(last)]
    vals = []
    for d in dates:
        if any(d > last for _, last in keep):
            vals.append(None)
            continue
        parts = [values[d] for values, _ in keep if d in values]
        known = [v for v in parts if v is not None]
        vals.append(sum(known) if known else None)
    return vals


def rescore_stored(rows: list[dict], cfg=None) -> list[dict]:
    """Bring stored pages.csv rows in line with the current rules without editing the report, so the
    dashboard does not repeat a finding the rules have since narrowed:
    - native_ads_foreign_tag from an audit made before the owned-ID split is re-derived from the row's
      native_ads_tags with onelink.native_tag_issue: an ID of the owner's account becomes
      native_ads_other_site_tag (attribution only). A row whose tags were not stored keeps its code,
      as does a row that already carries both codes (scored under the current rules).
    - earning_page_noindexed is dropped on a path the site's noindex_ok declares intentionally noindex
      (as ace/score.py now does); the plain noindex code stays.
    Without a config nothing changes."""
    conf = {s.domain: s for s in cfg.sites} if cfg is not None else {}
    for r in rows:
        site = conf.get(r.get("site"))
        if site is None:
            continue
        codes = (r.get("issues") or "").split()
        changed = False
        tags = (r.get("native_ads_tags") or "").split()
        if "native_ads_foreign_tag" in codes and "native_ads_other_site_tag" not in codes and tags:
            found = {onelink.native_tag_issue(t, site, cfg) for t in tags}
            new = [c for c in ("native_ads_foreign_tag", "native_ads_other_site_tag") if c in found]
            at = codes.index("native_ads_foreign_tag")
            codes[at:at + 1] = new
            changed = True
        if "earning_page_noindexed" in codes and noindex_intended(site, r.get("url") or ""):
            codes.remove("earning_page_noindexed")
            changed = True
        if changed:
            r["issues"] = " ".join(codes)
    return rows


EDIT_UI_MAX = 600
UNDO_CHANGES = frozenset({"rollback", "restored", "box_removed", "seo_copy_rolled_back"})
UNDOABLE_CHANGES = frozenset({"box_added", "box_updated", "box_removed", "rel_added", "disclosure_added",
                              "blocked_repointed", "affiliate_link_added", "affiliate_rel_added",
                              "affiliate_link_removed", "edited"})
DOWNLOAD_FILES = ("pages.csv", "links.csv", "fix-log.csv", "indexnow-log.csv", "summary.md")


def _compact_edits(edits: list[dict], lift: dict | None) -> list[dict]:
    """Keep the newest EDIT_UI_MAX ledger rows plus any undo rows and any rows for regression URLs,
    keeping data-edits bounded as the ledger grows while preserving rollback/regression state."""
    if len(edits) <= EDIT_UI_MAX:
        return edits
    reg_urls = {norm_url(e["url"]) for e in (lift or {}).get("edits") or []
                if isinstance(e, dict) and e.get("status") == "regression" and e.get("url")}
    out = []
    for i, e in enumerate(edits):
        if i < EDIT_UI_MAX or e.get("change") in UNDO_CHANGES or norm_url(e.get("url") or "") in reg_urls:
            out.append(e)
    return out


def _held_fixes(dirs: list[Path], refreshes: list[Path], controls: list[Path]) -> list[dict]:
    """Safety holds and aborted saves from the most recent run logs (held_*, aborted_*)."""
    folders = sorted(dirs[-2:] + refreshes[-2:] + controls[-3:],
                     key=lambda d: (_folder_date(d), FIX_SOURCES.index(_source_of(d)), _run_order(d.name)),
                     reverse=True)
    seen: set[str] = set()
    out: list[dict] = []
    for folder in folders:
        for r in _csv(folder / "fix-log.csv"):
            st = r.get("status") or ""
            url = r.get("url") or ""
            if url and (st.startswith("held_") or st.startswith("aborted_")) and url not in seen:
                seen.add(url)
                out.append({"url": url, "site": r.get("site") or "", "status": st,
                            "fixes": r.get("fixes") or "", "date": _folder_date(folder), "report": folder.name})
                if len(out) >= 25:
                    return out
    return out


def _weeks(trend: dict | None, count: int = 12, stopped_after: int = 10) -> dict | None:
    """A site's search clicks per week, Google and Bing together, for the site comparison: {"end": the last day,
    "v": [oldest .. newest]}. The weeks end on the last day every source still reporting has data for; a week with
    a missing day is None, never a partial sum. A source more than `stopped_after` days behind is left out."""
    dates = (trend or {}).get("dates") or []
    series = {k: trend[k] for k in ("google", "bing") if any(v is not None for v in (trend or {}).get(k) or [])}
    if not dates or not series:
        return None
    last = {k: max(i for i, v in enumerate(vals) if v is not None) for k, vals in series.items()}
    series = {k: v for k, v in series.items() if max(last.values()) - last[k] <= stopped_after}
    stop = min(last[k] for k in series) + 1
    weeks: list = []
    while stop >= 7 and len(weeks) < count:
        days = [v for vals in series.values() for v in vals[stop - 7:stop]]
        weeks.insert(0, None if any(v is None for v in days) else int(sum(days)))
        stop -= 7
    return {"end": dates[min(last[k] for k in series)], "v": weeks} if any(w is not None for w in weeks) else None


def _today_summary(rows: list[dict], sites: list[dict], generated: str, product_boxes: dict, box_plan: dict,
                   removed_boxes: dict, edits: list[dict], fixes: list[dict], lift: dict | None) -> dict:
    """Compact summary embedded in data.json so #/today renders without eagerly loading 2+ MB of WORK parts."""
    live_count = len(product_boxes)
    todo_count = sum(1 for u in box_plan if u not in product_boxes)
    from_search = sum(1 for b in product_boxes.values() if "search" in (b.get("sources") or ()))

    # Active regressions (matching app.js prepare())
    by_url_edits: dict[str, list[tuple[str, str, int]]] = {}
    for i, e in enumerate(edits):
        by_url_edits.setdefault(norm_url(e.get("url") or ""), []).append((e.get("date") or "", e.get("change") or "", i))

    def _is_undone(e: dict) -> bool:
        if e.get("undone"):
            return True
        rows_u = by_url_edits.get(norm_url(e.get("url") or ""), [])
        day_s = str(e.get("date") or "")
        own = max((r[2] for r in rows_u if r[0] == day_s and r[1] == e.get("change")), default=-1)
        return any(r[1] in UNDO_CHANGES and (r[0] > day_s or (r[0] == day_s and (own < 0 or r[2] > own))) for r in rows_u)

    regress = {e["url"] for e in (lift or {}).get("edits") or []
               if isinstance(e, dict) and e.get("status") == "regression"
               and e.get("change") not in UNDO_CHANGES and not _is_undone(e)}

    # Recent edits summary for didCard
    edits_summary: dict = {"total": len(edits), "latest": "", "week_count": 0, "week_pages": 0, "week_counts": {}, "recent": []}
    if edits:
        latest = edits[0]["date"]
        try:
            since = (date.fromisoformat(latest[:10]) - timedelta(days=6)).isoformat()
        except ValueError:
            since = latest
        week = [e for e in edits if (e.get("date") or "") >= since]
        newest_idx: dict[str, int] = {}
        for i, e in enumerate(edits):
            u = e.get("url") or ""
            prev_i = newest_idx.get(u)
            if prev_i is None or (e.get("date") or "") >= (edits[prev_i].get("date") or ""):
                newest_idx[u] = i
        edits_summary = {
            "total": len(edits), "latest": latest, "week_count": len(week),
            "week_pages": len({e["url"] for e in week}),
            "week_counts": dict(Counter(e["change"] for e in week).most_common(12)),
            "recent": [{
                "url": e["url"], "site": e["site"], "date": e["date"], "change": e["change"],
                "run": e["run"], "detail": e["detail"],
                "undoable": e["change"] in UNDOABLE_CHANGES and newest_idx.get(e["url"]) == i,
            } for i, e in enumerate(edits[:7])],
        }

    # Top 5 open opportunities (matching app.js QUEUE + engineFixed)
    fixed_by_url = {f["url"]: f for f in fixes}
    site_map = {s["domain"]: s for s in sites}
    open_opps = []
    for r in rows:
        url = r.get("url") or ""
        score_val = _num(r.get("score"))
        codes = (r.get("issues") or "").split()
        # an address that now redirects has no search clicks of its own to lose (as app.js prepare())
        is_reg = url in regress and "redirects" not in codes
        if not (score_val > 0 or is_reg):
            continue
        f = fixed_by_url.get(url)
        if f and f.get("status") == "fixed" and not is_reg and not (f.get("date") and generated > f["date"] and any(c in TO_FIX for c in codes)):
            continue
        s = site_map.get(r.get("site") or "", {})
        u_parts = urlsplit(url)
        path = (u_parts.path or "/") + (f"?{u_parts.query}" if u_parts.query else "")
        open_opps.append((is_reg, score_val, {
            "url": url, "path": path, "site": r.get("site") or "", "site_name": s.get("name") or r.get("site") or "",
            "wordpress": bool(s.get("wordpress", True)),
            "search": int(_num(r.get("gsc_clicks")) + _num(r.get("bing_clicks"))),
            "impressions": int(_num(r.get("gsc_impressions")) + _num(r.get("bing_impressions"))),
            "aclicks": int(_num(r.get("ga_amazon_clicks"))),
            "codes": codes, "regression": is_reg,
            "live_box": url in product_boxes, "planned_box": url in box_plan, "removed_box": url in removed_boxes,
        }))
    open_opps.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return {
        "boxes": {"live": live_count, "todo": todo_count, "planned": live_count + todo_count, "from_search": from_search},
        "edits": edits_summary,
        # Room to grow and pages that fell are two different jobs, so each has its own list.
        "opportunities": [item for reg, _, item in open_opps if not reg][:6],
        "regressions": [item for reg, _, item in open_opps if reg][:6],
        "open": len(open_opps), "falling": sum(1 for reg, _, _ in open_opps if reg),
    }


def build_data(cfg=None, reports: Path = Path("reports"), docs: Path = Path("docs"), state: Path = Path("data/indexnow"),
               gsc: Path = Path("data/gsc"), ga4: Path = Path("data/ga4"), bing: Path = Path("data/bing")) -> dict:
    dirs = report_dirs(reports)
    if not dirs:
        raise SystemExit(f"No report with a pages.csv found under {reports}/")
    report = dirs[-1]
    from . import editorial
    raw_rows = _csv(report / "pages.csv")
    rows = rescore_stored(raw_rows, cfg)
    edits = dashdata.load_edits()  # full edit ledger: used by all_fixes/box_blocked/today_summary before UI compaction
    previous = dirs[-2] if len(dirs) > 1 else None
    prev_by_site: dict[str, list[dict]] = {}
    for r in (rescore_stored(_csv(previous / "pages.csv"), cfg) if previous else []):
        prev_by_site.setdefault(r["site"], []).append(r)

    domains = list(dict.fromkeys([s.domain for s in cfg.sites] if cfg else []) | dict.fromkeys(r["site"] for r in rows))
    # One point per report, oldest first, so the dashboard can draw trends once a few runs exist.
    history: dict[str, list[dict]] = {d: [] for d in domains}
    total_history = []
    for folder in dirs:
        past = rows if folder == report else rescore_stored(_csv(folder / "pages.csv"), cfg)
        grouped: dict[str, list[dict]] = {}
        for r in past:
            grouped.setdefault(r["site"], []).append(r)
        whole = site_stats(past)
        total_history.append({"date": folder.name, **{k: whole[k] for k in TREND}})
        for d in domains:
            if d in grouped:
                stats = site_stats(grouped[d])
                history[d].append({"date": folder.name, **{k: stats[k] for k in TREND}})
    conf = {s.domain: s for s in cfg.sites} if cfg else {}
    options = dashdata.site_options()
    by_site: dict[str, list[dict]] = {d: [] for d in domains}
    for r in rows:
        by_site[r["site"]].append(r)
    log = {r["site"]: r for r in _csv(report / "indexnow-log.csv")}
    # Revenue state per site (missing / stale / measured_zero / measured; ace/associates.py), and what
    # the GA4 attribution audit found (ace/ga4audit.py)
    from . import associates, reconcile
    revenue_tags = {d: sorted(t) for d, t in reconcile.site_tags_for(cfg, reports).items()} if cfg else {}
    revenue = associates.revenue_states(dashdata.load_associates_summary(Path(ga4).parent / "associates" / "summary.json"),
                                        {d: revenue_tags.get(d, []) for d in domains},
                                        verified=getattr(cfg, "tracking_ids_verified", {}))
    ga_audit = dashdata.load_ga4_audit(Path(ga4) / "audit.json")

    sites = []
    for d in domains:
        s = site_stats(by_site[d])
        meta_path = gsc / d / "meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else None
        state_path = state / f"{d}.json"
        sent = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
        tags = Counter(t for r in by_site[d] for t in (r.get("tags") or "").split())
        s.update({
            "domain": d, "name": conf[d].name if d in conf else d,
            "expected_tags": list(conf[d].tags) if d in conf else [],
            "revenue_tags": revenue_tags.get(d, []),
            "revenue": revenue["sites"].get(d),
            "ga_audit": ga_audit.get(d),
            "wordpress": bool(conf[d].wordpress) if d in conf else True,
            "tags_seen": dict(tags), "has_gsc": meta is not None,
            "gsc_window": {k: meta[k] for k in ("start", "end", "property") if k in meta} if meta is not None else None,
            "gsc_property": conf[d].gsc_property if d in conf else "",
            "has_ga": any((ga4 / d / f).exists() for f in ("amazon_clicks.csv", "sessions.csv")),
            **_sources(d, gsc, ga4, bing),
            "submitted": len(sent.get("submitted", {})), "last_submission": sent.get("last_submission"),
            "submission_status": (log.get(d) or {}).get("detail", ""),
            "prev": site_stats(prev_by_site[d]) if d in prev_by_site else None,
            "history": history[d],
            "new_pages": len({r["url"] for r in by_site[d]} - {r["url"] for r in prev_by_site[d]}) if d in prev_by_site else None,
            "gone_pages": len({r["url"] for r in prev_by_site[d]} - {r["url"] for r in by_site[d]}) if d in prev_by_site else None,
        })
        s["onelink"] = dashdata.onelink_status(by_site[d], getattr(conf.get(d), "onelink", None) or options.get(d, {}).get("onelink"))
        s["ga_health"] = ga_health(s["ga"], (s["google_clicks_28"] or 0) + (s["bing_clicks_28"] or 0) if s["has_gsc"] or s["has_bing"] else None,
                                   service_account_email())
        sites.append(s)

    index = {d: i for i, d in enumerate(domains)}
    trends = [s["trend"] for s in sites if s.get("trend")]
    portfolio_trend = {}
    if trends:
        all_dates = sorted({d for tr in trends for d in tr["dates"]})[-90:]
        portfolio_trend = {"dates": all_dates, "google": _trend_total(trends, all_dates, "google"),
                           "bing": _trend_total(trends, all_dates, "bing")}
    notes = []
    if (report / "summary.md").exists():
        notes.append({"slug": "full-report", "title": f"Full audit report, {report.name}", "html": markdown((report / "summary.md").read_text(encoding="utf-8"))})
    for n in sorted(docs.glob("*.md")) if docs.exists() else []:
        text = n.read_text(encoding="utf-8")
        notes.append({"slug": n.stem, "title": text.splitlines()[0].lstrip("# ").strip() or n.stem, "html": markdown(text)})

    codes = sorted({c for r in rows for c in (r.get("issues") or "").split()} | set(ISSUE_TEXT))
    auto_fix = list(getattr(cfg, "auto_fix", []) or [])
    known = {r["url"] for r in rows}
    affiliates = dashdata.load_affiliates()
    refreshes = refresh_dirs(reports)
    controls = control_dirs(reports)
    product_boxes = _product_boxes()
    boxes_on = Counter(urlsplit(u).netloc.lower().removeprefix("www.") for u in product_boxes)
    for s in sites:  # for the site comparison on the first screen
        s["weeks"], s["boxes_live"] = _weeks(s.get("trend")), boxes_on.get(s["domain"], 0)
    box_plan = _box_plan()
    removed_boxes = dashdata.removed_boxes()
    fixes = all_fixes(dirs, refreshes, edits, controls)
    lift = dashdata.load_lift(compact=True)
    downloads = [name for name in DOWNLOAD_FILES if (report / name).exists()]
    if Path("data/edits.csv").exists():
        downloads.append("edits.csv")
    return {
        "generated": report.name, "previous": previous.name if previous else None,
        "repository": repository_slug(cfg),
        "repository_public": repository_public(repository_slug(cfg)),
        "auto_fix": auto_fix, "box_min_clicks": getattr(cfg, "box_min_clicks", 1),
        "schedule": schedule(), "history": total_history, "trend": portfolio_trend, "coverage_advice": COVERAGE_ADVICE,
        "last_run": json.loads(Path("data/last-run.json").read_text(encoding="utf-8")) if Path("data/last-run.json").exists() else None,
        "pull_status": json.loads(Path("data/pull-status.json").read_text(encoding="utf-8")) if Path("data/pull-status.json").exists() else None,
        "last_refresh": dashdata.load_last_refresh(),
        "drafts": _box_files(report / "fixes", known, by_site), "boxes": _box_files(Path("boxes"), known, by_site),
        "product_boxes": product_boxes, "box_plan": box_plan,
        "box_blocked": box_blocked(dirs + refreshes + controls, edits),
        "sites": sites, "cols": COLS, "pages": [_page_row(r, index) for r in rows],
        "issues": {
            c: {
                "label": ISSUE_TEXT.get(c) or (f"sitemap URL returns HTTP {c[5:]}" if c.startswith("http_") else c.replace("_", " ")), "short": SHORT.get(c, ""), "severity": SEVERITY.get(c, "info"), "action": ACTION.get(c, ""),
                "group": "money" if c in MONEY else ("indexing" if c in INDEXATION else "search"),
                "to_fix": c in TO_FIX, "fix": FIX_FOR.get(c, ""), "fix_on": FIX_FOR.get(c) in auto_fix,
            } for c in codes
        },
        "attention": attention(sites, rows),
        "fixes": fixes,
        "submissions": [{**r, "total": sites[index[r["site"]]]["submitted"]} for r in _csv(report / "indexnow-log.csv") if r["site"] in index],
        "notes": notes,
        # Optional signals: absent files give these empty values, and the dashboard shows nothing extra.
        "alerts": dashdata.load_alerts(), "health": dashdata.load_health(), "lift": lift,
        "edits": _compact_edits(edits, lift), "edits_total": len(edits),
        "today_summary": _today_summary(rows, sites, report.name, product_boxes, box_plan, removed_boxes, edits, fixes, lift),
        "downloads": downloads,
        "monetization_gaps": dashdata.load_gaps(),
        "editorial_review": editorial.build(cfg, report.name, raw_rows, edits) if cfg else None,
        "guard": dashdata.load_guard(), "experiments": dashdata.load_experiments(), "vault": dashdata.load_vault(),
        "held_fixes": _held_fixes(dirs, refreshes, controls),
        "removed_boxes": removed_boxes, "action_packs": dashdata.action_packs(),
        "revenue_summary": _revenue_summary(revenue),
        "affiliates": affiliates, "intelligence": intelligence.build(rows, sites, affiliates, **intelligence.inputs(conf, options, report.name)),
    }


def _revenue_summary(revenue: dict) -> dict:
    """What the Command Center needs to show commission honestly: per tracking ID, its revenue state and
    the earnings the imported Associates exports state (net of returns when Amazon nets them). A missing
    or stale ID has no current figure, so the dashboard shows commission as unknown, never $0."""
    keep = ("state", "reason", "earnings", "earnings_recent", "newest_day", "age_days")
    return {"as_of": revenue.get("as_of"), "stale_days": revenue.get("stale_days"),
            "tags": {t: {k: v.get(k) for k in keep} for t, v in (revenue.get("tags") or {}).items() if isinstance(v, dict)}}


def _short_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:8]


def _lead(body: str) -> str:
    """An alert's first paragraph: what happened, without the page list that follows it."""
    return body.split("\n\n", 1)[0].strip()


def split_data(data: dict) -> tuple[dict, dict[str, str]]:
    """(data.json, {file name: text}): data.json keeps what the first screen needs and names the other
    files in "parts" ({section: file}). A section the build left empty (None) stays in data.json."""
    first = {k: v for k, v in data.items() if not (k in PARTS and v is not None)}
    sections = {k: data[k] for k in PARTS if data.get(k) is not None}
    intel = data.get("intelligence")
    if isinstance(intel, dict) and intel.get("leaders") is not None:
        sections["intelligence"] = {k: v for k, v in intel.items() if k != "leaders"}
        sections["leaders"] = intel["leaders"]
    sites = data.get("sites")
    if isinstance(sites, list) and all(isinstance(s, dict) and isinstance(s.get("domain"), str) for s in sites):
        detail = {s["domain"]: {k: s[k] for k in SITE_DETAIL if k in s} for s in sites}
        if any(detail.values()):
            first["sites"] = [{k: v for k, v in s.items() if k not in SITE_DETAIL} for s in sites]
            sections["site_detail"] = detail
    alerts = data.get("alerts")
    if isinstance(alerts, dict) and alerts.get("alerts"):
        sections["alert_detail"] = [a.get("body") or "" for a in alerts["alerts"]]
        first["alerts"] = {**alerts, "alerts": [{**a, "body": _lead(a.get("body") or "")} for a in alerts["alerts"]]}
    files, parts = {}, {}
    for key, value in sections.items():
        text = json.dumps(value, separators=(",", ":"))
        # Named by content, so a page opened before a new build can never mix in the new build's data.
        name = f"data-{key.replace('_', '-')}.{_short_hash(text.encode())}.json"
        files[name], parts[key] = text, name
    first["parts"] = parts
    return first, files


def read_built(out: Path) -> dict:
    """A built dashboard's data as one object: data.json with its parts put back in place."""
    data = json.loads((out / "data.json").read_text(encoding="utf-8"))
    parts = {key: json.loads((out / name).read_text(encoding="utf-8")) for key, name in (data.pop("parts", None) or {}).items()}
    leaders, detail, bodies = parts.pop("leaders", None), parts.pop("site_detail", None), parts.pop("alert_detail", None)
    data.update(parts)
    if leaders is not None:
        data.setdefault("intelligence", {})["leaders"] = leaders
    if detail:
        for s in data.get("sites") or []:
            s.update(detail.get(s.get("domain"), {}))
    for a, body in zip((data.get("alerts") or {}).get("alerts") or [], bodies or []):
        a["body"] = body
    return data


def headers(hashed: list[str]) -> str:
    """The host's _headers file: everything private and never stored, except the content-named assets."""
    text = ("/*\n  X-Robots-Tag: noindex, nofollow\n  X-Content-Type-Options: nosniff\n  Referrer-Policy: no-referrer\n"
            "  Cache-Control: private, no-store\n  X-Frame-Options: DENY\n"
            "  Permissions-Policy: camera=(), microphone=(), geolocation=(), payment=()\n"
            f"  Content-Security-Policy: {CSP}\n")
    for name in hashed:  # "! Cache-Control" drops the /* value, which would otherwise be joined to this one
        text += f"/{name}\n  ! Cache-Control\n  Cache-Control: {IMMUTABLE}\n"
    return text


def build(out: Path, cfg=None, reports: Path = Path("reports"), docs: Path = Path("docs"), state: Path = Path("data/indexnow"),
          gsc: Path = Path("data/gsc"), ga4: Path = Path("data/ga4"), bing: Path = Path("data/bing"),
          mirrors: list[Path] | None = None) -> Path:
    data = build_data(cfg, reports, docs, state, gsc, ga4, bing)
    raw = json.dumps(data, separators=(",", ":"))
    try:  # before anything is written: a bad build must leave the last good dashboard in place
        warnings = validate(data, raw)
    except DataError as exc:
        raise SystemExit("dashboard not built, data.json failed its checks:\n  " + "\n  ".join(exc.problems)) from None
    first, part_files = split_data(data)
    first_raw = json.dumps(first, separators=(",", ":"))
    if len(first_raw.encode()) > FIRST_LOAD_BUDGET:
        warnings.append(f"data.json (the first load) is {len(first_raw.encode()) / 1e3:.0f} KB, over its "
                        f"{FIRST_LOAD_BUDGET / 1e3:.0f} KB budget: move a section only some views read into PARTS")
    for warning in warnings:  # the split sections load when a view needs them: name the first load too
        print(f"dashboard warning: {warning} (first load: data.json, {len(first_raw.encode()) / 1e3:.0f} KB)")
    report = report_dirs(reports)[-1]
    domains = [s["domain"] for s in data["sites"]]
    urls = [row[1] for row in data["pages"]]
    extra = {"links.json": links_by_page(report), "queries.json": queries_by_page(domains, urls, gsc, bing)}
    extra_raw = {name: json.dumps(value, separators=(",", ":")) for name, value in extra.items()}
    bad = [f"{name}: {p}" for name, value in extra.items() for p in dashdata.forbidden_content(value, extra_raw[name])]
    if bad:  # the page panel's files are published too, so they pass the same product-content check
        raise SystemExit("dashboard not built, its data failed its checks:\n  " + "\n  ".join(bad))
    page = (ASSETS / "index.html").read_text(encoding="utf-8")
    renamed = {}
    for name in HASHED:
        stem, dot, ext = name.rpartition(".")
        renamed[name] = f"{stem}.{_short_hash((ASSETS / name).read_bytes())}.{ext}"
        ref = ("src" if ext == "js" else "href") + f'="{name}"'
        if page.count(ref) != 1:
            raise SystemExit(f"dashboard not built: index.html must reference {name} exactly once ({ref})")
        page = page.replace(ref, ref.replace(name, renamed[name]))
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    for asset in sorted(ASSETS.iterdir()):
        if asset.is_file() and asset.name != "index.html":
            shutil.copy(asset, out / renamed.get(asset.name, asset.name))
    (out / "index.html").write_text(page, encoding="utf-8")
    (out / "data.json").write_text(first_raw, encoding="utf-8")
    for name, text in part_files.items():
        (out / name).write_text(text, encoding="utf-8")
    for name, text in extra_raw.items():
        (out / name).write_text(text, encoding="utf-8")
    (out / "downloads").mkdir()
    for name in DOWNLOAD_FILES:
        if (report / name).exists():
            shutil.copy(report / name, out / "downloads" / name)
    if Path("data/edits.csv").exists():
        shutil.copy(Path("data/edits.csv"), out / "downloads" / "edits.csv")
    # Ask search engines to stay away from this working dashboard.
    (out / "_headers").write_text(headers(sorted(renamed.values())), encoding="utf-8")
    (out / "robots.txt").write_text("User-agent: *\nDisallow: /\n", encoding="utf-8")
    # Hosting services differ in which folder they publish, so the same site can be written to several.
    for mirror in mirrors or []:
        if mirror.resolve() == out.resolve():
            continue
        if mirror.resolve() == Path.cwd().resolve():
            shutil.copytree(out, mirror, dirs_exist_ok=True)  # the project folder itself: add, never delete
            continue
        if mirror.exists():
            shutil.rmtree(mirror)
        shutil.copytree(out, mirror)
    return out
