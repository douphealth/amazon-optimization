"""GA4 attribution audit (`ace ga4-audit`): read-only checks of how each site's Amazon clicks reach
Google Analytics, written to data/ga4/audit.json. Nothing in Analytics or on the sites is changed.

Per site, over the same 28-day window as `ace pull` (ending two days ago):

  property        the property the engine reads (the site's live tag, then ga4_properties in sites.yaml,
                  then data/ga4/<site>/meta.json) and whether the service account can query it; every
                  configured property is tried, so an unreadable one is named
  tags            the G-/GTM-/GT- IDs on the live home page (base64 data: scripts decoded), how many gtag.js
                  loaders, Tag Manager containers and what they send to (when googletagmanager.com can be
                  read), versus the measurement IDs of the property's web streams: a second G- ID, gtag and a
                  container both sending to the same ID, or a tag no readable stream owns
  enhanced        the stream's enhanced-measurement switches (Admin API v1alpha, read only) and whether
                  `scroll` and `click` events actually arrive
  outbound        `click` events by link domain: Amazon (ga4.AMAZON_LINK) and everything else
  affiliate       the site's own *affiliate*click events: count, whether GA4 can tell Amazon from other
                  networks (a link domain or a registered custom dimension that is filled in), and the
                  parameters the page's script sends
  double count    affiliate events in the same page and minute as a `click` event (the same click recorded
                  twice). The engine itself never adds the two: Amazon clicks are `click` events only
                  (ace/ga4.py), affiliate events are counted apart and used only where no `click` arrives.
  findings        [{code, severity, fact, fix}]: facts from the data above and the owner's fix for each

Needs the same service account as the pull (GSC_SERVICE_ACCOUNT_JSON / _FILE, scope analytics.readonly).
"""
from __future__ import annotations

import csv
import io
import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

from . import ga4, gcp, safeio

AUDIT = Path("data/ga4/audit.json")
WINDOW_DAYS = 28
ADMIN = ga4.ADMIN
ADMIN_ALPHA = "https://analyticsadmin.googleapis.com/v1alpha"
DATA = "https://analyticsdata.googleapis.com/v1beta/properties/{pid}"
GTM_JS = "https://www.googletagmanager.com/gtm.js?id={id}"
AMAZON_TEXT = re.compile(r"(^|[/.])(amazon\.[a-z.]+|amzn\.(to|eu|asia))(/|$|\?)", re.I)
EM_FLAGS = {"streamEnabled": "stream_enabled", "scrollsEnabled": "scrolls", "outboundClicksEnabled": "outbound_clicks",
            "siteSearchEnabled": "site_search", "videoEngagementEnabled": "video", "fileDownloadsEnabled": "file_downloads",
            "pageChangesEnabled": "page_changes", "formInteractionsEnabled": "form_interactions"}
# event parameters an affiliate-click script may send that would tell Amazon from other networks
LINK_PARAMS = ("link_domain", "link_url", "affiliate_host", "affiliate_url", "merchant", "event_label", "outbound_url", "placement")
EVENT_NAME = re.compile(r"""(?:['"]event['"]\s*,\s*|\bevent\s*:\s*|\bsend\(\s*)['"]([a-z][a-z0-9_]{2,40})['"]""", re.I)
LAZY = re.compile(r"(touchstart|mousemove|keydown)", re.I)
SCRIPT = re.compile(r"<script\b([^>]*)>(.*?)</script>", re.I | re.S)
TIMER = re.compile(r"setTimeout\(\s*[\w$.]+\s*,\s*(\d{3,6})\s*\)|setTimeout\([\s\S]{0,800}?\}\s*,\s*(\d{3,6})\s*\)")
DYNAMIC_LOADER = re.compile(r"""gtag/js\?id=['"]?\s*\+""")
PLAIN = re.compile(r"""type\s*=\s*['"]?text/plain""", re.I)
CONSENT_MODE = re.compile(r"""gtag\(\s*['"]consent['"]\s*,\s*['"]default['"]""")
CMPS = {"CookieYes": re.compile(r"cookieyes", re.I), "Cookiebot": re.compile(r"cookiebot", re.I),
        "Complianz": re.compile(r"complianz|cmplz", re.I), "OneTrust": re.compile(r"onetrust|optanon", re.I)}


