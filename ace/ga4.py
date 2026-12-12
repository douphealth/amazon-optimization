"""Google Analytics 4 through the Data API, with the same service account as Search Console
(see ace/gcp.py). No third-party connector and no row cap that matters here.

Which property: each run reads the Analytics tag(s) the site's homepage actually loads (G-... IDs)
and looks them up among the properties the service account can read. A property whose tag is on the
site comes first; then the ones listed under ga4_properties in sites.yaml. The first that records
visits for the site's own hostname is used, so visits are never counted twice. When the live tag
belongs to a property the account cannot read, meta.json says so, with the tag ID to look for.

Files written per site, under data/ga4/<domain>/:

  sessions.csv        page, sessions, engaged_sessions   organic-search sessions by landing page
  amazon_clicks.csv   page, amazon_clicks                outbound clicks to Amazon, by page
  sources.csv         source, medium, channel, sessions, engaged_sessions
  daily.csv           date, sessions, engaged_sessions, organic_sessions, amazon_clicks (outbound Amazon clicks that day)
  page_weekly.csv     page, week_start, amazon_clicks, sessions   page x ISO week, kept for lift (ace/weekly.py);
                      sessions are organic-search sessions by landing page, as in sessions.csv
  meta.json           property, start, end, pulled, totals, notes and page_weekly {start, end}

Amazon clicks are GA4's `click` events (enhanced measurement, outbound links) whose link domain is
an Amazon or amzn.to address. `ace ga4-audit` (ace/ga4audit.py) checks per site whether those events
can arrive at all and how they relate to the sites' own affiliate_click events.
"""
from __future__ import annotations

import csv
import json
import re
from datetime import date, timedelta
from pathlib import Path

import requests

from . import gcp, safeio, weekly

API = "https://analyticsdata.googleapis.com/v1beta/properties/{pid}:runReport"
SCOPE = gcp.ANALYTICS
PAGE_SIZE = 100000
# GA4's FULL_REGEXP must match the WHOLE value (RE2), so subdomains are spelled out, not anchored with
# (^|\.): "www.amazon.com" must match. Local checks use re.fullmatch with the same pattern (amazon_host).
AMAZON_LINK = r"([a-z0-9-]+\.)*(amazon\.[a-z]{2,3}(\.[a-z]{2})?|amzn\.(to|eu|asia))"
# The sites' own affiliate-click events and the parameter each one carries the destination host in:
# frenchyfab.com sends ff_affiliate_click with link_domain (GA4's Link domain dimension), the others
# affiliate_click with an affiliate_host custom dimension.
AFFILIATE_EVENTS = {"affiliate_click": "customEvent:affiliate_host", "ff_affiliate_click": "linkDomain"}


def amazon_host(value: str) -> bool:
    """Whether a link domain is Amazon's, judged exactly as GA4's FULL_REGEXP filter judges it."""
    return bool(re.fullmatch(AMAZON_LINK, (value or "").strip().lower()))


ADMIN = "https://analyticsadmin.googleapis.com/v1beta"
TAG = re.compile(r"\b(G-[A-Z0-9]{6,12})\b")
GTM = re.compile(r"\b(GTM-[A-Z0-9]{4,10})\b")
GOOGLE_TAG = re.compile(r"\b(GT-[A-Z0-9]{5,12})\b|googletagmanager\.com/gtag/js")  # a Google tag of some kind is present
CHALLENGE = re.compile(r"cdn-cgi/challenge-platform|Just a moment\.\.\.|cf-chl-|Attention Required!|wordfence", re.I)
BROWSER = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"


