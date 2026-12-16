import hashlib
import json
import re
import os
import shutil
import tempfile
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

import requests
from ace import amazon, config, freshness, products

MAX_CATALOG = 85
MAX_REQUESTS = 90
MAX_MINUTES = 12
API_READS = set(amazon.TOKEN_URLS.values()) | {amazon.API + "/getItems"}
IMAGE_HOSTS = {"m.media-amazon.com", "images-na.ssl-images-amazon.com"}


class SourceReads(requests.Session):
    def __init__(self):
        super().__init__()
        self.trust_env = False
        self.catalog = self.oauth = 0
        self.statuses = {}
        self.blocked = False

    def post(self, url, **kwargs):
        if self.blocked or url not in API_READS or self.catalog + self.oauth >= MAX_REQUESTS:
            raise requests.RequestException("Source read budget or destination blocked")
        if url.endswith("/getItems"):
            if self.catalog >= MAX_CATALOG:
                raise requests.RequestException("Catalog budget reached")
            self.catalog += 1
        else:
            self.oauth += 1
        kwargs["timeout"] = min(kwargs.get("timeout", 12), 12)
        response = super().post(url, allow_redirects=False, **kwargs)
        code = str(response.status_code)
        self.statuses[code] = self.statuses.get(code, 0) + 1
        if response.status_code in {401, 403, 429}:
            self.blocked = True
        return response


class Probe(amazon.Creators):
    def _post(self, op, body, attempts=1):
        try:
            return super()._post(op, body, attempts=1)
        finally:
            self.broken |= self.http.blocked or self.http.catalog >= MAX_CATALOG


def image_available(url):
    split = urlsplit(url)
    if split.scheme != "https" or split.netloc.lower() not in IMAGE_HOSTS:
        return False
    with requests.Session() as session:
        session.trust_env = False
        with session.head(url, timeout=5, allow_redirects=False) as response:
            if response.status_code == 200:
                return response.headers.get("Content-Type", "").startswith("image/")
            if response.status_code not in (403, 405):
                return False
        with session.get(url, headers={"Range": "bytes=0-0"}, stream=True,
                         timeout=5, allow_redirects=False) as response:
            return response.status_code in (200, 206) and response.headers.get("Content-Type", "").startswith("image/")



# Audit only the previously identified WordPress sites. No retries, query aliases or private APIs.
SITES = frozenset({
    "affiliatemarketingforsuccess.com", "efficientgptprompts.com", "frenchyfab.com",
    "gearuptofit.com", "gearuptogrow.com", "micegoneguide.com", "mysticaldigits.com",
    "plantastichaven.com",
})
VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())
DEADLINE = datetime(2026, 12, 17, 0, 17, tzinfo=timezone.utc).timestamp()
MAX_LIVE_SECONDS = 19 * 60
BODY_LIMIT = 2_500_000
WAIT_PER_SITE = 1.15
PACE = threading.Lock()
NEXT_REQUEST = 0.0
BOOKKEEPING = {"confirmed_at", "checked"}


class SourceProbe(Probe):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.observed = {}

    def get_items(self, asins, tag, max_age=None):
        answer = super().get_items(asins, tag, max_age=max_age)
        self.observed.update(((tag, key), item) for key, item in answer.items())
        return answer


class Node:
    def __init__(self, tag, attrs):
        self.tag, self.attrs = tag, attrs
        self.children = []
        self.text = []


