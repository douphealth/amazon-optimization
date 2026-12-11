"""Cloudflare cache purge for changed pages, verified on the URL visitors get.

After the fixer saves a post, Cloudflare (and the site's own page cache) can keep serving the old
copy for hours. This module purges the changed URLs and then checks the live page, without a
cache-buster, for a marker of the change (for a product box, its `data-asins` value):

1. POST /zones/{zone}/purge_cache {"files": [...]} (30 URLs per call, Cloudflare's limit).
2. Fetch each URL as a visitor would. The marker is there: done. It is not: say which layer served
   the old copy, from the response headers:
     edge          cf-cache-status HIT/STALE/UPDATING/REVALIDATED: Cloudflare's copy is old
     origin_cache  Cloudflare passed the request on and the site's own cache (LiteSpeed, QUIC.cloud,
                   Seraphinite, Varnish...) answered from its copy (x-litespeed-cache: hit, x-cache: HIT)
     origin        nobody admits to caching it: the server itself returns the page without the change
   Purging Cloudflare only helps the first; the other two need the site's cache purged in WordPress
   or the save checked.
3. Retry up to `retries` times with exponential backoff, purging still-stale URLs again.
4. Still stale at the edge and the site allows it (sites.yaml `purge_everything_ok`, default off):
   purge the whole zone once and check again.
5. Whatever is still stale becomes an alert for data/alerts.json (`stale_alerts`).

Credentials: an API token with Zone > Cache Purge (and Zone > Zone Read to look up zone ids) in the
CF_PURGE_TOKEN environment variable. The zone id comes from sites.yaml `cloudflare_zone`, else
GET /zones?name=<domain>. Nothing here runs unless asked: `ace purge --url ... --apply` by hand, or
`after_save()` from the fixer for a site with `purge: true` (not wired in yet).
"""
from __future__ import annotations

import os
import time
from dataclasses import asdict, dataclass
from datetime import date

API = "https://api.cloudflare.com/client/v4"
TOKEN_ENV = "CF_PURGE_TOKEN"
MAX_FILES = 30          # URLs per purge call
EDGE_HIT = {"HIT", "STALE", "UPDATING", "REVALIDATED"}
# Headers that origin page caches set; a value containing "hit" means the page came from that cache.
ORIGIN_CACHE_HEADERS = ("x-litespeed-cache", "x-qc-cache", "x-seraph-accel-cache", "x-cache", "x-cache-status",
                        "x-proxy-cache", "x-varnish-cache", "x-sg-cache", "x-wp-super-cache")
USER_AGENT = "Mozilla/5.0 (compatible; ace-cache-check)"
RETRY_STATUS = {429, 500, 502, 503, 504}


class CloudflareError(Exception):
    pass


@dataclass
class Check:
    url: str
    status: int = 0
    has_marker: bool | None = None   # None: no marker given, content not verified
    cf_cache_status: str = ""
    origin_cache: str = ""           # "<header>: <value>" when an origin cache says it served the page
    layer: str = ""                  # fresh | edge | origin_cache | origin | error
    error: str = ""


@dataclass
class Result:
    url: str
    fresh: bool
    layer: str
    verified: bool = True            # False when no marker was given: purge accepted, content not checked
    attempts: int = 0
    purged: bool = False
    zone_purged: bool = False
    cf_cache_status: str = ""
    origin_cache: str = ""
    detail: str = ""


def _session():
    import requests
    return requests.Session()


def token_from_env(env=None) -> str:
    return (env if env is not None else os.environ).get(TOKEN_ENV, "").strip()


class Cloudflare:
    """The three Cloudflare calls this module needs. Errors never include the token."""

    def __init__(self, token: str, session=None, retries: int = 3, backoff: float = 2.0, sleep=time.sleep):
        self.token, self.session = token, session or _session()
        self.retries, self.backoff, self.sleep = retries, backoff, sleep
        self.calls = 0

    def _call(self, method: str, path: str, **kwargs) -> dict:
        headers = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
        problem = ""
        for attempt in range(self.retries):
            if attempt:
                self.sleep(self.backoff * 2 ** (attempt - 1))
            self.calls += 1
            try:
                r = self.session.request(method, f"{API}{path}", headers=headers, timeout=30, **kwargs)
            except Exception as exc:  # network trouble: try again
                problem = f"{type(exc).__name__}"
                continue
            if r.status_code in RETRY_STATUS:
                problem = f"HTTP {r.status_code}"
                continue
            try:
                body = r.json()
            except ValueError:
                body = {}
            if r.status_code >= 400 or not body.get("success", False):
                errors = "; ".join(str(e.get("message", e)) for e in body.get("errors") or []) or f"HTTP {r.status_code}"
                raise CloudflareError(f"{method} {path}: {errors}")
            return body
        raise CloudflareError(f"{method} {path}: {problem or 'failed'} after {self.retries} tries")

    def zone_id(self, domain: str) -> str:
        body = self._call("GET", "/zones", params={"name": domain})
        zones = body.get("result") or []
        if not zones:
            raise CloudflareError(f"no Cloudflare zone named {domain} for this token")
        return zones[0]["id"]

    def purge_urls(self, zone: str, urls: list[str]) -> None:
        for i in range(0, len(urls), MAX_FILES):
            self._call("POST", f"/zones/{zone}/purge_cache", json={"files": urls[i:i + MAX_FILES]})

    def purge_everything(self, zone: str) -> None:
        self._call("POST", f"/zones/{zone}/purge_cache", json={"purge_everything": True})


