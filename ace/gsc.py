"""Search Console data through the official API: every page, its top queries, the daily trend,
and Google's own verdict on whether each page is indexed (URL Inspection).

Credentials and access: see ace/gcp.py. Files written per site, under data/gsc/<domain>/:

  pages.csv     page, clicks, impressions, position        last `days` days, every page
  queries.csv   page, query, clicks, impressions, position top queries per page
  daily.csv     date, clicks, impressions, position        last 90 days, whole site
  sitemaps.csv  path, last_submitted, last_downloaded, ...  the sitemaps Google holds for the property
  page_weekly.csv  page, week_start, clicks, impressions, position   page x ISO week, kept for lift (ace/weekly.py)
  meta.json     property, start, end, pulled, note, page_weekly {start, end}
  index.csv     url, inspected, verdict, coverage, ...     one row per inspected page (URL Inspection)
  index_history.csv  url, date, verdict, coverage          a row each time a page's verdict changes

The weekly series is one more search-analytics query per property and pull (dimensions page and
date, paged at 25,000 rows), well inside the per-property quota.

The API has no row cap that matters here (25,000 rows per request, paged). URL Inspection allows
2,000 inspections per property per day; `inspect` stays under that and refreshes the oldest first.
"""
from __future__ import annotations

import csv
import json
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote, urlsplit

from . import coord, gcp, safeio, weekly
from .config import norm_url

API = "https://www.googleapis.com/webmasters/v3"
INSPECT = "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect"
SCOPE = gcp.SEARCH_CONSOLE
PAGE_SIZE = 25000
LAG_DAYS = 3          # Search Console's final data trails by two to three days
TREND_DAYS = 90
QUERIES_PER_PAGE = 10
INSPECT_DAILY_CAP = 1900   # stay under the 2,000-per-property daily quota
INSPECT_REFRESH_DAYS = 7
INSPECT_WORKERS = 20       # per property; each call takes ~6 s, so about 3 a second
INSPECT_PER_MINUTE = 480   # hard cap on calls started per property per minute (Google allows 600)
INSPECT_SITE_WORKERS = 4   # properties inspected at once: the quotas are per property (project: 15,000 a minute)
INSPECT_MINUTE_WAITS = (20, 40)  # seconds to wait when Google says the per-minute quota is exceeded
INSPECT_SAVE_EVERY = 100   # write results as they come, so an interrupted run keeps its work
INSPECT_RETRY_PAUSE = 2.0  # seconds before retrying a 5xx, doubled on the second retry
WEEKLY_FIELDS = ["page", "week_start", "clicks", "impressions", "position"]
HISTORY_FIELDS = ["url", "date", "verdict", "coverage"]
INDEX_FIELDS = ["url", "inspected", "verdict", "coverage", "indexing_state", "robots_txt", "page_fetch",
                "google_canonical", "user_canonical", "last_crawl", "crawled_as"]


def authed_session():
    return gcp.session(SCOPE)


def list_properties(session) -> list[str]:
    resp = session.get(f"{API}/sites", timeout=60)
    resp.raise_for_status()
    return [e["siteUrl"] for e in resp.json().get("siteEntry", []) if e.get("permissionLevel") != "siteUnverifiedUser"]


def resolve_property(site, available: list[str]) -> str | None:
    """The Search Console property to use for a site: the configured one if the account can see it,
    else the domain property, else a URL-prefix property for the site's address."""
    host = site.domain.lower().removeprefix("www.")
    candidates = [site.gsc_property, f"sc-domain:{host}", f"https://{host}/", f"https://www.{host}/", f"http://{host}/", f"http://www.{host}/"]
    return next((c for c in candidates if c and c in available), None)


QUERY_TRIES = 3          # a read timeout, dropped connection, 429 or 5xx is retried; anything else fails at once
QUERY_RETRY_PAUSE = 5.0  # seconds before the first retry, doubled on the next


