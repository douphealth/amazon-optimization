"""Action Pack: copy-paste instructions for the changes the engine cannot make itself.

Read-only. It writes files under data/actionpacks/ and never calls a website or an API:

- `<domain>.md` for every site. For sites the fixer cannot reach (sites.yaml `wordpress: false`,
  e.g. Outdoor Misting) it lists every open finding per page with the exact fix: the tagged link to
  put in place of an untagged one, the rel attribute, the disclosure paragraph, where a product box
  goes. For every site it carries an "SEO copy" section driven only by the human-written
  `data/seo/copy.csv` (url,new_title,new_meta_description,reviewed_by). On Yoast sites `ace seo-copy`
  (ace/seocopy.py) saves reviewed rows itself; the pack is for the other sites and overridden titles. Each entry shows the current title and description from the audit, the
  page's top Search Console queries and the SEO plugin the site runs (where to paste).
- `index.json`: one line per site with the counts.

What it never puts in a file: secrets (it reads no environment variable), and Amazon product
content. Links are named by ASIN, search phrase or short URL, never by their anchor text, image alt
or the product slug in the original href, and replacement links are rebuilt as /dp/<ASIN>?tag=...

Tracking IDs: a replacement link uses the site's own tracking ID from sites.yaml `tags`. A site
without one gets `default_tag` only when sites.yaml sets `default_tag_ok: true`; otherwise the pack
says that a tracking ID has to be chosen first.
"""
from __future__ import annotations

import csv
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, quote_plus, urlsplit

from . import onelink
from .config import Config, Site, norm_url
from .page import Link
from .report import ISSUE_TEXT
from .score import Row
from .shortlinks import lookup as short_lookup

OUT = Path("data/actionpacks")
COPY_CSV = Path("data/seo/copy.csv")
SHORTLINKS = Path("data/products/shortlinks.json")
GSC = Path("data/gsc")
REL = "sponsored nofollow noopener"
TITLE_CHARS, META_CHARS = 60, 160  # roughly what Google shows before cutting off

PLUGIN_NAMES = {"yoast": "Yoast SEO", "rankmath": "Rank Math", "squirrly": "Squirrly SEO",
                "aioseo": "All in One SEO", "seopress": "SEOPress", "unknown": "unknown"}
WHERE_TO_PASTE = {
    "yoast": "Yoast SEO box under the editor: \"SEO title\" and \"Meta description\"",
    "rankmath": "Rank Math > Edit Snippet: \"Title\" and \"Description\"",
    "squirrly": "Squirrly SEO > Snippet: \"Title\" and \"Description\"",
    "aioseo": "AIOSEO Settings under the editor: \"Post Title\" and \"Meta Description\"",
    "seopress": "SEOPress > Titles settings: \"Title\" and \"Meta description\"",
}
# Findings with no mechanical fix: what to do, in one line.
GUIDANCE = {
    "no_amazon_links": "If the page recommends products, link the products it names (or add a product box after the introduction). Otherwise leave it.",
    "search_links_only": "Where the article names a specific product, link that product's page (/dp/<ASIN>) instead of an Amazon search.",
    "cloaked_links": "Check that each /go/ or /recommends/ redirect ends at an Amazon link with this site's tracking ID.",
    "noindex": "If the page should be found in search, remove the noindex robots meta tag.",
    "canonical_elsewhere": "Point <link rel=\"canonical\"> at this page's own URL unless the other URL is meant to replace it.",
    "redirects": "List the final URL in the sitemap instead of the one that redirects.",
    "no_meta_description": "Add a <meta name=\"description\">; write it in data/seo/copy.csv so it is reviewed (see SEO copy).",
    "thin_content": "Expand the article or merge it into a related page.",
    "near_duplicate": "Make the page's text distinct from its near-copies, or merge them and redirect.",
    "duplicate_title": "Give the page a title of its own (see SEO copy).",
    "low_serp_ctr": "Rewrite the title and description to match the queries it shows for (see SEO copy).",
    "low_bing_ctr": "Rewrite the title and description to match the queries it shows for (see SEO copy).",
    "earning_page_noindexed": "This page earns: remove its noindex.",
    "demand_page_not_in_google": "Request indexing in Search Console and link to it from related pages.",
    "not_in_google": "Request indexing in Search Console if the page matters.",
    "google_verdict_outdated": "Request indexing in Search Console so Google sees the page as it is now.",
    "google_canonical_mismatch": "Make the page's canonical, internal links and sitemap agree on one URL.",
    "bing_crawl_error": "Check the URL loads for Bing (Bing Webmaster Tools > URL Inspection).",
    "onelink_config_mismatch": "The page loads onejs ad instances, none of them the OneLink ad instance in sites.yaml: check in Associates Central which is right, then fix the script or sites.yaml.",
    "amazon_widget_legacy": "Remove the legacy Amazon widget (amzn_assoc_* settings and the widgets/q?...GetScript or onejs loader) from the shared render-time snippet: Amazon has published a deprecation notice for Native Shopping Ads, and it is not OneLink (OneLink is set up in Associates Central).",
}


