"""Amazon short links (amzn.to, amzn.com, a.co): which product and tracking ID each one leads to.

A short link hides its tracking ID, so the audit cannot tell whether a sale through it earns
anything, and the product box cannot see which product the article recommends. `ace resolve-short`
follows each short link's redirects by hand (HEAD, then GET when HEAD is refused; at most 6 hops,
10 s per request, a User-Agent that says what it is) and stops at the first address that is not a
short link. It stores only what the address says, never anything from Amazon's pages:

    data/products/shortlinks.json
    {"https://amzn.to/3abc": {"status": "resolved", "asin": "B0...", "tag": "site-20",
                               "final_host": "www.amazon.com", "checked": "2026-11-30"}}

status  resolved    the chain ends on an Amazon store (asin may be empty: a search or store page)
        not_amazon  the chain ends somewhere else
        blocked     HTTP 403/407/429/503 or the proxy refused: the run stops and tries again next time
        error       timeout, redirect loop, too many hops, or an answer that is not a redirect

Resolved and not_amazon entries are checked again after 30 days; blocked and error ones every run.
A blocked answer never replaces an earlier good entry.
"""
from __future__ import annotations

import html as htmllib
import json
import re
import time
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlsplit

from . import htmlscan, transform
from .page import AMAZON_HOST, SHORT_HOST
from . import safeio

CACHE = Path("data/products/shortlinks.json")
MAX_HOPS = 6
TIMEOUT = 10
RECHECK_DAYS = 30
PAUSE = 1.0  # seconds between short links: a few dozen links, no need to hurry
USER_AGENT = "ace-shortlink-check/1.0 (Amazon Commission Engine; reads where an affiliate short link redirects)"
REDIRECT = {301, 302, 303, 307, 308}
BLOCKED = {403, 407, 429, 503}
PRODUCT = re.compile(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})(?:[/?]|$)", re.I)
SHORT_URL = re.compile(r"https?://(?:www\.)?(?:amzn\.to|amzn\.com|a\.co)/[^\"'\s<>]+", re.I)

def key(url: str) -> str:
    """The cache key for a short link: https, lower-case host without www, path as written
    (short codes are case-sensitive), no trailing slash."""
    parts = urlsplit(url.strip())
    host = parts.netloc.lower().removeprefix("www.")
    path = parts.path.rstrip("/") if parts.path not in ("", "/") else parts.path
    return f"https://{host}{path}" + (f"?{parts.query}" if parts.query else "")


def is_short(url: str) -> bool:
    try:
        return bool(SHORT_HOST.match(urlsplit(url.strip()).netloc))
    except ValueError:
        return False


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _entry(status: str, url: str, today: str, detail: str = "") -> dict:
    out = {"status": status, "asin": "", "tag": "", "final_host": urlsplit(url).netloc.lower(), "checked": today}
    if detail:
        out["detail"] = detail
    return out


def _final(url: str, today: str) -> dict:
    """What the first address past the short link says: Amazon store or not, product, tag."""
    parts = urlsplit(url)
    if not AMAZON_HOST.match(parts.netloc):
        return _entry("not_amazon", url, today)
    out = _entry("resolved", url, today)
    m = PRODUCT.search(parts.path)
    out["asin"] = m.group(1).upper() if m else ""
    out["tag"] = (parse_qs(parts.query).get("tag") or [""])[0]
    return out


def _request(session, url: str, timeout: float):
    """HEAD first (no body); GET when HEAD is not answered with a redirect."""
    headers = {"User-Agent": USER_AGENT}
    r = session.head(url, allow_redirects=False, timeout=timeout, headers=headers)
    if r.status_code in REDIRECT and r.headers.get("Location"):
        return r
    r = session.get(url, allow_redirects=False, timeout=timeout, headers=headers, stream=True)
    r.close()  # only the status and Location header are read
    return r