def _post(session, url: str, payload: dict, tries: int | None = None, pause: float | None = None, sleep=time.sleep):
    """POST with bounded retries: one slow answer from Google (a read timeout on 2026-12-02 lost
    gearuptofit.com's weekly series) should not cost a site its data until the next run."""
    import requests
    tries = QUERY_TRIES if tries is None else tries
    pause = QUERY_RETRY_PAUSE if pause is None else pause
    for attempt in range(tries):
        try:
            resp = session.post(url, json=payload, timeout=120)
        except (requests.Timeout, requests.ConnectionError):
            if attempt == tries - 1:
                raise
        else:
            if resp.status_code != 429 and resp.status_code < 500 or attempt == tries - 1:
                return resp
        sleep(pause * 2 ** attempt)
    raise AssertionError("unreachable")


def _query(session, prop: str, body: dict) -> list[dict]:
    url = f"{API}/sites/{quote(prop, safe='')}/searchAnalytics/query"
    rows, offset = [], 0
    while True:
        resp = _post(session, url, {**body, "rowLimit": PAGE_SIZE, "startRow": offset})
        resp.raise_for_status()
        batch = resp.json().get("rows", [])
        rows += batch
        if len(batch) < PAGE_SIZE:
            return rows
        offset += PAGE_SIZE


def query_pages(session, gsc_property: str, start: date, end: date) -> list[dict]:
    """[{page, clicks, impressions, position}] for every page with impressions in the range."""
    body = {"startDate": start.isoformat(), "endDate": end.isoformat(), "dimensions": ["page"], "type": "web"}
    rows = [{"page": r["keys"][0], "clicks": r["clicks"], "impressions": r["impressions"], "position": round(r["position"], 2)}
            for r in _query(session, gsc_property, body)]
    return sorted(rows, key=lambda r: (-r["clicks"], -r["impressions"], r["page"]))


def query_page_queries(session, gsc_property: str, start: date, end: date, per_page: int = QUERIES_PER_PAGE) -> list[dict]:
    """Top queries per page, by impressions. Google withholds rare queries, so these add up to less
    than the page totals."""
    body = {"startDate": start.isoformat(), "endDate": end.isoformat(), "dimensions": ["page", "query"], "type": "web"}
    by_page: dict[str, list[dict]] = {}
    for r in _query(session, gsc_property, body):
        by_page.setdefault(r["keys"][0], []).append(
            {"page": r["keys"][0], "query": r["keys"][1], "clicks": r["clicks"], "impressions": r["impressions"], "position": round(r["position"], 2)})
    out = []
    for rows in by_page.values():
        out += sorted(rows, key=lambda r: (-r["clicks"], -r["impressions"]))[:per_page]
    return out


def query_daily(session, gsc_property: str, start: date, end: date) -> list[dict]:
    body = {"startDate": start.isoformat(), "endDate": end.isoformat(), "dimensions": ["date"], "type": "web"}
    return sorted(({"date": r["keys"][0], "clicks": r["clicks"], "impressions": r["impressions"], "position": round(r["position"], 2)}
                   for r in _query(session, gsc_property, body)), key=lambda r: r["date"])


def query_page_weekly(session, gsc_property: str, start: date, end: date) -> list[dict]:
    """[{page, week_start, clicks, impressions, position}] per page and ISO week, from the daily
    page x date rows. `start` should be a Monday and `end` a Sunday, so every week is complete."""
    body = {"startDate": start.isoformat(), "endDate": end.isoformat(), "dimensions": ["page", "date"], "type": "web"}

    def day(r):
        try:
            return date.fromisoformat(r["keys"][1])
        except (IndexError, ValueError, TypeError):
            return None

    rows = [r for r in _query(session, gsc_property, body) if len(r.get("keys", [])) == 2 and "#" not in r["keys"][0]]
    return weekly.by_iso_week(rows, day, lambda r: r["keys"][0],
                              {"clicks": lambda r: r.get("clicks", 0), "impressions": lambda r: r.get("impressions", 0),
                               "position": lambda r: r.get("position", 0)}, start, end)