class RenderedPage(HTMLParser):
    """Keep only the article's canonical URL and the marked engine-box DOM structure."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.roots = []
        self.stack = []
        self.canonicals = []
        self.excluded = []
        self.invalid = False

    def handle_starttag(self, name, pairs):
        data = dict(pairs)
        if self.excluded:
            if name in {"template", "noscript", "textarea"}:
                self.excluded.append(name)
            return
        if name in {"template", "noscript", "textarea"}:
            self.excluded.append(name)
            self.invalid |= bool(self.stack)
            return
        if name == "link" and "canonical" in (data.get("rel") or "").lower().split():
            self.canonicals.append(data.get("href"))
        marker = "data-ace-box" in data or "ace-quick-picks" in (data.get("class") or "").split()
        if not (self.stack or marker):
            return
        invalid = len(data) != len(pairs) or any(x.startswith("on") for x in data)
        invalid |= "hidden" in data or (data.get("aria-hidden") or "").lower() == "true"
        invalid |= bool(re.search(r"(?:display:\s*none|visibility:\s*hidden|opacity:\s*0(?:[;. ]|$))",
                                  re.sub(r"\s+", "", (data.get("style") or "").lower())))
        self.invalid |= invalid or (marker and bool(self.stack))
        if len(self.stack) > 12:
            raise ValueError("unexpected nested engine box")
        node = Node(name, data)
        if self.stack:
            self.stack[-1].children.append(node)
        else:
            self.roots.append(node)
        if name not in VOID:
            self.stack.append(node)

    def handle_endtag(self, name):
        if self.excluded:
            if name == self.excluded[-1]:
                self.excluded.pop()
            return
        if not self.stack:
            return
        if name != self.stack[-1].tag:
            self.invalid = True
        else:
            self.stack.pop()

    def handle_startendtag(self, name, pairs):
        self.handle_starttag(name, pairs)
        if name not in VOID:
            self.handle_endtag(name)

    def handle_data(self, data):
        if self.stack and not self.excluded:
            self.stack[-1].text.append(data)


def classify_render(html, canonical, asins, items):
    page = RenderedPage()
    page.feed(html)
    page.close()
    if page.canonicals != [canonical]:
        return "canonical missing or different"
    if page.invalid or page.stack or len(page.roots) != 1:
        return "box absent, duplicated or ambiguous"
    root, = page.roots
    if (root.tag != "div" or not root.attrs.get("data-ace-box")
            or "data-ace-fallback" in root.attrs or root.attrs.get("data-asins") != ",".join(asins)
            or [n.tag for n in root.children] != ["p", "p", "p", "ul"]):
        return "box layout, state or ASIN order differs"
    disclosure = "".join(root.children[2].text)
    if "As an Amazon Associate" not in disclosure or "qualifying purchases" not in disclosure:
        return "disclosure not identifiable"
    entries = root.children[-1].children
    if len(entries) != len(items) or any(node.tag != "li" for node in entries):
        return "product count differs"
    for entry, item in zip(entries, items):
        if [n.tag for n in entry.children] != ["a", "span"]:
            return "product layout differs"
        image_link, details = entry.children
        if ([n.tag for n in image_link.children] != ["img"]
                or [n.tag for n in details.children] not in (["span", "a"], ["span", "span", "a"])):
            return "link or name structure differs"
        img = image_link.children[0]
        name, cta = details.children[0], details.children[-1]
        if name.children or "".join(name.text).strip() != products.display_name(item):
            return "visible product name differs"
        if img.attrs.get("src") != item.image or img.attrs.get("alt") != products.display_name(item):
            return "rendered product image or alt differs"
        # Hold a different image that a responsive/lazy client may choose.
        for key in ("srcset", "data-srcset", "data-lazy-srcset", "data-original-set"):
            if key in img.attrs and (not img.attrs[key] or any(
                    not chunk.split() or chunk.split()[0] != item.image for chunk in img.attrs[key].split(","))):
                return "alternate product image differs"
        for key in ("data-src", "data-lazy-src", "data-original", "data-orig-file", "data-image"):
            if key in img.attrs and img.attrs[key] != item.image:
                return "alternate product image differs"
        if any(a.attrs.get("href") != item.url or any(key in a.attrs for key in ("data-href", "data-url", "ping"))
               or not {"sponsored","nofollow"} <= set((a.attrs.get("rel") or "").lower().split())
               for a in (image_link, cta)):
            return "live destination or sponsored attributes differ"
    return ""


def stale_header(headers, now):
    if (headers.get("cf-cache-status", "").upper() in {"STALE", "UPDATING"}
            or re.search(r"\b11[01]\b", headers.get("warning", ""))
            or headers.get("cf-mitigated", "").lower() == "challenge"):
        return True
    if any(w in {"user-agent", "cookie", "accept-language", "*"}
           for w in re.split(r"[\s,]+", headers.get("vary", "").lower())):
        return True
    try:
        # Without a coherent Date or Cache Age, do not infer representation freshness.
        stamp = parsedate_to_datetime(headers["date"]).timestamp()
        age = int(headers.get("age", "0"))
        if age < 0 or stamp > now + 120 or max(now - stamp, age) > 8 * 3600:
            return True
        if headers.get("cf-cache-status", "").upper() == "HIT" and "age" not in headers:
            return True
        max_age = re.search(r"(?:^|,)\s*s-maxage=(\d+)", headers.get("cache-control", ""))
        if not max_age:
            max_age = re.search(r"(?:^|,)\s*max-age=(\d+)", headers.get("cache-control", ""))
        return bool(age and max_age and age > int(max_age.group(1)))
    except (KeyError, ValueError, TypeError, OverflowError):
        return True


def safe_article_url(url, site):
    try:
        p = urlsplit(url)
        return bool(site in SITES and p.scheme == "https"
                    and p.netloc in {site, "www." + site}
                    and p.path.startswith("/") and p.path != "/"
                    and not (p.query or p.fragment)
                    and not any(ord(ch) < 33 or ch == "\\" for ch in url))
    except (TypeError, ValueError):
        return False


def row_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def guarded_update(snapshot, evidence, minimum, maximum):
    """No mutation unless the complete original per-URL record and the source time match."""
    patched = dict(snapshot)
    for url, info in evidence.items():
        rec = snapshot.get(url)
        if (not isinstance(rec, dict) or freshness._flagged(rec)
                or row_hash(rec) != info["previous_row_sha256"]):
            raise ValueError("missing, held or drifted row")
        at = info["confirmed_at"]
        dt = datetime.fromisoformat(at)
        if (not dt.tzinfo or not minimum <= dt.timestamp() <= maximum
                or dt.timestamp() <= products.confirmed_at(rec)):
            raise ValueError("unreliable or non-monotonic source timestamp")
        updated = {**rec, "confirmed_at": at, "checked": at[:10]}
        if {k for k in set(rec) | set(updated) if rec.get(k) != updated.get(k)} - BOOKKEEPING:
            raise ValueError("not a bookkeeping-only edit")
        patched[url] = updated
    return patched


def global_slot(deadline):
    global NEXT_REQUEST
    with PACE:
        now = time.monotonic()
        wait = max(0, NEXT_REQUEST - now)
        if now + wait >= deadline:
            return False
        if wait:
            time.sleep(wait)
        NEXT_REQUEST = time.monotonic() + 0.35
        return True


def check_site(site, entries, stop_at):
    evidence, counts, errors = {}, Counter(), 0
    with requests.Session() as session:
        session.trust_env = False
        session.headers.update({"User-Agent": "ACE-Include-Verification/1.0", "Accept": "text/html",
                                "Accept-Encoding": "gzip, deflate"})
        for url, rec, items, source_at in entries:
            if errors >= 3:
                counts["site access blocked or unreliable"] += 1
                continue
            if time.monotonic() >= stop_at:
                counts["read time budget"] += 1
                continue
            if not safe_article_url(url, site):
                counts["unexpected article URL"] += 1
                continue
            if not global_slot(stop_at):
                counts["read time budget"] += 1
                continue
            started = time.monotonic()
            counts["public GET attempted"] += 1
            try:
                with session.get(url, timeout=(5, 9), stream=True, allow_redirects=False) as response:
                    if response.status_code != 200:
                        counts["public status " + str(response.status_code)] += 1
                        errors = errors + 1 if response.status_code in {401,403,429,500,502,503,504} else 0
                        if response.status_code == 429:
                            errors = 3  # never retry a throttled host
                        continue
                    errors = 0
                    if stale_header(response.headers, time.time()):
                        counts["stale, ambiguous or variant cache"] += 1
                        continue
                    if (response.headers.get("content-type","").split(";",1)[0].strip().lower() != "text/html"
                            or "noindex" in response.headers.get("x-robots-tag","").lower()):
                        counts["non-eligible HTML response"] += 1
                        continue
                    buf = bytearray()
                    for chunk in response.iter_content(chunk_size=65536):
                        buf.extend(chunk)
                        if len(buf) > BODY_LIMIT or time.monotonic() - started > 15:
                            break
                    if len(buf) > BODY_LIMIT or time.monotonic() - started > 15:
                        counts["incomplete or oversized response"] += 1
                        continue
                    mime = response.headers.get("content-type","")
                    charset = requests.utils.get_encoding_from_headers(response.headers) if "charset=" in mime.lower() else "utf-8"
                    outcome = classify_render(buf.decode(charset or "utf-8"), url, rec["asins"], items)
                    if outcome:
                        counts[outcome] += 1
                        continue
                    evidence[url] = {"confirmed_at": source_at, "previous_row_sha256": row_hash(rec)}
            except requests.RequestException:
                errors += 1
                counts["public page request failed"] += 1
            except (ValueError, LookupError, TypeError, OverflowError):
                counts["public page parse failed"] += 1
            finally:
                pause = WAIT_PER_SITE - (time.monotonic() - started)
                if pause > 0:
                    time.sleep(pause)
    return evidence, counts


def main():
    directory = Path(os.environ["SNAPSHOT_DIR"])
    source_file = directory / "boxes.json"
    old = source_file.read_bytes()
    snapshot = products.load_registry(source_file)
    sha = os.environ["SNAPSHOT_SHA"]
    if re.fullmatch(r"[a-f0-9]{40}", sha) is None or not isinstance(snapshot, dict) or not snapshot:
        raise ValueError("invalid or empty snapshot")
    cfg = config.load(directory / "sites.yaml")
    if cfg.marketplace != "www.amazon.com":
        raise ValueError("unexpected marketplace")
    http = SourceReads()
    client = SourceProbe.from_env(marketplace=cfg.marketplace, cache_dir=None,
                                  session=http, min_interval=1.5, log=lambda _: None)
    if client is None:
        raise RuntimeError("no Amazon access")
    floor = time.time() - 1
    freshness.CHECK_AFTER = 0
    with tempfile.TemporaryDirectory() as work:
        temporary = Path(work) / "boxes.json"
        temporary.write_bytes(old)
        source = freshness.verify(cfg, client, registry=temporary, health=Path(work)/"health.json",
                                  max_batches=MAX_CATALOG, max_minutes=MAX_MINUTES, image_check=image_available)
        compared = products.load_registry(temporary)
    groups = defaultdict(list)
    for url, rec in sorted(snapshot.items()):
        updated = compared[url]
        if updated == rec:
            continue
        if not isinstance(rec, dict) or freshness._flagged(rec) or rec["site"] not in SITES:
            raise ValueError("unexpected refreshed row")
        partner = freshness._tag(cfg, url, rec)
        when = updated["confirmed_at"]
        items = [client.observed[partner, asin] for asin in rec["asins"]]
        groups[rec["site"]].append((url, rec, items, when))
    end = time.monotonic() + MAX_LIVE_SECONDS
    evidence, counts = {}, Counter()
    with ThreadPoolExecutor(max_workers=len(SITES)) as pool:
        futures = [pool.submit(check_site, domain, candidates, end) for domain, candidates in groups.items()]
        for future in futures:
            rows, summary = future.result()
            evidence.update(rows)
            counts.update(summary)
    now = time.time()
    patched = guarded_update(snapshot, evidence, floor, now)
    assert source_file.read_bytes() == old
    if len(evidence) != sum(snapshot[url] != row for url,row in patched.items()):
        raise ValueError("evidence and resulting rows disagree")
    remaining = sum(products.deadline_due(row, DEADLINE) for row in patched.values() if isinstance(row,dict))
    report = {
        "main_snapshot_sha": sha,
        "snapshot_sha256": hashlib.sha256(old).hexdigest(),
        "registry_rows": len(snapshot),
        "catalog_http_attempts": http.catalog,
        "eligible": source["candidates"],
        "source_matched": source["verified"],
        "source_reason_counts": source["reasons"],
        "public_get_attempted": counts["public GET attempted"],
        "public_hold_reasons": {k:v for k,v in sorted(counts.items()) if k != "public GET attempted"},
        "public_exact_and_source_verified": len(evidence),
        "main_rows_due_at_0217_athens_if_draft_approved_and_main_unchanged": remaining,
        "public_html_scope": "One canonical anonymous GET per eligible source-matched article; no alternate endpoints",
        "main_updated": False,
        "wordpress_updated": False,
    }
    out = Path(os.environ["EVIDENCE_DIR"])
    out.mkdir(exist_ok=True)
    (out/"report.json").write_text(json.dumps(report,indent=2,sort_keys=True)+"\n")
    (out/"evidence.json").write_text(json.dumps(
        {"main_commit": sha, "registry_sha256": report["snapshot_sha256"], "earliest_source_time": floor,
         "finished_at": now, "rows": evidence}, separators=(",",":"), sort_keys=True)+"\n")
    print(json.dumps(report,indent=2,sort_keys=True))
    return 0 if evidence else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as failure:
        print("Read-only verification failed:", type(failure).__name__)
        raise SystemExit(2) from None
