"""Alerts: conditions that need a person, as data/alerts.json and as GitHub Issues.

Conditions (each has a stable key; one open issue per key):

    run-idle:<workflow>     the run did nothing: every data and fix step skipped (health.json)
    run-failed:<workflow>   a step failed (health.json)
    breaker:<workflow>      the Amazon circuit breaker tripped (health.json)
    stale-data              a source the last pull skipped or failed, or data older than 10 days
    link-loss:<site>        the site lost more than 10% of its Amazon links on the pages both of
                            the latest two reports crawled; it stays open while the latest report
                            still has that loss against the report before the loss was first seen.
                            Boxes removed on purpose (data/edits.csv) do not count; closing the
                            issue by hand accepts the loss
    noindex:<site>          a page with Amazon links (or recorded Amazon clicks) turned noindex
                            since the previous report; `noindex_ok` in sites.yaml (a regex of
                            paths) lists pages that are meant to be noindex. It stays open while
                            such a page is still noindex in the latest report
    ga4-organic:<site>      Google Analytics records ~0 organic visits while Search Console and
                            Bing report 30 or more clicks (the tag or the property is wrong)
    revenue-data            once Associates exports are imported (data/associates/summary.json), some
                            site's earnings are not current: a tracking ID no export covers
                            (`missing`, info) or whose newest covered day is over 10 days old
                            (`stale`, warning). States per site and tracking ID, no amounts
                            (ace/associates.py revenue_states). A measured $0 is no alert.
    regression:<site>       edits after which the page did worse (data/lift.json, ace/lift.py): a
                            significant fall, a page that turned noindex, left Google's index or
                            lost its Amazon links, or a whole group of edits down 25% or more
    schedule:weekly|daily   the scheduled run did not happen (weekly: none in 8 days; daily: none
                            in 2 days) or started late (with the run list from GitHub)
    keep-modified:<site>    the site's saves cannot keep WordPress's modified date (the AEO helper's
                            keep_modified is missing, or a save moved the date anyway): optional box
                            and link saves wait there; deadline work (compliance fixes, Amazon's
                            24-hour rule, box takedowns) goes out and moves the date (ace/quiet.py). From the newest
                            reports/*/keep-modified.json that names the site; it closes when a later
                            run's saves keep the date again
    product-deadline:unverified
                            pages whose product content is past Amazon's 24-hour limit and is not proven gone
                            (data/products/deadline-health.json, `ace expire-boxes`), per site with the reason
                            a site gave for refusing the save and what removes it
    push-failed:<workflow>:<run id>
                            the run could not push its work (`ace alerts --push-failed ARTIFACT`,
                            run by the workflow after a failed push): its live edits are only in
                            that artifact. It never closes itself; a person restores the work.
                            The failed run cannot push data/alerts.json, so every later
                            `--publish` run rebuilds these alerts from the open issues.

`ace alerts --publish` keeps one open issue per key (label `ace-alert`, the key in a hidden HTML
comment), rewrites its body when the condition changes and closes it when the condition clears.
A condition is only closed when this run could check it (e.g. link loss needs two reports), so a
missing input never closes an issue. Both workflows share data/alerts.json: an alert this run
could not check (the other workflow's run-* alerts, link loss without two reports ...) is carried
over unchanged, with its `since` date and body. With ALERT_WEBHOOK_URL set, each change is also
POSTed there.

data/alerts.json is merged key by key when two runs' pushes meet (`python -m ace.alerts merge`,
tools/push.sh): the replayed run's alerts win within the scopes it checked, the branch's elsewhere.

The repository is public: titles and bodies hold only the sites' own public URLs, counts and the
*names* of secrets. Everything published passes `public_safe`, which removes other links (Amazon
included) and anything that looks like a credential.
"""
from __future__ import annotations

import csv
import json
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

import requests

from . import safeio
from . import data, health
from .config import norm_url
from .lift import AMAZON_REMOVALS as REMOVALS, edit_status

ALERTS = Path("data/alerts.json")
LABEL = "ace-alert"
MARKER = re.compile(r"<!--\s*ace-alert-key:\s*([A-Za-z0-9._:/-]+)\s*-->")
LINK_LOSS_SHARE = 0.10    # more than this share of links gone on common URLs
LINK_LOSS_MIN = 2         # and at least this many links, so one link on a tiny site is not an alert
GA4_MIN_CLICKS = 30
GA4_ZERO = 2              # this many organic sessions or fewer counts as "about zero"
WEEKLY_DAYS = 8
DAILY_DAYS = 2
LATE_HOURS = 3
ARTIFACT_DAYS = 90        # how long the workflows keep the work a failed push left behind
SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}
LIFT_RULES = {"noindex": "turned noindex after the edit", "lost_index": "dropped out of Google's index after the edit",
              "amazon_links_gone": "lost all Amazon links after the edit"}
SECRETS_FOR = {
    "pull": "GSC_SERVICE_ACCOUNT_JSON, BING_API_KEY",
    "fix": "WP_AUTH_<DOMAIN> (one per WordPress site), AMAZON_CREATORS_CREDENTIAL_ID, AMAZON_CREATORS_CREDENTIAL_SECRET",
    "refresh": "AMAZON_CREATORS_CREDENTIAL_ID, AMAZON_CREATORS_CREDENTIAL_SECRET, WP_AUTH_<DOMAIN>",
    "submit": "INDEXNOW_KEY",
    "gsc": "GSC_SERVICE_ACCOUNT_JSON", "ga4": "GSC_SERVICE_ACCOUNT_JSON", "inspect": "GSC_SERVICE_ACCOUNT_JSON",
    "bing": "BING_API_KEY",
}


@dataclass
class Alert:
    key: str
    severity: str
    title: str
    body: str
    urls: list[str] = field(default_factory=list)
    since: str = ""


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-") or "run"


def in_scope(key: str, checked) -> bool:
    return any(key == c or key.startswith(c + ":") for c in checked)


# ---------- public safety ----------

SECRET_NAME = re.compile(r"SECRET|TOKEN|PASSWORD|PASSWD|AUTH|CREDENTIAL|WEBHOOK|API_KEY|_KEY$|PRIVATE", re.I)
SECRET_SHAPES = [
    re.compile(r"-----BEGIN [A-Z ]+-----.*?-----END [A-Z ]+-----", re.S),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bamzn1\.[A-Za-z0-9._-]+"), re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{8,}", re.I),
    # long opaque strings (keys, tokens, signatures): letters and digits mixed, no hyphen, so URL slugs survive
    re.compile(r"(?<![A-Za-z0-9+_=])(?=[A-Za-z0-9+_=]*\d)(?=[A-Za-z0-9+_=]*[A-Za-z])[A-Za-z0-9+_=]{32,}"),
]
URL = re.compile(r"https?://[^\s<>()\"'`\]]+")


def _allowed(url: str, hosts: set[str]) -> bool:
    host = urlsplit(url).netloc.lower().split("@")[-1].split(":")[0].removeprefix("www.")
    return host in hosts


def public_safe(text: str, hosts: set[str], env=None) -> str:
    """Text fit for a public issue: links only to the given hosts, no credential values."""
    env = os.environ if env is None else env
    for name, value in env.items():
        if value and len(value) >= 8 and SECRET_NAME.search(name):
            text = text.replace(value, "[redacted]")
    for shape in SECRET_SHAPES:
        text = shape.sub("[redacted]", text)
    return URL.sub(lambda m: m.group(0) if _allowed(m.group(0), hosts) else "[link removed]", text)


def safe_alert(alert: Alert, hosts: set[str], env=None) -> Alert:
    return Alert(key=alert.key, severity=alert.severity if alert.severity in SEVERITY_ORDER else "warning",
                 title=public_safe(alert.title, hosts, env)[:200], body=public_safe(alert.body, hosts, env),
                 urls=[u for u in alert.urls if _allowed(u, hosts) and public_safe(u, hosts, env) == u][:25], since=alert.since)


# ---------- conditions ----------

def run_alerts(h: dict) -> tuple[list[Alert], list[str]]:
    run = h.get("run") or {}
    name = run.get("workflow") or "run"
    wf = slug(name)
    steps = run.get("steps") or {}
    out = []
    if not h.get("did_work", True):
        skipped = [f"- `{s}`: {state}" + (f" (needs secrets: {SECRETS_FOR[s]})" if s in SECRETS_FOR and state != health.NOT_REACHED else "")
                   for s, state in steps.items() if s in health.WORK_STEPS]
        failed_first = any(str(state).startswith("failed") for state in steps.values())
        out.append(Alert(f"run-idle:{wf}", "warning", f"{name}: the run did nothing",
                         "Every data and fix step of the latest run skipped, so nothing was pulled or changed"
                         + (": a step failed first (see the run-failed alert)." if failed_first else ", although the run shows green.")
                         + "\n\n" + "\n".join(skipped)))
    failed = [f"- `{s}`: {state}" for s, state in steps.items() if str(state).startswith("failed")]
    if failed:
        out.append(Alert(f"run-failed:{wf}", "critical", f"{name}: {len(failed)} step(s) failed",
                         "Steps that failed in the latest run:\n\n" + "\n".join(failed)))
    if h.get("breaker_tripped"):
        out.append(Alert(f"breaker:{wf}", "critical", f"{name}: Amazon Creators API circuit breaker tripped",
                         f"Three Creators API calls in a row failed, so the run stopped calling Amazon "
                         f"({h.get('creators_calls', 0)} calls made). Posts were left as they were. Usual causes: "
                         "Amazon outage, spent quota, or the account lost API access (it needs 10 qualifying sales in 30 days)."))
    return out, [f"run-idle:{wf}", f"run-failed:{wf}", f"breaker:{wf}"]