def list_sitemaps(session, prop: str) -> list[dict]:
    resp = session.get(f"{API}/sites/{quote(prop, safe='')}/sitemaps", timeout=60)
    resp.raise_for_status()
    out = []
    for m in resp.json().get("sitemap", []):
        web = sum(int(c.get("submitted", 0) or 0) for c in m.get("contents", []) if c.get("type") == "web")
        out.append({"path": m.get("path", ""), "last_submitted": (m.get("lastSubmitted") or "")[:10],
                    "last_downloaded": (m.get("lastDownloaded") or "")[:10], "pending": m.get("isPending", False),
                    "errors": int(m.get("errors", 0) or 0), "warnings": int(m.get("warnings", 0) or 0), "web_urls": web})
    return out


def _write(path: Path, fields: list[str], rows: list[dict]) -> None:
    safeio.write_csv(path, fields, rows)  # in one step: a cancelled run never leaves half a file


def pull(sites, days: int = 28, root: str | Path = "data/gsc", session=None, today: date | None = None, log=print) -> dict[str, str]:
    """Write pages, queries, daily trend and meta for every site. Returns {domain: property used}."""
    session = session or authed_session()
    today = today or date.today()
    end = today - timedelta(days=LAG_DAYS)
    start = end - timedelta(days=days - 1)
    try:
        available = list_properties(session)
    except Exception as exc:
        log(f"Search Console skipped: could not list properties ({exc})")
        return {}
    used = {}
    for site in sites:
        prop = resolve_property(site, available)
        if not prop:
            log(f"[{site.domain}] no Search Console property this account can read (add the service account as a user)")
            continue
        if site.gsc_property and prop != site.gsc_property:
            log(f"[{site.domain}] sites.yaml names {site.gsc_property}, which this account cannot see; using {prop}")
        try:
            pages = query_pages(session, prop, start, end)
            queries = query_page_queries(session, prop, start, end)
            daily = query_daily(session, prop, end - timedelta(days=TREND_DAYS - 1), end)
            sitemaps = list_sitemaps(session, prop)
        except Exception as exc:  # one failing property must not stop the rest
            log(f"[{site.domain}] Search Console pull failed: {exc}")
            continue
        folder = Path(root) / site.domain
        week_start, week_end = weekly.complete_iso_weeks(end)
        page_weekly = None
        try:  # the weekly series is for lift; failing it must not cost the rest of the pull
            page_weekly = query_page_weekly(session, prop, week_start, week_end)
        except Exception as exc:
            log(f"[{site.domain}] Search Console weekly page series failed: {exc}")
        covered = None
        if page_weekly is not None:
            weekly.merge(folder / weekly.FILE, WEEKLY_FIELDS, page_weekly, week_start, week_end)
            covered = weekly.coverage(folder / "meta.json", week_start, week_end)
        else:
            try:
                covered = json.loads((folder / "meta.json").read_text()).get("page_weekly")
            except (OSError, ValueError):
                covered = None
        _write(folder / "pages.csv", ["page", "clicks", "impressions", "position"], pages)
        _write(folder / "queries.csv", ["page", "query", "clicks", "impressions", "position"], queries)
        _write(folder / "daily.csv", ["date", "clicks", "impressions", "position"], daily)
        _write(folder / "sitemaps.csv", ["path", "last_submitted", "last_downloaded", "pending", "errors", "warnings", "web_urls"], sitemaps)
        safeio.write_text(folder / "meta.json", json.dumps({
            "property": prop, "start": start.isoformat(), "end": end.isoformat(), "pulled": today.isoformat(),
            "note": "Search Console API, every page with impressions",
            **({"page_weekly": covered} if covered else {}),
        }, indent=1))
        used[site.domain] = prop
        log(f"[{site.domain}] Search Console: {len(pages)} pages, {int(sum(p['clicks'] for p in pages))} clicks, "
            f"{int(sum(p['impressions'] for p in pages))} impressions ({start} to {end}) from {prop}")
    return used