def _origin_cache(headers) -> str:
    for name in ORIGIN_CACHE_HEADERS:
        value = str(headers.get(name, "") or "")
        if "hit" in value.lower():
            return f"{name}: {value}"
    return ""


def check(url: str, marker: str | None, session=None, user_agent: str = USER_AGENT) -> Check:
    """Fetch `url` as a visitor would (no cache-buster) and say whether the change shows and, if
    not, which cache layer answered."""
    session = session or _session()
    c = Check(url=url)
    try:
        r = session.get(url, headers={"User-Agent": user_agent}, timeout=30)
    except Exception as exc:
        c.layer, c.error = "error", type(exc).__name__
        return c
    headers = {k.lower(): v for k, v in (r.headers or {}).items()}
    c.status = r.status_code
    c.cf_cache_status = str(headers.get("cf-cache-status", "")).upper()
    c.origin_cache = _origin_cache(headers)
    if c.status != 200:
        c.layer, c.error = "error", f"HTTP {c.status}"
        return c
    if not marker:
        c.layer = "fresh"
        return c
    # A marker starting with "!" must be ABSENT (a box that was taken down), otherwise present.
    c.has_marker = (marker[1:] not in (r.text or "")) if marker.startswith("!") else (marker in (r.text or ""))
    if c.has_marker:
        c.layer = "fresh"
    elif c.cf_cache_status in EDGE_HIT:
        c.layer = "edge"
    elif c.origin_cache:
        c.layer = "origin_cache"
    else:
        c.layer = "origin"
    return c


def _marker(expect, url: str) -> str | None:
    if isinstance(expect, dict):
        return expect.get(url) or None
    return expect or None


def purge_and_verify(urls: list[str], expect: str | dict[str, str] | None, zone_id: str, token: str, *,
                     session=None, api=None, retries: int = 3, backoff: float = 2.0,
                     allow_zone_purge: bool = False, sleep=time.sleep, user_agent: str = USER_AGENT) -> list[Result]:
    """Purge `urls` from the zone and verify each on the live page; see the module docstring.
    `expect` is one marker for every URL or {url: marker}. Without a token nothing is purged and the
    live state is checked once. Never raises for a Cloudflare error: it is in the results' detail."""
    urls = list(dict.fromkeys(urls))
    session = session or _session()
    client = (api or Cloudflare(token, session=session, retries=retries, backoff=backoff, sleep=sleep)) if token else None
    note = ""
    purged_urls: set[str] = set()   # per URL: a failed later batch does not undo the batches before it
    if client is None:
        note = f"{TOKEN_ENV} not set: not purged"
    elif not zone_id:
        note = "no Cloudflare zone id: not purged"
    else:
        for i in range(0, len(urls), MAX_FILES):
            batch = urls[i:i + MAX_FILES]
            try:
                client.purge_urls(zone_id, batch)
                purged_urls.update(batch)
            except CloudflareError as exc:
                note = f"purge failed for {len(batch)} of {len(urls)} page(s): {exc}"
    purged = bool(purged_urls)

    last: dict[str, Check] = {}
    done: dict[str, int] = {}
    pending = list(urls)
    rounds = retries if purged else 1
    for attempt in range(1, rounds + 1):
        if purged:
            sleep(backoff * 2 ** (attempt - 1))  # give the edge a moment, longer each time
        for url in pending:
            last[url] = check(url, _marker(expect, url), session, user_agent)
            if last[url].layer == "fresh":
                done[url] = attempt
        pending = [u for u in pending if u not in done]
        if not pending or attempt == rounds:
            break
        edge = [u for u in pending if last[u].layer == "edge"]
        if edge:
            try:
                client.purge_urls(zone_id, edge)
                purged_urls.update(edge)
            except CloudflareError as exc:
                note = f"repeat purge failed: {exc}"

    zone_purged = False
    edge = [u for u in pending if last[u].layer == "edge"]
    if edge and purged and allow_zone_purge:
        try:
            client.purge_everything(zone_id)
            zone_purged = True
        except CloudflareError as exc:
            note = f"zone purge failed: {exc}"
        if zone_purged:
            sleep(backoff * 2 ** rounds)
            for url in pending:
                last[url] = check(url, _marker(expect, url), session, user_agent)
                if last[url].layer == "fresh":
                    done[url] = rounds + 1
            pending = [u for u in pending if u not in done]

    results = []
    for url in urls:
        c = last[url]
        fresh = url in done
        detail = note
        if not fresh:
            detail = "; ".join(x for x in (_explain(c), note) if x)
        results.append(Result(url=url, fresh=fresh, layer=c.layer, verified=c.has_marker is not None,
                              attempts=done.get(url, rounds + (1 if zone_purged else 0)), purged=url in purged_urls or zone_purged,
                              zone_purged=zone_purged, cf_cache_status=c.cf_cache_status,
                              origin_cache=c.origin_cache, detail=detail))
    return results