def site_tag(site: Site, cfg: Config) -> str:
    """The tracking ID a replacement link may use, or "" when none is approved for this site."""
    if site.tags:
        return site.tags[0]
    return cfg.default_tag if site.default_tag_ok and cfg.default_tag else ""


def _host(cfg: Config) -> str:
    return f"https://{cfg.marketplace or 'www.amazon.com'}"


def link_label(link: Link) -> str:
    """Name a link without repeating any Amazon product text."""
    if link.kind == "product":
        return f"the link to product {link.asin}"
    if link.kind == "search":
        return f"the Amazon search link for \"{_search_phrase(link)}\""
    if link.kind == "short":
        parts = urlsplit(link.href)
        return f"the short link {parts.netloc}{parts.path}"
    return "an Amazon link"


def _search_phrase(link: Link) -> str:
    q = parse_qs(urlsplit(link.href).query)
    return " ".join((q.get("k") or q.get("field-keywords") or [""])[0].split())


def tagged_href(link: Link, tag: str, cfg: Config, asin: str = "") -> str:
    """A clean replacement link: the product page or the search, with the tag and nothing else."""
    asin = asin or link.asin
    if asin:
        return f"{_host(cfg)}/dp/{asin}?tag={tag}"
    if link.kind == "search" and _search_phrase(link):
        return f"{_host(cfg)}/s?k={quote_plus(_search_phrase(link))}&tag={tag}"
    return ""


def _fence(text: str, lang: str = "") -> list[str]:
    return [f"```{lang}", text, "```"]


def _no_tag_line(site: Site, cfg: Config) -> str:
    return ("No tracking ID is approved for this site yet: create one in Associates Central and add it to "
            f"`tags` for {site.domain} in sites.yaml"
            + (f" (or set `default_tag_ok: true` to use {cfg.default_tag})" if cfg.default_tag else "") + ".")


def _links_fix(links: list[Link], site: Site, cfg: Config, shortlinks: dict) -> list[str]:
    tag = site_tag(site, cfg)
    if not tag:
        return ["  " + _no_tag_line(site, cfg)]
    out = []
    store = (cfg.marketplace or "www.amazon.com").lower().removeprefix("www.")
    for link in links:
        asin = ""
        if link.kind == "short":
            resolved = short_lookup(link.href, shortlinks) or {}  # the cache is keyed by shortlinks.key()
            if resolved.get("status") == "resolved":
                label, final_host = link_label(link), resolved.get("final_host", "")
                label = label[:1].upper() + label[1:]
                old_tag = resolved.get("tag", "")
                if old_tag and not old_tag.startswith(cfg.account_tag_prefix):  # as foreign_tag does for full links
                    out.append(f"  {label} carries `{old_tag}`, not this account's."
                               " Confirm the tracking ID is not intentional before changing it.")
                if final_host.lower().removeprefix("www.") != store:  # another store: a /dp/ link here would be wrong
                    out.append(f"  {label} leads to {final_host or 'another Amazon store'}, not {cfg.marketplace or 'www.amazon.com'}:"
                               " replace it with the full link on that store, with this site's tracking ID for that store,"
                               " or keep it if it is intended.")
                    continue
                asin = resolved.get("asin", "")
        href = tagged_href(link, tag, cfg, asin)
        if href:
            out += [f"  Set the href of {link_label(link)} to:", *("  " + line for line in _fence(href))]
        else:
            label = link_label(link)
            out.append(f"  {label[:1].upper() + label[1:]}: replace it with the full Amazon link ending in `tag={tag}`.")
    return out