def tag_loading(raw: str, decoded: list[str]) -> dict:
    """How the Google tag is loaded, from every script that requests gtag.js (inline, in a data: URI,
    or as its src): after a timer (the longest delay), on an idle callback, on first interaction, only
    after cookie consent (a text/plain script a consent banner switches on), and with the ID put
    together at run time ('gtag/js?id='+id), whose IDs are the ones the same script names."""
    scripts = [(a, b) for a, b in SCRIPT.findall(raw or "")] + [("", d) for d in decoded]
    timers, idle, interaction, gated, dynamic = [], False, False, set(), set()
    for attrs, body in scripts:
        if "gtag/js" not in attrs and "gtag/js" not in body:
            continue
        ids = set(ga4.TAG.findall(attrs + " " + body))
        if PLAIN.search(attrs):
            gated |= ids or {"(unnamed)"}
            continue
        timers += [int(a or b) for a, b in TIMER.findall(body)]
        idle = idle or "requestIdleCallback" in body
        interaction = interaction or bool(LAZY.search(body))
        if DYNAMIC_LOADER.search(body):
            dynamic |= ids
    return {"delay_ms": max(timers) if timers else None, "idle": idle, "on_interaction": interaction,
            "consent_gated": sorted(gated), "dynamic_ids": sorted(dynamic)}
UA = ga4.BROWSER


def _report(session, pid: str, body: dict) -> list[list[str]]:
    return ga4._report(session, pid, body)


def _num(v) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


# ---------- Admin API: properties, streams, enhanced measurement ----------

def inventory(session) -> tuple[dict[str, dict], bool]:
    """({property ID: {name, streams: [{measurement_id, stream_id, default_uri, enhanced}]}}, complete).
    `enhanced` is {switch: bool} from the stream's enhanced-measurement settings, None when unreadable
    (the API omits switches that are off, so a missing one is False)."""
    out, token, complete = {}, None, True
    while True:
        resp = session.get(f"{ADMIN}/accountSummaries", params={"pageSize": 200, **({"pageToken": token} if token else {})}, timeout=60)
        resp.raise_for_status()
        j = resp.json()
        for account in j.get("accountSummaries", []):
            for prop in account.get("propertySummaries", []):
                pid = prop["property"].split("/")[-1]
                entry = out.setdefault(pid, {"name": prop.get("displayName", ""), "streams": []})
                resp_s = session.get(f"{ADMIN}/properties/{pid}/dataStreams", params={"pageSize": 200}, timeout=60)
                if not resp_s.ok:
                    complete = False
                    continue
                for s in resp_s.json().get("dataStreams", []):
                    web = s.get("webStreamData") or {}
                    if not web.get("measurementId"):
                        continue
                    sid = s["name"].split("/")[-1]
                    em = session.get(f"{ADMIN_ALPHA}/properties/{pid}/dataStreams/{sid}/enhancedMeasurementSettings", timeout=60)
                    enhanced = {v: bool(em.json().get(k)) for k, v in EM_FLAGS.items()} if em.ok else None
                    entry["streams"].append({"measurement_id": web["measurementId"], "stream_id": sid,
                                             "default_uri": web.get("defaultUri", ""), "enhanced": enhanced})
        token = j.get("nextPageToken")
        if not token:
            return out, complete


# ---------- the live page ----------

