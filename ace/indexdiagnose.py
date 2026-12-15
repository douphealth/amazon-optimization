"""Read-only site-level Google discovery diagnostics. No WP writes, submissions or purges."""
from __future__ import annotations

import csv
import ipaddress
import json
import os
import re
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict, deque
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests

from . import gsc, gcp, safeio

LIMIT_BYTES = 5 * 1024 * 1024
MAX_SITEMAPS = 24
MAX_URLS = 50000
CF_API = "https://api.cloudflare.com/client/v4"
GOOGLE_RANGES = "https://developers.google.com/static/crawling/ipranges/common-crawlers.json"
MITIGATION = {"block", "challenge", "jschallenge", "managedchallenge", "managed_challenge", "js_challenge"}


def utcnow():
    return datetime.now(timezone.utc)


def number(value):
    try:
        return int(float(value or 0))
    except (ValueError, TypeError, OverflowError):
        return 0


def read_rows(path):
    try:
        with path.open(newline="", encoding="utf-8-sig") as file:
            return list(csv.DictReader(file))
    except OSError:
        return None


def read_meta(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def scoped_url(url, domain):
    """Only configured apex or www, normal HTTP(S), no credentials/ports/fragments.
    Do not use norm_url: protocol, host, trailing slash and query matter here.
    """
    try:
        p = urlsplit(url)
        host = domain.lower().removeprefix("www.")
        return (p.scheme in {"http", "https"} and p.hostname in {host, "www." + host}
                and p.username is None and p.password is None and p.port is None
                and not p.fragment)
    except (ValueError, TypeError):
        return False


def in_property(url, prop):
    if not prop:
        return None
    if prop.startswith("sc-domain:"):
        host = urlsplit(url).hostname or ""
        root = prop.removeprefix("sc-domain:").lower()
        return host == root or host.endswith("." + root)
    return url.startswith(prop)


def inspection_summary(rows, prop):
    if rows is None:
        return {"state": "unavailable"}
    # Exact URL, latest inspection only. Never count an API error as an exclusion.
    latest = {}
    for row in rows:
        url = row.get("url", "")
        if url and (url not in latest or row.get("inspected", "") >= latest[url].get("inspected", "")):
            latest[url] = row
    valid = [r for r in latest.values() if r.get("verdict") not in {"", None, "ERROR", "VERDICT_UNSPECIFIED"}]
    dates = sorted(r["inspected"] for r in valid if r.get("inspected"))
    return {"state": "snapshot", "records": len(rows), "unique_urls": len(latest),
            "verdict_records": len(valid), "unusable": len(latest) - len(valid),
            "indexed": sum(r.get("verdict") == "PASS" for r in valid),
            "coverage": dict(Counter(r.get("coverage") or "unspecified" for r in valid)),
            "no_crawl_date": sum(not r.get("last_crawl") for r in valid),
            "explicit_robots_block": sum(r.get("robots_txt") == "DISALLOWED" for r in valid),
            "explicit_noindex": sum(r.get("indexing_state") in {"BLOCKED_BY_META_TAG", "BLOCKED_BY_HTTP_HEADER"} for r in valid),
            "fetch_states": dict(Counter(r.get("page_fetch") or "unspecified" for r in valid)),
            "out_of_property": sum(in_property(r["url"], prop) is False for r in valid),
            "first_inspected": dates[0] if dates else None, "last_inspected": dates[-1] if dates else None}


def get_public(session, url, domain):
    """Bounded GETs only, manual same-site redirects. Never use an authenticated session."""
    chain = []
    for _ in range(6):
        if not scoped_url(url, domain):
            return {"state": "redirect_outside_scope", "chain": chain, "final_url": url}, b""
        try:
            with session.get(url, allow_redirects=False, stream=True, timeout=(5, 12)) as response:
                status = response.status_code
                chain.append({"url": url, "status": status})
                if status in {301, 302, 303, 307, 308} and response.headers.get("Location"):
                    url = urljoin(url, response.headers["Location"])
                    continue
                headers = {k.lower(): v for k, v in response.headers.items()}
                body = bytearray()
                for chunk in response.iter_content(chunk_size=65536):
                    body.extend(chunk)
                    if len(body) > LIMIT_BYTES:
                        return {"state": "body_limit", "chain": chain, "status": status, "final_url": url}, b""
                return {"state": "ok", "chain": chain, "status": status, "final_url": url,
                        "content_type": headers.get("content-type", ""),
                        "x_robots_tag": headers.get("x-robots-tag", ""),
                        "cf_mitigated": headers.get("cf-mitigated", ""),
                        "link_header": headers.get("link", "")}, bytes(body)
        except requests.RequestException as exc:
            return {"state": "unavailable", "error": type(exc).__name__, "chain": chain, "final_url": url}, b""
    return {"state": "redirect_limit", "chain": chain, "final_url": url}, b""


def robots_groups(text):
    """Group consecutive agents, honor Googlebot group over wildcard; basic path matching."""
    groups = []
    agents, rules = [], []
    for line in text.splitlines():
        key, sep, val = line.split("#", 1)[0].partition(":")
        if not sep:
            continue
        key, val = key.strip().lower(), val.strip()
        if key == "user-agent":
            if rules:
                groups.append((agents, rules))
                agents, rules = [], []
            agents.append(val.lower())
        elif key in {"allow", "disallow"} and agents:
            rules.append((key, val))
    if agents:
        groups.append((agents, rules))
    return groups


def robots_allowed(text, url):
    groups = robots_groups(text)
    exact = [rules for agents, rules in groups if "googlebot" in agents]
    selected = exact or [rules for agents, rules in groups if "*" in agents]
    p = urlsplit(url)
    target = (p.path or "/") + ("?" + p.query if p.query else "")
    matches = []
    for rules in selected:
        for key, rule in rules:
            if not rule or not rule.startswith("/"):
                continue
            end = rule.endswith("$")
            pattern = re.escape(rule[:-1] if end else rule).replace(r"\*", ".*")
            if re.match(pattern + ("$" if end else ""), target):
                matches.append((len(rule.rstrip("$").replace("*", "")), key == "allow"))
    return max(matches)[1] if matches else True


def robots_check(session, url, domain):
    probe, body = get_public(session, url, domain)
    # 401/403/429/5xx are evidence, not an assertion of Google's current cached rules.
    if probe.get("status") == 200 and not probe.get("cf_mitigated"):
        text = body.decode("utf-8-sig", errors="replace")
        if re.search(r"<(?:html|!doctype)\b", text[:1024], re.I):
            return {**probe, "state": "unexpected_html"}, None, []
        maps = [line.split(":", 1)[1].strip() for line in text.splitlines()
                if line.strip().lower().startswith("sitemap:")]
        return probe, text, maps
    if probe.get("status") in {404, 410}:
        return probe, "", []
    return probe, None, []


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def sitemap_inventory(session, domain, roots):
    queue = deque(dict.fromkeys(roots))
    visited, found, entries = set(), set(), []
    invalid = 0
    while queue and len(visited) < MAX_SITEMAPS and len(found) < MAX_URLS:
        url = queue.popleft()
        if url in visited:
            continue
        visited.add(url)
        probe, body = get_public(session, url, domain)
        item = {"url": url, "status": probe.get("status"), "state": probe["state"],
                "final_url": probe.get("final_url")}
        entries.append(item)
        if probe.get("status") != 200 or probe["state"] != "ok" or probe.get("cf_mitigated"):
            item["state"] = "unavailable"
            continue
        # Reject DTD/entity declarations before parsing untrusted XML.
        if re.search(br"<!\s*(?:DOCTYPE|ENTITY)\b", body, re.I):
            item["state"] = "unsafe_xml"
            continue
        try:
            root = ET.fromstring(body)
        except ET.ParseError:
            item["state"] = "invalid_xml"
            continue
        kind = local_name(root.tag)
        expected = {"sitemapindex": "sitemap", "urlset": "url"}.get(kind)
        if not expected:
            item["state"] = "unsupported_xml"
            continue
        locs = [loc.text.strip() for child in root if local_name(child.tag) == expected
                for loc in child if local_name(loc.tag) == "loc" and loc.text]
        item.update({"kind": kind, "locs": len(locs)})
        for loc in locs:
            if not scoped_url(loc, domain):
                invalid += 1
            elif kind == "sitemapindex":
                if loc not in visited:
                    queue.append(loc)
            else:
                found.add(loc)
                if len(found) >= MAX_URLS:
                    break
    complete = not queue and len(found) < MAX_URLS and invalid == 0 and bool(entries) and all(e["state"] == "ok" for e in entries)
    return {"state": "complete" if complete else "partial", "files": entries,
            "unique_urls": len(found), "outside_scope_locs": invalid}, found


class Head(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_head = False
        self.canonicals, self.robots = [], []

    def handle_starttag(self, tag, attrs):
        if tag == "head":
            self.in_head = True
        if tag == "body":
            self.in_head = False
        if not self.in_head:
            return
        a = dict(attrs)
        if tag == "link" and "canonical" in (a.get("rel") or "").lower().split() and a.get("href"):
            self.canonicals.append(a["href"])
        if tag == "meta" and (a.get("name") or "").lower() in {"robots", "googlebot"}:
            self.robots.append(a.get("content") or "")

    def handle_endtag(self, tag):
        if tag == "head":
            self.in_head = False


def header_directives(value):
    # A user-agent prefix applies until a new prefix; ignore other bots' directives.
    applicable, agent = [], ""
    for item in value.split(","):
        item = item.strip().lower()
        m = re.match(r"^([\w-]+):\s*(.*)$", item)
        if m and m[1] not in {"max-snippet", "max-image-preview", "max-video-preview", "unavailable_after"}:
            agent, item = m.groups()
        if agent in {"", "googlebot"}:
            applicable.append(item)
    return " ".join(applicable)


def noindex(value):
    return bool(re.search(r"(?:^|[\s,])(?:noindex|none)(?:$|[\s,])", value.lower()))


def page_probe(session, url, site, prop, robots):
    p, body = get_public(session, url, site.domain)
    p["url"] = url
    p["property_contains_url"] = in_property(url, prop)
    p["robots_googlebot_allowed"] = robots_allowed(robots, url) if robots is not None else None
    p["intentional_noindex"] = bool(site.noindex_ok and re.search(site.noindex_ok, urlsplit(url).path))
    if p.get("status") != 200 or p["state"] != "ok" or p.get("cf_mitigated"):
        return p
    if "html" not in p.get("content_type", "").lower():
        p["state"] = "non_html"
        return p
    head = Head()
    head.feed(body.decode("utf-8", errors="replace"))
    canonicals = [urljoin(p["final_url"], c) for c in head.canonicals]
    for match in re.finditer(r'<([^>]+)>\s*;[^,]*?\brel\s*=\s*["\']?canonical\b', p.get("link_header", ""), re.I):
        canonicals.append(urljoin(p["final_url"], match[1]))
    p["canonicals"] = sorted(set(canonicals))
    p["canonical_matches_final"] = (p["canonicals"] == [p["final_url"]]) if canonicals else None
    p["canonical_in_property"] = [in_property(c, prop) for c in p["canonicals"]]
    p["meta_noindex"] = any(noindex(x) for x in head.robots)
    p["header_noindex"] = noindex(header_directives(p["x_robots_tag"]))
    return p


def choose_sample(urls, rows, home, limit):
    """Deterministic stratification; prioritize sitemap URLs, not old deleted URLs."""
    by_url = {r.get("url"): r for r in rows or []}
    buckets = defaultdict(list)
    for url in sorted(urls):
        if url != home:
            buckets[by_url.get(url, {}).get("coverage") or "not inspected"].append(url)
    out = [home]
    while len(out) < limit and any(buckets.values()):
        for key in sorted(buckets):
            if buckets[key] and len(out) < limit:
                out.append(buckets[key].pop(0))
    return out


def cloudflare_check(site, token, hours=24, session=None, now=None):
    if not token:
        return {"state": "unavailable", "reason": "CF_ANALYTICS_READ_TOKEN not configured"}
    session = session or requests.Session()
    now = now or utcnow()
    headers = {"Authorization": "Bearer " + token}
    query = """query Events($zone: string, $filter: FirewallEventsAdaptiveFilter_InputObject) {
      viewer { zones(filter: {zoneTag: $zone}) { firewallEventsAdaptive(filter: $filter,
        limit: 1000, orderBy: [datetime_DESC]) { action userAgent clientIP clientRequestHTTPHost } } } }"""
    try:
        zone = site.cloudflare_zone
        if not zone:
            res = session.get(CF_API + "/zones", params={"name": site.domain}, headers=headers, timeout=20)
            res.raise_for_status()
            zones = res.json().get("result") or []
            zone = next(z["id"] for z in zones if z["name"] == site.domain)
        response = session.post(CF_API + "/graphql", headers=headers, timeout=30, json={
            "query": query, "variables": {"zone": zone, "filter": {
                "datetime_geq": (now - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "datetime_leq": now.strftime("%Y-%m-%dT%H:%M:%SZ")}}})
        response.raise_for_status()
        payload = response.json()
        if payload.get("errors"):
            return {"state": "unavailable", "reason": "GraphQL error or missing analytics permissions"}
        zones = payload["data"]["viewer"]["zones"]
        if not zones:
            return {"state": "unavailable", "reason": "zone not visible"}
        events = zones[0]["firewallEventsAdaptive"]
        candidates = [e for e in events if "googlebot" in (e.get("userAgent") or "").lower()
                      and scoped_url("https://" + (e.get("clientRequestHTTPHost") or "") + "/", site.domain)]
        verified, unverified = Counter(), Counter()
        networks = []
        if candidates:
            # Fetch Google's public list without forwarding the Cloudflare token.
            try:
                ranges = session.get(GOOGLE_RANGES, timeout=15)
                ranges.raise_for_status()
                networks = [ipaddress.ip_network(v) for p in ranges.json()["prefixes"]
                            for k, v in p.items() if k in {"ipv4Prefix", "ipv6Prefix"}]
            except (requests.RequestException, ValueError, KeyError):
                networks = []
        for event in candidates:
            action = (event.get("action") or "unknown").lower()
            try:
                address = ipaddress.ip_address(event.get("clientIP") or "")
                matched = any(address in network for network in networks if network.version == address.version)
            except ValueError:
                matched = False
            (verified if matched else unverified)[action] += 1
        return {"state": "sampled", "hours": hours, "events_returned": len(events),
                "limit_reached": len(events) >= 1000, "verified_googlebot_ua_actions": dict(verified),
                "unverified_googlebot_ua_actions": dict(unverified),
                "ip_ranges_available": bool(networks) if candidates else None,
                "verified_mitigations": sum(v for k, v in verified.items() if k in MITIGATION),
                "note": "Adaptive sample; no observed events does not prove absence. No IPs or raw event data retained."}
    except (requests.RequestException, KeyError, TypeError, ValueError, StopIteration, IndexError) as exc:
        return {"state": "unavailable", "reason": type(exc).__name__}


def findings(result):
    out = []
    def add(code, state, detail, action):
        out.append({"code": code, "state": state, "detail": detail, "next_action": action})
    snap = result["inspection_snapshot"]
    if snap.get("verdict_records") and snap["indexed"] / snap["verdict_records"] < .1:
        add("index_suppression", "observed", "Under 10% PASS in stored usable inspections; not a live inventory denominator.",
            "Reconcile current sitemap URLs, then inspect representative unknown and crawled URLs.")
    sm = result["search_console"]["sitemaps"]
    if sm.get("state") in {"live", "snapshot"}:
        rows = sm.get("rows", [])
        if any(number(r.get("errors")) or str(r.get("pending")).lower() == "true" for r in rows):
            add("gsc_sitemap_errors", "observed", "At least one submitted sitemap is pending or has errors.", "Review exact submitted sitemap records.")
        elif rows:
            add("gsc_sitemap_download", "observed", "No errors or pending flags in returned sitemap rows.", "Do not infer URL discovery from sitemap acceptance.")
        else:
            add("gsc_no_sitemaps", "observed", "No submitted sitemap returned for the selected property.", "Check the property and sitemap submission history before any changes.")
    if result["sitemap_inventory"].get("state") == "partial":
        add("sitemap_partial", "unresolved", "Live sitemap crawl incomplete or invalid.", "Inspect failed XML files before treating URLs as missing.")
    if result.get("sitemap_outside_property"):
        add("property_scope", "observed", "Some live sitemap URLs fall outside the selected GSC property.", "Check canonical host/protocol and verify a matching property; do not change redirects automatically.")
    for p in result["page_probes"]:
        if p.get("property_contains_url") is False or False in p.get("canonical_in_property", []):
            add("sample_property_scope", "observed", p["url"], "Verify the final canonical is covered by the GSC property.")
        if p.get("robots_googlebot_allowed") is False:
            add("sample_robots_block", "observed", p["url"], "Review the matching Googlebot robots rule; retain deliberate exclusions.")
        if p.get("status") != 200 or p.get("state") != "ok" or p.get("cf_mitigated"):
            add("sample_fetch", "observed", p["url"] + " " + str(p.get("status")) + " " + p["state"],
                "Inspect the response/redirect or challenge; public probe is not verified Googlebot.")
        if p.get("canonical_matches_final") is False:
            add("sample_canonical", "observed", p["url"], "Review duplicate or non-self canonical declarations against the intended cluster owner.")
        if (p.get("meta_noindex") or p.get("header_noindex")) and not p["intentional_noindex"]:
            add("sample_noindex", "observed", p["url"], "Identify whether the noindex comes from HTML or HTTP headers; confirm intent in WordPress before changing.")
    cf = result["cloudflare"]
    if cf.get("verified_mitigations"):
        add("waf_googlebot", "observed", "Verified Google crawler IP and Googlebot UA mitigation in sampled events.",
            "Review matching WAF events and rule IDs in Cloudflare; narrow any exception to verified crawlers.")
    elif cf.get("state") != "sampled":
        add("waf_unchecked", "unresolved", cf.get("reason", "not checked"), "Read Cloudflare Security Events with a Zone Analytics Read credential.")
    else:
        add("waf_sample", "inconclusive", "No verified mitigation in returned sample.", "Check longer history and origin access logs; zero sampled events is not clearance.")
    add("manual_actions_and_quality", "unresolved", "The API cannot establish manual actions, quality suppression or historical origin availability.",
        "Check Search Console Manual Actions, Security Issues, Crawl Stats and live URL test; then compare content duplication and internal discovery.")
    return out


def diagnose(site, *, root=Path("data/gsc"), offline=False, sample=8, gsc_sample=3, cf_hours=24,
             public_session=None, google_session=None, cf_token=None):
    folder = Path(root) / site.domain
    meta = read_meta(folder / "meta.json")
    rows = read_rows(folder / "index.csv")
    pages = read_rows(folder / "pages.csv")
    sm = read_rows(folder / "sitemaps.csv")
    cached_prop = meta.get("property") or site.gsc_property
    prop = cached_prop
    result = {"domain": site.domain, "checked_at": utcnow().isoformat(), "read_only": True,
              "search_console": {"configured_property": site.gsc_property, "snapshot_meta": meta,
                  "property_state": "snapshot" if meta.get("property") else "unverified_config",
                  "sitemaps": {"state": "snapshot" if sm is not None else "unavailable", "rows": sm or []},
                  "fresh_inspections": []},
              "traffic_snapshot": {"state": "snapshot" if pages is not None else "unavailable",
                  "clicks": sum(number(r.get("clicks")) for r in pages or []) if pages is not None else None,
                  "impressions": sum(number(r.get("impressions")) for r in pages or []) if pages is not None else None},
              "sitemap_inventory": {"state": "not_checked"}, "robots": [], "page_probes": [],
              "cloudflare": {"state": "not_checked", "reason": "offline mode"}}
    sc = result["search_console"]
    if not offline:
        try:
            gs = google_session or (gsc.authed_session() if gcp.available() else None)
            if gs is None:
                sc["live_error"] = "Google service account not configured"
            else:
                available = gsc.list_properties(gs)
                resolved = gsc.resolve_property(site, available)
                if resolved:
                    prop = resolved
                    sc["property_state"] = "live"
                    try:
                        sc["sitemaps"] = {"state": "live", "rows": gsc.list_sitemaps(gs, prop)}
                    except Exception as exc:
                        sc["sitemap_live_error"] = type(exc).__name__
                else:
                    sc["live_error"] = "No accessible matching property"
                    gs = None
        except (Exception, SystemExit) as exc:
            sc["live_error"] = type(exc).__name__
            gs = None
        public = public_session or requests.Session()
        public.headers.update({"User-Agent": site.user_agent})
        home = "https://" + site.domain + "/"
        # Probe both HTTPS host variants; HTTP redirects are captured separately.
        variants = [home, "https://www." + site.domain.removeprefix("www.") + "/", "http://" + site.domain + "/"]
        home_results = [get_public(public, u, site.domain)[0] for u in dict.fromkeys(variants)]
        result["host_probes"] = home_results
        robots_by_origin, declared = {}, []
        origins = {urlsplit(home).scheme + "://" + urlsplit(home).netloc}
        for h in home_results:
            final = h.get("final_url", "")
            if scoped_url(final, site.domain):
                p = urlsplit(final)
                origins.add(p.scheme + "://" + p.netloc)
        for origin in sorted(origins):
            probe, txt, maps = robots_check(public, origin + "/robots.txt", site.domain)
            robots_by_origin[origin] = txt
            result["robots"].append({**probe, "declared_sitemaps": maps, "rules_available": txt is not None})
            declared.extend(maps)
        roots = list(dict.fromkeys([*site.sitemaps, *declared] or [home + "sitemap_index.xml"]))
        inv, urls = sitemap_inventory(public, site.domain, roots)
        result["sitemap_inventory"] = inv
        result["sitemap_outside_property"] = sum(in_property(u, prop) is False for u in urls)
        cached_urls = {r["url"] for r in rows or [] if r.get("url")}
        result["sitemap_reconciliation"] = {"live_inventoried_urls": len(urls),
            "with_snapshot_record": len(urls & cached_urls),
            "without_snapshot_record": len(urls - cached_urls),
            "snapshot_not_in_fetched_sitemaps": len(cached_urls - urls) if inv["state"] == "complete" else None,
            "note": "Exact URL match; a snapshot record absent from sitemap is not necessarily deleted."}
        targets = choose_sample(urls or {u for u in cached_urls if scoped_url(u, site.domain)}, rows, home, sample)
        for url in targets:
            p = urlsplit(url)
            origin = p.scheme + "://" + p.netloc
            if origin not in robots_by_origin:
                probe, txt, maps = robots_check(public, origin + "/robots.txt", site.domain)
                robots_by_origin[origin] = txt
                result["robots"].append({**probe, "declared_sitemaps": maps, "rules_available": txt is not None})
            result["page_probes"].append(page_probe(public, url, site, prop, robots_by_origin[origin]))
        if gs and sc["property_state"] == "live":
            for url in [u for u in targets if in_property(u, prop)][:gsc_sample]:
                try:
                    resp = gs.post(gsc.INSPECT, json={"inspectionUrl": url, "siteUrl": prop, "languageCode": "en-US"}, timeout=30)
                    resp.raise_for_status()
                    status = resp.json().get("inspectionResult", {}).get("indexStatusResult", {})
                    sc["fresh_inspections"].append({"url": url, "state": "live_api_index_snapshot",
                        **{k: status.get(k) for k in ("verdict", "coverageState", "indexingState", "robotsTxtState",
                            "pageFetchState", "lastCrawlTime", "userCanonical", "googleCanonical")},
                        "sitemaps_reported": len(status.get("sitemap") or []),
                        "referring_urls_reported": len(status.get("referringUrls") or [])})
                except Exception as exc:
                    sc["fresh_inspections"].append({"url": url, "state": "unavailable", "error": type(exc).__name__})
        result["cloudflare"] = cloudflare_check(site, cf_token if cf_token is not None else os.environ.get("CF_ANALYTICS_READ_TOKEN", ""), cf_hours)
    sc["property"] = prop
    sc["property_type"] = "domain" if prop.startswith("sc-domain:") else "url-prefix" if prop else "unknown"
    result["inspection_snapshot"] = inspection_summary(rows, cached_prop)
    result["findings"] = findings(result)
    return result


def run(cfg, args):
    if args.apply:
        raise SystemExit("index-diagnose is read-only; --apply is not permitted")
    if not 1 <= args.sample <= 25 or not 0 <= args.gsc_sample <= min(args.sample, 10) or not 1 <= args.cf_hours <= 168:
        raise SystemExit("Use --sample 1..25, --gsc-sample 0..min(sample,10), --cf-hours 1..168")
    requested = set(args.site or [])
    unknown = requested - {s.domain for s in cfg.sites}
    if unknown:
        raise SystemExit("Unknown configured site(s): " + ", ".join(sorted(unknown)))
    sites = [s for s in cfg.sites if not requested or s.domain in requested]
    report = {"schema": 1, "read_only": True, "mode": "offline" if args.offline else "live_with_snapshot_fallback",
              "sites": [diagnose(s, offline=args.offline, sample=args.sample, gsc_sample=args.gsc_sample,
                                 cf_hours=args.cf_hours) for s in sites]}
    output = Path(args.out) / "index-diagnose.json"
    safeio.write_text(output, json.dumps(report, indent=2, ensure_ascii=False))
    for result in report["sites"]:
        sc, snap, inv = result["search_console"], result["inspection_snapshot"], result["sitemap_inventory"]
        print(f"{result['domain']}: property={sc['property']} ({sc['property_state']}); "
              f"indexed={snap.get('indexed')}/{snap.get('verdict_records')} stored verdicts; "
              f"sitemaps={sc['sitemaps']['state']}; live inventory={inv.get('unique_urls')} ({inv['state']}); "
              f"cloudflare={result['cloudflare']['state']}")
        for f in result["findings"]:
            print(f"  {f['state']} {f['code']}: {f['detail']}")
    print(f"Report: {output} (no website, Google submission, Cloudflare configuration or ledger writes)")
