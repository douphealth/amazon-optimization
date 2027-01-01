"""Minimal WordPress REST client: find a post by its public URL, read its raw content, save it.

Authentication is a WordPress Application Password (Users > Profile > Application Passwords).
Provide it as the environment variable WP_AUTH_<DOMAIN>, e.g.

    WP_AUTH_PLANTASTICHAVEN_COM="username:abcd efgh ijkl mnop qrst uvwx"

Never put it in sites.yaml or commit it. When the variable is absent the client sends no
credentials, which works where a network proxy adds them and fails cleanly elsewhere.

Keeping the modified date. The sites run the AEO engine's WordPress helper (douphealth/aeo-optimization,
infra/wordpress/aeo-engine-helper.php). GET /wp-json/aeo/v1/ping answers a logged-in editor with the
features it offers; with "keep_modified", a REST save that carries aeo_keep_modified=true keeps the
post's stored modified date. `save(..., keep_modified=True)` sends that flag and refuses to send
anything (KeepModifiedUnavailable) when the helper does not offer it, so a change that is not a
content change never moves the date by accident (ace/quiet.py).
"""
from __future__ import annotations

import json
import os
import re
import secrets
import time
from urllib.parse import urlsplit

import requests

from .config import norm_url


GATE = "gutf_gate"  # the error codes of the owner's own write switch start with this (see `refusal_code`)


class NoAccess(Exception):
    """The site refused to show or save raw post content. `code` is the reason the site itself gave (its REST
    error code), "" when it gave none: a missing login, a user without the right and the owner's write switch
    all answer 401 or 403, and only the code tells them apart."""

    def __init__(self, message: str = "", code: str = ""):
        super().__init__(message)
        self.code = code


def refusal_code(resp) -> str:
    """The REST error code of a refused request, e.g. `rest_cannot_edit`, or `gutf_gate_blocked_source` from
    the owner's write switch (the "Single Writer Gate" plugin, set in Writer Control). Only the code: the
    answer's text may name accounts and never reaches the public logs."""
    text = getattr(resp, "text", "") or ""
    try:
        data = json.loads(text)
        code = data.get("code") if isinstance(data, dict) else ""
    except (TypeError, ValueError):
        code = ""
    code = code if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,60}", code) else ""
    if not code.startswith(GATE) and "Single Writer Gate" in str(text)[:4000]:  # its later stop answers with wp_die
        return GATE
    return code


class KeepModifiedUnavailable(Exception):
    """A save asked to keep the modified date, and the site's helper does not offer it: nothing was sent."""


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
        self.root = f"https://{domain}/wp-json"
        self.base = f"{self.root}/wp/v2"
        self.session = session or requests.Session()
        self._helper: dict | None = None
        self.last_modified: str | None = None  # the modified date WordPress reported for the last save
        self.session.headers.update({"User-Agent": user_agent})
        if session is None:
            self.session.auth = auth_for(domain)

    def _check(self, resp: requests.Response) -> requests.Response:
        if resp.status_code in (401, 403):
            code = refusal_code(resp)
            raise NoAccess(f"{resp.status_code}{f' ({code})' if code else ''} from {resp.url.split('?')[0]}", code)
        resp.raise_for_status()
        return resp

    FIELDS = "id,link,modified,content,status"

    @staticmethod
    def _match(kind: str, item: dict, url: str) -> dict | None:
        if norm_url(item["link"]) != norm_url(url) or item.get("status") != "publish":
            return None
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

    def helper(self) -> dict:
        """The AEO helper's ping answer, {"version", "features"}, or {} when it is not installed, this login
        may not see it, or the site did not answer. Asked once per client (one run, one site). The query
        parameter is new each time: page caches have served a stored "no route" answer for the ping."""
        if self._helper is None:
            self._helper = {}
            try:
                resp = self.session.get(f"{self.root}/aeo/v1/ping", params={"ace_nc": secrets.token_hex(6)}, timeout=30)
                data = resp.json() if resp.status_code == 200 else None
            except (requests.RequestException, ValueError):
                data = None
            if isinstance(data, dict) and isinstance(data.get("version"), int) and isinstance(data.get("features"), list):
                self._helper = {"version": data["version"], "features": frozenset(str(f) for f in data["features"])}
        return self._helper

    def keeps_modified(self) -> bool:
        """Whether a save here can keep the post's modified date (the helper offers keep_modified)."""
        return "keep_modified" in self.helper().get("features", frozenset())

    def save(self, kind: str, post_id: int, content: str, keep_modified: bool = False) -> str:
        """Save new content (WordPress keeps the old version as a revision). Returns what was stored.
        keep_modified: the change is not a content change, so the modified date must stay; the flag is sent
        to the helper, and without the helper nothing is sent (KeepModifiedUnavailable). `last_modified`
        then holds the date WordPress reports, so the caller can check that it really stayed (None until this
        save answers: never the previous save's date)."""
        self.last_modified = None
        body: dict = {"content": content}
        if keep_modified:
            if not self.keeps_modified():
                raise KeepModifiedUnavailable("the AEO helper's keep_modified is not available on this site")
            body["aeo_keep_modified"] = True
        resp = self._check(self.session.post(
            f"{self.base}/{kind}/{post_id}",
            params={"context": "edit", "_fields": "id,content,modified"},
            json=body, timeout=60,
        ))
        item = resp.json()
        self.last_modified = item.get("modified")
        return item["content"]["raw"]