def page_scan(domain: str, get=requests.get) -> dict:
    """What the live home page loads: Analytics IDs, Tag Manager containers (and the IDs inside them
    when googletagmanager.com answers), gtag.js loaders, a tag loaded only on interaction, and the
    affiliate-click events and link parameters its scripts send."""
    try:
        resp = get(f"https://{domain}/", headers={"User-Agent": UA}, timeout=40)
        raw = resp.text
    except requests.RequestException as exc:
        return {"checked": False, "error": type(exc).__name__}
    if getattr(resp, "status_code", 200) != 200 or ga4.CHALLENGE.search(raw[:20000]):
        return {"checked": False, "error": f"HTTP {getattr(resp, 'status_code', '?')} or a firewall challenge"}
    html = ga4.with_inline_scripts(raw)
    ga_ids = sorted(set(ga4.TAG.findall(html)))
    gtm_ids = sorted(set(ga4.GTM.findall(html)))
    loaders = re.findall(r"googletagmanager\.com/gtag/js\?id=([A-Z0-9-]+)", html)
    configs = sorted(set(re.findall(r"""gtag\(\s*['"]config['"]\s*,\s*['"]([A-Z0-9-]+)['"]""", html)))
    decoded = html[len(raw):]
    loading = tag_loading(raw, [decoded] if decoded else [])
    loaders += loading["dynamic_ids"]  # 'gtag/js?id='+id: the loader is there, its ID is put together at run time
    configs = sorted(set(configs) | (set(loading["dynamic_ids"]) if re.search(r"""gtag\(\s*['"]config['"]\s*,\s*[\w$]""", html) else set()))
    lazy = loading["on_interaction"] and not loading["delay_ms"] and not loading["idle"]
    events = sorted({e for e in EVENT_NAME.findall(html) if "affiliate" in e.lower()})
    containers = {}
    for cid in gtm_ids:
        try:
            r = get(GTM_JS.format(id=cid), headers={"User-Agent": UA}, timeout=40)
            body = r.text if getattr(r, "status_code", 200) == 200 else ""
        except requests.RequestException:
            body = ""
        containers[cid] = {"checked": bool(body), "ga": sorted(set(ga4.TAG.findall(body)))} if body else {"checked": False, "ga": []}
    return {"checked": True, "ga": ga_ids, "gtm": gtm_ids, "gt": sorted(set(re.findall(r"\b(GT-[A-Z0-9]{5,12})\b", html))),
            "gtag_loaders": loaders, "gtag_config": configs, "data_uri_tag": any(t not in raw for t in ga_ids),
            "loads_on_interaction_only": lazy, "tag_loading": loading,
            "consent_mode": bool(CONSENT_MODE.search(html)), "cmp": [n for n, rx in CMPS.items() if rx.search(raw)],
            "affiliate_events": events,
            "affiliate_params": [p for p in LINK_PARAMS if re.search(rf"\b{p}\b", html)], "gtm_containers": containers}


# ---------- Data API ----------

def accessible(session, pid: str, domain: str, start: date, end: date) -> tuple[bool, int | None, str]:
    """(the service account can query the property, its sessions for the site's hostname, error)."""
    try:
        rows = _report(session, pid, {"dateRanges": [{"startDate": start.isoformat(), "endDate": end.isoformat()}],
                                      "metrics": [{"name": "sessions"}], "dimensionFilter": ga4._host_filter(domain)})
    except PermissionError:
        return False, None, "no access (403)"
    except Exception as exc:  # noqa: BLE001 - an audit records the failure and moves on
        return False, None, type(exc).__name__
    return True, (_num(rows[0][0]) if rows else 0), ""


def _event_filter(host: dict, names: list[str]) -> dict:
    return ga4._and(host, {"filter": {"fieldName": "eventName", "inListFilter": {"values": names}}})