def resolve(url: str, session=None, today: str | None = None, max_hops: int = MAX_HOPS, timeout: float = TIMEOUT) -> dict:
    """Follow one short link's redirects by hand and say where it ends."""
    import requests
    session = session or requests.Session()
    today = today or _today()
    current, seen = url.strip(), []
    while is_short(current):
        if current in seen:
            return _entry("error", current, today, "redirect loop")
        if len(seen) >= max_hops:
            return _entry("error", current, today, f"more than {max_hops} redirects")
        seen.append(current)
        try:
            r = _request(session, current, timeout)
        except requests.exceptions.ProxyError as exc:
            return _entry("blocked", current, today, f"proxy refused: {type(exc).__name__}")
        except requests.Timeout:
            return _entry("error", current, today, f"timeout after {timeout:g} s")
        except requests.RequestException as exc:
            return _entry("error", current, today, type(exc).__name__)
        location = r.headers.get("Location", "")
        if r.status_code in REDIRECT and location:
            current = urljoin(current, location.strip())
            continue
        if r.status_code in BLOCKED:
            return _entry("blocked", current, today, f"HTTP {r.status_code}")
        return _entry("error", current, today, f"HTTP {r.status_code} without a redirect")
    return _final(current, today)


# ---------- the cache ----------

_memo: dict[str, tuple[tuple, dict]] = {}


def load(path: Path | None = None) -> dict:
    """The cache (read once per change of the file). Callers must not modify the dict returned."""
    path = Path(path or CACHE)
    try:
        st = path.stat()
    except OSError:
        return {}
    stamp = (st.st_mtime_ns, st.st_size)
    hit = _memo.get(str(path))
    if hit is None or hit[0] != stamp:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            data = {}
        hit = (stamp, data if isinstance(data, dict) else {})
        _memo[str(path)] = hit
    return hit[1]


def save(cache: dict, path: Path | None = None) -> None:
    path = Path(path or CACHE)
    path.parent.mkdir(parents=True, exist_ok=True)
    safeio.write_text(path, json.dumps(dict(sorted(cache.items())), indent=1) + "\n")


def lookup(href: str, cache: dict | None = None) -> dict | None:
    cache = load() if cache is None else cache
    return cache.get(key(href))


def due(entry: dict | None, today: str, days: int = RECHECK_DAYS) -> bool:
    """Check a link again: never checked, failed or blocked last time, or checked over `days` ago."""
    if not entry or entry.get("status") not in ("resolved", "not_amazon"):
        return True
    try:
        age = (date.fromisoformat(today) - date.fromisoformat(entry.get("checked", ""))).days
    except ValueError:
        return True
    return age >= days


TRANSIENT_ERRORS = ("ConnectionError", "SSLError", "ChunkedEncodingError", "ContentDecodingError")


def transient(entry: dict) -> bool:
    """An error that says nothing about where the link leads: a timeout, a dropped connection or a
    5xx. A 4xx (the short link was deleted) or a redirect loop is an answer, not a hiccup."""
    detail = entry.get("detail", "")
    return entry.get("status") == "error" and (detail.startswith("timeout") or detail in TRANSIENT_ERRORS
                                               or re.fullmatch(r"HTTP 5\d\d without a redirect", detail) is not None)


def refresh(urls, path: Path | None = None, session=None, today: str | None = None, pause: float = PAUSE,
            log=print, sleep=time.sleep, max_hops: int = MAX_HOPS, timeout: float = TIMEOUT) -> Counter:
    """Resolve the short links that are due and save the cache. Stops at the first blocked answer
    (being rate-limited is no reason to keep asking). Returns a count of outcomes."""
    today = today or _today()
    cache = dict(load(path))
    todo = [k for k in dict.fromkeys(key(u) for u in urls if is_short(u)) if due(cache.get(k), today)]
    counts: Counter = Counter(fresh=len(set(key(u) for u in urls if is_short(u))) - len(todo))
    for n, k in enumerate(todo):
        if n:
            sleep(pause)
        entry = resolve(k, session=session, today=today, max_hops=max_hops, timeout=timeout)
        counts[entry["status"]] += 1
        old = cache.get(k)
        good = old and old.get("status") in ("resolved", "not_amazon")
        if entry["status"] == "blocked":
            if not good:
                cache[k] = entry
            counts["skipped_after_block"] = len(todo) - n - 1
            log(f"{k}: blocked ({entry.get('detail', '')}); skipping the other {len(todo) - n - 1} until the next run")
            break
        if good and transient(entry):  # a timeout or a 5xx says nothing new: keep the last good answer
            log(f"{k}: error ({entry.get('detail', '')}); keeping the last {old['status']} entry")
            continue
        cache[k] = entry
        log(f"{k}: {entry['status']} {entry.get('asin', '')} {entry.get('tag', '')} {entry.get('detail', '')}".rstrip())
    if todo:
        save(cache, path)
    return +counts