# ---------- URL Inspection ----------

def _inspection_row(url: str, result: dict, today: date) -> dict:
    s = result.get("inspectionResult", {}).get("indexStatusResult", {})
    return {
        "url": url, "inspected": today.isoformat(), "verdict": s.get("verdict", ""), "coverage": s.get("coverageState", ""),
        "indexing_state": s.get("indexingState", ""), "robots_txt": s.get("robotsTxtState", ""), "page_fetch": s.get("pageFetchState", ""),
        "google_canonical": s.get("googleCanonical", ""), "user_canonical": s.get("userCanonical", ""),
        "last_crawl": (s.get("lastCrawlTime") or "")[:10], "crawled_as": s.get("crawledAs", ""),
    }


def load_index(domain: str, root: str | Path = "data/gsc") -> dict[str, dict]:
    """{normalised url: inspection row} from data/gsc/<domain>/index.csv."""
    path = Path(root) / domain / "index.csv"
    if not path.exists():
        return {}
    with path.open(newline="") as f:
        return {norm_url(r["url"]): r for r in csv.DictReader(f)}


def load_index_history(domain: str, root: str | Path = "data/gsc") -> dict[str, list[dict]]:
    """{normalised url: [{date, verdict, coverage}, ...] oldest first} from index_history.csv."""
    path = Path(root) / domain / "index_history.csv"
    out: dict[str, list[dict]] = {}
    if not path.exists():
        return out
    with path.open(newline="") as f:
        for r in csv.DictReader(f):
            out.setdefault(norm_url(r.get("url", "")), []).append(r)
    for rows in out.values():
        rows.sort(key=lambda r: r.get("date", ""))
    return out


def load_last_crawl(domain: str, root: str | Path = "data/gsc") -> dict[str, str]:
    """{normalised url: day (YYYY-MM-DD) Google last crawled it} from the latest URL inspection
    (index.csv). Pages never inspected, or with no crawl date, are left out."""
    path = Path(root) / domain / "index.csv"
    out: dict[str, str] = {}
    if not path.exists():
        return out
    with path.open(newline="") as f:
        for r in csv.DictReader(f):
            day = (r.get("last_crawl") or "")[:10]
            if len(day) == 10 and day[4] == "-":
                out[norm_url(r.get("url", ""))] = day
    return out


def record_index_history(path: Path, rows) -> int:
    """Append a row for each page whose verdict differs from the last one recorded (the first verdict
    seen for a page counts as a change). Rows are {url, inspected, verdict, coverage}; ERROR and empty
    verdicts are not verdicts and are skipped, as are rows older than the page's last entry. Returns
    how many rows were added."""
    path = Path(path)
    last: dict[str, dict] = {}
    if path.exists():
        with path.open(newline="") as f:
            for r in csv.DictReader(f):
                key = norm_url(r.get("url", ""))
                if key not in last or r.get("date", "") >= last[key].get("date", ""):
                    last[key] = r
    added = []
    for r in sorted(rows, key=lambda r: r.get("inspected", "")):
        verdict, day = r.get("verdict", ""), r.get("inspected", "")
        if verdict in ("", "ERROR") or not day:
            continue
        key = norm_url(r["url"])
        prev = last.get(key)
        if prev and (day < prev.get("date", "") or prev.get("verdict") == verdict):
            continue
        entry = {"url": r["url"], "date": day, "verdict": verdict, "coverage": r.get("coverage", "")}
        last[key] = entry
        added.append(entry)
    if added:
        new = not path.exists() or path.stat().st_size == 0
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=HISTORY_FIELDS, extrasaction="ignore")
            if new:
                w.writeheader()
            w.writerows(added)
    return len(added)


