"""Site-level search health: is a site's Google traffic falling, since when, and what can be ruled out.

Page-level index verdicts (ace/gsc.py) cannot say why a whole site has no search traffic. This module
reads, per site and read-only:

1. trend    up to 16 months of daily Search Console clicks, impressions and position, grouped into
            weeks; the last COMPLETE_LAG days are left out (Search Console's data is not final yet);
2. verdict  `never_ranked` (the baseline weeks never had real demand), `dropping` (the last RECENT
            weeks hold under DROP_SHARE of the baseline's clicks), `rising`, or `stable`; for a drop,
            the week it started and every confirmed Google update (data/google-updates.yaml) whose
            window it starts in (or within UPDATE_GRACE_DAYS after): *coincides with*, never "caused by";
3. technical what can be ruled out: robots.txt blocks every crawler from the whole site, the home page's
            URL inspection (verdict, robots, fetch, canonical), the sitemaps Google holds (when it last
            read them, errors) against the sitemap the site serves now.

Writes data/search-health.json (counts only, no query text) and feeds alerts.search_alerts:
`search-drop:<site>`. Nothing here writes to a website.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote

OUT = Path("data/search-health.json")
UPDATES = Path("data/google-updates.yaml")
HISTORY_DAYS = 480        # Search Console keeps 16 months
COMPLETE_LAG = 3          # days at the end that are not final yet
RECENT = 3                # weeks compared ...
BASELINE = 8              # ... against the 8 weeks before them (skipping SKIP weeks between)
SKIP = 1
DROP_SHARE = 0.5          # recent clicks under half the baseline's: dropping
RISE_SHARE = 1.5
MIN_WEEKLY_CLICKS = 5     # a baseline under this and under MIN_WEEKLY_IMPRESSIONS never ranked
MIN_WEEKLY_IMPRESSIONS = 500
UPDATE_GRACE_DAYS = 7
UA = "Mozilla/5.0 (compatible; ace-search-health; +https://github.com/douphealth/amazon-optimization)"


@dataclass
class Week:
    start: str
    clicks: float
    impressions: float
    position: float | None   # impression-weighted


def load_updates(path: Path = UPDATES, problems: list[str] | None = None) -> list[dict]:
    """[{name, start, end}] with ISO dates. An unreadable file or entry is skipped and named in `problems`
    (run() records them in search-health.json: never read as "no updates")."""
    import yaml
    problems = [] if problems is None else problems
    try:
        doc = yaml.safe_load(Path(path).read_text()) or {}
    except (OSError, ValueError, yaml.YAMLError) as exc:
        problems.append(f"{path} unreadable ({type(exc).__name__})")
        return []
    out = []
    for i, u in enumerate(doc.get("updates") or []):
        try:
            out.append({"name": str(u["name"]), "start": date.fromisoformat(str(u["start"])).isoformat(),
                        "end": date.fromisoformat(str(u.get("end") or u["start"])).isoformat()})
        except (KeyError, TypeError, ValueError, AttributeError):
            problems.append(f"{path} entry {i + 1} has no valid name/start/end")
    return out


def weekly(rows: list[dict], last_day: date) -> list[Week]:
    """Daily Search Console rows ({keys: [date], clicks, impressions, position}) as Monday weeks, oldest
    first; only whole weeks that end on or before `last_day`."""
    acc: dict[date, list[float]] = {}
    for r in rows:
        try:
            d = date.fromisoformat(r["keys"][0])
        except (KeyError, IndexError, ValueError):
            continue
        w = d - timedelta(days=d.weekday())
        a = acc.setdefault(w, [0.0, 0.0, 0.0])
        a[0] += float(r.get("clicks") or 0)
        a[1] += float(r.get("impressions") or 0)
        a[2] += float(r.get("position") or 0) * float(r.get("impressions") or 0)
    return [Week(w.isoformat(), a[0], a[1], round(a[2] / a[1], 1) if a[1] else None)
            for w, a in sorted(acc.items()) if w + timedelta(days=6) <= last_day]


def _sum(weeks: list[Week], attr: str) -> float:
    return sum(getattr(w, attr) for w in weeks)


def _position(weeks: list[Week]) -> float | None:
    imp = _sum(weeks, "impressions")
    return round(sum((w.position or 0) * w.impressions for w in weeks) / imp, 1) if imp else None


def verdict(weeks: list[Week], updates: list[dict]) -> dict:
    """The site's state from its weekly series (see the module docstring)."""
    if len(weeks) < RECENT + SKIP + 2:
        return {"state": "unknown", "reason": f"only {len(weeks)} complete week(s) of Search Console data"}
    recent = weeks[-RECENT:]
    base = weeks[-(RECENT + SKIP + BASELINE):-(RECENT + SKIP)]
    b_clicks, r_clicks = _sum(base, "clicks") / len(base), _sum(recent, "clicks") / len(recent)
    b_imp, r_imp = _sum(base, "impressions") / len(base), _sum(recent, "impressions") / len(recent)
    peak = max(weeks, key=lambda w: (w.clicks, w.impressions))
    out = {"baseline_weeks": f"{base[0].start}..{base[-1].start}", "recent_weeks": f"{recent[0].start}..{recent[-1].start}",
           "baseline_clicks_per_week": round(b_clicks, 1), "recent_clicks_per_week": round(r_clicks, 1),
           "baseline_impressions_per_week": round(b_imp), "recent_impressions_per_week": round(r_imp),
           "baseline_position": _position(base), "recent_position": _position(recent),
           "peak_week": peak.start, "peak_clicks": round(peak.clicks), "peak_impressions": round(peak.impressions)}
    if b_clicks < MIN_WEEKLY_CLICKS and b_imp < MIN_WEEKLY_IMPRESSIONS:
        # a site that lost its demand long ago also reads "never ranked" on the recent baseline: say when
        # it last had demand, so the two cases are told apart
        had = [w for w in weeks if w.impressions >= MIN_WEEKLY_IMPRESSIONS or w.clicks >= MIN_WEEKLY_CLICKS]
        out.update(state="never_ranked" if not had else "lost_earlier",
                   last_week_with_demand=had[-1].start if had else None)
        if had:
            out.update(_drop_start(weeks, updates, threshold=MIN_WEEKLY_IMPRESSIONS, attr="impressions"))
        return out
    share = r_clicks / b_clicks if b_clicks else (1.0 if not r_clicks else RISE_SHARE)
    out["clicks_share"] = round(share, 3)
    if share < DROP_SHARE:
        out["state"] = "dropping"
        out.update(_drop_start(weeks[-(RECENT + SKIP + BASELINE):], updates, threshold=b_clicks * 0.6, attr="clicks"))
    elif share >= RISE_SHARE:
        out["state"] = "rising"
    else:
        out["state"] = "stable"
    return out