def readable_streams(session) -> tuple[dict[str, str], bool]:
    """({measurement ID: property ID} for every web stream the service account can read, complete).
    `complete` is False when some property's streams could not be listed; a tag missing from the map
    then proves nothing."""
    out, token, complete = {}, None, True
    while True:
        resp = session.get(f"{ADMIN}/accountSummaries", params={"pageSize": 200, **({"pageToken": token} if token else {})}, timeout=60)
        resp.raise_for_status()
        j = resp.json()
        for account in j.get("accountSummaries", []):
            for prop in account.get("propertySummaries", []):
                pid = prop["property"].split("/")[-1]
                streams = session.get(f"{ADMIN}/properties/{pid}/dataStreams", params={"pageSize": 200}, timeout=60)
                if not streams.ok:
                    complete = False
                    continue
                for s in streams.json().get("dataStreams", []):
                    mid = s.get("webStreamData", {}).get("measurementId")
                    if mid:
                        out[mid] = pid
        token = j.get("nextPageToken")
        if not token:
            return out, complete


DATA_SCRIPT = re.compile(r"data:(?:text|application)/(?:javascript|x-javascript|ecmascript);base64,([A-Za-z0-9+/=]{8,})", re.I)


def with_inline_scripts(html: str) -> str:
    """The HTML plus the decoded text of its base64 `data:` scripts. Optimisers (LiteSpeed's "load
    JS deferred", WP Rocket) move inline scripts such as the gtag config into data: URIs, where the
    tag ID is not readable as text (affiliatemarketingforsuccess.com, 2026-12-09)."""
    import base64
    extra = []
    for blob in DATA_SCRIPT.findall(html or "")[:200]:
        try:
            extra.append(base64.b64decode(blob + "=" * (-len(blob) % 4)).decode("utf-8", "replace"))
        except ValueError:
            continue
    return html + ("\n" + "\n".join(extra) if extra else "")


def live_tags(domain: str, get=requests.get) -> dict:
    """The Analytics tag IDs and Tag Manager containers on the site's homepage."""
    try:
        resp = get(f"https://{domain}/", headers={"User-Agent": BROWSER}, timeout=40)
        html = resp.text
    except requests.RequestException:
        return {"checked": False, "ga": [], "gtm": [], "other": False}
    # Only a normal page proves anything: a firewall challenge or an error page has no tags either.
    if getattr(resp, "status_code", 200) != 200 or CHALLENGE.search(html[:20000]):
        return {"checked": False, "ga": [], "gtm": [], "other": False}
    html = with_inline_scripts(html)
    return {"checked": True, "ga": sorted(set(TAG.findall(html))), "gtm": sorted(set(GTM.findall(html))),
            "other": bool(GOOGLE_TAG.search(html))}


def _report(session, pid: str, body: dict) -> list[list[str]]:
    rows, offset = [], 0
    while True:
        resp = session.post(API.format(pid=pid), json={**body, "limit": PAGE_SIZE, "offset": offset}, timeout=120)
        if resp.status_code == 403:
            raise PermissionError(f"no access to property {pid} (add the service account as a Viewer)")
        resp.raise_for_status()
        j = resp.json()
        batch = [[d["value"] for d in r.get("dimensionValues", [])] + [m["value"] for m in r.get("metricValues", [])] for r in j.get("rows", [])]
        rows += batch
        offset += len(batch)
        if not batch or offset >= int(j.get("rowCount", 0)):
            return rows


def _host_filter(domain: str) -> dict:
    host = domain.lower().removeprefix("www.")
    return {"filter": {"fieldName": "hostName", "inListFilter": {"values": [host, f"www.{host}"]}}}


def _and(*filters) -> dict:
    return {"andGroup": {"expressions": list(filters)}}


def _write(path: Path, fields: list[str], rows: list[dict]) -> None:
    safeio.write_csv(path, fields, rows)  # in one step: a cancelled run never leaves half a file


def _page(path: str) -> str:
    """A landing page or page path as the engine expects it: /path/ with a trailing slash."""
    path = (path or "").split("?")[0].strip()
    if not path.startswith("/"):
        return ""
    return path if path.endswith("/") or "." in path.rsplit("/", 1)[-1] else path + "/"


WEEKLY_FIELDS = ["page", "week_start", "amazon_clicks", "sessions"]