def stale_alerts(details: dict[str, str]) -> tuple[list[Alert], list[str]]:
    if not details:
        return [], ["stale-data"]
    lines = [f"- `{name}`: {why}" + (f" (secret: {SECRETS_FOR[name]})" if name in SECRETS_FOR else "")
             for name, why in details.items()]
    return [Alert("stale-data", "warning", f"Stale data: {', '.join(details)}",
                  f"These sources were skipped or failed in the last pull, or their newest data is older than "
                  f"{health.STALE_DAYS} days. Scores and alerts that depend on them are out of date.\n\n" + "\n".join(lines))], ["stale-data"]


def report_dirs(root: Path = Path("reports")) -> list[Path]:
    """Dated report folders that hold a pages.csv, oldest first."""
    if not root.exists():
        return []
    return sorted(d for d in root.iterdir() if d.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", d.name) and (d / "pages.csv").exists())


def read_pages(report: Path) -> dict[str, dict]:
    with (report / "pages.csv").open(newline="") as f:
        return {r["url"]: r for r in csv.DictReader(f)}


def _int(value) -> int:
    try:
        return int(float(value or 0))
    except ValueError:
        return 0


def read_removals(path: Path) -> dict[str, list[str]]:
    """{normalized url: [days]} of the ledger rows (data/edits.csv) that took a page's Amazon links down
    on purpose (lift.AMAZON_REMOVALS: a box removed from the dashboard, a rollback)."""
    out: dict[str, list[str]] = {}
    try:
        with path.open(newline="") as f:
            for e in csv.DictReader(f):
                if (e.get("change") or "").strip() in REMOVALS and e.get("url") and e.get("date"):
                    out.setdefault(norm_url(e["url"]), []).append(e["date"].strip()[:10])
    except OSError:
        pass
    return out


def link_loss_alerts(prev: dict[str, dict], cur: dict[str, dict], prev_name: str, cur_name: str,
                     removed: dict[str, list[str]] | None = None) -> list[Alert]:
    by_site: dict[str, list[tuple[str, int, int]]] = {}
    for url, p in prev.items():
        c = cur.get(url)
        if c is None or str(p.get("status")) != "200" or str(c.get("status")) != "200":
            continue  # only pages both crawls loaded: a failed fetch is not a lost link
        if c.get("words") not in (None, "") and _int(c.get("words")) == 0 and _int(c.get("amazon_links")) == 0:
            continue  # an empty 200 with zero words is a bad read, not a page that lost its links
        if any(d >= prev_name for d in (removed or {}).get(norm_url(url), [])):
            continue  # its links were taken down on purpose (the report dated that day was crawled before)
        by_site.setdefault(p["site"], []).append((url, _int(p.get("amazon_links")), _int(c.get("amazon_links"))))
    out = []
    for site, rows in sorted(by_site.items()):
        before, now = sum(r[1] for r in rows), sum(r[2] for r in rows)
        lost = before - now
        if before <= 0 or lost < LINK_LOSS_MIN or lost / before <= LINK_LOSS_SHARE:
            continue
        worst = sorted((r for r in rows if r[2] < r[1]), key=lambda r: (r[2] - r[1], r[0]))[:10]
        out.append(Alert(f"link-loss:{site}", "critical" if lost / before >= 0.25 else "warning",
                         f"{site} lost {lost / before:.0%} of its Amazon links",
                         f"On the {len(rows)} pages both reports crawled, {site} had {before} Amazon links on {prev_name} "
                         f"and has {now} on {cur_name} ({lost} fewer).\n\nPages that lost the most:\n\n"
                         + "\n".join(f"- {u}: {a} -> {b}" for u, a, b in worst)
                         + "\n\nPages whose box was removed on purpose (data/edits.csv) are left out. If the rest of the loss "
                         "is intended too, close this issue: the next run takes the current links as the new baseline.",
                         urls=[u for u, _, _ in worst]))
    return out


def noindex_alerts(prev: dict[str, dict], cur: dict[str, dict], allow: dict[str, str], prev_name: str, cur_name: str) -> list[Alert]:
    return [_noindex_alert(site, urls, prev_name, cur_name) for site, urls in sorted(_turned_noindex(prev, cur, allow).items())]


def _turned_noindex(prev: dict[str, dict], cur: dict[str, dict], allow: dict[str, str]) -> dict[str, list[str]]:
    """{site: [url]} earning pages indexable in `prev` that ask not to be indexed in `cur`."""
    by_site: dict[str, list[str]] = {}
    for url, p in prev.items():
        c = cur.get(url)
        if c is None or str(p.get("status")) != "200":
            continue
        earning = _int(p.get("amazon_links")) > 0 or data._num(p.get("ga_amazon_clicks", "")) > 0
        was = "noindex" in (p.get("issues") or "").split()
        now = "noindex" in (c.get("issues") or "").split()
        pattern = allow.get(p["site"]) or ""
        if earning and not was and now and not (pattern and re.search(pattern, urlsplit(url).path or "/")):
            by_site.setdefault(p["site"], []).append(url)
    return by_site


DROPPED_LOOKBACK = 7   # reports back in which a page counts as earning for the dropped-page check


def dropped_alerts(history: list[tuple[str, dict[str, dict]]], cur: dict[str, dict], cur_name: str,
                   allow: dict[str, str], coverage: dict[str, dict] | None = None,
                   unjudged: set[str] | None = None) -> list[Alert]:
    """dropped:<site>: pages with Amazon links (or recorded Amazon clicks) in any of the last
    DROPPED_LOOKBACK reports that the latest crawl no longer has at all. The crawl follows the
    sitemap, so a page that turns noindex by an X-Robots-Tag header or leaves the sitemap disappears
    instead of showing as noindex (affiliatemarketingforsuccess.com, 27 pages, 2026-12-07..09). A site
    the latest crawl has no page of is not judged (a failed crawl is not a lost page). `coverage`
    (report.load_coverage): a URL the crawl skipped (past max_urls) is not crawled, not gone, and a site
    whose child sitemap failed to load is not judged at all; its domain goes into `unjudged` so the
    caller keeps its alert as it was. The alert stays while the page is missing and closes when it is
    crawled again or listed in noindex_ok."""
    crawled = {str(r.get("site") or "") for r in cur.values()}
    skipped: set[str] = set()
    for site, cov in (coverage or {}).items():
        if not isinstance(cov, dict):
            continue
        skipped |= {norm_url(u) for u in cov.get("skipped") or []}
        if cov.get("failed_sitemaps"):
            crawled.discard(site)
            if unjudged is not None:
                unjudged.add(site)
    first_seen: dict[str, tuple[str, str]] = {}
    for name, pages in history:
        for url, p in pages.items():
            earning = _int(p.get("amazon_links")) > 0 or data._num(p.get("ga_amazon_clicks", "")) > 0
            if earning and url not in cur and url not in first_seen and str(p.get("status")) == "200" \
                    and norm_url(url) not in skipped:
                first_seen[url] = (str(p.get("site") or ""), name)
    by_site: dict[str, list[tuple[str, str]]] = {}
    for url, (site, name) in first_seen.items():
        pattern = allow.get(site) or ""
        if site in crawled and not (pattern and re.search(pattern, urlsplit(url).path or "/")):
            by_site.setdefault(site, []).append((url, name))
    out = []
    for site, items in sorted(by_site.items()):
        urls = sorted(u for u, _ in items)
        last = max(n for _, n in items)
        out.append(Alert(f"dropped:{site}", "warning",
                         f"{site}: {len(urls)} page(s) with Amazon links dropped out of the crawl",
                         f"These pages had Amazon links in the report of {last} or earlier and are not in {cur_name} at "
                         "all: the crawl follows the sitemap, so a page set to noindex (also by an X-Robots-Tag header), "
                         "redirected or deleted leaves it without showing as noindex. Open each URL and check its "
                         "status, redirect and X-Robots-Tag header. If they were pruned on purpose, add the paths to "
                         "`noindex_ok` for the site in sites.yaml.", urls[:25]))
    return out


def coverage_alerts(coverage: dict[str, dict] | None, cur_name: str) -> list[Alert]:
    """crawl-coverage:<site>: the latest crawl did not reach every sitemap URL (past the site's max_urls)
    or a child sitemap failed to load. Those pages were not checked at all this run, so no loss on them
    can be seen; the alert says so instead of leaving them silently out."""
    out = []
    for site, cov in sorted((coverage or {}).items()):
        if not isinstance(cov, dict):
            continue
        skipped, failed = list(cov.get("skipped") or []), list(cov.get("failed_sitemaps") or [])
        if not skipped and not failed:
            continue
        lines = []
        if skipped:
            lines.append(f"{len(skipped)} of {cov.get('sitemap_urls', '?')} sitemap URLs were past the crawl limit "
                         f"(max_urls in sites.yaml) and were not checked on {cur_name}. Raise max_urls for the site "
                         "if they matter; they are not counted as dropped.")
        if failed:
            lines.append(f"{len(failed)} child sitemap(s) failed to load, so the pages they list were not crawled and "
                         "dropped pages are not judged for this site until a crawl loads them:")
            lines += [f"- {u}" for u in failed[:10]]
        out.append(Alert(f"crawl-coverage:{site}", "warning",
                         f"{site}: the crawl did not cover every sitemap URL", "\n".join(lines), skipped[:25]))
    return out


def _noindex_alert(site: str, urls: list[str], prev_name: str, cur_name: str) -> Alert:
    return Alert(f"noindex:{site}", "critical", f"{site}: {len(urls)} page(s) with Amazon links turned noindex",
                 f"These pages carry Amazon links (or recorded Amazon clicks) and were indexable on {prev_name}; on "
                 f"{cur_name} they ask search engines not to index them, so they will lose their search traffic. "
                 "If that is intended, add the paths to `noindex_ok` for the site in sites.yaml.\n\n"
                 + "\n".join(f"- {u}" for u in urls[:25]), urls=urls[:25])


def _not_loaded(urls, cur: dict[str, dict]) -> bool:
    return any(str((cur.get(u) or {}).get("status")) != "200" for u in urls or [])


def still_open(found: list[Alert], previous: dict | None, reports: list[Path], prev: dict[str, dict], cur: dict[str, dict],
               allow: dict[str, str], removed: dict[str, list[str]] | None = None) -> list[Alert]:
    """link-loss and noindex compare the two newest reports, so on their own they would close at the next
    report although nothing came back. An open one is checked again against the report before the one it
    was first seen in: it stays open (with the pages still affected) until the links return or the pages
    are indexable again. Without that earlier report nothing can be checked, so it is kept as it was; so
    is one whose pages the latest crawl could not load (a failed fetch is not a recovery)."""
    have = {a.key: a for a in found}
    pages: dict[int, dict[str, dict]] = {}
    for old in (previous or {}).get("alerts", []):
        if not isinstance(old, dict):
            continue
        key = str(old.get("key") or "")
        kind, _, site = key.partition(":")
        if kind not in ("link-loss", "noindex") or not site:
            continue
        seen = [i for i, r in enumerate(reports) if r.name <= str(old.get("since") or "")[:10]]
        base = seen[-1] - 1 if seen else -1
        if base < 0:
            if key not in have:
                have[key] = _from_dict(old)
                found.append(have[key])
            continue
        if base == len(reports) - 2:  # the two newest reports are that comparison: already done
            continue
        if base not in pages:
            pages[base] = read_pages(reports[base])
        then, now = reports[base].name, reports[-1].name
        if kind == "link-loss":
            again = [a for a in link_loss_alerts(pages[base], cur, then, now, removed) if a.key == key]
            if again:
                # base to latest covers a further loss since the last report as well: keep the worse severity
                merged = again[0]
                if key in have:
                    merged.severity = min(merged.severity, have[key].severity, key=lambda s: SEVERITY_ORDER.get(s, 9))
                    merged.urls = list(dict.fromkeys(merged.urls + have[key].urls))[:25]
                    found[found.index(have[key])] = merged
                else:
                    found.append(merged)
                have[key] = merged
            elif key not in have and _not_loaded(old.get("urls"), cur):
                have[key] = _from_dict(old)
                found.append(have[key])
            continue
        urls = _turned_noindex(pages[base], cur, allow).get(site)
        if not urls:
            pattern = allow.get(site) or ""  # a page since listed in noindex_ok no longer holds the alert open
            pending = [u for u in old.get("urls") or [] if not (pattern and re.search(pattern, urlsplit(str(u)).path or "/"))]
            if key not in have and _not_loaded(pending, cur):
                have[key] = _from_dict(old)
                found.append(have[key])
            continue
        fresh = _turned_noindex(prev, cur, allow).get(site, [])
        merged = _noindex_alert(site, fresh + [u for u in urls if u not in fresh],
                                f"{then} or {reports[-2].name}" if fresh else then, now)
        if key in have:
            found[found.index(have[key])] = merged
        else:
            found.append(merged)
        have[key] = merged
    return found


def _from_dict(a: dict, today: str = "") -> Alert:
    return Alert(key=a["key"], severity=str(a.get("severity") or "warning"), title=str(a.get("title") or a["key"]),
                 body=str(a.get("body") or ""), urls=[str(u) for u in a.get("urls") or []],
                 since=str(a.get("since") or today))


def ga4_alerts(domains: list[str], data_root: Path = Path("data"), unchecked: list[str] | None = None) -> list[Alert]:
    """`unchecked` collects the domains without Analytics numbers to judge by (no meta.json, a failed
    pull): their open alert is kept as it was, not closed."""
    out = []
    for domain in domains:
        meta_path = data_root / "ga4" / domain / "meta.json"
        try:
            meta = json.loads(meta_path.read_text()) if meta_path.exists() else None
        except ValueError:
            meta = None
        tags = [str(t) for t in (meta or {}).get("unreadable_tags") or []] if isinstance(meta, dict) else []
        if not isinstance(meta, dict) or ("organic_sessions" not in meta and not tags):
            if unchecked is not None:
                unchecked.append(domain)
            continue
        gsc_rows, gsc_meta = data.load_gsc(domain, data_root / "gsc")
        google = sum(r.clicks for r in gsc_rows.values())
        bing_meta_path = data_root / "bing" / domain / "meta.json"
        try:
            bing = float((json.loads(bing_meta_path.read_text()) if bing_meta_path.exists() else {}).get("site_clicks_in_window") or 0)
        except (ValueError, AttributeError):
            bing = 0.0
        clicks = google + bing
        if "organic_sessions" not in meta:  # the site's tag sends its visits to a property no one here can read
            if clicks >= GA4_MIN_CLICKS:
                out.append(Alert(f"ga4-organic:{domain}", "warning",
                                 f"{domain}: Analytics cannot be read against {clicks:.0f} search clicks",
                                 f"The site's Analytics tag ({', '.join(tags)}) belongs to a property the engine's service account "
                                 f"cannot read, and sites.yaml lists no readable property, while Search Console reports {google:.0f} "
                                 f"clicks ({gsc_meta.get('start', '?')} to {gsc_meta.get('end', '?')}) and Bing {bing:.0f}. Amazon "
                                 "clicks and landing pages are not measured. Give the service account Viewer access to that "
                                 "property (Admin > Property access management), or add the right property to `ga4_properties` "
                                 "for the site in sites.yaml."))
            continue
        organic = float(meta.get("organic_sessions") or 0)
        if clicks < GA4_MIN_CLICKS or organic > GA4_ZERO:
            continue
        notes = [str(n) for n in meta.get("notes") or []]
        out.append(Alert(f"ga4-organic:{domain}", "warning",
                         f"{domain}: Analytics records no organic visits against {clicks:.0f} search clicks",
                         f"Google Analytics (property {meta.get('property', '?')}, {meta.get('start', '?')} to {meta.get('end', '?')}) "
                         f"records {organic:.0f} organic-search sessions, while Search Console reports {google:.0f} clicks "
                         f"({gsc_meta.get('start', '?')} to {gsc_meta.get('end', '?')}) and Bing {bing:.0f}. The Analytics tag is "
                         "probably missing or points at another property, so Amazon clicks and landing pages are not measured."
                         + ("\n\nNotes from the pull:\n\n" + "\n".join(f"- {n}" for n in notes) if notes else "")))
    return out


def search_alerts(doc: dict | None) -> list[Alert]:
    """search-drop:<site> while a site's Google clicks hold under half their baseline
    (data/search-health.json, ace/searchhealth.py), and one `search-demand` alert naming the sites with
    no search demand to monetize. Counts and dates only."""
    out: list[Alert] = []
    if not isinstance(doc, dict):
        return out
    idle = []
    for site, e in sorted((doc.get("sites") or {}).items()):
        if not isinstance(e, dict):
            continue
        if e.get("state") == "dropping":
            base, now = e.get("baseline_clicks_per_week") or 0, e.get("recent_clicks_per_week") or 0
            lines = [f"Google clicks fell from {base:g} to {now:g} a week ({e.get('baseline_weeks')} vs {e.get('recent_weeks')}); "
                     f"average position {e.get('baseline_position')} -> {e.get('recent_position')}."]
            if e.get("drop_week"):
                lines.append(f"The drop starts in the week of {e['drop_week']}.")
            if e.get("coincides_with"):
                lines.append("It coincides with: " + ", ".join(e["coincides_with"]) + ". Coinciding is not proof of cause; "
                             "after a core update Google advises judging the week after the rollout ends against the week before it began, "
                             "and improving the content of the pages that lost the most rather than making site-wide changes.")
            if e.get("ruled_out"):
                lines += ["", "Ruled out:"] + [f"- {r}" for r in e["ruled_out"]]
            if (e.get("technical") or {}).get("sitemap_mismatch"):
                lines.append(f"- not ruled out: {e['technical']['sitemap_mismatch']}")
            out.append(Alert(f"search-drop:{site}", "critical" if base >= 20 else "warning",
                             f"{site}: Google clicks down {round(100 * (1 - now / base)) if base else 100}% since {e.get('drop_week') or 'recently'}",
                             "\n".join(lines)))
        elif e.get("state") in ("never_ranked", "lost_earlier"):
            idle.append(f"- {site}: {'never had' if e['state'] == 'never_ranked' else 'has had no'} search demand"
                        + (f" since {e['last_week_with_demand']}" if e.get("last_week_with_demand") else "")
                        + f" ({e.get('recent_clicks_per_week', 0):g} clicks, {e.get('recent_impressions_per_week', 0)} impressions a week)")
    count = len(idle)  # before the notes below, which are lines about these sites, not more sites
    shared = doc.get("shared_drop_weeks") or {}
    if shared:
        idle.append("")
        idle += [f"{len(s)} sites lost their demand in the same week, {w} ({', '.join(s)}): look for a change they share "
                 "(hosting, theme, plugin, CDN, a migration) in that week before treating them separately." for w, s in shared.items()]
    if idle:
        out.append(Alert("search-demand", "warning", f"{count} site(s) have no Google search demand to monetize",
                         "Product boxes and links on these sites reach almost no search visitors; their growth work is "
                         "search visibility first (content quality, topical focus, links), monetization second:\n\n" + "\n".join(idle)))
    return out


def revenue_alerts(cfg, data_root: Path = Path("data"), today: date | None = None) -> list[Alert]:
    """One `revenue-data` alert while some site's Associates earnings are missing or stale (see
    associates.revenue_states). The body names states, tracking IDs and dates only: no amounts."""
    from . import associates
    path = associates.root_for(data_root / "associates") / "summary.json"
    unreadable = ""
    try:
        summary = json.loads(path.read_text())
    except FileNotFoundError:
        summary = None
    except (OSError, ValueError) as exc:
        summary, unreadable = None, type(exc).__name__
    if not isinstance(summary, dict) or not summary.get("tags"):
        # Nothing imported (or the summary cannot be read): revenue is unmeasured on every site. That is
        # the engine's biggest blind spot, so it is a standing blocker, never silence.
        sites = sorted(associates.expected_tags(cfg))
        why = (f"The Associates summary cannot be read ({unreadable}): re-run `ace associates` on the exports." if unreadable
               else "No Associates export has been imported, so no site's commission is measured.")
        return [Alert("revenue-data", "warning", f"Revenue not measured: no Associates reports imported ({len(sites)} sites)",
                      why + " Every site's revenue shows as `missing` (never $0), rankings stay neutral on earnings, "
                      "and no edit can be judged on commission.\n\n"
                      + "\n".join(f"- {d}: **missing**" for d in sites)
                      + "\n\nFix: in Associates Central > Reports, download the Tracking ID Summary and the Earnings "
                      "report for the last 30 days as CSV (US store, every tracking ID), put the files in "
                      "`data/associates/` and run `ace associates` (see the README, \"Associates exports\").")]
    states = associates.revenue_states(summary, associates.expected_tags(cfg), today)
    bad = {d: s for d, s in states["sites"].items() if s["state"] in ("missing", "stale")}
    if not bad:
        return []
    stale = sorted(d for d, s in bad.items() if s["state"] == "stale")
    lines = []
    for d, s in sorted(bad.items()):
        tags = ", ".join(f"`{t}` {st.replace('_', ' ')}" + (f" (newest day {states['tags'][t]['newest_day']})"
                                                           if states["tags"].get(t, {}).get("newest_day") else "")
                         for t, st in s["tags"].items()) or "no tracking ID"
        lines.append(f"- {d}: **{s['state']}** ({tags})")
    title = (f"Associates data stale for {len(stale)} site(s)" if stale
             else f"Associates earnings not imported for {len(bad)} site(s)")
    return [Alert("revenue-data", "warning" if stale else "info", title,
                  "Revenue per site is not measured where the Associates earnings are missing (no export covers the "
                  f"tracking ID) or stale (newest day over {associates.STALE_DAYS} days old). Missing is never counted as $0: "
                  "scores stay neutral and revenue shows as not measured.\n\n" + "\n".join(lines)
                  + "\n\nFix: in Associates Central > Reports, download the Tracking ID Summary (and the Earnings report) "
                  "for the last 30 days as CSV, put the files in `data/associates/` and run `ace associates` "
                  "(see the README, \"Associates exports\").")]


def guard_alerts(data_root: Path = Path("data")) -> tuple[list[Alert], bool]:
    """One `site-guard:<domain>` alert per site whose circuit breaker is open (data/guard.json, see
    ace/guard.py): new boxes and affiliate links are paused there until the regression is dealt with.
    The second value says whether guard.json was read (without it nothing was checked)."""
    try:
        doc = json.loads((data_root / "guard.json").read_text())
    except (OSError, ValueError):
        return [], False
    out = []
    for domain, s in sorted((doc.get("sites") or {}).items() if isinstance(doc, dict) else []):
        if not isinstance(s, dict) or s.get("state") != "open":
            continue
        reasons = "\n".join(f"- {r}" for r in s.get("reasons") or []) or "- (no reason recorded)"
        out.append(Alert(f"site-guard:{domain}", "warning", f"New boxes and affiliate links paused on {domain}",
                         f"The site's circuit breaker opened on {s.get('since', '')}:\n\n{reasons}\n\n"
                         "Compliance fixes and box upkeep continue. Hard-rule incidents require fresh positive "
                         "crawl or inspection evidence; an aged-out or rolled-back ledger row is not recovery. "
                         "Use `ace incident-audit` to investigate. Do not disable the guard to manufacture recovery."))
    return out, True


def fallback_alerts(data_root: Path = Path("data")) -> tuple[list[Alert], bool]:
    """`fallback:bulk` (critical) when more live boxes show the fallback box than one run should ever
    need (products.FALLBACK_MAX_PER_RUN): the Creators API is down or its credentials are gone, and the
    product content came down to stay within Amazon's 24-hour limit. Read from the box registry."""
    from . import products
    try:
        reg = json.loads((data_root / "products" / "boxes.json").read_text())
    except (OSError, ValueError):
        return [], False
    live = {u: r for u, r in reg.items() if isinstance(r, dict) and not r.get("removed_by_editor")
            and not r.get("withdrawn_by_plan") and not r.get("lost_in_rewrite")} if isinstance(reg, dict) else {}
    down = sorted(u for u, r in live.items() if r.get("fallback"))
    if len(down) <= products.FALLBACK_MAX_PER_RUN:
        return [], True
    runs = sorted({str(live[u]["fallback"]) for u in down})
    return [Alert("fallback:bulk", "critical", f"{len(down)} of {len(live)} product boxes show the fallback box",
                  f"The daily refresh could not confirm these boxes' products with Amazon (runs: {', '.join(runs[-3:])}), "
                  "so their names, images and prices were taken down to stay within Amazon's 24-hour limit on "
                  "product content. Only tagged text links are left. Usual causes: Creators API outage, spent quota "
                  "(data/amazon-usage.json, data/amazon-cooldown.json) or missing CREATORS_* secrets. The next refresh "
                  "that can confirm them rebuilds the boxes by itself.")], True


def keep_modified_alerts(reports_root: Path = Path("reports")) -> tuple[list[Alert], bool]:
    """One `keep-modified:<domain>` warning per site whose newest run could not keep the modified date
    (ace/quiet.py). The second value says whether any run recorded the state (else nothing was checked)."""
    from . import quiet
    states = quiet.latest_states(reports_root)
    out = []
    for domain, s in sorted(states.items()):
        if s.get("state") == "ok":
            continue
        moved = int(s.get("moved") or 0)
        out.append(Alert(f"keep-modified:{domain}", "warning", f"Engine saves on {domain} cannot keep the modified date",
                         f"Run {s.get('run', '')}: {int(s.get('deferred') or 0)} save(s) deferred"
                         + (f", {moved} moved the modified date" if moved else "") + f". {s.get('reason', '')}\n\n"
                         "Product boxes, rel attributes, disclosures and search titles are not content changes, so the "
                         "engine saves them only with the AEO engine helper's keep_modified (douphealth/aeo-optimization, "
                         "infra/wordpress/aeo-engine-helper.php). Install or switch the helper on for this site with the "
                         "AEO engine; the deferred saves go out on the next run that can keep the date. Only deadline "
                         "work goes out without it: compliance fixes (rel, disclosure, blocked or retired links), saves "
                         "Amazon's 24-hour limit on product content forces (the fallback box, forced rebuilds) and box "
                         "takedowns."))
    return out, bool(states)


def conflict_alerts(data_root: Path = Path("data")) -> tuple[list[Alert], bool]:
    """Other writers working against the engine's boxes (data/products/conflicts.json, ace integrity):
    `conflict-hidden:<site>` (critical) when stored boxes are stripped at render, naming the filter;
    `conflict-rewritten:<site>` when a render layer swaps the site's tracking ID; `conflict-lost:<site>`
    when an agent's rewrites drop boxes (they go back by themselves once the post is quiet); `conflict-edited:<site>`
    when someone changed the products in a box (what they took out stays out). Each closes when its pages are clear."""
    try:
        doc = json.loads((data_root / "products" / "conflicts.json").read_text())
    except (OSError, ValueError):
        return [], False
    out = []
    for site, entry in sorted((doc.get("sites") or {}).items()):
        pages = entry.get("pages") or {}
        culprits = entry.get("culprits") or []
        hidden = pages.get("hidden_at_render") or []
        if hidden:
            who = "; ".join(culprits) if culprits else ("no active Code Snippet names the box: look for a theme/plugin "
                                                         "`the_content` filter or an edge Worker")
            out.append(Alert(f"conflict-hidden:{site}", "critical",
                             f"{site}: {len(hidden)} product boxes are stored but hidden at render",
                             f"WordPress holds these boxes but the rendered page strips them. Cause: {who}. The engine never "
                             "fights a render filter (that is how two systems end up undoing each other). Decide once: "
                             "deactivate the filter to show the boxes, or run `ace withdraw` for the pages that should have "
                             "none. The boxes stay current meanwhile, so either choice is safe.", urls=hidden))
        for cls, key, sev, title, body in (
                ("rewritten_at_render", "conflict-rewritten", "warning", "boxes render with another tracking ID",
                 "The stored box carries the site's tag; a render layer (snippet, plugin or Worker) swaps it on the "
                 "page, so sales are credited to another tracking ID."),
                ("lost_in_rewrite", "conflict-lost", "warning", "boxes dropped by another writer's rewrite",
                 "Another editor or agent rewrote these posts and did not carry the box over. The engine puts each box "
                 "back once the post has been quiet for 48 hours (ace integrity --restore). If an agent keeps doing "
                 "this, have it keep `div.ace-quick-picks` when it rewrites."),
                ("retagged_in_post", "conflict-retagged", "warning", "boxes whose stored links carry another tracking ID",
                 "Someone (an agent or a link tool) rewrote the links inside the engine's stored box to another tracking "
                 "ID. The engine does not edit them back (two writers would trade edits forever): stop the other writer, "
                 "and the next rebuild writes the site's own tag."),
                ("edited", "conflict-edited", "info", "boxes edited by someone else",
                 "Someone changed the products in these boxes. Products they took out stay out on every rebuild. A product "
                 "they added or swapped in is not in the engine's record, so its price, name and image are not kept "
                 "current and a later rebuild of that box can replace it.")):
            urls = pages.get(cls) or []
            if urls:
                out.append(Alert(f"{key}:{site}", sev, f"{site}: {len(urls)} {title}", body, urls=urls))
    return out, True


def lost_boxes(data_root: Path = Path("data")) -> set[str]:
    """Pages whose box another writer's rewrite dropped, as proven by the post's revisions (data/products/
    conflicts.json, class lost_in_rewrite). `conflict-lost:<site>` carries them, with their one answer (the
    box goes back by itself), so no second alert reports the same missing links."""
    try:
        doc = json.loads((data_root / "products" / "conflicts.json").read_text())
        return {u for entry in (doc.get("sites") or {}).values() for u in (entry.get("pages") or {}).get("lost_in_rewrite") or []}
    except (OSError, ValueError, TypeError, AttributeError):
        return set()


def deadline_alert(pending: dict[str, str]) -> Alert:
    """`product-deadline:unverified`: pages that still show product content past Amazon's 24-hour limit
    (data/products/deadline-health.json). Per site, why: a site that refused the save answers with a reason
    (wp.NoAccess), and each reason has its own remedy. `pending` is {url: why}."""
    from .verification import REFUSED
    from .wp import GATE
    by_site: dict[str, list[str]] = {}
    for url in sorted(pending):
        by_site.setdefault(urlsplit(url).netloc.lower().removeprefix("www."), []).append(url)
    lines = ["The expiry sweep could not take expiring product content off these pages, or could not prove that it is gone.", ""]
    for site, urls in by_site.items():
        why = next((str(pending[u])[len(REFUSED):] for u in urls if str(pending[u]).startswith(REFUSED)), "")
        if not why:
            lines.append(f"- {site}, {len(urls)} page(s): the live page still shows the old box or did not load. Check "
                         "WordPress and the cache purge.")
        elif GATE in why:
            lines.append(f"- {site}, {len(urls)} page(s): the site's own write switch is off for this engine ({why}). The "
                         "login works; the \"Single Writer Gate\" plugin refuses the save. Only the owner changes that: "
                         "Writer Control > the site, or wp-admin > Tools on the site itself. Until then this engine can "
                         "neither renew nor take down a product box there, and every sweep fails.")
        elif re.search(r"\b401\b", why):
            lines.append(f"- {site}, {len(urls)} page(s): WordPress did not accept the login ({why}). Renew the site's "
                         "application password and its WP_AUTH secret.")
        else:
            lines.append(f"- {site}, {len(urls)} page(s): the site refused the save ({why}). Check the engine user's role and "
                         "the site's security plugins.")
    return Alert("product-deadline:unverified", "critical", f"{len(pending)} product expiry changes are not live-confirmed",
                 "\n".join(lines), urls=sorted(pending))


def index_alerts(data_root: Path = Path("data")) -> tuple[list[Alert], bool]:
    """One `index-suppressed:<domain>` alert per site Google indexes almost none of
    (data/evidence/sites.json, see ace/evidence.py): a site-level cause, not something per-URL
    submission fixes. Counts and URLs only."""
    try:
        doc = json.loads((data_root / "evidence" / "sites.json").read_text())
    except (OSError, ValueError):
        return [], False
    out = []
    for domain, s in sorted((doc.get("sites") or {}).items() if isinstance(doc, dict) else []):
        if not isinstance(s, dict) or not s.get("index_suppressed"):
            continue
        top = [p["url"] for p in s.get("index_priority") or [] if p.get("tier") == "commercial"][:10]
        out.append(Alert(f"index-suppressed:{domain}", "warning", f"Google indexes almost none of {domain}",
                         f"{s.get('indexed', 0)} of {s.get('inspected', 0)} inspected pages are indexed; "
                         f"{s.get('commercial_unindexed', 0)} unindexed pages already send Amazon clicks. Google can fetch "
                         "the pages (robots, status and canonical are checked weekly), so the cause is site-wide: check "
                         "Search Console > Manual actions and Security issues, then the site's thin or duplicate pages. "
                         "Per-URL submission will not fix it.\n\nUnindexed pages with Amazon clicks, most first:",
                         urls=top))
    return out, True


def _read_lift(path: Path) -> dict | None:
    try:
        raw = json.loads(path.read_text()) if path.exists() else None
    except ValueError:
        return None
    return raw if isinstance(raw, dict) else None


def _only_lost_its_box(e: dict, lost) -> bool:
    """Another writer dropped this page's box after the engine's save (lost_boxes), and nothing else speaks
    against the edit: the missing Amazon links are its only rule and no measured window fell."""
    return e["url"] in lost and e.get("hard_rules") == ["amazon_links_gone"] \
        and edit_status(e.get("windows") or {}, []) != "regression"


def regression_alerts(lift: dict, lost: set[str] | frozenset = frozenset()) -> list[Alert]:
    """One alert per site with edits that fell afterwards (data/lift.json). The body holds only the
    pages' URLs and counts. A page that only lost its box to another writer (`lost`, see lost_boxes) is
    not counted."""
    by_site: dict[str, list[dict]] = {}
    for e in lift.get("edits") or []:
        if isinstance(e, dict) and e.get("status") == "regression" and e.get("site") and e.get("url") \
                and not e.get("undone") and not _only_lost_its_box(e, lost):  # undone: the owner already rolled it back
            by_site.setdefault(e["site"], []).append(e)
    groups: dict[str, list[dict]] = {}
    for c in lift.get("cohorts") or []:
        if isinstance(c, dict) and c.get("status") == "regression" and c.get("site"):
            groups.setdefault(c["site"], []).append(c)
    out = []
    for site in sorted(set(by_site) | set(groups)):
        edits, cohorts = by_site.get(site, []), groups.get(site, [])
        urls = list(dict.fromkeys(e["url"] for e in sorted(edits, key=lambda e: (not e.get("hard_rules"), e.get("date", "")))))
        hard = sorted({e["url"] for e in edits if e.get("hard_rules")})
        rules: dict[str, int] = {}
        for e in edits:
            for r in e.get("hard_rules") or []:
                rules[r] = rules.get(r, 0) + 1
        lines = [f"{len(urls)} page(s) on {site} did worse after an engine edit ({len(edits)} edit(s)); "
                 f"{len(hard)} by a rule that needs no statistics."]
        if rules:
            lines.append("")
            lines += [f"- {LIFT_RULES.get(r, r)}: {n}" for r, n in sorted(rules.items())]
        if cohorts:
            lines += ["", f"{len(cohorts)} group(s) of edits of one kind fell by 25% or more together (pages per group: "
                      + ", ".join(str(int(c.get("n") or 0)) for c in cohorts) + ")."]
        if urls:
            lines += ["", "Pages:", ""] + [f"- {u}" for u in urls[:25]]
            if len(urls) > 25:
                lines.append(f"- and {len(urls) - 25} more")
        lines += ["", "Each page's before/after numbers are in data/lift.json and on the dashboard. Before undoing "
                      "anything, open the page and confirm the loss is live (a crawl that read the page as empty is not "
                      "a lost box). `python -m ace rollback --url <page>` is a dry run that names the backup it would "
                      "restore; restoring a backup from before the box takes the box's Amazon links down with it. "
                      "Add --apply only after that check."]
        out.append(Alert(f"regression:{site}", "critical" if hard else "warning",
                         f"{site}: {len(urls)} page(s) did worse after an edit" if urls else f"{site}: a group of edits did worse",
                         "\n".join(lines), urls=urls[:25]))
    return out


def sibling_removed_alerts(lift: dict, lost: set[str] | frozenset = frozenset()) -> list[Alert]:
    """One alert per site whose pages lost every Amazon link after the engine's save left them in place
    (data/lift.json `removed_by`): an aeo save, or a site filter that strips the box at render. Not an
    engine regression: no breaker, no heal, no automatic restore. The owner decides whether it stays. Pages in
    `lost` (lost_boxes) are left to their conflict-lost alert, which restores them."""
    by_site: dict[str, dict[str, dict]] = {}
    for e in lift.get("edits") or []:
        r = e.get("removed_by") if isinstance(e, dict) else None
        if isinstance(r, dict) and e.get("site") and e.get("url") and not e.get("undone") and e["url"] not in lost:
            by_site.setdefault(e["site"], {}).setdefault(e["url"], r)
    out = []
    for site, pages in sorted(by_site.items()):
        urls = sorted(pages, key=lambda u: ((pages[u].get("window") or ["", ""])[1], u), reverse=True)
        aeo = sum(1 for u in urls if pages[u].get("editor") == "aeo")
        lines = [f"{len(urls)} page(s) on {site} lost all their Amazon links after the engine's save had left them in "
                 f"place, with no engine save in between: {aeo} in a window where the other editor (aeo) saved the "
                 f"page, {len(urls) - aeo} with no recorded save at all (a site snippet or plugin that strips the box "
                 "at render, a cache, or an unrecorded edit). Not an engine regression: no breaker opens and nothing "
                 "is restored automatically.", "", "Pages (window in which the links went; aeo saves):", ""]
        for u in urls[:25]:
            r = pages[u]
            w = "–".join(r.get("window") or [])
            lines.append(f"- {u} ({w}{'; aeo ' + ', '.join(r['days']) if r.get('days') else ''})")
        if len(urls) > 25:
            lines.append(f"- and {len(urls) - 25} more")
        lines += ["", "Check whether the box is still in the post: if the stored content has it and the live page does "
                      "not, a render-time filter removes it (compare the post's raw and rendered content in the REST "
                      "API). Deciding whether that stays is the owner's call; the engine does not fight another editor."]
        out.append(Alert(f"sibling-removed:{site}", "warning",
                         f"{site}: {len(urls)} page(s) lost Amazon links after the engine's save, not by it",
                         "\n".join(lines), urls=urls[:25]))
    return out


def _parse_time(value) -> datetime | None:
    if not value:
        return None
    try:
        t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def cron_of(workflow: Path) -> str:
    if not workflow.exists():
        return ""
    m = re.search(r"cron:\s*[\"']([^\"']+)[\"']", workflow.read_text())
    return m.group(1).strip() if m else ""


def last_slot(cron: str, before: datetime) -> datetime | None:
    """The latest time at or before `before` that a simple cron line ("M H * * D" or "M H * * *") fires."""
    parts = cron.split()
    if len(parts) != 5 or not parts[0].isdigit() or not parts[1].isdigit():
        return None
    minute, hour, dow = int(parts[0]), int(parts[1]), parts[4]
    for back in range(0, 8):
        day = (before - timedelta(days=back)).date()
        slot = datetime(day.year, day.month, day.day, hour, minute, tzinfo=timezone.utc)
        if slot <= before and (dow == "*" or (dow.isdigit() and (day.isoweekday() % 7) == int(dow) % 7)):
            return slot
    return None


def _scheduled_runs(runs) -> list[datetime]:
    """When each scheduled run that really ran was created (its slot time as GitHub saw it). A
    cancelled or skipped run did no work (e.g. a pending run the concurrency group replaced), and a
    re-run moves `run_started_at` to the re-run, so neither counts. Any other run that does the slot's full
    work counts, whoever started it (GitHub's schedule, the gateway's catch-up, the dashboard): the same rule
    as the gateway (worker.js coversSlot) and the guard (tools/schedule_guard.py covers_slot). A weekly
    preview (run-name "... (preview)": fixes or submissions left off) does not."""
    items = runs.get("workflow_runs", []) if isinstance(runs, dict) else (runs or [])
    times = [_parse_time(r.get("created_at") or r.get("run_started_at")) for r in items
             if isinstance(r, dict) and "(preview)" not in str(r.get("display_title") or "")
             and r.get("conclusion") not in ("cancelled", "skipped")]
    return sorted(t for t in times if t)


def push_failed_alert(workflow: str, artifact: str, run_url: str = "", run_id: str = "") -> Alert:
    """The run's commit could not be pushed: the work it did (live edits included) exists only in the
    workflow artifact. One key per run, so a second failure opens its own issue instead of rewriting
    the first one's (and dropping its artifact's name). Only a person closes the issue."""
    where = f" ({run_url})" if run_url else ""
    key = f"push-failed:{slug(workflow)}" + (f":{slug(run_id)}" if run_id else "")
    return Alert(key, "critical", f"{workflow}: the run could not push its work",
                 "tools/push.sh could not push this run's commit after all its attempts, and the commit was only on "
                 "the runner. Edits the run made to live posts are therefore missing from data/products/boxes.json, "
                 "data/edits.csv and the saved fingerprints on the main branch, so later runs do not know about them, "
                 "and the CDN keeps serving the old copies until their cache runs out.\n\n"
                 f"The run's commit is kept as `unpushed.bundle` in the workflow artifact `{artifact}` for "
                 f"{ARTIFACT_DAYS} days{where}. In a clone with the main branch fetched, replay that commit onto main:\n\n"
                 "```\ngit fetch unpushed.bundle HEAD:restore && git checkout restore\n"
                 "PUSH_REPLAY=1 PUSH_BRANCH=main tools/push.sh \"restore\" data reports backups\n```\n\n"
                 "tools/push.sh rebases the commit onto main and merges the registry, the fingerprints, the ledger and "
                 "the purge queue with what later runs pushed (so the gateway Worker purges the saved pages from the "
                 "CDN), and keeps main's newer run records, health and alerts (PUSH_REPLAY). The artifact also holds the run's data/products/, data/edits.csv, data/purge-queue.json, backups/ "
                 "and report folder for reference only: do not copy them over a checkout, they are whole files and "
                 "would replace newer boxes, ledger rows, plan withdrawals and queued purges. Then close this issue: "
                 "it does not close itself.")


def schedule_alerts(last_run: dict | None, last_refresh: dict | None, now: datetime, runs=None,
                    weekly_cron: str = "", daily_cron: str = "") -> tuple[list[Alert], list[str]]:
    out, checked = [], []
    if last_run is not None or runs is not None:
        checked.append("schedule:weekly")
        times = _scheduled_runs(runs) if runs is not None else []
        last = times[-1] if times else _parse_time((last_run or {}).get("last_scheduled"))
        if last is None or now - last > timedelta(days=WEEKLY_DAYS):
            seen = f"the last scheduled run started {last:%Y-%m-%d %H:%M} UTC" if last else "no scheduled run is recorded"
            manual = str((last_run or {}).get("finished") or "")[:10]
            out.append(Alert("schedule:weekly", "warning", "The weekly audit did not run on its schedule",
                             f"The weekly audit ({weekly_cron or 'schedule'} UTC) should run every week; {seen}. "
                             + (f"The last run of any kind finished on {manual}. " if manual else "")
                             + "GitHub disables schedules after 60 days without repository activity and sometimes "
                               "drops scheduled runs; check Actions > Weekly commission audit."))
        elif runs is not None and weekly_cron:
            slot = last_slot(weekly_cron, last)
            # the slot's first run: GitHub's own late run after a catch-up skips its work (tools/schedule_guard.py)
            first = min((t for t in times if slot and t >= slot), default=last)
            if slot and first - slot > timedelta(hours=LATE_HOURS):
                out.append(Alert("schedule:weekly", "info", "The weekly audit started late",
                                 f"The last scheduled run started {first:%Y-%m-%d %H:%M} UTC, "
                                 f"{(first - slot).total_seconds() / 3600:.1f} hours after its slot ({weekly_cron} UTC)."))
    if last_refresh is not None:
        checked.append("schedule:daily")
        last = _parse_time(last_refresh.get("last_scheduled") or last_refresh.get("finished"))
        if last is None or now - last > timedelta(days=DAILY_DAYS):
            out.append(Alert("schedule:daily", "warning", "The daily box refresh did not run",
                             f"The daily product box refresh ({daily_cron or 'schedule'} UTC) last ran "
                             f"{f'{last:%Y-%m-%d %H:%M} UTC' if last else 'never'}; Amazon asks that product data be at most a day old."))
    return out, checked


# ---------- putting it together ----------

def compute(cfg, h: dict | None = None, reports_root: Path = Path("reports"), data_root: Path = Path("data"),
            last_run: dict | None = None, last_refresh: dict | None = None, runs=None, previous: dict | None = None,
            now: datetime | None = None, workflows: Path = Path(".github/workflows"),
            push_failed: Alert | None = None, open_issues: list[dict] | None = None) -> tuple[list[Alert], list[str]]:
    """All current alerts, and the key scopes this run could check. With `open_issues` (the open
    ace-alert issues), the push-failed alerts are exactly those issues: a failed run could not push
    its alert, and one a person closed (the work restored) leaves data/alerts.json."""
    now = now or datetime.now(timezone.utc).replace(microsecond=0)
    alerts: list[Alert] = []
    checked: list[str] = []
    old = [a for a in (previous or {}).get("alerts", []) if isinstance(a, dict) and a.get("key")]
    keep: set[str] = set()  # keys in checked scopes whose input this run lacked: kept as they were
    if h:
        found, scope = run_alerts(h)
        alerts += found
        checked += scope
    found, scope = stale_alerts(health.stale_details(data_root=data_root, today=now.date()))
    alerts += found
    checked += scope
    reports = report_dirs(reports_root)
    if len(reports) >= 2:
        prev, cur = read_pages(reports[-2]), read_pages(reports[-1])
        allow = {s.domain: getattr(s, "noindex_ok", "") or "" for s in cfg.sites}
        removed = read_removals(data_root / "edits.csv")
        alerts += still_open(link_loss_alerts(prev, cur, reports[-2].name, reports[-1].name, removed)
                             + noindex_alerts(prev, cur, allow, reports[-2].name, reports[-1].name),
                             {"alerts": old}, reports, prev, cur, allow, removed)
        checked += ["link-loss", "noindex"]
        history = [(r.name, read_pages(r)) for r in reports[-1 - DROPPED_LOOKBACK:-1]]
        from .report import load_coverage
        coverage, unjudged = load_coverage(reports[-1]), set()
        alerts += dropped_alerts(history, cur, reports[-1].name, allow, coverage, unjudged)
        alerts += coverage_alerts(coverage, reports[-1].name)
        checked += ["dropped", "crawl-coverage"]
        keep |= {f"dropped:{d}" for d in unjudged}
    unread: list[str] = []
    alerts += ga4_alerts([s.domain for s in cfg.sites], data_root, unread)
    checked.append("ga4-organic")
    keep |= {f"ga4-organic:{d}" for d in unread}
    alerts += revenue_alerts(cfg, data_root, now.date())
    checked.append("revenue-data")
    from . import searchhealth
    health_doc = searchhealth.load(data_root / "search-health.json")
    if health_doc is not None:   # never read: the scopes keep their alerts as they were
        alerts += search_alerts(health_doc)
        checked += ["search-drop", "search-demand"]
    for found, read, scope in ((*guard_alerts(data_root), "site-guard"), (*index_alerts(data_root), "index-suppressed"),
                               (*fallback_alerts(data_root), "fallback"),
                               (*keep_modified_alerts(reports_root), "keep-modified")):
        alerts += found
        if read:
            checked.append(scope)
    found, read = conflict_alerts(data_root)
    alerts += found
    if read:  # an alert of each kind closes once ace integrity finds its pages clear
        checked += ["conflict-hidden", "conflict-rewritten", "conflict-retagged", "conflict-lost", "conflict-edited"]
    deadline =data_root / "products" / "deadline-health.json"
    if deadline.exists():
        try:
            status = json.loads(deadline.read_text())
            pending = status.get("unresolved") or {}
            checked.append("product-deadline")
            if pending:
                alerts.append(deadline_alert(pending))
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    lift = _read_lift(data_root / "lift.json")
    if lift is not None:  # without lift.json nothing was checked, so no regression issue closes
        lost = lost_boxes(data_root)
        alerts += regression_alerts(lift, lost)
        alerts += sibling_removed_alerts(lift, lost)
        checked += ["regression", "sibling-removed"]
    found, scope = schedule_alerts(last_run, last_refresh, now, runs, cron_of(workflows / "weekly-audit.yml"),
                                   cron_of(workflows / "daily-boxes.yml"))
    if runs is None and not any(a.key == "schedule:weekly" for a in found):
        # "started late" needs the run list: without it an open one stays as it was
        keep |= {a["key"] for a in old if a["key"] == "schedule:weekly" and a.get("severity") == "info"}
    alerts += found
    checked += scope
    if push_failed is not None:  # not a checked scope: a later run's push does not restore this run's work
        alerts.append(push_failed)
    if open_issues is not None:
        have = {a.key for a in alerts}
        alerts += [a for a in issue_alerts(open_issues, PUSH_FAILED) if a.key not in have]
        checked.append(PUSH_FAILED)
    since = {a["key"]: a.get("since") for a in old}
    for a in alerts:
        a.since = since.get(a.key) or a.since or now.date().isoformat()
    # An alert this run could not check (e.g. the other workflow's run-failed) is still true as far
    # as anyone knows: keep it as it was, so the file, the dashboard and the issue stay unchanged.
    have = {a.key for a in alerts}
    for a in old:
        if a["key"] not in have and (a["key"] in keep or not in_scope(a["key"], checked)):
            alerts.append(_from_dict(a, now.date().isoformat()))
            have.add(a["key"])
    alerts.sort(key=lambda a: (SEVERITY_ORDER.get(a.severity, 9), a.key))
    return alerts, checked


PUSH_FAILED = "push-failed"
SINCE = re.compile(r"^\*\*(\w+)\*\* · since (\S*)$")


def accepted_losses(alerts: list[Alert], closed_issues: list[dict] | None, open_issues: list[dict] | None) -> list[Alert]:
    """`alerts` without the link-loss ones a person accepted by closing their issue: no open issue carries
    the key, and a closed one shows this very alert (the same reports and counts). publish closes an issue
    only once its alert is gone, so the same loss coming back unchanged is one a person closed. The next
    report compares against the accepted state, so a further loss opens a new issue."""
    if not closed_issues or open_issues is None:
        return alerts
    open_keys = {k for k, _ in _issue_bodies(open_issues)}
    closed = set(_issue_bodies(closed_issues))
    return [a for a in alerts if not (a.key.startswith("link-loss:") and a.key not in open_keys
                                      and _issue_bodies([{"body": render(a)}])[0] in closed)]


def _issue_bodies(issues: list[dict]) -> list[tuple[str, str]]:
    """(key, text) of each issue `render` wrote, without the severity and `since` line."""
    out = []
    for issue in issues:
        text = issue.get("body") or ""
        m = MARKER.search(text)
        if not m:
            continue
        lines = text.splitlines()
        end = max((i for i, line in enumerate(lines) if line == "---"), default=len(lines))
        out.append((m.group(1), "\n".join(lines[3:end]).strip()))
    return out


def issue_alerts(issues: list[dict], scope: str) -> list[Alert]:
    """The alerts behind the open issues whose key is in `scope`, read back from what `render` wrote."""
    out: dict[str, Alert] = {}
    for issue in sorted(issues or [], key=lambda i: i.get("number", 0)):
        text = issue.get("body") or ""
        m = MARKER.search(text)
        if not m or not in_scope(m.group(1), [scope]) or m.group(1) in out:
            continue
        lines = text.splitlines()
        head = SINCE.match(lines[1]) if len(lines) > 1 else None
        end = max((i for i, line in enumerate(lines) if line == "---"), default=len(lines))
        body = "\n".join(lines[3:end]).strip()
        out[m.group(1)] = Alert(m.group(1), head.group(1).lower() if head else "critical",
                                str(issue.get("title") or m.group(1)), body, since=head.group(2) if head else "")
    return list(out.values())


def merge_alert_files(upstream: dict | None, mine: dict | None, base: dict | None = None) -> dict:
    """data/alerts.json from two runs: this run's alerts for the scopes it checked (an alert it found
    gone is gone), the branch's for every other key (e.g. the other workflow's run-failed). Outside
    those scopes this run's copy only carries over what its checkout had, so the branch wins there:
    an alert the branch cleared does not come back. This run's out-of-scope alert the branch lacks
    is kept only when it is new, i.e. neither in `base` (the file this run started from) nor in a
    scope the branch's run checked. With no branch copy at all, this run's file stands."""
    upstream, mine, base = upstream or {}, mine or {}, base or {}
    checked = list(mine.get("checked") or [])
    valid = lambda doc: [a for a in doc.get("alerts") or [] if isinstance(a, dict) and a.get("key")]
    if "alerts" not in upstream:
        ours = valid(mine)
    else:
        theirs = valid(upstream)
        cleared = list(upstream.get("checked") or [])
        carried = {a["key"] for a in valid(base)} | {a["key"] for a in theirs}
        ours = [a for a in valid(mine) if in_scope(a["key"], checked)
                or (a["key"] not in carried and not in_scope(a["key"], cleared))]
        keys = {a["key"] for a in ours}
        ours += [a for a in theirs if a["key"] not in keys and not in_scope(a["key"], checked)]
    ours.sort(key=lambda a: (SEVERITY_ORDER.get(str(a.get("severity")), 9), a["key"]))
    return {"generated": mine.get("generated") or upstream.get("generated"), "alerts": ours, "checked": checked}


def merge_files(base, ours, theirs) -> int:
    """git merge driver convention: write the merge of `ours` (the branch) and `theirs` (this run) into `ours`;
    `base` is the file both started from (empty, missing or unreadable: unknown, so it cannot fail the merge)."""
    import sys
    read = lambda p: json.loads(Path(p).read_text() or "{}")
    try:
        old = read(base) if base else None
    except (OSError, ValueError):
        old = None
    try:
        merged = merge_alert_files(read(ours), read(theirs), old if isinstance(old, dict) else None)
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        print(f"ace.alerts merge: {exc}", file=sys.stderr)
        return 1
    safeio.write_text(Path(ours), json.dumps(merged, indent=1) + "\n")
    return 0


def hosts_for(cfg) -> set[str]:
    return {s.domain.lower().removeprefix("www.") for s in cfg.sites} | {"github.com"}


def write(alerts: list[Alert], checked: list[str], path: Path = ALERTS, now: datetime | None = None) -> None:
    now = now or datetime.now(timezone.utc).replace(microsecond=0)
    path.parent.mkdir(parents=True, exist_ok=True)
    safeio.write_text(path, json.dumps({"generated": now.isoformat(), "alerts": [asdict(a) for a in alerts],
                                "checked": sorted(set(checked))}, indent=1) + "\n")


# ---------- GitHub Issues ----------

def render(alert: Alert) -> str:
    lines = [f"<!-- ace-alert-key: {alert.key} -->", f"**{alert.severity.capitalize()}** · since {alert.since}", "", alert.body.strip(), ""]
    extra = [u for u in alert.urls if u not in alert.body]
    if extra:
        lines += ["Pages:", ""] + [f"- {u}" for u in extra] + [""]
    lines += ["---", "_Opened and kept current by the commission engine (`python -m ace alerts --publish`). "
                     "It closes itself when the condition clears._"]
    return "\n".join(lines)


class GitHubError(RuntimeError):
    pass


class GitHub:
    """The few REST calls alerts need, with the workflow's GITHUB_TOKEN. The token is never printed."""

    def __init__(self, repo: str, token: str, session=None, api: str = "https://api.github.com"):
        self.repo, self.api = repo, api.rstrip("/")
        self.http = session or requests.Session()
        self._headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                         "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "commission-engine-alerts"}

    def _call(self, method: str, path: str, **kw):
        r = self.http.request(method, f"{self.api}/repos/{self.repo}{path}", headers=self._headers, timeout=30, **kw)
        if r.status_code >= 400:
            raise GitHubError(f"{method} {path}: HTTP {r.status_code}")
        return r.json() if r.text else {}

    def open_issues(self) -> list[dict]:
        return self._issues("open")

    def closed_issues(self, since: str = "") -> list[dict]:
        """Closed ace-alert issues updated at or after `since` (YYYY-MM-DD)."""
        return self._issues("closed", **({"since": f"{since[:10]}T00:00:00Z"} if since else {}))

    def _issues(self, state: str, **params) -> list[dict]:
        out, page = [], 1
        while True:
            batch = self._call("GET", "/issues", params={"labels": LABEL, "state": state, "per_page": 100, "page": page, **params})
            out += [i for i in batch if "pull_request" not in i]
            if len(batch) < 100:
                return out
            page += 1

    def create(self, title: str, body: str) -> dict:
        return self._call("POST", "/issues", json={"title": title, "body": body, "labels": [LABEL]})

    def update(self, number: int, **fields) -> dict:
        return self._call("PATCH", f"/issues/{number}", json=fields)

    def comment(self, number: int, body: str) -> dict:
        return self._call("POST", f"/issues/{number}/comments", json={"body": body})


def publish(alerts: list[Alert], checked: list[str], gh: GitHub, hosts: set[str], today: str = "",
            webhook: str = "", session=None, log=print, env=None, issues: list[dict] | None = None,
            raised=()) -> dict[str, list[str]]:
    """Make the open `ace-alert` issues match `alerts` (`issues`: the open ones, if already read).
    An issue is opened only for an alert this run checked (its key in a `checked` scope) or raised
    (`raised`: its push-failed key): one merely carried over from data/alerts.json whose issue is
    closed (a person closed it, or the owning run cleared it but could not push) is left to the run
    that owns it. Returns {"opened", "updated", "closed", "unchanged"}: keys."""
    today = today or date.today().isoformat()
    result: dict[str, list[str]] = {"opened": [], "updated": [], "closed": [], "unchanged": []}
    by_key: dict[str, list[dict]] = {}
    for issue in sorted(gh.open_issues() if issues is None else issues, key=lambda i: i["number"]):
        m = MARKER.search(issue.get("body") or "")
        if m:
            by_key.setdefault(m.group(1), []).append(issue)
    for key, issues in by_key.items():  # one open issue per key: close any duplicates
        for dup in issues[1:]:
            gh.comment(dup["number"], f"Duplicate of #{issues[0]['number']}.")
            gh.update(dup["number"], state="closed", state_reason="not_planned")
    current = {}
    for alert in alerts:
        safe = safe_alert(alert, hosts, env)
        current[safe.key] = safe
        title, body = safe.title, render(safe)
        existing = by_key.get(safe.key, [None])[0]
        if existing is None and not (in_scope(safe.key, checked) or safe.key in raised):
            result["unchanged"].append(safe.key)  # not checked this run: its own workflow publishes it
        elif existing is None:
            created = gh.create(title, body)
            result["opened"].append(safe.key)
            log(f"opened #{created.get('number', '?')}: {title}")
        elif existing.get("body") != body or existing.get("title") != title:
            gh.update(existing["number"], title=title, body=body)
            result["updated"].append(safe.key)
            log(f"updated #{existing['number']}: {title}")
        else:
            result["unchanged"].append(safe.key)
    for key, issues in by_key.items():
        if key in current or not in_scope(key, checked):
            continue  # still true, or not checked this run: leave it open
        gh.comment(issues[0]["number"], f"The condition cleared on {today}. Closing.")
        gh.update(issues[0]["number"], state="closed", state_reason="completed")
        result["closed"].append(key)
        log(f"closed #{issues[0]['number']}: {issues[0].get('title', key)}")
    if webhook and (result["opened"] or result["updated"] or result["closed"]):
        notify(webhook, result, current, session=session, log=log)
    return result


def notify(webhook: str, result: dict, current: dict[str, Alert], session=None, log=print) -> None:
    """POST a short summary of what changed to ALERT_WEBHOOK_URL (Slack/Discord-style {"text": ...})."""
    changes = [{"key": k, "action": action, "severity": current[k].severity if k in current else "info",
                "title": current[k].title if k in current else f"cleared: {k}"}
               for action in ("opened", "updated", "closed") for k in result[action]]
    text = "Commission engine alerts: " + ", ".join(f"{len(result[a])} {a}" for a in ("opened", "updated", "closed") if result[a])
    text += "".join(f"\n- [{c['severity']}] {c['action']}: {c['title']}" for c in changes)
    try:
        r = (session or requests).post(webhook, json={"text": text, "changes": changes}, timeout=15)
        if r.status_code >= 400:
            log(f"alert webhook answered HTTP {r.status_code}")
    except requests.RequestException as exc:
        log(f"alert webhook failed: {type(exc).__name__}")  # never the URL: it is a secret


def summarize(alerts: list[Alert]) -> str:
    if not alerts:
        return "no alerts"
    return "\n".join(f"[{a.severity}] {a.key}: {a.title}" for a in alerts)


def main(argv: list[str]) -> int:
    if len(argv) >= 4 and argv[0] == "merge":
        return merge_files(*argv[1:4])
    print("usage: python -m ace.alerts merge BASE OURS THEIRS", file=__import__("sys").stderr)
    return 2


if __name__ == "__main__":
    import sys
    sys.exit(main(sys.argv[1:]))