def property_events(session, pid: str, domain: str, start: date, end: date, page_events: list[str] | None = None) -> dict:
    dr = [{"startDate": start.isoformat(), "endDate": end.isoformat()}]
    host = ga4._host_filter(domain)
    events = {r[0]: _num(r[1]) for r in _report(session, pid, {"dateRanges": dr, "dimensions": [{"name": "eventName"}],
                                                               "metrics": [{"name": "eventCount"}], "dimensionFilter": host})}
    by_domain = {}
    for d, n in _report(session, pid, {"dateRanges": dr, "dimensions": [{"name": "linkDomain"}], "metrics": [{"name": "eventCount"}],
                                       "dimensionFilter": _event_filter(host, ["click"])}):
        by_domain[d or "(not set)"] = by_domain.get(d or "(not set)", 0) + _num(n)
    amazon = sum(n for d, n in by_domain.items() if ga4.amazon_host(d))
    custom = []
    try:
        meta = session.get(f"{DATA.format(pid=pid)}/metadata", timeout=60)
        if meta.ok:
            custom = sorted(d["apiName"] for d in meta.json().get("dimensions", []) if d.get("customDefinition"))
    except requests.RequestException:
        pass
    affiliate = {}
    names = sorted({e for e in events if "affiliate" in e.lower()} | set(page_events or []))
    clicks_at = {}
    if any(events.get(e) for e in names):
        for path, minute, d, n in _report(session, pid, {"dateRanges": dr, "dimensions": [{"name": "pagePath"}, {"name": "dateHourMinute"},
                                                                                       {"name": "linkDomain"}],
                                                         "metrics": [{"name": "eventCount"}], "dimensionFilter": _event_filter(host, ["click"])}):
            cell = clicks_at.setdefault((path, minute), [0, 0])
            cell[0] += _num(n)
            cell[1] += _num(n) if ga4.amazon_host(d or "") else 0
    for name in names:
        count = events.get(name, 0)
        entry = {"count": count, "link_domains": {}, "custom_dimensions": {}, "amazon": None,
                 "same_minute_as_click": 0, "same_minute_as_amazon_click": 0}
        if count:
            for d, u, n in _report(session, pid, {"dateRanges": dr, "dimensions": [{"name": "linkDomain"}, {"name": "linkUrl"}],
                                                  "metrics": [{"name": "eventCount"}], "dimensionFilter": _event_filter(host, [name])}):
                key = d or "(not set)"
                entry["link_domains"][key] = entry["link_domains"].get(key, 0) + _num(n)
            for dim in [c for c in custom if c.split(":", 1)[-1] in LINK_PARAMS]:
                values = {}
                for v, n in _report(session, pid, {"dateRanges": dr, "dimensions": [{"name": dim}], "metrics": [{"name": "eventCount"}],
                                                   "dimensionFilter": _event_filter(host, [name])}):
                    values[v or "(not set)"] = values.get(v or "(not set)", 0) + _num(n)
                filled = {v: n for v, n in values.items() if v not in ("(not set)", "")}
                entry["custom_dimensions"][dim] = {"filled": sum(filled.values()), "not_set": sum(values.values()) - sum(filled.values()),
                                                   "amazon": sum(n for v, n in filled.items() if AMAZON_TEXT.search(v) or ga4.amazon_host(v))}
            known = {k: n for k, n in entry["link_domains"].items() if k != "(not set)"}
            if known:
                entry["amazon"] = sum(n for k, n in known.items() if ga4.amazon_host(k))
            else:
                filled_dims = [v for v in entry["custom_dimensions"].values() if v["filled"]]
                if filled_dims:
                    entry["amazon"] = max(v["amazon"] for v in filled_dims)
            for path, minute, n in _report(session, pid, {"dateRanges": dr, "dimensions": [{"name": "pagePath"}, {"name": "dateHourMinute"}],
                                                          "metrics": [{"name": "eventCount"}], "dimensionFilter": _event_filter(host, [name])}):
                both = clicks_at.get((path, minute))
                if both:
                    entry["same_minute_as_click"] += min(_num(n), both[0])
                    entry["same_minute_as_amazon_click"] += min(_num(n), both[1])
        affiliate[name] = entry
    return {"events": dict(sorted(events.items(), key=lambda kv: -kv[1])), "outbound": {
        "click_events": events.get("click", 0), "amazon": amazon, "non_amazon": sum(by_domain.values()) - amazon,
        "by_domain": dict(sorted(by_domain.items(), key=lambda kv: -kv[1])[:15])},
        "custom_dimensions": custom, "affiliate": affiliate}


# ---------- findings ----------

def _f(code, severity, fact, fix):
    return {"code": code, "severity": severity, "fact": fact, "fix": fix}