def inspect(site_urls, root: str | Path = "data/gsc", session_factory=None, today: date | None = None,
            refresh_days: int = INSPECT_REFRESH_DAYS, cap: int = INSPECT_DAILY_CAP, workers: int = INSPECT_WORKERS,
            log=print, site_workers: int = INSPECT_SITE_WORKERS, sibling_rows=None) -> dict[str, int]:
    """Ask Google whether each page is indexed. `sibling_rows(domain)`: another engine's newer
    inspections to take instead of inspecting again (the CLI passes coord.sibling_index). `site_urls` is a list of (Site, URLs), most important URLs first.

    Pages inspected within `refresh_days` are skipped, so repeated runs spread the daily quota.
    Up to `site_workers` properties are inspected at once (quotas are per property), each with
    `workers` calls in flight and never more than INSPECT_PER_MINUTE calls started a minute.
    Results are merged into data/gsc/<domain>/index.csv, and each change of a page's verdict is
    appended to index_history.csv (so a page that drops out of the index after an edit shows up in
    ace/lift.py). Returns {domain: pages inspected now}."""
    today = today or date.today()
    pool = gcp.PerThread(SCOPE, factory=session_factory) if session_factory or gcp.available() else None
    if pool is None:
        raise SystemExit("No Google service account: set GSC_SERVICE_ACCOUNT_JSON (see ace/gcp.py).")
    try:
        available = list_properties(pool.get())
    except Exception as exc:
        log(f"URL inspection skipped: could not list Search Console properties ({exc})")
        return {}
    pairs = list(site_urls.items() if isinstance(site_urls, dict) else site_urls)

    def site_run(pair) -> dict[str, int]:
        site, urls = pair
        try:
            return _inspect_site(site, urls, available, root, pool, today, refresh_days, cap, workers, log, sibling_rows)
        except Exception as exc:  # one site failing must not stop the others
            log(f"[{site.domain}] URL inspection failed: {exc}")
            return {}

    # Each property has its own quota and its own files, so properties run side by side; the longest
    # lists start first so the run ends when the biggest site does. Results keep the given order.
    order = sorted(range(len(pairs)), key=lambda i: -len(pairs[i][1]))
    results: dict[int, dict[str, int]] = {}
    with ThreadPoolExecutor(max(1, min(site_workers, len(pairs) or 1))) as ex:
        for i, res in zip(order, ex.map(site_run, [pairs[i] for i in order])):
            results[i] = res
    done: dict[str, int] = {}
    for i in range(len(pairs)):
        done.update(results.get(i, {}))
    return done


class _Pace:
    """At most `per_minute` calls started in any 60 seconds, across the threads sharing it. Calls
    below that rate never wait."""

    def __init__(self, per_minute: int, clock=time.monotonic, sleep=time.sleep):
        self.per_minute, self.clock, self.sleep = per_minute, clock, sleep
        self.lock, self.starts = threading.Lock(), deque()

    def wait(self) -> None:
        if not self.per_minute:
            return
        while True:
            with self.lock:
                now = self.clock()
                while self.starts and now - self.starts[0] >= 60:
                    self.starts.popleft()
                if len(self.starts) < self.per_minute:
                    self.starts.append(now)
                    return
                pause = 60 - (now - self.starts[0])
            self.sleep(max(pause, 0.01))


def _per_minute(resp) -> bool:
    """Whether a 429 names the per-minute quota (as opposed to the per-day one)."""
    try:
        return "per minute" in (resp.text or "").lower()
    except Exception:
        return False