def _ga_date(value: str) -> date | None:
    """GA4's "20261120" as a date; None for anything else."""
    try:
        return date(int(value[:4]), int(value[4:6]), int(value[6:8])) if len(value) == 8 and value.isdigit() else None
    except ValueError:
        return None


def _amazon_click_filter(host: dict) -> dict:
    """Outbound clicks to Amazon on the site: GA4 `click` events whose link domain is Amazon's."""
    return _and(host, {"filter": {"fieldName": "eventName", "stringFilter": {"value": "click"}}},
                {"filter": {"fieldName": "linkDomain", "stringFilter": {"matchType": "FULL_REGEXP", "value": AMAZON_LINK}}})


def _affiliate_amazon(session, pid: str, host: dict, dims: list[dict], dr: list[dict]) -> list[list[str]]:
    """The site's own affiliate-click events (AFFILIATE_EVENTS) whose destination host is Amazon's, by
    `dims`; per key the larger of the event names' counts, so a click never counts twice. A property without an event's
    custom dimension registered answers 400 for that event: no rows from it, not an error."""
    merged: dict[tuple, int] = {}
    keys = len(dims)
    for event, field in AFFILIATE_EVENTS.items():
        flt = _and(host, {"filter": {"fieldName": "eventName", "stringFilter": {"value": event}}},
                   {"filter": {"fieldName": field, "stringFilter": {"matchType": "FULL_REGEXP", "value": AMAZON_LINK}}})
        try:
            rows = _report(session, pid, {"dateRanges": dr, "dimensions": dims, "metrics": [{"name": "eventCount"}],
                                          "dimensionFilter": flt})
        except requests.HTTPError as exc:
            if getattr(exc.response, "status_code", None) == 400:
                continue
            raise
        for row in rows:  # per key the larger count: a click one script reports under both names counts once
            k = tuple(row[:keys])
            merged[k] = max(merged.get(k, 0), int(float(row[-1])))
    return [[*k, str(v)] for k, v in merged.items()]


def _max_merge(a: list[list[str]], b: list[list[str]], keys: int) -> list[list[str]]:
    """Per key (the first `keys` values), the larger count: a click both the Google tag and the site's
    own script record is one click, never two."""
    out: dict[tuple, int] = {}
    for rows in (a, b):
        best: dict[tuple, int] = {}
        for r in rows:
            if len(r) > keys:
                try:
                    best[tuple(r[:keys])] = best.get(tuple(r[:keys]), 0) + int(float(r[keys]))
                except ValueError:
                    continue
        for k, n in best.items():
            out[k] = max(out.get(k, 0), n)
    return [[*k, str(n)] for k, n in out.items()]


def _organic() -> dict:
    return {"filter": {"fieldName": "sessionDefaultChannelGroup", "stringFilter": {"value": "Organic Search"}}}


def pull_page_weekly(session, pid: str, domain: str, start: date, end: date) -> list[dict]:
    """[{page, week_start, amazon_clicks, sessions}] per page and ISO week, from two page x date
    reports (the same Amazon click events and organic landing sessions as the 28-day files)."""
    dr = [{"startDate": start.isoformat(), "endDate": end.isoformat()}]
    host = _host_filter(domain)
    dims = [{"name": "pagePath"}, {"name": "date"}]
    clicks = _max_merge(_report(session, pid, {"dateRanges": dr, "dimensions": dims, "metrics": [{"name": "eventCount"}],
                                               "dimensionFilter": _amazon_click_filter(host)}),
                        _affiliate_amazon(session, pid, host, dims, dr), 2)
    landing = _report(session, pid, {"dateRanges": dr, "dimensions": [{"name": "landingPage"}, {"name": "date"}],
                                     "metrics": [{"name": "sessions"}], "dimensionFilter": _and(host, _organic())})

    def num(v):
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return 0

    rows = [{"page": _page(r[0]), "day": _ga_date(r[1]), "amazon_clicks": num(r[2]), "sessions": 0} for r in clicks if len(r) >= 3]
    rows += [{"page": _page(r[0]), "day": _ga_date(r[1]), "amazon_clicks": 0, "sessions": num(r[2])} for r in landing if len(r) >= 3]
    return weekly.by_iso_week(rows, lambda r: r["day"], lambda r: r["page"],
                              {"amazon_clicks": lambda r: r["amazon_clicks"], "sessions": lambda r: r["sessions"]}, start, end)


