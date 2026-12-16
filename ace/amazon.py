"""Amazon Creators API client: product search and product data for the product boxes.

The Creators API replaced the Product Advertising API 5.0, which Amazon shut off on 2026-05-15.
Credentials are a Login with Amazon client (Associates Central > Tools > Creators API):

    AMAZON_CREATORS_CREDENTIAL_ID      amzn1.application-oa2-client....
    AMAZON_CREATORS_CREDENTIAL_SECRET  amzn1.oa2-cs.v1....
    AMAZON_CREATORS_VERSION            3.1 (North America, the default), 3.2 (Europe) or 3.3 (Far East)

How the API is used, per Amazon's documentation:
- one access token per hour (client credentials, scope creatorsapi::default), cached;
- calls spread at most one per second (new credentials start at 1 TPS / 8640 per day);
- 429 and 5xx retried with backoff, honouring retryAfterSeconds;
- every resource cached no longer than Amazon allows (CACHE_TTL below: offers and browse nodes one
  hour, item info, images and the product link one day; ASINs may be kept indefinitely), and when
  only some resources of a cached item are out of date only those are asked for again;
- the partnerTag is the site's own tracking ID, and the product link Amazon returns
  (detailPageURL) is used unchanged, so every click is attributed.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import requests

from .safeio import file_lock, write_text

TOKEN_URLS = {
    "3.1": "https://api.amazon.com/auth/o2/token",
    "3.2": "https://api.amazon.co.uk/auth/o2/token",
    "3.3": "https://api.amazon.co.jp/auth/o2/token",
}
API = "https://creatorsapi.amazon/catalog/v1"

# ---------- how long Amazon lets each kind of product data be kept ----------
# Creators API, Best Programming Practices > Caching (the table of cache times per resource):
#   Offers 1 hour; BrowseNodeInfo 1 hour; all other Fields/Nodes/Resources (BrowseNodes,
#   DetailPageURL, Images, ItemInfo ...) 1 day.
DOCS_CREATORS_CACHING = "https://affiliate-program.amazon.com/creatorsapi/docs/en-us/concepts/best-programming-practices"
# Associates Program Policies (the Product Advertising Content / API licence terms, which name the
# Creators API): "you may store individual ASINs for an indefinite period"; "You will not store or
# cache Product Advertising Content consisting of an image, but you may store a link to [it] for up to
# 24 hours"; other Product Advertising Content "for caching purposes for up to 24 hours, but if you do
# so you must immediately thereafter refresh and re-display" it. Pricing or availability shown from the
# API needs a date/time stamp beside it: the boxes show neither (ace/products.py).
DOCS_ASSOCIATES_POLICIES = "https://affiliate-program.amazon.com/help/operating/policies"
HOUR, DAY = 3600, 24 * 3600
ASIN_TTL = None               # an ASIN (and the box registry's list of them) may be kept indefinitely
OFFERS_TTL = HOUR             # offersV2: availability, buy box
BROWSE_NODE_INFO_TTL = HOUR   # browseNodeInfo: browse nodes, sales rank
ITEM_INFO_TTL = DAY           # itemInfo: title, brand, features
IMAGES_TTL = DAY              # images: the image links (never the image itself)
DETAIL_PAGE_URL_TTL = DAY     # detailPageURL: Amazon's tagged product link
# The longest any product content shown in a box (its name, from itemInfo, and its image link) may stay
# on a page without being fetched from Amazon again. ace/cli.py refresh-boxes enforces it on live boxes.
PRODUCT_CONTENT_MAX_AGE = min(ITEM_INFO_TTL, IMAGES_TTL, DETAIL_PAGE_URL_TTL)

# The resources of each part of an item, the Item fields filled from it, and how long it may be cached.
# detailPageURL comes with every answer, whatever resources were asked for.
PARTS = {
    "itemInfo": (ITEM_INFO_TTL, ("itemInfo.title", "itemInfo.byLineInfo", "itemInfo.features"), ("title", "brand", "features")),
    "images": (IMAGES_TTL, ("images.primary.medium", "images.primary.large"), ("image", "image_w", "image_h", "image_large")),
    "offersV2": (OFFERS_TTL, ("offersV2.listings.availability", "offersV2.listings.isBuyBoxWinner"), ("available", "availability", "buybox")),
    "browseNodeInfo": (BROWSE_NODE_INFO_TTL, ("browseNodeInfo.browseNodes", "browseNodeInfo.websiteSalesRank"), ("sales_rank", "nodes")),
    "detailPageURL": (DETAIL_PAGE_URL_TTL, (), ("url",)),
}
CACHE_TTL = {part: ttl for part, (ttl, _, _) in PARTS.items()}
RESOURCES = [r for _, resources, _ in PARTS.values() for r in resources]
DISPLAYED = ("itemInfo", "images", "detailPageURL")  # what a product box shows (name, image, link)
# An ASIN Amazon did not return is unsellable or unknown, which is offers data: asked again after an hour.
MISSING_TTL = OFFERS_TTL
# A search answer mixes every part (and is filtered on availability): it lives as long as the shortest.
SEARCH_TTL = min(CACHE_TTL.values())
# offersV2 availability.type, compared without underscores (Amazon's docs spell them both ways).
# A box names only products a reader can buy: BUYABLE. A listing that is not buyable: NOT_BUYABLE.
# Anything else (UNKNOWN, no type, a type this code does not know) is unknown, never "available".
BUYABLE = {"INSTOCK", "INSTOCKSCARCE", "PREORDER", "LEADTIME", "AVAILABLEDATE"}
NOT_BUYABLE = {"OUTOFSTOCK", "UNAVAILABLE", "DISCONTINUED"}
UNAVAILABLE = {"OUT_OF_STOCK", "UNAVAILABLE", "DISCONTINUED", "UNKNOWN"}  # kept for callers: not shown


def listing_state(listing: dict) -> str:
    """One offersV2 listing: "available", "unavailable" or "unknown"."""
    avail = listing.get("availability")
    raw = avail.get("type") if isinstance(avail, dict) else avail
    kind = "".join(ch for ch in str(raw or "").upper() if ch.isalpha())
    return "available" if kind in BUYABLE else "unavailable" if kind in NOT_BUYABLE else "unknown"


def offer_state(listings: list) -> tuple[str, dict]:
    """The item's availability from all its listings, and the listing it rests on.
    No listing: no offer today ("unavailable"). The buy-box winner decides when it states a known
    availability (it is the offer the product link leads to); otherwise any buyable listing makes the
    item available; otherwise unknown if any listing is unknown, else unavailable."""
    listings = [x for x in listings if isinstance(x, dict)]
    if not listings:
        return "unavailable", {}
    states = [(listing_state(x), x) for x in listings]
    for st, x in states:
        if x.get("isBuyBoxWinner") and st != "unknown":
            return st, x
    for st, x in states:
        if st == "available":
            return st, x
    for st, x in states:
        if st == "unknown":
            return st, x
    return "unavailable", states[0][1]


class AmazonError(RuntimeError):
    pass


# https://affiliate-program.amazon.com/creatorsapi/docs/en-us/troubleshooting/processing-of-errors
# A successful catalog response may carry both valid items and documented item-level errors.
# ItemNotAccessible ("The ItemId X is not accessible through the Product Advertising API") names one
# ASIN the API will not serve: that product cannot be confirmed, so it is absent like ItemNotFound and
# its box is rebuilt without it. Before 2026-12-16 it was not listed here: one such ASIN rejected its
# whole batch, three in a row opened the "failed repeatedly" breaker and 230 boxes went to fallback.
_ITEM_ERRORS = frozenset({"InvalidParameterValue", "ItemNotFound", "ItemNotAccessible"})
_ASIN = re.compile(r"[A-Z0-9]{10}", re.ASCII)


def catalog_items(data: dict, op: str, requested: list[str] | None = None) -> list[Item]:
    """Reject untrustworthy envelopes before any product or negative cache entry is written.

    Explicit empty results are valid. Partial GetItems results are accepted only when any errors
    are documented item-level errors and identify the omitted ASINs, not an ambiguous outage.
    """
    keys = ("itemsResult", "itemResults") if op == "getItems" else ("searchResult",)
    if not isinstance(data, dict):
        raise AmazonError(f"{op}: invalid catalog response")
    containers = [data[k] for k in keys if k in data]
    if len(containers) != 1 or not isinstance(containers[0], dict):
        raise AmazonError(f"{op}: missing or ambiguous result container")
    raw = containers[0].get("items")
    if not isinstance(raw, list):
        raise AmazonError(f"{op}: missing or invalid items array")
    errors = data.get("errors", [])
    if not isinstance(errors, list) or any(not isinstance(e, dict) or e.get("code") not in _ITEM_ERRORS
                                           for e in errors):
        raise AmazonError(f"{op}: unresolved catalog errors")
    if errors and not raw and requested is None:
        # A search cannot say which products its errors are about. A getItems batch whose every requested
        # ASIN is named by a documented item-level error (checked below) is a complete answer: all absent.
        # Since 2026-12-16 Amazon answers a batch of only ItemNotAccessible products this way; rejecting it
        # left 13 boxes on the fallback because no replacement product could be looked up.
        raise AmazonError(f"{op}: empty partial response cannot establish absence")
    seen: set[str] = set()
    items: list[Item] = []
    wanted = set(requested or [])
    for row in raw:
        asin = row.get("asin") if isinstance(row, dict) else None
        if not isinstance(asin, str) or not _ASIN.fullmatch(asin) or asin in seen or (requested is not None and asin not in wanted):
            raise AmazonError(f"{op}: invalid, duplicate or unrequested ASIN in response")
        try:
            items.append(parse_item(row))
        except (AttributeError, TypeError, ValueError, OverflowError) as exc:
            raise AmazonError(f"{op}: malformed product resource") from exc
        seen.add(asin)
    if errors and requested is not None:
        # Do not silently interpret an unrelated validation error as a missing product.
        identified = set()
        for e in errors:
            identified.update(re.findall(r"(?<![A-Z0-9])[A-Z0-9]{10}(?![A-Z0-9])", str(e.get("message", ""))))
        if not wanted - seen <= identified:
            raise AmazonError(f"{op}: partial response leaves requested products unresolved")
    return items


@dataclass
class Item:
    asin: str
    title: str = ""
    url: str = ""          # Amazon's own product link, with the partner tag
    image: str = ""        # 160 px image (medium)
    image_w: int = 0
    image_h: int = 0
    image_large: str = ""  # 500 px image
    brand: str = ""
    available: bool = False
    availability: str = ""  # "available", "unavailable" or "unknown" ("" in caches written before it)
    buybox: bool = False
    sales_rank: int = 0    # 0 = not reported
    nodes: list[str] = field(default_factory=list)
    features: list[str] = field(default_factory=list)
    # When the product content a box shows (name, image link, product link) was fetched from Amazon
    # (epoch seconds, the oldest of those parts). Set on every item get_items returns; never cached.
    fetched_at: float = 0.0


def cache_fields(item: Item) -> dict:
    return {k: v for k, v in asdict(item).items() if k != "fetched_at"}


def parse_item(raw: dict) -> Item:
    info = raw.get("itemInfo") or {}
    img = ((raw.get("images") or {}).get("primary") or {})
    medium, large = img.get("medium") or {}, img.get("large") or {}
    listings = (raw.get("offersV2") or {}).get("listings") or []
    state, offer = offer_state(listings)
    nodes_info = raw.get("browseNodeInfo") or {}
    rank = (nodes_info.get("websiteSalesRank") or {}).get("salesRank") or 0
    byline = info.get("byLineInfo") or {}
    brand = ((byline.get("brand") or {}).get("displayValue") or (byline.get("manufacturer") or {}).get("displayValue") or "")
    return Item(
        asin=raw.get("asin", ""),
        title=((info.get("title") or {}).get("displayValue") or "").strip(),
        url=raw.get("detailPageURL") or "",
        image=medium.get("url") or "", image_w=int(medium.get("width") or 0), image_h=int(medium.get("height") or 0),
        image_large=large.get("url") or "",
        brand=brand.strip(),
        # Only a stated buyable offer counts: no listing, out of stock or an unknown/missing type
        # is not shown as a product a reader can buy (offer_state).
        available=state == "available",
        availability=state,
        buybox=bool(offer.get("isBuyBoxWinner")),
        sales_rank=int(rank or 0),
        nodes=[n.get("displayName") or n.get("contextFreeName") or "" for n in (nodes_info.get("browseNodes") or [])],
        features=list(((info.get("features") or {}).get("displayValues") or [])[:5]),
    )


# ---------- shared spacing, provider cooldown and daily budget ----------
# Every client of one credential and marketplace in this process shares one gate: the spacing between
# calls, and the provider's cooldown. A cooldown longer than MAX_INLINE_WAIT is not slept through: it is
# written to <state dir>/cooldown.json, and every caller (this run and later ones) refuses to call Amazon
# until it is over. An optional daily call budget is reserved under a file lock before each call.
MAX_INLINE_WAIT = 120.0


class _Gate:
    def __init__(self):
        self.lock = threading.Lock()
        self.last = 0.0
        self.cooldown_until = 0.0


_GATES: dict[tuple, _Gate] = {}
_GATES_LOCK = threading.Lock()


def _gate(key: tuple) -> _Gate:
    with _GATES_LOCK:
        return _GATES.setdefault(key, _Gate())


def retry_after_seconds(value, now: float) -> float | None:
    """Retry-After as seconds or as an HTTP date; None when absent or unreadable."""
    if value in (None, ""):
        return None
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        pass
    try:
        from email.utils import parsedate_to_datetime
        return max(0.0, parsedate_to_datetime(str(value)).timestamp() - now)
    except (TypeError, ValueError, IndexError):
        return None


def _locked_json(path: Path, update):
    """Cross-platform, crash-safe quota/cooldown update; corrupt state must not reset a budget."""
    with file_lock(path):
        try:
            data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            if not isinstance(data, dict):
                raise ValueError("state is not an object")
        except (ValueError, OSError) as exc:
            raise AmazonError("Creators API state is unreadable; refusing to reset quota/cooldown") from exc
        result, new = update(data)
        if new is not None:
            write_text(path, json.dumps(new, sort_keys=True))
        return result


class Creators:
    def __init__(self, credential_id: str, credential_secret: str, version: str = "3.1",
                 marketplace: str = "www.amazon.com", cache_dir: Path | None = Path("data/amazon/cache"),
                 min_interval: float = 1.05, session=None, clock=time.time, sleep=time.sleep, log=print,
                 max_calls_per_day: int | None = None):
        if version not in TOKEN_URLS:
            raise AmazonError(f"Unsupported credential version {version}: use 3.1, 3.2 or 3.3")
        self.credential_id, self.credential_secret = credential_id, credential_secret
        self.token_url, self.marketplace = TOKEN_URLS[version], marketplace
        self.cache_dir = cache_dir
        self.min_interval, self.http = min_interval, session or requests.Session()
        self.clock, self.sleep, self.log = clock, sleep, log
        self._token, self._token_until, self._last = "", 0.0, 0.0
        self._lock = threading.Lock()
        self._gate = _gate((credential_id, marketplace))
        # Where the cooldown and the daily usage live. The default cache is not committed, so the engine's
        # own runs keep them in data/ (committed by every workflow: later runs honour the cooldown);
        # any other cache keeps them inside it; none without a cache.
        self.state_dir = (Path("data") if cache_dir == Path("data/amazon/cache") else cache_dir / "_state") if cache_dir else None
        env_budget = os.environ.get("ACE_CREATORS_MAX_CALLS_PER_DAY", "")
        self.max_calls_per_day = max_calls_per_day if max_calls_per_day is not None else (int(env_budget) if env_budget.isdigit() else None)
        self.calls = 0
        self.failures = 0     # calls that failed after every retry, in a row
        self.broken = False   # after 3 such failures every later call fails fast: Amazon is down or the quota is spent

    @classmethod
    def from_env(cls, **kw) -> "Creators | None":
        cid, secret = os.environ.get("AMAZON_CREATORS_CREDENTIAL_ID"), os.environ.get("AMAZON_CREATORS_CREDENTIAL_SECRET")
        if not cid or not secret:
            return None
        return cls(cid, secret, os.environ.get("AMAZON_CREATORS_VERSION", "3.1"), **kw)

    # ---------- transport ----------

    def token(self) -> str:
        if self._token and self.clock() < self._token_until:
            return self._token
        last_err = ""
        for attempt in range(3):
            try:
                r = self.http.post(self.token_url, json={"grant_type": "client_credentials", "client_id": self.credential_id,
                                                         "client_secret": self.credential_secret, "scope": "creatorsapi::default"}, timeout=30)
            except requests.RequestException as exc:
                last_err = type(exc).__name__  # avoid exception text containing credential data
                if attempt < 2:
                    self.sleep(2 ** attempt)
                    continue
                raise AmazonError(f"token request failed: {last_err}") from exc
            if r.status_code == 200:
                try:
                    body = r.json()
                    token = body["access_token"]
                    expires = int(body.get("expires_in", 3600))
                    if not isinstance(token, str) or not token.strip() or expires <= 0:
                        raise ValueError("invalid token or lifetime")
                except (KeyError, AttributeError, TypeError, ValueError, OverflowError) as exc:
                    raise AmazonError("token request failed: invalid success response") from exc
                self._token = token
                self._token_until = self.clock() + max(0, expires - 120)
                return self._token
            last_err = f"HTTP {r.status_code}"  # never echo credential/token endpoint bodies
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                self.sleep(2 ** attempt)
                continue
            break
        raise AmazonError(f"token request failed: {last_err}")

    def _post(self, op: str, body: dict, attempts: int = 6) -> dict:
        if self.broken:
            raise AmazonError(f"{op}: skipped, the Creators API failed repeatedly in this run")
        try:
            result = self._post_once(op, body, attempts)
            if op in ("getItems", "searchItems") and "partnerTag" in body:
                catalog_items(result, op, body.get("itemIds") if op == "getItems" else None)
        except AmazonError as exc:
            if "ValidationException" not in str(exc):  # a rejected request is not an outage
                self.failures += 1
                self.broken = self.failures >= 3
            raise
        self.failures = 0
        return result

    def _post_once(self, op: str, body: dict, attempts: int) -> dict:
        refreshed = False
        for attempt in range(attempts):
            self._check_cooldown(op)
            self._reserve_budget(op)
            with self._gate.lock:  # one call at a time per credential, spaced out: excess calls are throttled
                wait = max(self._gate.last + self.min_interval, self._gate.cooldown_until) - self.clock()
                if wait > 0:
                    self.sleep(wait)
                self._gate.last = self._last = self.clock()
            self.calls += 1
            try:
                r = self.http.post(f"{API}/{op}", json=body, timeout=30, headers={
                    "Authorization": f"Bearer {self.token()}", "Content-Type": "application/json", "x-marketplace": self.marketplace})
            except requests.RequestException as exc:
                if attempt == attempts - 1:
                    raise AmazonError(f"{op}: {exc}") from exc
                self.sleep(2 ** attempt)
                continue
            if r.status_code == 200:
                try:
                    result = r.json()
                except ValueError as exc:
                    raise AmazonError(f"{op}: non-JSON success response") from exc
                if not isinstance(result, dict):
                    raise AmazonError(f"{op}: invalid success response")
                return result
            try:
                err = r.json()
            except ValueError:
                err = {"message": r.text[:200]}
            if r.status_code == 401 and not refreshed:  # token expired early or was revoked
                self._token, refreshed = "", True
                continue
            if not isinstance(err, dict):
                err = {}
            if r.status_code == 404 and str(err.get("type") or err.get("__type") or "").split("#")[-1] == "ResourceNotFoundException":
                # A documented no-results error, unlike a proxy/endpoint 404, is a valid negative.
                return {"itemsResult" if op == "getItems" else "searchResult": {"items": []}}
            if r.status_code in (429, 500, 502, 503, 504):
                asked = retry_after_seconds(err.get("retryAfterSeconds"), self.clock())
                if asked is None:
                    asked = retry_after_seconds((getattr(r, "headers", None) or {}).get("Retry-After"), self.clock())
                if asked is not None and asked > MAX_INLINE_WAIT:  # the provider's cooldown, honoured in full
                    self._set_cooldown(self.clock() + asked, f"{op}: HTTP {r.status_code}")
                    raise AmazonError(f"{op}: HTTP {r.status_code}, Amazon asked to cool down for {asked:.0f} s; "
                                      "no call until then")
                if attempt < attempts - 1:
                    self.sleep(asked if asked is not None else min(60, 2 ** (attempt + 1)))
                    continue
            raise AmazonError(f"{op}: HTTP {r.status_code} {err.get('type', '')} {err.get('reason', '')} {err.get('message', '')}".strip())
        raise AmazonError(f"{op}: gave up after {attempts} attempts")

    def _cooldown_file(self) -> Path | None:
        return self.state_dir / ("amazon-cooldown.json" if self.state_dir == Path("data") else "cooldown.json") if self.state_dir else None

    def _set_cooldown(self, until: float, why: str) -> None:
        with self._gate.lock:
            self._gate.cooldown_until = max(self._gate.cooldown_until, until)
        f = self._cooldown_file()
        if f:
            _locked_json(f, lambda d: (None, {"until": max(float(d.get("until") or 0), until), "why": why,
                                              "set_at": self.clock()}))
        self.log(f"Creators API: cooling down until {time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(until))} UTC ({why})")

    def _check_cooldown(self, op: str) -> None:
        until = self._gate.cooldown_until
        f = self._cooldown_file()
        if f and f.exists():
            try:
                until = max(until, float(json.loads(f.read_text() or "{}").get("until") or 0))
            except (ValueError, OSError, TypeError, AttributeError) as exc:
                raise AmazonError(f"{op}: cooldown state unreadable; not called") from exc
        if until > self.clock():
            raise AmazonError(f"{op}: Creators API cooling down for {until - self.clock():.0f} s more "
                              "(Amazon asked to wait); not called")

    def _reserve_budget(self, op: str) -> None:
        if not self.max_calls_per_day:
            return
        day = time.strftime("%Y-%m-%d", time.gmtime(self.clock()))
        limit = self.max_calls_per_day

        def take(d):
            used = int(d.get(day) or 0)
            if used >= limit:
                return False, None
            return True, {day: used + 1}  # only today's count is kept
        ok = _locked_json(self.state_dir / ("amazon-usage.json" if self.state_dir == Path("data") else "usage.json"), take) if self.state_dir else True
        if not ok:
            raise AmazonError(f"{op}: the daily Creators API budget ({limit} calls) is used up; not called")

    # ---------- cache ----------

    def _cache_path(self, kind: str, key: str) -> Path | None:
        if not self.cache_dir:
            return None
        # Cached offers and product links are marketplace-specific. Keep tag in the caller's key.
        scoped = f"{self.marketplace.lower()}:{key}"
        return self.cache_dir / kind / (hashlib.sha256(scoped.encode()).hexdigest()[:24] + ".json")

    def _read(self, kind: str, key: str) -> dict | None:
        path = self._cache_path(kind, key)
        if path and path.exists():
            try:
                data = json.loads(path.read_text())
                if not isinstance(data, dict):
                    raise ValueError("not an object")
                return data
            except (ValueError, OSError):
                pass  # ignore bad data; a successful fetch atomically replaces it
        return None

    def _cached(self, kind: str, key: str, ttl: float = SEARCH_TTL):
        data = self._read(kind, key)
        try:
            if data is not None and 0 <= self.clock() - float(data["at"]) < ttl:
                return data["value"]
        except (KeyError, TypeError, ValueError):
            pass
        return None

    def _store(self, kind: str, key: str, value) -> None:
        self._write(kind, key, {"at": self.clock(), "value": value})

    def _write(self, kind: str, key: str, data: dict) -> None:
        path = self._cache_path(kind, key)
        if path:
            write_text(path, json.dumps(data))

    def _item_entry(self, key: str) -> dict | None:
        """A cached item as {"found": bool, "fields": {...}, "at": {part: epoch}}. Files written before
        per-part times ({"at": t, "value": {...}}) count as every part fetched at t."""
        data = self._read("item", key)
        if data is None:
            return None
        try:
            if "parts" in data:
                return {"found": bool(data.get("found")), "fields": dict(data.get("fields") or {}),
                        "at": {p: float(t) for p, t in (data.get("parts") or {}).items()}}
            at, value = float(data["at"]), data["value"]
            return {"found": bool(value), "fields": dict(value or {}), "at": {p: at for p in PARTS}}
        except (KeyError, TypeError, ValueError):
            return None

    def _store_item(self, key: str, item: Item | None, parts, old: dict | None = None) -> dict:
        """Remember what Amazon just said about one ASIN: the fields of `parts` (and detailPageURL, which
        comes with every answer) at the current time; other parts keep their earlier values and times."""
        now = self.clock()
        if item is None:
            entry = {"found": False, "fields": {}, "at": {"missing": now}}
            self._write("item", key, {"found": False, "fields": {}, "parts": entry["at"]})
            return entry
        fields = dict(old["fields"]) if old and old.get("found") else {}
        at = dict(old["at"]) if old and old.get("found") else {}
        new = cache_fields(item)
        for part in set(parts) | {"detailPageURL"}:
            for name in PARTS[part][2]:
                fields[name] = new[name]
            at[part] = now
        fields["asin"] = item.asin
        self._write("item", key, {"found": True, "fields": fields, "parts": at})
        return {"found": True, "fields": fields, "at": at}

    def _stale_parts(self, entry: dict | None, max_age: float | None) -> set[str]:
        """The parts of a cached item that must be fetched again (all of them when nothing is cached)."""
        now = self.clock()
        if entry is None:
            return set(PARTS)
        if not entry["found"]:
            limit = MISSING_TTL if max_age is None else min(MISSING_TTL, max_age)
            stamp = entry["at"].get("missing")
            return set() if stamp is not None and 0 <= now - stamp < limit else set(PARTS)
        stale = set()
        for part, ttl in CACHE_TTL.items():
            limit = ttl if max_age is None else min(ttl, max_age)
            stamp = entry["at"].get(part)
            if stamp is None or not 0 <= now - stamp < limit:
                stale.add(part)
        return stale

    # ---------- operations ----------

    def get_items(self, asins: list[str], tag: str, max_age: float | None = None) -> dict[str, Item]:
        """Product data for these ASINs, keyed by ASIN. Unknown or unsellable ASINs are absent.

        Each part of a cached item is used while it is younger than its CACHE_TTL (and `max_age`, when
        given: the daily refresh passes OFFERS_TTL so a box is confirmed with data fetched this run).
        An item with only some parts out of date is asked for those parts only. Every returned item
        carries `fetched_at`: when the content a box shows was fetched."""
        out: dict[str, Item] = {}
        entries: dict[str, dict | None] = {}
        todo: dict[frozenset, list[str]] = {}
        for asin in dict.fromkeys(a.upper() for a in asins if a):
            entry = entries[asin] = self._item_entry(f"{tag}:{asin}")
            stale = self._stale_parts(entry, max_age)
            if stale:
                todo.setdefault(frozenset(stale if entry and entry["found"] else PARTS), []).append(asin)
            elif entry["found"]:
                out[asin] = self._item(entry)
        for parts, group in todo.items():
            if not parts - {"detailPageURL"}:  # the product link alone has no resource of its own
                parts = parts | {"itemInfo"}
            resources = [r for part in PARTS if part in parts for r in PARTS[part][1]]
            for i in range(0, len(group), 10):  # ten ASINs count as one call
                batch = group[i:i + 10]
                data = self._post("getItems", {"partnerTag": tag, "marketplace": self.marketplace, "itemIds": batch,
                                               "itemIdType": "ASIN", "condition": "New", "resources": resources})
                found = {it.asin: it for it in catalog_items(data, "getItems", batch)}
                for asin in batch:
                    item = found.get(asin)
                    merged = self._store_item(f"{tag}:{asin}", item, parts, entries.get(asin))
                    if item:
                        out[asin] = self._item(merged)
        return out

    def _item(self, entry: dict) -> Item:
        known = {f.name for f in Item.__dataclass_fields__.values()} - {"fetched_at"}
        item = Item(**{k: v for k, v in entry["fields"].items() if k in known})
        item.fetched_at = min(entry["at"].get(part, 0.0) for part in DISPLAYED)
        return item

    def search(self, keywords: str, tag: str, index: str = "All", count: int = 10) -> list[Item]:
        """Products for a search phrase, in Amazon's relevance order, in stock only."""
        key = f"{tag}:{index}:{count}:{keywords.lower().strip()}"
        cached = self._read("search", key)
        if cached is not None:
            try:
                at = float(cached["at"])
                hit = cached["value"]
                if 0 <= self.clock() - at < SEARCH_TTL and isinstance(hit, list):
                    known = {f.name for f in Item.__dataclass_fields__.values()} - {"fetched_at"}
                    if all(isinstance(h, dict) and isinstance(h.get("asin"), str) and _ASIN.fullmatch(h["asin"]) for h in hit):
                        return [Item(**{k: v for k, v in h.items() if k in known}, fetched_at=at) for h in hit]
            except (KeyError, TypeError, ValueError):
                pass
        data = self._post("searchItems", {"partnerTag": tag, "marketplace": self.marketplace, "keywords": keywords,
                                          "searchIndex": index or "All", "itemCount": max(1, min(10, count)),
                                          "availability": "Available", "condition": "New", "resources": RESOURCES})
        items = catalog_items(data, "searchItems")
        self._store("search", key, [cache_fields(i) for i in items])
        now = self.clock()
        for item in items:  # a search answer is fresh product data too (every part)
            self._store_item(f"{tag}:{item.asin}", item, PARTS)
            item.fetched_at = now
        return items
