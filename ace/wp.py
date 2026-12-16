"""Minimal WordPress REST client: find a post by its public URL, read its raw content, save it.

Authentication is a WordPress Application Password (Users > Profile > Application Passwords).
Provide it as the environment variable WP_AUTH_<DOMAIN>, e.g.

    WP_AUTH_PLANTASTICHAVEN_COM="username:abcd efgh ijkl mnop qrst uvwx"

Never put it in sites.yaml or commit it. When the variable is absent the client sends no
credentials, which works where a network proxy adds them and fails cleanly elsewhere.
"""
from __future__ import annotations

import os
import re
import time
from urllib.parse import urlsplit

import requests

from .config import norm_url


class NoAccess(Exception):
    """The site refused to show or save raw post content (missing or wrong credentials)."""


def _retry_after(header: str | None, default: float) -> float:
    try:
        return min(30.0, max(0.5, float(header))) if header else default
    except ValueError:
        return default


def auth_for(domain: str) -> tuple[str, str] | None:
    raw = os.environ.get("WP_AUTH_" + re.sub(r"[^A-Za-z0-9]", "_", domain).upper(), "")
    user, sep, password = raw.partition(":")
    return (user, password) if sep and user and password else None


class WordPress:
    def __init__(self, domain: str, user_agent: str, session: requests.Session | None = None):
        self.domain = domain
        self.matched = {}
        self.base = f"https://{domain}/wp-json/wp/v2"
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": user_agent})
        if session is None:
            self.session.auth = auth_for(domain)

    def _check(self, resp: requests.Response) -> requests.Response:
        if resp.status_code in (401, 403):
            raise NoAccess(f"{resp.status_code} from {resp.url.split('?')[0]}")
        if 300 <= resp.status_code < 400:
            raise NoAccess("unexpected WordPress redirect")
        resp.raise_for_status()
        return resp

    FIELDS = "id,link,modified,content,status"

    def _match(self, kind: str, item: dict, url: str) -> dict | None:
        if norm_url(item["link"]) != norm_url(url) or item.get("status") != "publish":
            return None
        self.matched[kind, item["id"]] = norm_url(url)
        return {"kind": kind, "id": item["id"], "link": item["link"],
                "modified": item["modified"], "raw": item["content"]["raw"]}

    RETRYABLE = (429, 500, 502, 503, 504)
    GET_TRIES = 3

    def _get(self, url: str, **kw) -> requests.Response:
        """Idempotent GET with bounded retry/backoff on 429/5xx and transient network errors."""
        last_exc: Exception | None = None
        for attempt in range(self.GET_TRIES):
            try:
                resp = self.session.get(url, **kw)
                if resp.status_code not in self.RETRYABLE or attempt == self.GET_TRIES - 1:
                    return resp
                wait = _retry_after(resp.headers.get("Retry-After"), 2 ** attempt)
            except requests.RequestException as exc:
                last_exc = exc
                if attempt == self.GET_TRIES - 1:
                    raise
                wait = 2 ** attempt
            time.sleep(wait)
        raise last_exc  # pragma: no cover

    def find(self, url: str, title: str = "") -> dict | None:
        """Return {kind, id, link, modified, raw} for the post or page published at `url`.

        Looks the URL slug up first. Sites with custom permalinks can publish a post under a URL
        that differs from its slug, so the fallback searches by `title` and matches on the URL."""
        slug = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
        if slug:
            for kind in ("posts", "pages"):
                resp = self._check(self._get(
                    f"{self.base}/{kind}", params={"slug": slug, "context": "edit", "_fields": self.FIELDS}, timeout=40))
                for item in resp.json():
                    found = self._match(kind, item, url)
                    if found:
                        return found
        if title:
            hits = self._check(self._get(
                f"{self.base}/search", params={"search": title, "per_page": 10, "_fields": "id,url,subtype"}, timeout=40)).json()
            for hit in hits:
                if norm_url(hit.get("url", "")) == norm_url(url) and hit.get("subtype") in ("post", "page"):
                    kind = hit["subtype"] + "s"
                    item = self._check(self._get(
                        f"{self.base}/{kind}/{hit['id']}", params={"context": "edit", "_fields": self.FIELDS}, timeout=40)).json()
                    found = self._match(kind, item, url)
                    if found:
                        return found
        return None

    def find_by_id(self, post_id: int, url: str, kind: str | None = None) -> dict | None:
        """Return {kind, id, link, modified, raw} for post or page `post_id` when it is published at
        `url`: for an undo or optimistic re-read, which knows the ID (and optionally kind) it read."""
        kinds = (kind,) + tuple(k for k in ("posts", "pages") if k != kind) if kind else ("posts", "pages")
        for k in kinds:
            resp = self._get(f"{self.base}/{k}/{post_id}", params={"context": "edit", "_fields": self.FIELDS}, timeout=40)
            if resp.status_code == 404:  # not of this kind (or gone)
                continue
            return self._match(k, self._check(resp).json(), url)
        return None

    def revisions(self, kind: str, post_id: int, per_page: int = 5) -> list[dict]:
        """The post's newest revisions, newest first: [{id, date_gmt, author, raw}]. [] when the site
        keeps none (WP_POST_REVISIONS off) or the endpoint is not there."""
        resp = self._get(f"{self.base}/{kind}/{post_id}/revisions", timeout=40,
                         params={"context": "edit", "per_page": per_page, "orderby": "date", "order": "desc",
                                 "_fields": "id,date_gmt,author,content"})
        if resp.status_code in (400, 404):
            return []
        out = []
        for item in self._check(resp).json():
            out.append({"id": item.get("id"), "date_gmt": item.get("date_gmt") or "", "author": item.get("author"),
                        "raw": (item.get("content") or {}).get("raw", "")})
        return out

    def save_meta(self, kind: str, post_id: int, values: dict) -> dict:
        from .writegate import before_post
        before_post(self, kind, post_id, meta=True)
        resp = self._check(self.session.post(
            f"{self.base}/{kind}/{post_id}", params={"context": "edit", "_fields": "id,meta"},
            json={"meta": values}, timeout=60, allow_redirects=False))
        return resp.json().get("meta") or {}

    def save(self, kind: str, post_id: int, content: str, *, recovery=False) -> str:
        """Save new content (WordPress keeps the old version as a revision). Returns what was stored."""
        from .writegate import before_post
        before_post(self, kind, post_id, recovery=recovery)
        resp = self._check(self.session.post(
            f"{self.base}/{kind}/{post_id}",
            params={"context": "edit", "_fields": "id,content"},
            json={"content": content}, timeout=60, allow_redirects=False,
        ))
        return resp.json()["content"]["raw"]