def pull_property(session, pid: str, domain: str, start: date, end: date) -> dict:
    dr = [{"startDate": start.isoformat(), "endDate": end.isoformat()}]
    host = _host_filter(domain)
    organic = _organic()
    landing = _report(session, pid, {"dateRanges": dr, "dimensions": [{"name": "landingPage"}],
                                     "metrics": [{"name": "sessions"}, {"name": "engagedSessions"}], "dimensionFilter": _and(host, organic)})
    clicks = _max_merge(_report(session, pid, {"dateRanges": dr, "dimensions": [{"name": "pagePath"}], "metrics": [{"name": "eventCount"}],
                                               "dimensionFilter": _amazon_click_filter(host)}),
                        _affiliate_amazon(session, pid, host, [{"name": "pagePath"}], dr), 1)
    sources = _report(session, pid, {"dateRanges": dr, "dimensions": [{"name": "sessionSource"}, {"name": "sessionMedium"}, {"name": "sessionDefaultChannelGroup"}],
                                     "metrics": [{"name": "sessions"}, {"name": "engagedSessions"}], "dimensionFilter": host})
    daily = _report(session, pid, {"dateRanges": [{"startDate": (end - timedelta(days=89)).isoformat(), "endDate": end.isoformat()}],
                                   "dimensions": [{"name": "date"}, {"name": "sessionDefaultChannelGroup"}],
                                   "metrics": [{"name": "sessions"}, {"name": "engagedSessions"}], "dimensionFilter": host})
    # Outbound Amazon clicks per day over the same 90 days, so they can be set against an Associates
    # report's exact period (ace/reconcile.py). The site's own affiliate_click events count, never twice.
    daily_dr = [{"startDate": (end - timedelta(days=89)).isoformat(), "endDate": end.isoformat()}]
    daily_clicks = _max_merge(_report(session, pid, {"dateRanges": daily_dr, "dimensions": [{"name": "date"}],
                                                     "metrics": [{"name": "eventCount"}], "dimensionFilter": _amazon_click_filter(host)}),
                              _affiliate_amazon(session, pid, host, [{"name": "date"}], daily_dr), 1)
    # Session counts are estimates that do not add up across rows, so totals come from GA4 itself.
    def total(extra=None):
        rows = _report(session, pid, {"dateRanges": dr, "metrics": [{"name": "sessions"}, {"name": "engagedSessions"}],
                                      "dimensionFilter": _and(host, extra) if extra else host})
        return (int(rows[0][0]), int(rows[0][1])) if rows else (0, 0)
    sessions_total, engaged_total = total()
    # The sites' own affiliate_click events (all networks), counted so a site that tracks clicks this way
    # is not read as "not measured". Those whose `affiliate_host` dimension is Amazon's are Amazon clicks above.
    affiliate_rows = _report(session, pid, {"dateRanges": dr, "metrics": [{"name": "eventCount"}],
                                            "dimensionFilter": _and(host, {"filter": {"fieldName": "eventName", "inListFilter": {"values": sorted(AFFILIATE_EVENTS)}}})})
    affiliate_events = int(affiliate_rows[0][0]) if affiliate_rows else 0
    # Every outbound `click` event, any domain: zero means the stream records no outbound clicks at all
    # (enhanced measurement off, a tag that loads late), so a zero Amazon count is not a measurement.
    click_rows = _report(session, pid, {"dateRanges": dr, "metrics": [{"name": "eventCount"}],
                                        "dimensionFilter": _and(host, {"filter": {"fieldName": "eventName", "stringFilter": {"value": "click"}}})})
    click_events = int(click_rows[0][0]) if click_rows else 0
    organic_total = total(organic)[0]
    by_day: dict[str, dict] = {}
    for d, channel, s, e in daily:
        row = by_day.setdefault(d, {"date": f"{d[:4]}-{d[4:6]}-{d[6:]}", "sessions": 0, "engaged_sessions": 0, "organic_sessions": 0})
        row["sessions"] += int(s)
        row["engaged_sessions"] += int(e)
        if channel == "Organic Search":
            row["organic_sessions"] += int(s)
    for d, n in daily_clicks:
        row = by_day.setdefault(d, {"date": f"{d[:4]}-{d[4:6]}-{d[6:]}", "sessions": 0, "engaged_sessions": 0, "organic_sessions": 0})
        row["amazon_clicks"] = row.get("amazon_clicks", 0) + int(n)
    for row in by_day.values():
        row.setdefault("amazon_clicks", 0)  # the query ran: a day without a click event is a measured 0
    merged: dict[str, dict] = {}
    for path, s, e in landing:
        page = _page(path)
        if page:
            m = merged.setdefault(page, {"page": page, "sessions": 0, "engaged_sessions": 0})
            m["sessions"] += int(s)
            m["engaged_sessions"] += int(e)
    amazon: dict[str, int] = {}
    for path, n in clicks:
        page = _page(path)
        if page:
            amazon[page] = amazon.get(page, 0) + int(n)
    return {
        "sessions": sorted(merged.values(), key=lambda r: -r["sessions"]),
        "amazon_clicks": sorted(({"page": k, "amazon_clicks": v} for k, v in amazon.items()), key=lambda r: -r["amazon_clicks"]),
        "sources": sorted(({"source": s, "medium": m, "channel": c, "sessions": int(n), "engaged_sessions": int(e)} for s, m, c, n, e in sources),
                          key=lambda r: -r["sessions"]),
        "daily": sorted(by_day.values(), key=lambda r: r["date"]),
        "totals": {"sessions": sessions_total, "engaged_sessions": engaged_total, "organic_sessions": organic_total,
                   "affiliate_click_events": affiliate_events, "click_events": click_events},
    }