def _dedupe(links: list[Link]) -> list[Link]:
    seen, out = set(), []
    for l in links:
        key = (l.kind, l.asin, _search_phrase(l) if l.kind == "search" else l.href if l.kind == "short" else "")
        if key not in seen:
            seen.add(key)
            out.append(l)
    return out


def page_fixes(row: Row, cfg: Config, shortlinks: dict, drafts: Path | None = None) -> list[str]:
    """Markdown for every open finding on one page of a site the fixer cannot reach."""
    site, page = row.site, row.page
    prefix = cfg.account_tag_prefix
    lines: list[str] = []
    for code in row.issues:
        label = ISSUE_TEXT.get(code) or (f"the URL returns HTTP {code[5:]}" if code.startswith("http_") else code.replace("_", " "))
        lines.append(f"- **{label}** (`{code}`)")
        tagged = [l for l in page.links if l.kind != "short"]
        if code == "untagged_link":
            lines += _links_fix(_dedupe([l for l in tagged if not l.tag]), site, cfg, shortlinks)
        elif code in ("foreign_tag", "other_site_tag"):
            wrong = [l for l in tagged if l.tag and (not l.tag.startswith(prefix) if code == "foreign_tag"
                                                     else l.tag.startswith(prefix) and site.tags and l.tag not in site.tags)]
            lines.append("  Currently: " + ", ".join(f"{link_label(l)} uses `{l.tag}`" for l in _dedupe(wrong)) + ".")
            lines.append("  Confirm the tracking ID is not intentional before changing it.")
            lines += _links_fix(_dedupe(wrong), site, cfg, shortlinks)
        elif code == "short_link":
            lines.append("  The tracking ID behind a short link cannot be checked. Replace it with the full link:")
            lines += _links_fix(_dedupe([l for l in page.links if l.kind == "short"]), site, cfg, shortlinks)
        elif code == "missing_rel_sponsored":
            missing = _dedupe([l for l in page.links if not l.rel_ok])
            lines.append("  Add this attribute to " + ", ".join(link_label(l) for l in missing) + ":")
            lines += ["  " + line for line in _fence(f'rel="{REL}"')]
        elif code == "no_disclosure":
            lines.append("  Paste this paragraph at the top of the article, above the first Amazon link:")
            lines += ["  " + line for line in _fence(
                f"<p><em>As an Amazon Associate, {site.name} earns from qualifying purchases.</em></p>", "html")]
        elif code in ("first_link_late", "first_link_very_late"):
            depth = page.first_link_depth or 0
            lines.append(f"  The first Amazon link is {depth:.0%} of the way down. Put a product box with the page's own"
                         " products right after the introduction, before the first H2 heading.")
            if drafts is not None:
                slug = urlsplit(page.url).path.strip("/").replace("/", "__") or "home"
                draft = drafts / site.domain / f"{slug}.html"
                if draft.exists():
                    lines.append(f"  A ready-made box is in `{draft.as_posix()}`.")
        elif code == "blocked_product":
            tag = site_tag(site, cfg)
            for l in _dedupe([l for l in page.links if l.asin in cfg.blocked_asins]):
                phrase = cfg.blocked_asins.get(l.asin)
                if tag and phrase:
                    lines += [f"  Product {l.asin} is listed as wrong or gone. Point {link_label(l)} at:",
                              *("  " + line for line in _fence(f"{_host(cfg)}/s?k={quote_plus(phrase)}&tag={tag}"))]
                else:
                    lines.append(f"  Product {l.asin} is listed as wrong or gone: replace {link_label(l)} with a current product.")
        elif code == "amazon_script_unfilled":
            lines.append("  An Amazon script here is half set up: " + "; ".join(onelink.problem_words(p) for p in page.script_problems) + ".")
            lines.append("  It comes from the shared render-time snippet: remove it there (or fill it in from Associates Central), not page by page.")
        elif code in ("native_ads_foreign_tag", "native_ads_other_site_tag"):
            tag = site_tag(site, cfg)
            wrong = [t for t in dict.fromkeys(page.native_ads_tags) if onelink.native_tag_issue(t, site, cfg) == code]
            lines.append("  The Native Shopping Ads script uses " + ", ".join(f"`{t or '(empty)'}`" for t in wrong or page.native_ads_tags) + ".")
            lines.append("  That ID is one of the owner's: clicks are credited to it in Associates reports, no commission is lost."
                         if code == "native_ads_other_site_tag" else
                         "  That ID is empty or outside the owner's account: verify it in Associates Central before changing it.")
            lines.append("  The widget comes from the shared render-time snippet, so fix it once there, not page by page.")
            lines += (["  Set its tracking ID line to:", *("  " + line for line in _fence(f'amzn_assoc_tracking_id = "{tag}";', "js"))]
                      if tag else ["  " + _no_tag_line(site, cfg)])
        elif code.startswith("http_"):
            lines.append("  Fix the page or take it out of the sitemap.")
        elif code in GUIDANCE:
            lines.append(f"  {GUIDANCE[code]}")
    return lines


