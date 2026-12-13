"""Discover a site's URLs from its sitemaps and fetch + parse the pages that may have changed.

Incremental (`crawl(..., cache=...)`, ace/crawlcache.py): a page is fetched again when it is new, its
sitemap <lastmod> changed or is missing, its cached copy is older than crawlcache.FULL_DAYS, or it
falls in this run's rotation slice (1 in crawlcache.ROTATION pages a run, so every page is fetched
at least once per ROTATION runs: the periodic full reconciliation). Site-wide changes do not move
<lastmod> (a theme, a widget, a snippet): when a rotation page that WordPress says is unchanged comes
back different, the template drifted and every page of the site is fetched (`drift`).

Conditional requests (If-None-Match / If-Modified-Since) were measured on all eight WordPress sites
on 2026-12-09: no ETag, and Last-Modified is not honoured (200, not 304), so they would save nothing.

Retries are bounded per site (RETRY_BUDGET) and concurrency adapts: halved when a batch sees
throttling or server errors, raised again by one after a clean batch."""
from __future__ import annotations

import re
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin

import requests

from .config import Site, norm_url
from .page import Page, parse


def select_urls(urls: list[str], limit: int, priority: dict | None = None, cache: dict | None = None, run: int = 0) -> list[str]:
    """Spend half the budget on observed demand, the rest on least-recently checked URLs.

    Never starve a quiet page merely because it was discovered late. With no cache, rotate
    the exploratory slice deterministically; with a cache, prefer never/oldest fetched.
    Priority tuples contain observed affiliate clicks, sessions, search clicks, impressions.
    """
    limit = max(0, limit)
    if len(urls) <= limit:
        return urls
    if not limit:
        return []
    priority = priority or {}
    entries = (cache or {}).get("pages", {})
    if not priority and cache is None and not run:
        return urls[:limit]
    ranked = sorted(urls, key=lambda u: priority.get(norm_url(u), (0, 0, 0, 0)), reverse=True)
    high = ranked[:limit // 2] if priority else []
    picked = set(high)
    rest = [u for u in urls if u not in picked]
    offset = (run * max(1, limit - len(high))) % len(rest) if rest else 0
    rest = rest[offset:] + rest[:offset]
    rest.sort(key=lambda u: str(entries.get(u, {}).get("fetched", "")))
    return high + rest[:limit - len(high)]

_sessions_lock = threading.Lock()
_sessions: dict[str, requests.Session] = {}


def _session(ua: str) -> requests.Session:
    """Shared keep-alive Session per User-Agent so TLS connections stay warm across batches."""
    s = _sessions.get(ua)
    if s is None:
        with _sessions_lock:
            s = _sessions.get(ua)
            if s is None:
                s = requests.Session()
                adapter = requests.adapters.HTTPAdapter(pool_connections=16, pool_maxsize=16)
                s.mount("https://", adapter)
                s.mount("http://", adapter)
                s.headers.update({"User-Agent": ua, "Accept-Language": "en-US,en;q=0.9"})
                _sessions[ua] = s
    return s


RETRY_BUDGET = 60      # retries a site may spend in one crawl; past it each page gets one try
BATCH = 24             # pages per batch between concurrency adjustments


class Budget:
    """Retries left for one site's crawl, shared by its worker threads."""
    def __init__(self, n: int = RETRY_BUDGET):
        self.left, self.lock, self.throttled = n, threading.Lock(), 0

    def take(self) -> bool:
        with self.lock:
            if self.left <= 0:
                return False
            self.left -= 1
            return True

    def saw_throttle(self) -> None:
        with self.lock:
            self.throttled += 1


def fetch(url: str, ua: str, timeout: int = 25, tries: int = 3, budget: Budget | None = None) -> requests.Response | None:
    """GET with backoff on 429/5xx and network errors. Returns None if every try failed."""
    r = None
    for attempt in range(tries):
        if attempt and budget is not None and not budget.take():
            break
        try:
            r = _session(ua).get(url, timeout=timeout)
            if r.status_code not in (429, 500, 502, 503, 504):
                return r
            if budget is not None:
                budget.saw_throttle()
        except requests.RequestException:
            r = None
        if attempt < tries - 1:
            time.sleep(2 ** attempt)
    return r


def _locs(xml_text: str, lastmods: dict | None = None) -> tuple[list[str], list[str]]:
    """Return (child sitemaps, page URLs) from a sitemap or sitemap index; each page's <lastmod>
    goes into `lastmods` when given."""
    try:
        root = ET.fromstring(xml_text.encode("utf-8", "ignore"))
    except ET.ParseError:
        return [], []
    children, urls = [], []
    for el in root:
        kind = el.tag.rsplit("}", 1)[-1]
        tags = {c.tag.rsplit("}", 1)[-1]: (c.text or "").strip() for c in el}
        loc = tags.get("loc")
        if not loc:
            continue
        (children if kind == "sitemap" else urls).append(loc)
        if kind != "sitemap" and lastmods is not None and tags.get("lastmod"):
            lastmods[loc] = tags["lastmod"]
    return children, urls


def discover(site: Site, lastmods: dict | None = None, failed: list[str] | None = None) -> dict[str, list[str]]:
    """Map every page URL to the sitemap(s) that list it (and fill `lastmods`: url -> <lastmod>).
    If `failed` is given, any child sitemap that failed to load is appended to it."""
    roots = list(site.sitemaps)
    if not roots:
        robots = fetch(f"https://{site.domain}/robots.txt", site.user_agent)
        if robots is not None and robots.ok:
            # Some sites write a relative path here, so resolve it against the domain.
            roots = [urljoin(f"https://{site.domain}/", u) for u in re.findall(r"(?im)^sitemap:\s*(\S+)", robots.text)]
    if not roots:
        roots = [f"https://{site.domain}/{p}" for p in ("sitemap_index.xml", "sitemap.xml", "wp-sitemap.xml")]
    skip = re.compile(site.skip_sitemaps) if site.skip_sitemaps else None
    seen, queue, found = set(), list(dict.fromkeys(roots)), {}
    explicit_roots = set(roots)
    while queue:
        sm = queue.pop(0)
        if sm in seen or (skip and skip.search(sm)):
            continue
        seen.add(sm)
        r = fetch(sm, site.user_agent)
        if r is None or not r.ok:
            if failed is not None and (sm not in explicit_roots or bool(site.sitemaps)):
                failed.append(sm)
            continue
        final = getattr(r, "url", None)
        if final:
            seen.add(final)
        children, urls = _locs(r.text, lastmods)
        queue.extend(children)
        for u in urls:
            found.setdefault(u, []).append(sm)
    return found


def audit_url(url: str, site: Site, budget: Budget | None = None) -> Page:
    r = fetch(url, site.user_agent, budget=budget)
    if r is None:
        return Page(url=url, error="fetch failed")
    ctype = r.headers.get("content-type", "").lower()
    if not r.ok:
        return Page(url=url, status=r.status_code, final_url=r.url)
    if "html" not in ctype:
        return Page(url=url, status=r.status_code, final_url=r.url, error="non-html response")
    page = parse(url, r.text)
    if _empty(page) and (budget is None or budget.take()):
        # A 200 with no article and no links is a bad read (an origin or cache hiccup), not the page:
        # once cached, the incremental crawl would reuse it for weeks and report every link as gone.
        again = fetch(url, site.user_agent, budget=budget)
        if again is not None and again.ok and "html" in again.headers.get("content-type", "").lower():
            r, page = again, parse(url, again.text)
    page.status, page.final_url = r.status_code, r.url
    if _empty(page):
        page.error = EMPTY_PAGE  # scored as unread, never cached (crawlcache.update), fetched again next run
    if "noindex" in r.headers.get("x-robots-tag", "").lower():
        page.noindex = True
    return page


EMPTY_PAGE = "empty page (no text and no links)"


def _empty(page: Page) -> bool:
    return not page.words and not page.links


def loaded_share(pages_by_site: dict[str, list[Page]]) -> float:
    """Share of crawled pages that loaded (HTTP 200). 1.0 when nothing was crawled."""
    pages = [p for site_pages in pages_by_site.values() for p in site_pages]
    return sum(p.status == 200 for p in pages) / len(pages) if pages else 1.0


ANALYTICS_ONLY = "(not in a sitemap; seen in analytics)"
FETCHED: dict[str, list[Page]] = {}   # domain -> pages fetched (not reused) by the last crawl: the blocked-crawl check
# domain -> what the last crawl could not cover: {"sitemap_urls", "crawled", "skipped" (URLs past
# max_urls), "failed_sitemaps"}. A page it did not reach is "not crawled", never "gone" (alerts.dropped_alerts).
COVERAGE: dict[str, dict] = {}


def fetch_adaptive(urls: list[str], site: Site, budget: Budget, log=print) -> dict[str, Page]:
    """Fetch `urls` in batches; halve the workers after a batch that met throttling or 5xx, add one
    back (up to site.concurrency) after a clean one. Uses pooled keep-alive Sessions across batches."""
    workers, out = max(1, site.concurrency), {}
    for i in range(0, len(urls), BATCH):
        batch, before = urls[i:i + BATCH], budget.throttled
        with ThreadPoolExecutor(max_workers=workers) as pool:
            out.update(zip(batch, pool.map(lambda u: audit_url(u, site, budget), batch)))
        if budget.throttled > before:
            new = max(1, workers // 2)
            if new != workers:
                log(f"[{site.domain}] server pushed back: {workers} -> {new} parallel requests")
            workers = new
            time.sleep(2)
        elif workers < site.concurrency:
            workers += 1
    return out


def crawl(site: Site, log=print, extra_urls: tuple[str, ...] | list[str] = (), cache: dict | None = None,
          run: int | None = None, full: bool = False, priority: dict | None = None) -> tuple[list[Page], dict[str, list[str]]]:
    """Crawl every sitemap URL, plus `extra_urls` (pages analytics shows visitors on). With `cache`
    (crawlcache.load), only pages that may have changed are fetched; the rest reuse the cached copy
    and `cache` is updated in place for crawlcache.save."""
    from . import crawlcache
    lastmods: dict[str, str] = {}
    failed_sitemaps: list[str] = []
    try:
        sitemap_map = discover(site, lastmods, failed=failed_sitemaps)
    except TypeError:  # test stubs with (site, lastmods) signature only
        sitemap_map = discover(site, lastmods)
    known = {norm_url(u) for u in sitemap_map}
    for url in extra_urls:
        if norm_url(url) not in known:
            sitemap_map[url] = [ANALYTICS_ONLY]
            known.add(norm_url(url))
    urls = select_urls(list(sitemap_map), site.max_urls, priority, cache,
                       int((cache or {}).get("runs") or 0) if run is None else run)
    selected = set(urls)
    COVERAGE[site.domain] = {"sitemap_urls": len(sitemap_map), "crawled": len(urls),
                             "skipped": [u for u in sitemap_map if u not in selected], "failed_sitemaps": list(failed_sitemaps)}
    budget = Budget()
    if cache is None:
        log(f"[{site.domain}] {len(sitemap_map)} URLs in sitemaps, crawling {len(urls)}")
        fetched = fetch_adaptive(urls, site, budget, log)
        FETCHED[site.domain] = list(fetched.values())
        return [fetched[u] for u in urls], sitemap_map
    plan = crawlcache.plan(cache, urls, lastmods, run=run, full=full)
    fetched = fetch_adaptive(plan.fetch, site, budget, log)
    drift = crawlcache.drifted(cache, fetched, lastmods)
    if drift:
        log(f"[{site.domain}] {len(drift)} unchanged page(s) came back different (template change): fetching every page")
        fetched.update(fetch_adaptive([u for u in urls if u not in fetched], site, budget, log))
    pages = [fetched[u] if u in fetched else crawlcache.page(cache, u) for u in urls]
    FETCHED[site.domain] = list(fetched.values())
    crawlcache.update(cache, fetched, lastmods)
    if not failed_sitemaps:  # never wipe cached pages when a child sitemap temporarily failed to load
        crawlcache.forget(cache, list(sitemap_map))  # budget-skipped URLs are still known
    log(f"[{site.domain}] {len(sitemap_map)} URLs in sitemaps: fetched {len(fetched)}, reused {len(urls) - len(fetched)}"
        f" ({', '.join(f'{k} {v}' for k, v in plan.why.items() if v)}{', drift' if drift else ''})")
    return pages, sitemap_map