# ---------- what the audit and the fixer use ----------

def tag_issues(links, site_tags, prefix: str, cache: dict | None = None) -> list[str]:
    """Findings about the tracking IDs behind a page's resolved short links:
    short_link_untagged     the link leads to Amazon with no tracking ID (a sale earns nothing)
    short_link_foreign_tag  the tracking ID is not this site's (another site's or another account's)"""
    cache = load() if cache is None else cache
    untagged = foreign = False
    for link in links:
        if getattr(link, "kind", "") != "short":
            continue
        entry = cache.get(key(link.href))
        if not entry or entry.get("status") != "resolved":
            continue
        tag = entry.get("tag", "")
        if not tag:
            untagged = True
        elif (site_tags and tag not in site_tags) or (not site_tags and prefix and not tag.startswith(prefix)):
            foreign = True
    return (["short_link_untagged"] if untagged else []) + (["short_link_foreign_tag"] if foreign else [])


def expand(html: str, site_tags, marketplace: str = "www.amazon.com", cache: dict | None = None,
           stats=None, prefix: str = "") -> tuple[str, int, int]:
    """Replace each short link in an href with https://<marketplace>/dp/<ASIN>?tag=<site tag>,
    when the link resolved to a product on that marketplace and its tag is one of the site's own
    (or, with `prefix`, another tag of the same account, re-tagged to site_tags[0]). Returns
    (html, expanded, left as they were).

    Like the other link edits it works on htmlscan's anchors: links in comments, scripts and shortcode
    attributes are not markup, and anchors in blocks another plugin owns are left alone (counted in
    stats["skipped_dynamic_block"])."""
    cache = load() if cache is None else cache
    tag_list = list(site_tags or ())
    tags = set(tag_list)
    edits, left = [], 0
    for tag in htmlscan.start_tags(html, "a"):
        href = tag.attr("href")
        url = htmllib.unescape(href.value).strip() if href is not None and href.value else ""
        if not SHORT_URL.fullmatch(url):
            continue
        entry = cache.get(key(url))
        resolved_tag = entry.get("tag", "") if entry else ""
        same_account = bool(prefix and tag_list and resolved_tag.startswith(prefix))
        target_tag = resolved_tag if resolved_tag in tags else (tag_list[0] if same_account else "")
        ok = (entry and entry.get("status") == "resolved" and entry.get("asin") and target_tag
              and entry.get("final_host", "").lower().removeprefix("www.") == marketplace.lower().removeprefix("www."))
        if not ok:
            left += 1
            continue
        if transform._skip_dynamic(tag, stats):
            continue
        edits.append(transform._set_value(html, href, f'https://{marketplace}/dp/{entry["asin"]}?tag={target_tag}'))
    return transform._splice(html, edits), len(edits), left


def short_hrefs_in_audit(pages_by_site: dict, sites=None) -> list[str]:
    """Every short link the audit saw, in order, for the sites asked."""
    out = []
    for domain, pages in pages_by_site.items():
        if sites and domain not in sites:
            continue
        for page in pages:
            out += [l.href for l in page.links if l.kind == "short"]
    return list(dict.fromkeys(out))