def findings(site: dict) -> list[dict]:
    """The owner-facing findings for one audited site (facts from `site`, one fix each)."""
    out = []
    d = site["domain"]
    page, prop, streams = site.get("page") or {}, site.get("property") or {}, site.get("streams") or []
    pid = prop.get("id")
    for p in site.get("properties_checked") or []:
        if not p["accessible"]:
            out.append(_f("property_not_readable", "warning", f"Property {p['id']} ({p['source']}) cannot be queried by the service account: {p['error']}.",
                          f"In GA4 Admin > Property access management of {p['id']}, add the service account as Viewer, or remove {p['id']} from ga4_properties in sites.yaml if it is not this site's."))
    if page.get("checked") and not page.get("ga") and not page.get("gtm") and not pid:
        out.append(_f("no_analytics", "warning", f"No Google Analytics tag on the live home page and no readable GA4 property for {d}.",
                      f"Create a GA4 property and web stream for {d}, add its Google tag to the site header, give the service account Viewer access and add the property ID to ga4_properties in sites.yaml."))
    if not page.get("checked") and page:
        out.append(_f("page_not_checked", "info", f"The live home page could not be read ({page.get('error')}): tags not verified.", "Re-run `ace ga4-audit` when the site answers normally."))
    stream_ids = {s["measurement_id"] for s in streams}
    ga_ids = page.get("ga") or []
    if len(ga_ids) > 1:
        out.append(_f("duplicate_tags", "warning", f"The home page sends to {len(ga_ids)} Analytics IDs ({', '.join(ga_ids)}); "
                      f"{', '.join(i for i in ga_ids if i in stream_ids) or 'none'} of them belong to the property the engine reads ({pid or 'none'}).",
                      "Keep one Google tag per site: remove the ID that belongs to an old or unused property from the site's header scripts (or give the service account access if that one is the real property)."))
    loaders = page.get("gtag_loaders") or []
    if len(loaders) > len(set(loaders)):
        out.append(_f("duplicate_loader", "warning", f"gtag.js is loaded {len(loaders)} times for {', '.join(sorted(set(loaders)))}.",
                      "Load gtag.js once: remove the duplicate snippet (theme header vs a plugin such as Site Kit)."))
    for cid, info in (page.get("gtm_containers") or {}).items():
        both = sorted(set(info.get("ga") or []) & set(ga_ids))
        if both:
            out.append(_f("duplicate_tags", "warning", f"{', '.join(both)} is configured directly on the page and inside Tag Manager container {cid}: every hit is sent twice.",
                          f"Remove either the direct gtag snippet or the GA4 tag in container {cid}."))
        elif not info.get("checked"):
            out.append(_f("gtm_not_verified", "info", f"The page loads Tag Manager container {cid} only; its contents could not be read here, so which property it sends to "
                          f"is inferred from the data (property {pid or 'none'} records the site's visits).",
                          f"In Tag Manager {cid}, check there is exactly one GA4 configuration (Google tag) for {', '.join(sorted(stream_ids)) or 'the site property'} and no second one."))
    unknown = [i for i in ga_ids if i not in stream_ids and i not in site.get("readable_ids", [])]
    if unknown and site.get("inventory_complete"):
        out.append(_f("tag_unreadable", "warning", f"The page's tag {', '.join(unknown)} belongs to no property the service account can read.",
                      "Give the service account Viewer access to that property (find it by measurement ID in GA4 Admin > Data streams), or remove the tag if the property is unused."))
    loading = page.get("tag_loading") or {}
    gated = loading.get("consent_gated") or []
    if gated:
        cmp = ", ".join(page.get("cmp") or []) or "a consent banner"
        out.append(_f("tag_consent_gated", "warning",
                      f"The Google tag ({', '.join(gated)}) is blocked until a visitor accepts analytics cookies in {cmp}"
                      + ("" if page.get("consent_mode") else ", and Google Consent Mode is not set up")
                      + ": visitors who do not accept send nothing, so GA4 click counts are a sample of consenting visitors.",
                      "In the consent banner, turn on Google Consent Mode (v2) so the tag loads in a denied state and sends cookieless pings, "
                      "instead of blocking the script; until then read GA4 Amazon clicks as a lower bound."))
    if (loading.get("delay_ms") or 0) >= 3000:
        out.append(_f("tag_delayed", "warning",
                      f"The Google tag is requested {loading['delay_ms'] / 1000:g}s after the page loads"
                      + (" (or on the first interaction, if sooner)" if loading.get("on_interaction") else "")
                      + ": visits that end sooner, and clicks made before it loads, are not recorded.",
                      "Load the Google tag in the header without a delay (exclude it from the optimiser's delayed JavaScript)."))
    if page.get("loads_on_interaction_only"):
        out.append(_f("tag_on_interaction", "warning", "The Google tag is injected by script only after the first scroll, click or key press: visits without interaction, and the "
                      "first click itself, are not recorded.",
                      "Load the Google tag normally in the header (exclude it from the optimiser's delayed/lazy JavaScript)."))
    ev = site.get("events") or {}
    if pid and ev:
        em = next((s["enhanced"] for s in streams if s.get("enhanced") is not None), None)
        events = ev.get("events") or {}
        if em is not None and (not em.get("stream_enabled") or not em.get("outbound_clicks")):
            off = "enhanced measurement is off for the stream" if not em.get("stream_enabled") else "Outbound clicks is off"
            out.append(_f("enhanced_measurement_off", "warning", f"{off} ({', '.join(s['measurement_id'] for s in streams)}); "
                          f"{events.get('click', 0)} click and {events.get('scroll', 0)} scroll events in {site['window']}.",
                          "GA4 Admin > Data streams > the web stream > Enhanced measurement: switch it on with Outbound clicks and Scrolls; "
                          "Amazon clicks then arrive as `click` events with the link domain (the engine's measure). Not retroactive."))
        elif not events.get("click") and not events.get("scroll"):
            out.append(_f("no_enhanced_events", "warning", f"Enhanced measurement is on but no click or scroll event arrived in {site['window']} ({events.get('page_view', 0)} page views).",
                          "Check the Google tag fires on article pages (Tag Assistant), and that no consent or optimiser setting drops events."))
        out_ = ev.get("outbound") or {}
        if out_.get("click_events"):
            out.append(_f("outbound_clicks", "good" if out_.get("amazon") else "info",
                          f"{out_['amazon']} outbound clicks to Amazon and {out_['non_amazon']} to other domains in {site['window']}.", ""))
        elif em and em.get("stream_enabled") and em.get("outbound_clicks") and (site.get("amazon_link_pages") or 0) > 0:
            out.append(_f("no_outbound_clicks", "info", f"No outbound click event in {site['window']} although {site['amazon_link_pages']} audited pages carry Amazon links "
                          f"and Outbound clicks is on ({events.get('page_view', 0)} page views).",
                          "Click an Amazon link on a live article with Tag Assistant open: a `click` event with link_domain amazon.com must fire. If it does not, the tag is not on article pages or the links open through a same-site redirect."))
        for name, a in (ev.get("affiliate") or {}).items():
            if not a["count"]:
                if name in (page.get("affiliate_events") or []):
                    why = ("the Google tag waits for cookie consent, so most visitors' events never leave the page"
                           if gated else "it may go to another property, or only to the dataLayer with no GA4 tag listening")
                    out.append(_f("affiliate_event_silent", "info", f"The page's script sends `{name}` but GA4 recorded none in {site['window']}.",
                                  f"Check that `{name}` reaches this property ({pid}): {why}."))
                continue
            if a["amazon"] is None:
                dims = a.get("custom_dimensions") or {}
                empty = [k for k, v in dims.items() if not v["filled"]]
                params = page.get("affiliate_params") or []
                fact = (f"{a['count']} `{name}` events in {site['window']} with no link domain"
                        + (f"; registered custom dimension(s) {', '.join(empty)} are empty on all of them" if empty else "; no custom dimension holds its link")
                        + ": GA4 cannot tell Amazon clicks from other networks."
                        + (f" The page's script sends {', '.join(params)}." if params else ""))
                if empty and page.get("gtm"):
                    fix = f"In Tag Manager, add the link parameters ({', '.join(params) or 'affiliate_host, affiliate_url'}) to the GA4 event tag that sends `{name}` (they are not forwarded now)."
                else:
                    fix = (f"GA4 Admin > Custom definitions > Create custom dimension: event-scoped, parameter `{'affiliate_host' if 'affiliate_host' in params else 'link_domain'}` "
                           f"(the script already sends it). Not retroactive: Amazon's share shows from then on.")
                out.append(_f("affiliate_not_attributable", "warning", fact, fix))
            else:
                out.append(_f("affiliate_attributable", "good", f"{a['count']} `{name}` events, {a['amazon']} of them to Amazon.", ""))
            if a.get("same_minute_as_click"):
                out.append(_f("possible_double_count", "info",
                              f"{a['same_minute_as_click']} of {a['count']} `{name}` events fall in the same page and minute as a `click` event "
                              f"({a['same_minute_as_amazon_click']} an Amazon click): likely the same click recorded twice. The engine counts Amazon clicks from `click` only and never adds the two.",
                              f"Do not add `{name}` to `click` in GA4 reports or key events; use one of them as the Amazon click measure."))
    return out


