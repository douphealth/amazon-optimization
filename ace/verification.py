"""Check a saved change on the live page: the page visitors get, and a cache-busted copy.

The visitor URL is what counts: when it shows the change, the fix is live. When only the
cache-busted URL shows it, the save worked and a cache in front of the site still serves the
old page (live_stale_cache). When the page does not load, nothing can be said (live_unverified).
For product boxes the check is the box itself: its data-asins must be on the page.
"""
from __future__ import annotations

import html as htmllib
import time

from . import crawl, htmlscan, products, transform
from .config import Site
from .page import Page, parse

FIXED, STALE, UNVERIFIED, UNCHANGED = "fixed", "live_stale_cache", "live_unverified", "saved_but_live_page_unchanged"
# Every status that means the post body was saved (fix-log rows with these are kept).
SAVED = (FIXED, UNCHANGED, STALE, UNVERIFIED)
NOT_LOADED = "live page did not load"


def live_page(url: str, site: Site) -> tuple[Page, str]:
    """Fetch and parse a live page. Returns (page, html); html is "" when it did not load."""
    r = crawl.fetch(url, site.user_agent)
    if r is None:
        return Page(url=url, error="fetch failed"), ""
    if not r.ok or "html" not in r.headers.get("content-type", ""):
        return Page(url=url, status=r.status_code, final_url=r.url), ""
    page = parse(url, r.text)
    page.status, page.final_url = r.status_code, r.url
    if "noindex" in r.headers.get("x-robots-tag", "").lower():
        page.noindex = True
    return page, r.text


def cache_busted(url: str) -> str:
    return f"{url}{'&' if '?' in url else '?'}ace_verify={int(time.time())}"


def box_expectations(before: str, after: str) -> tuple[list[str], list[str]]:
    """data-asins values the live page must show, and must no longer show, after a box change."""
    old, new = transform.find_box(before), transform.find_box(after)
    if products.same_box(old, new):
        return [], []
    new_asins, old_asins = ",".join(products.box_asins(new)), ",".join(products.box_asins(old))
    if new_asins:
        return [new_asins], ([old_asins] if old_asins and old_asins != new_asins else [])
    return [], ([old_asins] if old_asins else [])


def box_problems(page: Page, html: str | None, want: list[str], gone: list[str]) -> list[str]:
    """What is wrong with the box on a loaded live page ([] when it shows the change). Without the
    page's HTML (a verifier that returns only a parsed page) the box's ASINs must be linked."""
    problems = []
    if html is None:
        linked = {link.asin for link in page.links}
        if any(not set(asins.split(",")) <= linked for asins in want):
            problems.append("box_not_live")
        return problems
    if any(f'data-asins="{asins}"' not in html for asins in want):
        problems.append("box_not_live")
    if any(f'data-asins="{asins}"' in html for asins in gone):
        problems.append("old_box_still_live")
    return problems


NESTED = "affiliate_link_inside_another_link_or_button"


def affiliate_problems(page: Page, html: str | None, links: list[str]) -> list[str]:
    """What is wrong with the affiliate links just added on a loaded live page ([] when it carries
    them all, each on its own):
      affiliate_link_not_live  one of them is missing
      affiliate_link_inside_another_link_or_button  one sits inside another <a> or a <button> (a
          shortcode or plugin rendered markup around it): a browser breaks that link or button
    Hrefs are compared decoded, so WordPress writing & as &#038; does not matter. Without the HTML,
    the page's recorded affiliate links are compared (and nesting cannot be seen)."""
    if not links:
        return []
    if html is None:
        hrefs = {l.get("href", "") for l in page.affiliate_links}
        return ["affiliate_link_not_live"] if any(link not in hrefs for link in links) else []
    wanted, hrefs, nested = set(links), set(), False
    open_a = open_button = 0
    for tok in htmlscan.scan(html):
        if isinstance(tok, htmlscan.StartTag) and not tok.self_closing:
            if tok.name == "a":
                attr = tok.attr("href")
                href = htmllib.unescape(attr.value or "") if attr is not None else ""
                hrefs.add(href)
                if href in wanted and (open_a or open_button):
                    nested = True
                open_a += 1
            elif tok.name == "button":
                open_button += 1
        elif isinstance(tok, htmlscan.StartTag) and tok.name == "a":  # <a ... /> is no element, but count its href
            attr = tok.attr("href")
            hrefs.add(htmllib.unescape(attr.value or "") if attr is not None else "")
        elif isinstance(tok, htmlscan.EndTag):
            if tok.name == "a":
                open_a = max(0, open_a - 1)
            elif tok.name == "button":
                open_button = max(0, open_button - 1)
    problems = ["affiliate_link_not_live"] if any(link not in hrefs for link in links) else []
    return problems + ([NESTED] if nested else [])


def outcome(result, still_failing) -> list[str] | None:
    """Problems left on one fetched page, or None when it did not load. `result` is a Page or a
    (Page, html) pair; `still_failing(page, html)` lists what the change should have cleared."""
    page, html = result if isinstance(result, tuple) else (result, None)
    if page.status != 200:
        return None
    return still_failing(page, html)


def verify(url: str, site: Site, fetch, still_failing) -> tuple[str, list[str]]:
    """(status, problems) for a saved change. `fetch(url, site)` returns a Page or (Page, html).
    The cache-busted copy is only fetched when visitors do not see the change yet."""
    visitor = outcome(fetch(url, site), still_failing)
    if visitor == []:
        return FIXED, []
    busted = outcome(fetch(cache_busted(url), site), still_failing)
    if visitor is None:
        return UNVERIFIED, [NOT_LOADED]
    if busted == []:
        return STALE, visitor
    if busted is None:
        return UNVERIFIED, visitor
    return UNCHANGED, busted