def _inspect_site(site, urls, available, root, pool, today, refresh_days, cap, workers, log, sibling_rows=None) -> dict[str, int]:
    """Inspect one site's URLs; see `inspect`."""
    done: dict[str, int] = {}
    prop = resolve_property(site, available)
    if not prop:
        log(f"[{site.domain}] URL inspection skipped: no Search Console property")
        return done
    known = load_index(site.domain, root)
    history = Path(root) / site.domain / "index_history.csv"
    record_index_history(history, known.values())  # a first history starts from the verdicts already known
    # Inspections the AEO engine made after ours count as ours: no second call on the same quota (ace/coord.py)
    sibling = [] if sibling_rows is None else sibling_rows(site.domain)
    merged = coord.merge_index(known, sibling, INDEX_FIELDS)
    if merged:
        _write(Path(root) / site.domain / "index.csv", INDEX_FIELDS, sorted(known.values(), key=lambda r: r["url"]))
        record_index_history(history, [known[norm_url(r["url"])] for r in sibling if norm_url(r["url"]) in known])
        log(f"[{site.domain}] URL inspection: {merged} newer verdicts taken from the AEO engine's inspections")

    def fresh(url: str) -> bool:
        row = known.get(norm_url(url))
        if not row or row.get("verdict") == "ERROR":
            return False
        try:
            return (today - date.fromisoformat(row.get("inspected", ""))).days < refresh_days
        except ValueError:
            return False

    todo = [u for u in dict.fromkeys(urls) if not fresh(u)]
    # a URL-prefix property only accepts URLs under its own prefix
    if not prop.startswith("sc-domain:"):
        todo = [u for u in todo if u.startswith(prop) or urlsplit(u).netloc == urlsplit(prop).netloc]
    todo = todo[:cap]
    if not todo:
        log(f"[{site.domain}] URL inspection: all {len(known)} pages checked within {refresh_days} days")
        return done
    stop = {"quota": False}
    pace = _Pace(INSPECT_PER_MINUTE)

    def one(url):
        if stop["quota"]:
            return None
        minute_waits = list(INSPECT_MINUTE_WAITS)
        attempt = 0
        while attempt < 3:
            if stop["quota"]:
                return None
            pace.wait()
            try:
                resp = pool.get().post(INSPECT, json={"inspectionUrl": url, "siteUrl": prop}, timeout=90)
            except Exception:  # timeouts, dropped connections, token refresh: retry, then skip this URL
                attempt += 1
                if attempt < 3:
                    continue
                return None
            if resp.status_code == 429:
                # "per minute" is a burst limit that clears by itself: wait and try again. Anything
                # else is the daily quota: stop this property for the run.
                if _per_minute(resp) and minute_waits:
                    time.sleep(minute_waits.pop(0))
                    continue
                stop["quota"] = True
                return None
            attempt += 1
            if resp.status_code >= 500 and attempt < 3:
                time.sleep(INSPECT_RETRY_PAUSE * 2 ** (attempt - 1))  # a short 5xx spike: give it a moment
                continue
            if not resp.ok:
                return {"url": url, "inspected": today.isoformat(), "verdict": "ERROR", "coverage": f"HTTP {resp.status_code}"}
            try:
                return _inspection_row(url, resp.json(), today)
            except ValueError:
                return None
        return None

    results, errors = [], 0
    path = Path(root) / site.domain / "index.csv"
    with ThreadPoolExecutor(workers) as ex:
        for r in ex.map(one, todo):
            if not r:
                continue
            results.append(r)
            if r["verdict"] == "ERROR":
                errors += 1
                if known.get(norm_url(r["url"]), {}).get("verdict", "") not in ("", "ERROR"):
                    continue  # a failed inspection says nothing new: keep the page's last real verdict
            known[norm_url(r["url"])] = r
            if len(results) % INSPECT_SAVE_EVERY == 0:
                _write(path, INDEX_FIELDS, sorted(known.values(), key=lambda x: x["url"]))
                log(f"[{site.domain}] URL inspection: {len(results)} of {len(todo)} checked")
    _write(path, INDEX_FIELDS, sorted(known.values(), key=lambda r: r["url"]))
    changed = record_index_history(history, results)
    done[site.domain] = len(results)
    indexed = sum(1 for r in known.values() if r.get("verdict") == "PASS")
    log(f"[{site.domain}] URL inspection: {len(results)} pages checked now; {indexed} of {len(known)} known pages are in Google's index"
        + (f"; {changed} verdict change(s) recorded" if changed else "")
        + (f"; {errors} inspection(s) failed, last known verdicts kept" if errors else "")
        + (" (daily quota reached, the rest next run)" if stop["quota"] else ""))
    return done