# ---------- per site and the whole run ----------

def _amazon_link_pages(reports: Path = Path("reports")) -> dict[str, int]:
    """Pages per site with Amazon links in the newest audit report (pages.csv), for context only."""
    dirs = sorted(p.parent for p in reports.glob("*/pages.csv")) if reports.is_dir() else []
    if not dirs:
        return {}
    out: dict[str, int] = {}
    for row in csv.DictReader(io.StringIO((dirs[-1] / "pages.csv").read_text(encoding="utf-8-sig"))):
        try:
            if float(row.get("amazon_links") or 0) > 0:
                out[row.get("site", "")] = out.get(row.get("site", ""), 0) + 1
        except ValueError:
            continue
    return out


def audit_site(site, props: dict[str, dict], complete: bool, session, start: date, end: date, get=requests.get,
               root: Path = Path("data/ga4"), link_pages: dict[str, int] | None = None) -> dict:
    domain = site.domain
    page = page_scan(domain, get)
    by_mid = {s["measurement_id"]: pid for pid, p in props.items() for s in p["streams"]}
    tagged = [by_mid[m] for m in page.get("ga") or [] if m in by_mid]
    meta = ga4.load_meta(domain, root) or {}
    configured = [str(p) for p in (getattr(site, "ga4_properties", None) or [])]
    candidates = list(dict.fromkeys([(p, "live tag") for p in tagged] + [(p, "sites.yaml") for p in configured]
                                    + ([(str(meta["property"]), "meta.json")] if meta.get("property") else [])))
    seen, checked, chosen = set(), [], None
    for pid, source in candidates:
        if pid in seen:
            continue
        seen.add(pid)
        ok, sessions, error = accessible(session, pid, domain, start, end)
        checked.append({"id": pid, "source": source, "accessible": ok, "sessions": sessions, "error": error})
        if ok and sessions and chosen is None:
            chosen = pid
    entry = {"domain": domain, "window": f"{start.isoformat()}..{end.isoformat()}", "page": page,
             "properties_checked": checked, "inventory_complete": complete, "readable_ids": sorted(by_mid),
             "property": {"id": chosen, "name": props.get(chosen, {}).get("name", "") if chosen else ""},
             "streams": props.get(chosen, {}).get("streams", []) if chosen else [],
             "amazon_link_pages": (link_pages or {}).get(domain)}
    if chosen:
        try:
            entry["events"] = property_events(session, chosen, domain, start, end, page.get("affiliate_events"))
        except Exception as exc:  # noqa: BLE001
            entry["events"] = None
            entry["error"] = f"event reports failed: {type(exc).__name__}"
    entry["findings"] = findings(entry)
    entry.pop("readable_ids")
    return entry