def pull(sites, days: int = 28, root: str | Path = "data/ga4", session=None, today: date | None = None, log=print,
         get=requests.get) -> dict[str, dict]:
    session = session or gcp.session(SCOPE)
    today = today or date.today()
    try:
        streams, complete = readable_streams(session)
    except Exception as exc:
        log(f"Analytics: could not list readable properties ({exc}); using sites.yaml only")
        streams, complete = {}, False
    account = (gcp.service_account_info() or {}).get("client_email", "")
    end = today - timedelta(days=2)  # GA4 is still processing yesterday; its numbers would move after the pull
    start = end - timedelta(days=days - 1)
    out = {}
    for site in sites:
        configured = [str(p) for p in (getattr(site, "ga4_properties", None) or [])]
        tags = live_tags(site.domain, get=get)
        tagged = [streams[m] for m in tags["ga"] if m in streams]
        # Only claim "unreadable" when the list of readable properties is known to be complete.
        unreadable = [m for m in tags["ga"] if m not in streams] if complete else []
        props = list(dict.fromkeys(tagged + configured))
        folder = Path(root) / site.domain
        if not props and not unreadable:
            continue
        chosen, notes, data, errored = None, [], None, False
        if tags["checked"] and not tags["ga"] and not tags["gtm"] and not tags.get("other"):
            notes.append("no Google Analytics tag in the homepage HTML (a script-loaded tag would not show)")
        if not complete and tags["ga"] and not tagged:
            notes.append("could not check which property the site's tag belongs to")
        for m in unreadable:
            notes.append(f"the site's tag {m} belongs to a property this service account cannot read")
        for pid in props:
            try:
                result = pull_property(session, pid, site.domain, start, end)
            except PermissionError as exc:
                notes.append(str(exc))
                errored = True
                continue
            except Exception as exc:
                notes.append(f"property {pid}: {exc}")
                errored = True
                continue
            if result["totals"]["sessions"]:
                chosen, data = pid, result
                break
            notes.append(f"property {pid} recorded no visits for {site.domain}")
            data = data or result
            chosen = chosen or pid
        if errored and data is not None and not data["totals"]["sessions"]:
            # One property raised and the rest answered with no visits: the empty answer (often an old property)
            # must not stand in for the one that failed, or it would overwrite the CSVs and wipe page_weekly.
            data = chosen = None
        if data is None:
            # props left but data None: a property raised (no access, a 5xx, a timeout) and none had visits. That is a failed
            # pull, not a site without visits, and the last good meta.json stays: its 'pulled' date still dates
            # the CSVs beside it, so the data shows as stale instead of fresh.
            failed = bool(props)
            log(f"[{site.domain}] Analytics pull failed: {'; '.join(notes)}" if failed
                else f"[{site.domain}] Analytics: nothing readable ({'; '.join(notes)})")
            out[site.domain] = {"property": None, "sessions": 0, "notes": notes, "tags": tags, **({"failed": True} if failed else {})}
            if failed and (folder / "meta.json").exists():
                continue
            (folder / "meta.json").parent.mkdir(parents=True, exist_ok=True)
            safeio.write_text(folder / "meta.json", json.dumps({"property": None, "tags": tags, "unreadable_tags": unreadable, "service_account": account,
                                                          "start": start.isoformat(), "end": end.isoformat(), "pulled": today.isoformat(),
                                                          "notes": notes, "sessions": 0}, indent=1))
            continue
        _write(folder / "sessions.csv", ["page", "sessions", "engaged_sessions"], data["sessions"])
        _write(folder / "amazon_clicks.csv", ["page", "amazon_clicks"], data["amazon_clicks"])
        _write(folder / "sources.csv", ["source", "medium", "channel", "sessions", "engaged_sessions"], data["sources"])
        _write(folder / "daily.csv", ["date", "sessions", "engaged_sessions", "organic_sessions", "amazon_clicks"], data["daily"])
        total, organic = data["totals"]["sessions"], data["totals"]["organic_sessions"]
        meta = {"property": chosen, "tags": tags, "unreadable_tags": unreadable, "service_account": account,
                "start": start.isoformat(), "end": end.isoformat(), "pulled": today.isoformat(),
                "sessions": total, "organic_sessions": organic, "engaged_sessions": data["totals"]["engaged_sessions"],
                "amazon_clicks": sum(r["amazon_clicks"] for r in data["amazon_clicks"]),
                "affiliate_click_events": data["totals"].get("affiliate_click_events", 0),
                "click_events": data["totals"].get("click_events"), "notes": notes,
                "note": "Google Analytics Data API. Totals are GA4's own; rows are estimates and may not add up to them. "
                        "Sessions by landing page are organic search only."}
        week_start, week_end = weekly.complete_iso_weeks(end)
        try:  # the weekly series is for lift; failing it must not cost the rest
            rows = pull_page_weekly(session, chosen, site.domain, week_start, week_end)
        except Exception as exc:
            log(f"[{site.domain}] Analytics weekly page series failed: {exc}")
            old = load_meta(site.domain, root) or {}
            if old.get("page_weekly"):
                meta["page_weekly"] = old["page_weekly"]
        else:
            weekly.merge(folder / weekly.FILE, WEEKLY_FIELDS, rows, week_start, week_end)
            meta["page_weekly"] = weekly.coverage(folder / "meta.json", week_start, week_end)
        safeio.write_text(folder / "meta.json", json.dumps(meta, indent=1))
        for stale in ("sessions.meta.txt", ".gitkeep"):
            (folder / stale).unlink(missing_ok=True)
        out[site.domain] = meta
        log(f"[{site.domain}] Analytics {chosen}: {total} sessions ({organic} organic), {meta['amazon_clicks']} Amazon clicks"
            + (f"; {'; '.join(notes)}" if notes else ""))
    return out


def load_meta(domain: str, root: str | Path = "data/ga4") -> dict | None:
    path = Path(root) / domain / "meta.json"
    return json.loads(path.read_text()) if path.exists() else None