def _drop_start(weeks: list[Week], updates: list[dict], threshold: float, attr: str) -> dict:
    """The first week from which `attr` stayed under `threshold`, and the updates it coincides with."""
    start = None
    for i, w in enumerate(weeks):
        if all(getattr(x, attr) < threshold for x in weeks[i:]):
            start = w
            break
    if start is None:
        return {}
    s = date.fromisoformat(start.start)
    hits = [u["name"] for u in updates
            if date.fromisoformat(u["start"]) - timedelta(days=6) <= s
            <= date.fromisoformat(u["end"]) + timedelta(days=UPDATE_GRACE_DAYS)]
    return {"drop_week": start.start, "coincides_with": hits}


# ---------- what can be ruled out ----------

def robots_blocks_all(text: str) -> bool:
    """True when robots.txt disallows the whole site to every crawler or to Googlebot."""
    groups, agents, rules, in_rules = [], [], [], False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = (p.strip() for p in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            if in_rules:
                groups.append((agents, rules))
                agents, rules, in_rules = [], [], False
            agents.append(value.lower())
        elif key in ("allow", "disallow"):
            in_rules = True
            rules.append((key, value))
    groups.append((agents, rules))
    for agents, rules in groups:
        if any(a in ("*", "googlebot") for a in agents):
            if ("disallow", "/") in rules and not any(k == "allow" and v in ("/", "/*") for k, v in rules):
                return True
    return False


def _count_locs(http, url: str, depth: int = 0) -> int | None:
    try:
        r = http.get(url, headers={"User-Agent": UA}, timeout=30)
    except Exception:
        return None
    if r.status_code != 200:
        return None
    locs = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", r.text)
    if "<sitemapindex" in r.text and depth == 0:
        counts = [_count_locs(http, u, 1) for u in locs]
        return None if any(c is None for c in counts) else sum(counts)
    return len(locs)


def technical(session, http, site_url: str, prop: str, inspect_url: str) -> dict:
    """Robots, the home page's URL inspection and the sitemaps, as far as they can be read."""
    out: dict = {}
    try:
        r = http.get(site_url.rstrip("/") + "/robots.txt", headers={"User-Agent": UA}, timeout=30)
        out["robots"] = ("blocks_all" if robots_blocks_all(r.text) else "allows") if r.status_code == 200 else f"http_{r.status_code}"
    except Exception as exc:
        out["robots"] = f"unreadable ({type(exc).__name__})"
    try:
        r = session.post(inspect_url, json={"inspectionUrl": site_url, "siteUrl": prop}, timeout=60)
        ir = (r.json().get("inspectionResult") or {}).get("indexStatusResult") or {} if r.ok else {}
        out["home"] = {k: ir.get(k) for k in ("verdict", "coverageState", "robotsTxtState", "indexingState",
                                             "pageFetchState", "googleCanonical", "userCanonical", "lastCrawlTime")} if ir else {"error": f"http_{r.status_code}"}
    except Exception as exc:
        out["home"] = {"error": type(exc).__name__}
    from .gsc import API
    try:
        r = session.get(f"{API}/sites/{quote(prop, safe='')}/sitemaps", timeout=60)
        maps = r.json().get("sitemap", []) if r.ok else []
    except Exception:
        maps = []
    held = []
    for m in maps:
        held.append({"path": m.get("path", ""), "last_downloaded": (m.get("lastDownloaded") or "")[:10],
                     "errors": int(m.get("errors") or 0), "warnings": int(m.get("warnings") or 0),
                     # web pages only: Search Console also counts the images a sitemap lists
                     "google_urls": sum(int(c.get("submitted") or 0) for c in m.get("contents") or [] if c.get("type") == "web")})
    out["sitemaps"] = held
    index = next((m for m in held if m["path"].rstrip("/").endswith("sitemap_index.xml")), None)
    if index:
        live = _count_locs(http, index["path"])
        index["live_urls"] = live
        if live and index["google_urls"] > 2 * live:
            out["sitemap_mismatch"] = (f"Google's read of {index['path']} on {index['last_downloaded']} counted "
                                       f"{index['google_urls']} URLs; the site serves {live} now")
    out["sitemap_errors"] = sum(m["errors"] for m in held)
    return out


def ruled_out(tech: dict) -> list[str]:
    """What the technical reads rule out as a cause."""
    out = []
    if tech.get("robots") == "allows":
        out.append("robots.txt does not block Google")
    home = tech.get("home") or {}
    if home.get("verdict") == "PASS":
        out.append("the home page is indexed and fetched successfully")
    if home.get("googleCanonical") and home.get("googleCanonical") == home.get("userCanonical"):
        out.append("Google keeps the site's own canonical for the home page")
    if tech.get("sitemaps") and not tech.get("sitemap_errors"):
        out.append("no sitemap errors in Search Console")
    return out


def run(cfg, session=None, http=None, today: date | None = None, updates: list[dict] | None = None, log=print) -> dict:
    from . import gsc
    import requests
    session = session or gsc.authed_session()
    http = http or requests.Session()
    today = today or date.today()
    problems: list[str] = []
    updates = load_updates(problems=problems) if updates is None else updates
    last = today - timedelta(days=COMPLETE_LAG)
    available = gsc.list_properties(session)
    doc = {"generated": today.isoformat(), "data_through": last.isoformat(), "updates_known": len(updates),
           "updates_problems": problems, "sites": {}}
    for site in cfg.sites:
        prop = gsc.resolve_property(site, available)
        if not prop:
            doc["sites"][site.domain] = {"state": "unknown", "reason": "no Search Console property the service account can read"}
            continue
        try:
            rows = gsc._query(session, prop, {"startDate": (last - timedelta(days=HISTORY_DAYS)).isoformat(),
                                              "endDate": last.isoformat(), "dimensions": ["date"], "rowLimit": 1000})
        except Exception as exc:
            doc["sites"][site.domain] = {"state": "unknown", "reason": f"Search Console query failed ({type(exc).__name__})"}
            continue
        weeks = weekly(rows, last)
        entry = {"property": prop, **verdict(weeks, updates)}
        entry["technical"] = technical(session, http, f"https://{site.domain}/", prop, gsc.INSPECT)
        entry["ruled_out"] = ruled_out(entry["technical"])
        entry["weeks"] = [[w.start, round(w.clicks), round(w.impressions), w.position] for w in weeks[-26:]]
        doc["sites"][site.domain] = entry
        log(f"{site.domain}: {entry['state']}" + (f" since {entry['drop_week']}" if entry.get("drop_week") else "")
            + (f" (coincides with {', '.join(entry['coincides_with'])})" if entry.get("coincides_with") else ""))
    doc["shared_drop_weeks"] = shared_drops(doc["sites"])
    for week, sites in doc["shared_drop_weeks"].items():
        log(f"{len(sites)} sites lost their search demand in the week of {week}: {', '.join(sites)}")
    return doc


def shared_drops(sites: dict) -> dict[str, list[str]]:
    """{week: [sites]} where two or more sites' drops start in the same week: a shared cause (a host,
    theme, plugin or network change, or a Google update not in the list) is more likely than chance."""
    by: dict[str, list[str]] = {}
    for domain, e in sites.items():
        if isinstance(e, dict) and e.get("drop_week"):
            by.setdefault(e["drop_week"], []).append(domain)
    return {w: sorted(d) for w, d in sorted(by.items()) if len(d) >= 2}


def write(doc: dict, path: Path = OUT) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")


def load(path: Path = OUT) -> dict | None:
    try:
        doc = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None