def _explain(c: Check) -> str:
    return {
        "edge": f"Cloudflare still serves an old copy (cf-cache-status {c.cf_cache_status})",
        "origin_cache": f"the site's own page cache served an old copy ({c.origin_cache})",
        "origin": f"the server returns the page without the change (cf-cache-status {c.cf_cache_status or 'none'})",
        "error": f"the page did not load ({c.error})",
    }.get(c.layer, "")


ALERT_TEXT = {
    "edge": ("Cloudflare still serves the old version of {n} changed page(s)",
             "Purged by URL{zone} and re-checked; the edge copy still lacks the change. Purge these URLs in "
             "Cloudflare (Caching > Configuration > Custom purge), or allow `purge_everything_ok` for the site."),
    "origin_cache": ("The site's page cache still serves the old version of {n} changed page(s)",
                     "Cloudflare passed the request on and the site's own cache (LiteSpeed, QUIC.cloud or "
                     "Seraphinite) answered with an old copy. Purge the page in that plugin in WordPress."),
    "origin": ("{n} changed page(s) do not show the change on the live site",
               "No cache claims the response: the server itself returns the page without the change. Check "
               "that the save reached the live page (a render-time snippet or another cache may override it)."),
    "error": ("{n} changed page(s) could not be checked after a cache purge",
              "The live page did not load during verification. Check it by hand."),
}


def stale_alerts(results: list[Result], today: date | None = None) -> list[dict]:
    """Alerts for data/alerts.json, one per stale layer. Public-safe: only URLs, counts and the
    name of the secret, never a token or a response body."""
    since = (today or date.today()).isoformat()
    alerts = []
    for layer, (title, body) in ALERT_TEXT.items():
        stale = [r for r in results if not r.fresh and r.layer == layer]
        if not stale:
            continue
        text = body.format(zone=" and the whole zone" if any(r.zone_purged for r in stale) else "")
        if any(not r.purged for r in stale):
            text += f" Some were not purged ({TOKEN_ENV} or the zone id missing, or the purge call failed)."
        alerts.append({"key": f"cdn_stale_{layer}", "severity": "warning", "title": title.format(n=len(stale)),
                       "body": text, "urls": sorted(r.url for r in stale), "since": since})
    return alerts


def after_save(site, urls: list[str], expect: str | dict[str, str] | None, *, env=None, session=None,
               api=None, sleep=time.sleep, retries: int = 3, backoff: float = 2.0) -> list[Result] | None:
    """Hook for the fixer: call after a verified save with the changed URLs and their markers (for a
    product box, the box's data-asins value). Returns None when the site does not opt in
    (sites.yaml `purge: true`). Not wired into the fixer yet."""
    if not getattr(site, "purge", False):
        return None
    token = token_from_env(env)
    zone = getattr(site, "cloudflare_zone", "") or ""
    if token and not zone:
        try:
            zone = (api or Cloudflare(token, session=session, retries=retries, backoff=backoff, sleep=sleep)).zone_id(site.domain)
        except CloudflareError:
            zone = ""
    return purge_and_verify(urls, expect, zone, token, session=session, api=api, retries=retries, backoff=backoff,
                            allow_zone_purge=bool(getattr(site, "purge_everything_ok", False)), sleep=sleep)


def as_dicts(results: list[Result]) -> list[dict]:
    return [asdict(r) for r in results]