def run(cfg, session=None, get=requests.get, today: date | None = None, out: Path = AUDIT, root: Path = Path("data/ga4"),
        reports: Path = Path("reports"), log=print, sites=None) -> dict:
    session = session or gcp.session(gcp.ANALYTICS)
    today = today or date.today()
    end = today - timedelta(days=2)
    start = end - timedelta(days=WINDOW_DAYS - 1)
    try:
        props, complete = inventory(session)
    except Exception as exc:  # noqa: BLE001
        log(f"GA4 audit: could not list properties ({type(exc).__name__})")
        props, complete = {}, False
    link_pages = _amazon_link_pages(reports)
    result = {"generated": datetime.now(timezone.utc).replace(microsecond=0).isoformat(), "window": f"{start.isoformat()}..{end.isoformat()}",
              "note": "Read-only audit (ace/ga4audit.py). Counts are GA4's own for the window; findings are facts with the owner's fix.",
              "sites": {}}
    for site in sites or cfg.sites:
        entry = audit_site(site, props, complete, session, start, end, get, root, link_pages)
        result["sites"][site.domain] = entry
        log(f"[{site.domain}] {len(entry['findings'])} findings: " + ", ".join(f["code"] for f in entry["findings"]))
    out.parent.mkdir(parents=True, exist_ok=True)
    safeio.write_text(out, json.dumps(result, indent=1) + "\n")
    return result


def summary(result: dict) -> dict[str, list[str]]:
    """{domain: [finding codes that need the owner (warning)]}."""
    return {d: [f["code"] for f in s.get("findings") or [] if f.get("severity") == "warning"]
            for d, s in (result.get("sites") or {}).items()}