def load_copy(path: Path = COPY_CSV) -> list[dict]:
    """The human-written SEO copy. Missing file: no rows."""
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8-sig") as f:  # Excel's "CSV UTF-8" starts with a BOM
        return [{k: (v or "").strip() for k, v in r.items() if k} for r in csv.DictReader(f) if (r.get("url") or "").strip()]


def top_queries(domain: str, root: Path = GSC, n: int = 5) -> dict[str, list[tuple[str, float, float]]]:
    """{norm_url: [(query, clicks, impressions), ...]} from data/gsc/<domain>/queries.csv."""
    path = root / domain / "queries.csv"
    merged: dict[str, dict[str, list[float]]] = {}
    if not path.exists():
        return {}
    with path.open(newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            try:
                clicks, impressions = float(r.get("clicks") or 0), float(r.get("impressions") or 0)
            except ValueError:
                continue
            # Search Console lists #section jump links as separate pages: merge them into the page.
            m = merged.setdefault(norm_url(r.get("page", "")), {}).setdefault(r.get("query", ""), [0.0, 0.0])
            m[0] += clicks
            m[1] += impressions
    out = {k: [(q, c, i) for q, (c, i) in v.items()] for k, v in merged.items()}
    return {k: sorted(v, key=lambda q: (-q[1], -q[2], q[0]))[:n] for k, v in out.items()}


def seo_plugin(rows: list[Row]) -> str:
    found = Counter(r.page.seo_plugin for r in rows if r.page.status == 200 and r.page.seo_plugin)
    return found.most_common(1)[0][0] if found else "unknown"


def _seo_section(site: Site, rows: list[Row], copy_rows: list[dict], plugin: str, gsc: Path) -> tuple[list[str], int, int]:
    mine = [c for c in copy_rows if norm_url(c["url"]).split("/", 1)[0] == site.domain]
    reviewed = [c for c in mine if c.get("reviewed_by")]
    waiting = [c for c in mine if not c.get("reviewed_by")]
    lines = ["## SEO copy", ""]
    if not mine:
        lines += ["No entries for this site in `data/seo/copy.csv`. Titles and descriptions are written and reviewed by a person "
                  "there (columns url,new_title,new_meta_description,reviewed_by); the engine never writes them.", ""]
        return lines, 0, 0
    where = WHERE_TO_PASTE.get(plugin) or ("the page's <title> and <meta name=\"description\"> in the site's code"
                                           if not site.wordpress else "the SEO plugin's title and description fields")
    if reviewed:
        lines += [f"Paste into: {where}.", ""]
    by_url = {norm_url(r.page.url): r for r in rows}
    queries = top_queries(site.domain, gsc)
    for c in reviewed:
        key = norm_url(c["url"])
        row = by_url.get(key)
        lines += [f"### {c['url']}", ""]
        if row:
            lines.append(f"- Current title: {row.page.title or '(none)'}")
            lines.append(f"- Current meta description: {row.page.meta_description or '(none)'}")
        else:
            lines.append("- Not in the latest audit: check the URL.")
        qs = queries.get(key) or []
        if qs:
            lines.append("- Top Search Console queries: " + "; ".join(f"{q} ({int(cl)} clicks, {int(im)} impressions)" for q, cl, im in qs))
        lines.append(f"- Reviewed by: {c['reviewed_by']}")
        lines.append("")
        for field_name, label, limit in (("new_title", "New title", TITLE_CHARS), ("new_meta_description", "New meta description", META_CHARS)):
            text = c.get(field_name, "")
            if not text:
                continue
            note = f", over the ~{limit} Google usually shows" if len(text) > limit else ""
            lines += [f"{label} ({len(text)} characters{note}):", *_fence(text), ""]
    if waiting:
        lines += ["Waiting for review (fill `reviewed_by` in data/seo/copy.csv before pasting): "
                  + ", ".join(c["url"] for c in waiting), ""]
    return lines, len(reviewed), len(waiting)


def build(cfg: Config, rows: list[Row], out: Path = OUT, copy_csv: Path = COPY_CSV, gsc: Path = GSC,
          shortlinks_path: Path = SHORTLINKS, audit: Path | None = None, now: datetime | None = None,
          only: list[str] | None = None) -> dict:
    """Write data/actionpacks/<domain>.md for every site (or the `only` ones, keeping the others'
    index entries) and index.json; return the index."""
    now = now or datetime.now(timezone.utc)
    out.mkdir(parents=True, exist_ok=True)
    copy_rows = load_copy(copy_csv)
    try:
        shortlinks = json.loads(shortlinks_path.read_text()) if shortlinks_path.exists() else {}
    except ValueError:
        shortlinks = {}
    drafts = audit / "fixes" if audit else None
    index = {"generated": now.isoformat(timespec="seconds"), "audit": audit.as_posix() if audit else "", "sites": []}
    if only and (out / "index.json").exists():
        try:
            old = json.loads((out / "index.json").read_text())
        except ValueError:
            old = {}
        old = old if isinstance(old, dict) else {}
        kept = [e for e in old.get("sites") or [] if isinstance(e, dict) and e.get("domain") not in only]
        for e in kept:  # a kept pack was written by an earlier build, not this one
            e.setdefault("generated", old.get("generated") or "")
        index["sites"] = kept
    for site in cfg.sites:
        if only and site.domain not in only:
            continue
        rs = [r for r in rows if r.site.domain == site.domain]
        plugin = seo_plugin(rs)
        lines = [f"# Action pack: {site.name} ({site.domain})", "",
                 f"Generated {now.date().isoformat()}" + (f" from the audit in `{audit.as_posix()}`" if audit else "")
                 + ". Read-only: nothing here has been changed on the site.", "",
                 f"SEO plugin: {PLUGIN_NAMES.get(plugin, plugin)} (from the page HTML).", ""]
        findings = pages = 0
        if site.wordpress:
            lines += ["Link, disclosure and product-box fixes on this site are made by the fixer (`ace fix`); this pack "
                      "only carries SEO copy.", ""]
        else:
            open_rows = sorted((r for r in rs if r.issues), key=lambda r: (-r.score, r.page.url))
            findings, pages = sum(len(r.issues) for r in open_rows), len(open_rows)
            lines += ["## Fixes to make by hand", "",
                      f"The fixer cannot reach this site, so these are for whoever edits it: {findings} open findings on {pages} page(s), "
                      "highest priority first.", ""]
            if not site_tag(site, cfg) and any({"untagged_link", "short_link", "foreign_tag", "native_ads_foreign_tag"} & set(r.issues) for r in open_rows):
                lines += [_no_tag_line(site, cfg), ""]
            for r in open_rows:
                lines += [f"### {r.page.url}", ""] + page_fixes(r, cfg, shortlinks, drafts) + [""]
        seo, reviewed, waiting = _seo_section(site, rs, copy_rows, plugin, gsc)
        lines += seo
        name = f"{site.domain}.md"
        (out / name).write_text("\n".join(lines).rstrip() + "\n")
        index["sites"].append({"domain": site.domain, "name": site.name, "file": name, "wordpress": site.wordpress,
                               "seo_plugin": plugin, "pages_with_findings": pages, "findings": findings,
                               "seo_copy": reviewed, "seo_copy_unreviewed": waiting, "generated": index["generated"]})
    order = {s.domain: i for i, s in enumerate(cfg.sites)}
    index["sites"].sort(key=lambda e: order.get(e.get("domain"), len(order)))
    (out / "index.json").write_text(json.dumps(index, indent=1) + "\n")
    return index
