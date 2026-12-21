"""Lift after each edit: did a page do better or worse after the engine changed it?

For every row of the edit ledger (data/edits.csv) and each window of 7, 14 and 28 days, the
page's numbers in the window after the edit are set against the same-length window before it,
from the per-page weekly series (ace/weekly.py). Output: data/lift.json.

Windows are whole weeks of each source's own calendar (ISO weeks for Search Console and GA4,
Bing's Friday-to-Thursday weeks). The week that contains the edit is left out, so neither window
mixes days before and after the change: "after" is the next 1, 2 or 4 weeks, "before" the 1, 2 or
4 weeks that end before the edit's week.

Data lag. Search Console's data ends three days back, GA4's two days back, Bing's at its latest
complete week. A window is `pending` until every source it uses covers its last day.

What is measured, in order of preference (the first with enough data in the before window):

    amazon_clicks   GA4 outbound clicks to Amazon on the page        needs >= 8 before
    search_clicks   Search Console + Bing clicks                     needs >= 8 before
    impressions     Search Console + Bing impressions                needs >= 30 before

With less than that the window is `insufficient_data`. Otherwise a one-sided exact test (Poisson
rate ratio, through the binomial test conditional on the total, equal exposure) decides:
`regression` when the count fell with p < 0.05, `improved` when it rose with p < 0.05, else
`no_change`. Impressions are not independent events, so their p-values are optimistic; they are
used only for pages with too few clicks to say anything else.

Hard rules, independent of statistics, make an edit a `regression` at once (except `noindex`, below):

    noindex             the page was indexable in the last report on or before the edit day and
                        a later report found it noindex (unless sites.yaml's noindex_ok allows it)
    lost_index          Google's verdict was PASS on or before the edit day and a later URL
                        inspection is not (data/gsc/<site>/index_history.csv), and Google's last
                        crawl (index.csv) is not older than the edit: a page Google has not
                        crawled since the edit was dropped for its old version
    (noindex is recorded as `external` instead: the engine writes post bodies and Yoast's title and
    description, never a robots directive, so a page that turns noindex after an edit was switched by
    someone else, e.g. a prune. It never makes the edit a regression, opens a site breaker or triggers
    `ace heal`; the separate noindex alert still reports it.)
    amazon_links_gone   the page had Amazon links in the report on or before the edit day and
                        none in a later report. When a report after the edit still showed them and no
                        engine save falls in the window in which they went, the loss is someone else's
                        (an aeo save, a site snippet stripping the box at render): it moves to
                        `external` as amazon_links_removed_later with `removed_by`, and is never a
                        regression, a breaker or a heal. Not for edits that take links down on purpose
                        (box_removed, rollback, restored, affiliate_link_removed), and only up to
                        the page's next edit that takes Amazon links down: a deliberate removal is
                        never another edit's regression. A report in which the URL redirects shows
                        another page's links and is not read (`own_reads`).

An edit's status is that of its longest window with a verdict; with none it is `pending` while a
window can still complete, else `insufficient_data`. An edit that carries out the owner's own
decision (affiliate_link_removed: a retired program's links taken out) is never a `regression`, nor
is its cohort: a fall is recorded as `no_change`, the windows kept for reference.

Cohorts (site x change type) add up the edits' before and after counts per window, each page
once. One page rarely has enough clicks to show a 25% change; a cohort with at least 175 events
in its before window does: it is a `regression` when the after window is 25% or more below the
before window, `improved` when 25% or more above, else `no_change`. Under 175 it is
`insufficient_data`.

Matched controls. A site-wide swing (a season, a Google update, a crawl wave) moves edited and
unedited pages alike, so it is read off pages the engine did not touch. For each window, a control
is a page on the same site with no engine edit (upkeep box refreshes do not count) anywhere from the
before window's first day to the after window's last, whose count of the same metric in the before
window is half to twice the edited page's: matched on level, since pages picked for an edit are
rarely average ones. The controls are used with at least CONTROL_MIN_PAGES (10) such pages: each
has at least half the edited page's count, so together they hold at least 5 times its events and
their ratio is the steadier side. The control ratio is their after / before.

  one edit   with enough controls, the exact test asks whether the after count differs from the
             before count times the control ratio (the after window's exposure is the control
             ratio): `control_pages`, `control_ratio`, `adjusted_ratio` (the edit's ratio / the
             control ratio) and `raw_status` (the verdict without controls) are added to the window.
  cohort     each member's before count is weighted by its own controls' ratio: `control_before`
             (the matched members' before), `control_after` (what they would have had, moving as
             their controls did), `control_ratio`, `adjusted_ratio` = the cohort's ratio / the
             control ratio (a difference-in-differences on the log scale) and `coverage` (the share
             of the cohort's before count with enough controls). With coverage of at least 80%
             (CONTROL_MIN_COVERAGE) the window is `control: "matched"` and the 25% rule applies to
             the adjusted ratio (`raw_status` keeps the unadjusted verdict); otherwise it is
             `control: "none"` and decided as before. The cohort's `control` is that of the window
             its status comes from. A pending window reports the controls its members' complete
             before windows already have (`control_pages`, `coverage`).
"""
from __future__ import annotations

import csv
import json
import math
import re
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from . import gsc, weekly
from .config import norm_url
from . import safeio

LIFT = Path("data/lift.json")
WINDOWS = (7, 14, 28)
ALPHA = 0.05
MIN_EVENTS = 8
MIN_IMPRESSIONS = 30
COHORT_MIN_EVENTS = 175
COHORT_MIN_IMPRESSIONS = 3000   # a cohort read on impressions (its sites have too few clicks)
COHORT_CHANGE = 0.25
POWER_Z = 2.8                # z(alpha/2 = .025) + z(power .80): the change a window could detect (mde)
EQUIVALENCE = 0.25           # "no change" means: the 90% interval of the ratio lies inside 1 +/- this (TOST at .05)
Z90, Z95 = 1.6449, 1.96
CONTROL_MIN_PAGES = 10       # unedited pages at half to twice an edited page's level before their ratio stands in for a site-wide swing
CONTROL_MIN_COVERAGE = 0.8   # share of a cohort's before count that must have such controls
DISPERSION_MIN_PAIRS = 30    # unedited page-windows needed before a site's own dispersion is used
LAG_DAYS = {"gsc": gsc.LAG_DAYS, "ga4": 2, "bing": 1}   # Bing: its last complete week, never later than yesterday
SOURCES = ("gsc", "bing", "ga4")
# (metric, [(source, column)], minimum in the before window)
METRICS = [
    ("amazon_clicks", [("ga4", "amazon_clicks")], MIN_EVENTS),
    ("search_clicks", [("gsc", "clicks"), ("bing", "clicks")], MIN_EVENTS),
    ("impressions", [("gsc", "impressions"), ("bing", "impressions")], MIN_IMPRESSIONS),
]
EVENT_METRICS = ("amazon_clicks", "search_clicks")
DECIDED = ("regression", "improved", "no_change")
# "inconclusive": the window had enough data but neither a significant move nor an equivalence (TOST)
# result; it is not success and not "no change" (Dec 13). Insufficient data is not success either.
REPORT_DIR = re.compile(r"\d{4}-\d{2}-\d{2}")


# ---------- exact test ----------

def _log_pmf(k: int, n: int, logp: float, logq: float) -> float:
    return math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1) + k * logp + (n - k) * logq


def _tail(start: int, stop: int, step: int, n: int, p: float) -> float:
    """Sum of binomial probabilities from `start` towards `stop` (inclusive), moving away from the
    mean, so the terms only shrink: stop once they no longer change the sum."""
    logp, logq = math.log(p), math.log1p(-p)
    total = 0.0
    for k in range(start, stop + step, step):
        term = math.exp(_log_pmf(k, n, logp, logq))
        total += term
        if term < total * 1e-17:
            break
    return min(total, 1.0)


def binom_cdf(k: int, n: int, p: float = 0.5) -> float:
    """P(X <= k) for X ~ Binomial(n, p)."""
    if k < 0:
        return 0.0
    if k >= n:
        return 1.0
    if k <= n * p:
        return _tail(k, 0, -1, n, p)
    return max(0.0, 1.0 - binom_sf(k + 1, n, p))


def binom_sf(k: int, n: int, p: float = 0.5) -> float:
    """P(X >= k) for X ~ Binomial(n, p)."""
    if k <= 0:
        return 1.0
    if k > n:
        return 0.0
    if k >= n * p:
        return _tail(k, n, 1, n, p)
    return max(0.0, 1.0 - binom_cdf(k - 1, n, p))


def rate_test(before: float, after: float, exposure_before: float = 1.0, exposure_after: float = 1.0) -> tuple[float, float]:
    """One-sided exact p-values (fell, rose) for two Poisson counts: conditional on the total, the
    after count is Binomial(total, exposure_after / (exposure_before + exposure_after))."""
    b, a = int(round(before)), int(round(after))
    n = a + b
    if n == 0:
        return 1.0, 1.0
    p = exposure_after / (exposure_before + exposure_after)
    return binom_cdf(a, n, p), binom_sf(a, n, p)


def _sig(x: float | None) -> float | None:
    return None if x is None else float(f"{x:.3g}")


# ---------- series ----------

@dataclass
class Series:
    """One source's page x week numbers for one site."""
    source: str
    start: date                     # first day covered
    end: date                       # last day covered (data through)
    anchor: date                    # a week start on this source's calendar
    pages: dict[str, dict[date, dict[str, float]]] = field(default_factory=dict)

    def windows(self, edit: date, days: int) -> tuple[tuple[date, date], tuple[date, date]]:
        """((before start, before end), (after start, after end)) in whole weeks, leaving out the
        week that contains the edit."""
        weeks = max(1, days // 7)
        g = edit - timedelta(days=(edit - self.anchor).days % 7)  # start of the edit's week
        return (g - timedelta(days=7 * weeks), g - timedelta(days=1)), (g + timedelta(days=7), g + timedelta(days=7 * (weeks + 1) - 1))

    def total(self, key: str, column: str, lo: date, hi: date) -> float:
        return sum(m.get(column, 0.0) for w, m in self.pages.get(key, {}).items() if lo <= w <= hi)


def _num(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def load_series(source: str, domain: str, data_root: Path = Path("data"), today: date | None = None) -> Series | None:
    """The page_weekly.csv series of one source and site, or None when there is none."""
    folder = Path(data_root) / source / domain
    rows = weekly.read(folder / weekly.FILE)
    if not rows:
        return None
    try:
        meta = json.loads((folder / "meta.json").read_text()) if (folder / "meta.json").exists() else {}
    except ValueError:
        meta = {}
    starts = sorted({r["week_start"] for r in rows if r.get("week_start")})
    cover = meta.get("page_weekly") or {}
    try:
        start = date.fromisoformat(cover.get("start") or starts[0])
        end = date.fromisoformat(cover["end"]) if cover.get("end") else date.fromisoformat(starts[-1]) + timedelta(days=6)
    except (ValueError, IndexError):
        return None
    if today is not None:
        end = min(end, today - timedelta(days=LAG_DAYS.get(source, 0)))
    series = Series(source, start, end, start)
    for r in rows:
        page = (r.get("page") or "").strip()
        try:
            week = date.fromisoformat(r.get("week_start", ""))
        except ValueError:
            continue
        if not page or "#" in page:
            continue
        key = norm_url(page if page.startswith("http") else f"https://{domain}{page}")
        cell = series.pages.setdefault(key, {}).setdefault(week, {})
        for col, value in r.items():
            if col not in ("page", "week_start", "position"):
                cell[col] = cell.get(col, 0.0) + _num(value)
    return series


def load_site_series(domain: str, data_root: Path = Path("data"), today: date | None = None) -> dict[str, Series]:
    out = {}
    for source in SOURCES:
        s = load_series(source, domain, data_root, today)
        if s is not None:
            out[source] = s
    return out


# ---------- one edit ----------

def metric_values(series: dict[str, Series], key: str, edit: date, days: int, metric: str) -> tuple[str, float, float]:
    """(state, before, after) of one metric, added up over its sources. state:

    ok              both windows are covered by every source
    before_pending  a source's data does not reach the end of the before window yet
    after_pending   the before window is complete, the after window not yet
    too_old         the before window starts before a source's stored series
    no_source       the site has none of the metric's sources
    """
    parts = next(p for m, p, _ in METRICS if m == metric)
    used = [(series[s], col) for s, col in parts if s in series]
    if not used:
        return "no_source", 0.0, 0.0
    before = after = 0.0
    state = "ok"
    for s, col in used:
        (b0, b1), (a0, a1) = s.windows(edit, days)
        if b0 < s.start:
            return "too_old", 0.0, 0.0
        if b1 > s.end:
            state = "before_pending"
        elif a1 > s.end and state == "ok":
            state = "after_pending"
        before += s.total(key, col, b0, b1)
        after += s.total(key, col, a0, a1)
    return state, before, after


def _window(metric: str, status: str, before=None, after=None, ratio=None, p=None) -> dict:
    return {"metric": metric, "before": None if before is None else _int(before), "after": None if after is None else _int(after),
            "ratio": None if ratio is None else round(ratio, 3), "p": _sig(p), "status": status}


def ratio_interval(before: float, after: float, exposure_after: float = 1.0, z: float = Z90) -> tuple[float, float] | None:
    """Interval for after / (before x exposure_after) of two Poisson counts: log ratio, standard error
    sqrt(1/a + 1/b) with 0.5 added to each count (finite at zero). None without a before count."""
    if before <= 0 or exposure_after <= 0:
        return None
    a, b = after + 0.5, before + 0.5
    centre, se = math.log(a / (b * exposure_after)), math.sqrt(1 / a + 1 / b)
    return math.exp(centre - z * se), math.exp(centre + z * se)


def equivalent(interval: tuple[float, float] | None, margin: float = EQUIVALENCE) -> bool:
    """Two one-sided tests at .05: the 90% interval lies inside 1 +/- margin."""
    return interval is not None and interval[0] >= 1 - margin and interval[1] <= 1 + margin


def _verdict(before: float, after: float, exposure_after: float = 1.0) -> tuple[float, str]:
    """(p, status) of the exact test: after against before x exposure_after. A significant move is a
    regression or improvement; no significant move is `no_change` only when the 90% interval shows
    equivalence (within EQUIVALENCE), otherwise `inconclusive`: nonsignificant is not "no change"."""
    fell, rose = rate_test(before, after, 1.0, exposure_after)
    expected = before * exposure_after
    p = fell if after < expected else rose if after > expected else min(fell, rose)
    if p < ALPHA and after != expected:
        return p, "regression" if after < expected else "improved"
    return p, "no_change" if equivalent(ratio_interval(before, after, exposure_after)) else "inconclusive"


def _interval_fields(before: float, after: float, exposure_after: float = 1.0) -> dict:
    ci = ratio_interval(before, after, exposure_after, Z95)
    return {"ci95_low": round(ci[0], 3), "ci95_high": round(ci[1], 3)} if ci else {}


def _scaled(phi: float | None, *counts: float) -> list[float]:
    """Counts divided by the dispersion (quasi-Poisson): an overdispersed count carries 1/phi the
    information of a Poisson count of the same size."""
    return [c / phi for c in counts] if phi and phi > 1 else list(counts)


def evaluate_window(series: dict[str, Series], key: str, edit: date, days: int, match=None, phi=None) -> dict:
    """{metric, before, after, ratio, p, status} for one window: the first metric whose before
    window holds enough data is tested; a metric still waiting for data makes the window pending.
    `match(metric, edit, days, before)` -> (control pages, control ratio) or None (Controls.matcher):
    with controls the test is against the before count moved by the control ratio."""
    waiting, first = None, None
    for metric, _, minimum in METRICS:
        state, before, after = metric_values(series, key, edit, days, metric)
        if state in ("no_source", "too_old"):
            continue
        if state == "before_pending":  # the sample cannot be judged before the before window is complete
            waiting = waiting or metric
            continue
        first = first or (metric, before)
        if before < minimum:
            continue
        if state == "after_pending":
            return _window(metric, "pending", before)
        control = match(metric, edit, days, before) if match else None
        raw_phi = phi(metric, days, False) if phi else None
        p, status = _verdict(*_scaled(raw_phi, before, after))
        window = _window(metric, status, before, after, after / before, p)
        window.update(_interval_fields(*_scaled(raw_phi, before, after)))
        if raw_phi:
            window["dispersion"] = round(raw_phi, 2)
        if control:
            pages, ratio = control
            adj_phi = phi(metric, days, True) if phi else None
            adjusted_p, adjusted = _verdict(*_scaled(adj_phi, before, after), ratio)
            window.update(p=_sig(adjusted_p), status=adjusted, raw_status=status, control_pages=pages,
                          control_ratio=round(ratio, 3), adjusted_ratio=round(after / before / ratio, 3),
                          **_interval_fields(*_scaled(adj_phi, before, after), ratio))
            if adj_phi:
                window["dispersion"] = round(adj_phi, 2)
        return window
    if waiting or not series:  # no weekly data yet, or not far enough
        return _window(waiting or "search_clicks", "pending")
    metric, before = first or ("search_clicks", None)
    return _window(metric, "insufficient_data", before)


def _int(x: float) -> float | int:
    return int(x) if float(x).is_integer() else round(x, 2)


def edit_status(windows: dict[str, dict], rules: list[str]) -> str:
    if rules:
        return "regression"
    for days in sorted(windows, key=int, reverse=True):
        if windows[days]["status"] in DECIDED:
            return windows[days]["status"]
    if any(w["status"] == "pending" for w in windows.values()):
        return "pending"
    return "inconclusive" if any(w["status"] == "inconclusive" for w in windows.values()) else "insufficient_data"


# ---------- hard rules ----------

EXTERNAL_RULES = {"noindex"}   # robots directives: never set by the engine's writes (see the module docstring)

def load_reports(root: Path = Path("reports")) -> list[tuple[str, dict[str, dict]]]:
    """[(date, {normalised url: {status, amazon_links, issues}})] of every dated report, oldest first."""
    out = []
    if not Path(root).exists():
        return out
    for folder in sorted(p for p in Path(root).iterdir() if p.is_dir() and REPORT_DIR.fullmatch(p.name)):
        path = folder / "pages.csv"
        if not path.exists():
            continue
        with path.open(newline="") as f:
            pages = {norm_url(r["url"]): {"status": r.get("status", ""), "amazon_links": r.get("amazon_links", ""),
                                          "words": r.get("words", ""), "issues": (r.get("issues") or "").split()} for r in csv.DictReader(f) if r.get("url")}
        out.append((folder.name, pages))
    return out


def _around(entries, day: str):
    """(last entry dated on or before `day`, last entry dated after it) from [(date, value)] oldest first."""
    before = after = None
    for d, value in entries:
        if d <= day:
            before = value
        else:
            after = value
    return before, after


# Ledger changes that take a page's Amazon links down on purpose (ledger.CHANGES/STATUS_CHANGES).
AMAZON_REMOVALS = {"box_removed", "rollback", "restored"}
# ... and every change that takes links down on purpose (the owner's links to a retired affiliate
# program too): the hard rule amazon_links_gone never holds against the removal itself.
REMOVALS = AMAZON_REMOVALS | {"affiliate_link_removed"}
# The owner's decisions the engine carries out (a retired program's links taken out): measured, but
# never a regression. A fall after one is recorded as no_change, its windows kept for reference.
DELIBERATE = {"affiliate_link_removed"}


def _deliberate(change: str, status: str) -> str:
    return "no_change" if change in DELIBERATE and status == "regression" else status


def hard_rules(url: str, edit: str, reports, history: dict[str, list[dict]], noindex_ok: str = "",
               change: str = "", removed_on: str = "", last_crawl: dict[str, str] | None = None) -> list[str]:
    """The hard rules this edit broke. `change` is the ledger's change type; `removed_on` the day of
    the page's next edit that takes Amazon links down on purpose (REMOVALS), if any: a loss of links
    seen only after that day is that edit's doing, not this one's. `last_crawl`: {url: day Google
    last crawled it} (gsc.load_last_crawl); lost_index needs that day on or after the edit."""
    key = norm_url(url)
    rules = []
    seen = reports.get(key, []) if isinstance(reports, dict) else [(d, pages[key]) for d, pages in reports if key in pages]
    before, after = _around(seen, edit)
    if before and after and str(before["status"]) == "200" and str(after["status"]) == "200":
        allowed = noindex_ok and re.search(noindex_ok, urlsplit(url).path or "/")
        if "noindex" not in before["issues"] and "noindex" in after["issues"] and not allowed:
            rules.append("noindex")
    if change not in REMOVALS:
        # Exclude reports on or after an intentional removal day when the edit predates it (a same-day
        # re-crawl after ace heal intentionally shows 0 links).
        own = own_reads(seen)
        had, _ = _around(own, edit)
        _, gone = _around([(d, p) for d, p in own if not removed_on or d < removed_on], edit)
        # a report row with no words at all is a page that did not render (a bad read), not one whose
        # links were taken out
        if (had and gone and str(had["status"]) == "200" and str(gone["status"]) == "200"
                and _num(had["amazon_links"]) > 0 and _num(gone["amazon_links"]) == 0
                and not (gone.get("words") not in (None, "") and _num(gone["words"]) == 0)):
            rules.append("amazon_links_gone")
    verdicts = [(h.get("date", ""), h.get("verdict", "")) for h in history.get(key, []) if h.get("verdict") not in ("", "ERROR")]
    was, now = _around(verdicts, edit)
    # Google can only judge the edited page once it has crawled it: a drop while its last crawl
    # still predates the edit is Google's view of the old page, not this edit's doing.
    crawl = (last_crawl or {}).get(key, "")
    if was == "PASS" and now is not None and now != "PASS" and not (crawl and crawl < edit):
        rules.append("lost_index")
    return rules


def own_reads(seen: list[tuple[str, dict]]) -> list[tuple[str, dict]]:
    """The reports that read the page itself. The crawl follows redirects, so the row of a URL that
    redirects (issue `redirects`) counts the links of the page it leads to: an article merged into one
    without a box looked like an edit that took its links out (12-21: two merged gearuptofit.com articles
    opened the site's guard, for good, since a URL that redirects never shows links of its own again)."""
    return [(d, p) for d, p in seen if "redirects" not in (p.get("issues") or ())]


def loss_window(seen: list[tuple[str, dict]], edit: str) -> tuple[str, str] | None:
    """(from, to) days bracketing the loss of a page's Amazon links after an edit: `from` the edit day
    or the last later report that still showed links, `to` the first report after it that showed none.
    None when no such pair exists. Empty reads (0 words) and non-200 reads are skipped: a page that did
    not render says nothing about its links."""
    last_with = None
    for d, row in sorted(seen, key=lambda r: r[0]):
        if str(row.get("status")) != "200":
            continue
        if row.get("words") not in (None, "") and _num(row["words"]) == 0:
            continue
        if _num(row.get("amazon_links")) > 0:
            last_with = d
        elif last_with and d > edit:
            return max(last_with, edit), d
    return None


def later_removal(seen: list[tuple[str, dict]], edit: str, engine_saves: list[str],
                  sibling_days: list[str]) -> dict | None:
    """Who took the page's Amazon links down, when it was not this engine edit: a report after the edit
    still showed them (so the edit left them in place) and no engine save of the page falls in the window
    in which they went. {"editor": "aeo" | "not_engine", "window": [from, to], "days": [aeo saves in
    it]}; None when the loss may be the engine's (no later report with links, or an engine save in the
    window). A render-time filter on the site (a snippet stripping the box) is "not_engine" too."""
    window = loss_window(seen, edit)
    if not window or window[0] <= edit:
        return None
    if any(window[0] < d <= window[1] for d in engine_saves):
        return None
    days = sorted(d for d in sibling_days if window[0] <= d <= window[1])
    return {"editor": "aeo" if days else "not_engine", "window": list(window), "days": days}


def upkeep(e: dict) -> bool:
    """The daily box refresh's rebuild (a product's image or name changed at Amazon, or one went away),
    or its swap to and from the fallback box (products that could not be confirmed with Amazon in time)."""
    return e.get("change") in ("box_updated", "box_fallback") and (e.get("run") or "").startswith("refresh-")


# ---------- matched controls ----------

class Controls:
    """The pages of each site the engine did not edit around a window, by before-window count.

    `edited`: {normalised url: [edit days]} of every engine edit (upkeep refreshes left out)."""

    def __init__(self, series_by_site: dict[str, dict[str, Series]], edited: dict[str, list[str]]):
        self.series_by_site = series_by_site
        self.edited = {k: sorted(v) for k, v in edited.items()}
        self._sums: dict[tuple, dict] = {}
        self._tables: dict[tuple, tuple | None] = {}

    def _cumulative(self, site: str, s: Series, column: str) -> dict[str, tuple[list[date], list[float]]]:
        key = (site, s.source, column)
        if key not in self._sums:
            out = {}
            for page, cells in s.pages.items():
                weeks_, acc, cum = sorted(cells), 0.0, [0.0]
                for w in weeks_:
                    acc += cells[w].get(column, 0.0)
                    cum.append(acc)
                out[page] = (weeks_, cum)
            self._sums[key] = out
        return self._sums[key]

    def _touched(self, page: str, lo: date, hi: date) -> bool:
        days = self.edited.get(page) or []
        i = bisect_left(days, lo.isoformat())
        return i < len(days) and days[i] <= hi.isoformat()

    def table(self, site: str, metric: str, edit: date, days: int):
        """(table key, after complete, sorted before counts, their running sums, the running sums
        of their after counts) of the site's control pages for this window, or None while the before
        window is not covered by every source."""
        series = self.series_by_site.get(site) or {}
        parts = [(series[src], col) for src, col in next(p for m, p, _ in METRICS if m == metric) if src in series]
        if not parts:
            return None
        spans = tuple(s.windows(edit, days) for s, _ in parts)
        key = (site, metric, spans)
        if key in self._tables:
            return self._tables[key]
        result = None
        if all(b0 >= s.start and b1 <= s.end for (s, _), ((b0, b1), _) in zip(parts, spans)):
            complete = all(a1 <= s.end for (s, _), (_, (_, a1)) in zip(parts, spans))
            lo, hi = min(b[0] for b, _ in spans), max(a[1] for _, a in spans)
            totals: dict[str, list[float]] = {}
            for (s, col), ((b0, b1), (a0, a1)) in zip(parts, spans):
                for page, (weeks_, cum) in self._cumulative(site, s, col).items():
                    t = totals.setdefault(page, [0.0, 0.0])
                    t[0] += cum[bisect_right(weeks_, b1)] - cum[bisect_left(weeks_, b0)]
                    t[1] += cum[bisect_right(weeks_, a1)] - cum[bisect_left(weeks_, a0)]
            pool = sorted((b, a) for page, (b, a) in totals.items() if b > 0 and not self._touched(page, lo, hi))
            sum_b, sum_a = [0.0], [0.0]
            for b, a in pool:
                sum_b.append(sum_b[-1] + b)
                sum_a.append(sum_a[-1] + a)
            result = (key, complete, [b for b, _ in pool], sum_b, sum_a)
        self._tables[key] = result
        return result

    def band(self, site: str, metric: str, edit: date, days: int, before: float):
        """((table key, first, last + 1), control pages, control ratio or None while the after window
        is incomplete) for a page with `before` in the before window: the unedited pages with half to
        twice that count, when there are CONTROL_MIN_PAGES of them; else None."""
        table = self.table(site, metric, edit, days)
        if table is None or before <= 0:
            return None
        key, complete, befores, sum_b, sum_a = table
        i, j = bisect_left(befores, before / 2), bisect_right(befores, before * 2)
        after = sum_a[j] - sum_a[i]
        if j - i < CONTROL_MIN_PAGES or (complete and after <= 0):
            return None
        return (key, i, j), j - i, (after / (sum_b[j] - sum_b[i]) if complete else None)

    @staticmethod
    def pages(bands) -> int:
        """Distinct control pages in these bands (a page counted once per window it serves)."""
        by_table: dict[tuple, list[tuple[int, int]]] = {}
        for key, i, j in bands:
            by_table.setdefault(key, []).append((i, j))
        total = 0
        for ranges in by_table.values():
            end = -1
            for i, j in sorted(ranges):
                total += max(0, j - max(i, end))
                end = max(end, j)
        return total

    def matcher(self, site: str):
        """match(metric, edit, days, before) -> (control pages, control ratio) or None, for one site."""
        def match(metric, edit, days, before):
            found = self.band(site, metric, edit, days, before)
            return (found[1], found[2]) if found and found[2] is not None else None
        return match


class Dispersion:
    """How much more a page's count moves between two windows than a Poisson count would, read off
    the site's own history: every pair of adjacent windows (anchored weekly) of every page the engine
    did not touch in that span, whose before count meets the metric's minimum. Pearson's estimate:

        raw       mean of (a - b)^2 / (a + b): the spread around "no change"
        adjusted  around the site's own ratio for that anchor (what matched controls remove)

    A test of an edit divides both counts by it (quasi-Poisson). Without it, impressions (not
    independent events) made half of all unedited pages look like a regression or an improvement at
    p < 0.05 (placebo on 2026-12-09 data: 45-67% regressions, 13-30% improvements). A site with fewer
    than DISPERSION_MIN_PAIRS pairs uses the portfolio's estimate; never below 1."""

    def __init__(self, series_by_site: dict[str, dict[str, Series]], controls: "Controls"):
        self.series_by_site, self.controls = series_by_site, controls
        self._site: dict[tuple, tuple[float, int] | None] = {}
        self._pool: dict[tuple, float | None] = {}
        self._cache: dict[tuple, list] = {}

    def _pairs(self, site: str, metric: str, days: int) -> list[tuple[date, float, float]]:
        key = (site, metric, days)
        if key not in self._cache:
            self._cache[key] = self._collect(site, metric, days)
        return self._cache[key]

    def _collect(self, site: str, metric: str, days: int) -> list[tuple[date, float, float]]:
        series = self.series_by_site.get(site) or {}
        parts = [(series[src], col) for src, col in next(p for m, p, _ in METRICS if m == metric) if src in series]
        if not parts:
            return []
        minimum = next(m for name, _, m in METRICS if name == metric)
        start, end = max(s.start for s, _ in parts), min(s.end for s, _ in parts)
        sums = [self.controls._cumulative(site, s, col) for s, col in parts]
        pages = set().union(*(set(x) for x in sums))
        out = []
        anchor = start + timedelta(days=7 * (days // 7 + 1))
        while True:
            spans = [s.windows(anchor, days) for s, _ in parts]
            if any(a1 > end for _, (_, a1) in spans):
                break
            if all(b0 >= s.start for (s, _), ((b0, _), _) in zip(parts, spans)):
                lo, hi = min(b[0] for b, _ in spans), max(a[1] for _, a in spans)
                for page in pages:
                    if self.controls._touched(page, lo, hi):
                        continue
                    b = a = 0.0
                    for cum_by_page, ((b0, b1), (a0, a1)) in zip(sums, spans):
                        if page in cum_by_page:
                            weeks_, cum = cum_by_page[page]
                            b += cum[bisect_right(weeks_, b1)] - cum[bisect_left(weeks_, b0)]
                            a += cum[bisect_right(weeks_, a1)] - cum[bisect_left(weeks_, a0)]
                    if b >= minimum:
                        out.append((anchor, b, a))
            anchor += timedelta(days=7)
        return out

    @staticmethod
    def _estimate(pairs: list[tuple[date, float, float]], adjusted: bool) -> float | None:
        if len(pairs) < DISPERSION_MIN_PAIRS:
            return None
        ratio: dict[date, float] = {}
        if adjusted:
            tot: dict[date, list[float]] = {}
            for d, b, a in pairs:
                t = tot.setdefault(d, [0.0, 0.0])
                t[0] += b
                t[1] += a
            ratio = {d: (a / b if b > 0 else 1.0) for d, (b, a) in tot.items()}
        acc = 0.0
        for d, b, a in pairs:
            n = a + b
            p = ratio[d] / (1 + ratio[d]) if adjusted else 0.5
            p = min(max(p, 1e-6), 1 - 1e-6)
            acc += (a - n * p) ** 2 / (n * p * (1 - p))
        return max(1.0, acc / len(pairs))

    def site(self, site: str, metric: str, days: int, adjusted: bool) -> float | None:
        key = (site, metric, days, adjusted)
        if key not in self._site:
            self._site[key] = self._estimate(self._pairs(site, metric, days), adjusted)
        return self._site[key]

    def pooled(self, metric: str, days: int, adjusted: bool) -> float | None:
        key = (metric, days, adjusted)
        if key not in self._pool:
            pairs = [p for site in self.series_by_site for p in self._pairs(site, metric, days)]
            self._pool[key] = self._estimate(pairs, adjusted)
        return self._pool[key]

    def for_site(self, site: str):
        """phi(metric, days, adjusted) for one site: its own estimate, else the portfolio's, else None."""
        def phi(metric, days, adjusted):
            own = self.site(site, metric, days, adjusted)
            return own if own is not None else self.pooled(metric, days, adjusted)
        return phi


# ---------- cohorts ----------

def _cohort_min(metric: str) -> int:
    return COHORT_MIN_IMPRESSIONS if metric == "impressions" else COHORT_MIN_EVENTS


def mde(before: float) -> float | None:
    """The smallest relative change a before/after pair with `before` events could detect at alpha .05
    (two-sided) with 80% power: Poisson counts, log ratio with standard error sqrt(2 / before)."""
    return round(math.exp(POWER_Z * math.sqrt(2 / before)) - 1, 3) if before > 0 else None


def _rule(ratio: float | None, before: float, metric: str, p: float | None = None) -> str:
    """A cohort verdict: a move of COHORT_CHANGE or more that is also significant (p < ALPHA) is a
    regression or improvement; a smaller move is no_change only when the window could have detected a
    COHORT_CHANGE move (mde) and the 90% interval shows equivalence. Under the cohort minimum it is
    insufficient_data; with enough events but no verdict it is inconclusive. Neither is success."""
    if before < _cohort_min(metric) or ratio is None:
        return "insufficient_data"
    if ratio <= 1 - COHORT_CHANGE or ratio >= 1 + COHORT_CHANGE:
        if p is not None and p >= ALPHA:
            return "inconclusive"  # a large move the counts cannot tell from noise
        return "regression" if ratio < 1 else "improved"
    m = mde(before)
    if m is None or m > COHORT_CHANGE:
        return "inconclusive"  # the window could not have detected a COHORT_CHANGE move
    return "no_change" if equivalent(ratio_interval(before, before * ratio)) else "inconclusive"


def _cohort_windows(members: list[dict], series: dict, metric: str, controls: Controls | None = None) -> dict:
    windows = {}
    for days in WINDOWS:
        before = after = 0.0
        counted, pending, seen = 0, 0, set()
        # controls: matched before, before x control ratio, the bands used; for pending members on their before alone
        matched = expected = waiting = matched_waiting = 0.0
        bands: set[tuple] = set()
        for e in sorted(members, key=lambda e: e["date"]):
            key = norm_url(e["url"])
            if key in seen:
                continue
            day = date.fromisoformat(e["date"])
            state, b, a = metric_values(series, key, day, days, metric)
            if state in ("before_pending", "after_pending"):
                pending += 1
                if state == "after_pending":
                    seen.add(key)
                    waiting += b
                    if controls is not None:
                        found = controls.band(e["site"], metric, day, days, b)
                        if found:
                            bands.add(found[0])
                            matched_waiting += b
                continue
            if state != "ok":
                continue
            seen.add(key)
            before, after, counted = before + b, after + a, counted + 1
            found = controls.band(e["site"], metric, day, days, b) if controls is not None else None
            if found and found[2] is not None:
                bands.add(found[0])
                matched, expected = matched + b, expected + b * found[2]
        if not counted or (pending and before < _cohort_min(metric) and before + waiting >= _cohort_min(metric)):
            status = "pending" if pending or not series else "insufficient_data"
            w_pending = {"metric": metric, "edits": counted, "before": None, "after": None, "ratio": None, "p": None,
                         "status": status, "control": "none"}
            if waiting:
                w_pending["_waiting_before"] = waiting
            if bands and waiting:  # the controls the pending members' before windows already have
                w_pending.update(control_pages=Controls.pages(bands), coverage=round(matched_waiting / waiting, 3))
            windows[str(days)] = w_pending
            continue
        ratio = after / before if before else None
        fell, rose = rate_test(before, after)
        p_raw = fell if after < before else rose
        status = _rule(ratio, before, metric, p_raw)
        w = {"metric": metric, "edits": counted, "before": _int(before), "after": _int(after),
             "ratio": round(ratio, 3) if ratio is not None else None,
             "p": _sig(p_raw), "mde": mde(before), "status": status, "control": "none", **_interval_fields(before, after)}
        if matched and expected:
            control_ratio = expected / matched
            coverage = matched / before
            w.update(control_pages=Controls.pages(bands), control_before=_int(round(matched, 2)), control_after=_int(round(expected, 2)),
                     control_ratio=round(control_ratio, 3), coverage=round(coverage, 3))
            if ratio is not None:
                w["adjusted_ratio"] = round(ratio / control_ratio, 3)
                w.update({"adjusted_" + k: v for k, v in _interval_fields(before, after, control_ratio).items()})
            if ratio is not None and coverage >= CONTROL_MIN_COVERAGE:
                # significance against what the controls expected: before x control ratio vs after
                expect = before * control_ratio
                p_adj = rate_test(expect, after)[0 if after < expect else 1]
                w.update(control="matched", raw_status=status, p_adjusted=_sig(p_adj),
                         status=_rule(ratio / control_ratio, before, metric, p_adj))
        windows[str(days)] = w
    return windows


def cohorts(entries: list[dict], series_by_site: dict[str, dict[str, Series]], controls: Controls | None = None) -> list[dict]:
    """Site x change type: the members' before and after counts added up, each page once; with
    `controls`, each window against the matched unedited pages too (see the module docstring)."""
    groups: dict[tuple[str, str], list[dict]] = {}
    for e in entries:
        groups.setdefault((e["site"], e["change"]), []).append(e)
    out = []
    for (site, change), members in sorted(groups.items()):
        series = series_by_site.get(site, {})
        # Amazon clicks first, as for single edits; a site whose members together never reach
        # COHORT_MIN_EVENTS in the before window is read on search clicks, then on impressions.
        for metric in [m for m, _, _ in METRICS if m != "amazon_clicks" or "ga4" in series]:
            windows = _cohort_windows(members, series, metric, controls)
            floor = _cohort_min(metric)
            if any((w.get("before") or 0) >= floor or (w.get("_waiting_before") or 0) >= floor for w in windows.values()):
                break
        for w in windows.values():
            w.pop("_waiting_before", None)
        status = _deliberate(change, edit_status(windows, []))
        decided = next((d for d in sorted(windows, key=int, reverse=True) if windows[d]["status"] in DECIDED), None)
        detail = ""
        if decided:
            w = windows[decided]
            detail = (f"{decided} days: {w['before']} -> {w['after']} {metric.replace('_', ' ')} "
                      f"({(w['ratio'] - 1):+.0%}) on {w['edits']} pages")
            if w["control"] == "matched":
                detail += (f"; {w['control_pages']} unedited control pages {(w['control_ratio'] - 1):+.0%}, "
                           f"adjusted {(w['adjusted_ratio'] - 1):+.0%}")
        out.append({"site": site, "change": change, "n": len({norm_url(e['url']) for e in members}), "metric": metric,
                    "status": status, "control": windows[decided]["control"] if decided else "none",
                    "detail": detail, "windows": windows})
    return out


# ---------- putting it together ----------

def build(cfg, edits: list[dict], today: date | None = None, data_root: Path = Path("data"),
          reports_root: Path = Path("reports"), now: datetime | None = None, sibling: dict | None = None) -> dict:
    """The contents of data/lift.json for these ledger rows.

    `sibling`: {"edits": {domain: {normalised url: [days another editor (aeo) saved the page]}},
    "unknown": {domain: why its claims could not be read}}. An edit whose before or after windows hold
    another editor's save cannot be credited or blamed: a metric verdict becomes insufficient_data,
    kept under "confounded" (hard rules still stand: a lost index is a lost index). Sites whose claims
    could not be read are listed, never read as "no other edits"."""
    today = today or date.today()
    now = now or datetime.now(timezone.utc).replace(microsecond=0)
    domains = [s.domain for s in cfg.sites]
    allow = {s.domain: getattr(s, "noindex_ok", "") or "" for s in cfg.sites}
    series_by_site = {d: load_site_series(d, data_root, today) for d in domains}
    history = {d: gsc.load_index_history(d, Path(data_root) / "gsc") for d in domains}
    crawled = {d: gsc.load_last_crawl(d, Path(data_root) / "gsc") for d in domains}
    reports = load_reports(reports_root)
    reports_by_url: dict[str, list[tuple[str, dict]]] = {}
    for d, pages in reports:
        for k, row in pages.items():
            reports_by_url.setdefault(k, []).append((d, row))
    by_url: dict[str, list[str]] = {}
    removals: dict[str, list[str]] = {}  # url -> days of its edits that took links down on purpose
    undone_by: dict[str, list[str]] = {}  # url -> days of its rollbacks and restores
    box_undone_by: dict[str, list[str]] = {}  # url -> days its engine box was taken down
    seo_undone_by: dict[str, list[str]] = {}  # url -> days its seo_copy edit was rolled back
    saves: dict[str, list[str]] = {}  # url -> every day the engine saved it, upkeep included
    for e in edits:
        if e.get("url") and e.get("date"):
            saves.setdefault(norm_url(e["url"]), []).append(e["date"].strip())
            if not upkeep(e):  # a daily refresh swaps a product in the same box: not a new edit to the page
                by_url.setdefault(norm_url(e["url"]), []).append(e["date"])
            if e.get("change") in AMAZON_REMOVALS:  # an affiliate link removal leaves Amazon links alone
                removals.setdefault(norm_url(e["url"]), []).append(e["date"].strip())
            if e.get("change") in ("rollback", "restored"):
                undone_by.setdefault(norm_url(e["url"]), []).append(e["date"].strip())
            if e.get("change") == "box_removed":  # the box taken down (ace heal, withdraw): its box edits are undone
                box_undone_by.setdefault(norm_url(e["url"]), []).append(e["date"].strip())
            if e.get("change") == "seo_copy_rolled_back":
                seo_undone_by.setdefault(norm_url(e["url"]), []).append(e["date"].strip())
    controls = Controls(series_by_site, by_url)
    spread = Dispersion(series_by_site, controls)
    sib_edits = (sibling or {}).get("edits") or {}
    entries, cohort_entries, skipped = [], [], 0
    for e in edits:
        url, day, site = (e.get("url") or "").strip(), (e.get("date") or "").strip(), (e.get("site") or "").strip()
        try:
            edit_day = date.fromisoformat(day)
        except ValueError:
            skipped += 1
            continue
        if not url:
            skipped += 1
            continue
        key = norm_url(url)
        series = series_by_site.get(site)
        if series is None:  # a site no longer in sites.yaml: still measured from whatever data it has
            series = series_by_site.setdefault(site, load_site_series(site, data_root, today))
        windows = {str(d): evaluate_window(series, key, edit_day, d, controls.matcher(site), spread.for_site(site)) for d in WINDOWS}
        removed_on = min((d for d in removals.get(key, []) if d >= day), default="")
        rules = hard_rules(url, day, reports_by_url, history.get(site) or gsc.load_index_history(site, Path(data_root) / "gsc"),
                           allow.get(site, ""), change=e.get("change", ""), removed_on=removed_on,
                           last_crawl=crawled.get(site) if site in crawled else gsc.load_last_crawl(site, Path(data_root) / "gsc"))
        external = [r for r in rules if r in EXTERNAL_RULES]
        rules = [r for r in rules if r not in EXTERNAL_RULES]
        removed_by = None
        if "amazon_links_gone" in rules:
            removed_by = later_removal(own_reads(reports_by_url.get(key, [])), day, saves.get(key, []),
                                       sib_edits.get(site, {}).get(key, []))
            if removed_by:   # the links outlived the engine's save and went later: recorded, never its regression
                rules = [r for r in rules if r != "amazon_links_gone"]
                external.append("amazon_links_removed_later")
        entry = {"url": url, "site": site, "date": day, "change": e.get("change", ""),
                 "status": _deliberate(e.get("change", ""), edit_status(windows, rules)),
                 "windows": windows}
        if rules:
            entry["hard_rules"] = rules
        if external:
            entry["external"] = external
        if removed_by:
            entry["removed_by"] = removed_by
        if e.get("change") not in AMAZON_REMOVALS:  # undone later by `ace rollback` (or a restore): no longer the engine's
            undo_days = (undone_by.get(key, [])
                         + (box_undone_by.get(key, []) if e.get("change") in ("box_added", "box_updated") else [])
                         + (seo_undone_by.get(key, []) if e.get("change") == "seo_copy" else []))
            undone = min((d for d in undo_days if d >= day), default="")
            if undone:
                entry["undone"] = undone
        last_after = edit_day + timedelta(days=7 * (max(WINDOWS) // 7 + 1) + 6)
        later = sorted(d for d in by_url.get(key, []) if day < d <= last_after.isoformat())
        if later:
            entry["later_edit"] = later[0]  # another edit inside the after windows: read the result with care
        first_before = (edit_day - timedelta(days=max(WINDOWS))).isoformat()
        others = sorted(d for d in sib_edits.get(site, {}).get(key, []) if first_before <= d <= last_after.isoformat())
        if others:
            entry["confounded"] = {"by": "aeo", "days": others, "metric_status": entry["status"]}
            if not rules and entry["status"] in DECIDED:
                entry["status"] = "insufficient_data"
        entries.append(entry)
        if others:
            continue  # never in a cohort: its change is not the engine's alone
        if not upkeep(e):  # daily refresh upkeep must not pollute weekly box_updated cohorts
            cohort_entries.append(entry)
    through_by_site: dict[str, dict[str, str]] = {}
    through: dict[str, str] = {}
    for site, series in series_by_site.items():
        for source, s in series.items():
            through_by_site.setdefault(site, {})[source] = s.end.isoformat()
            through[source] = max(through.get(source, ""), s.end.isoformat())
    fdr(entries)
    counts: dict[str, int] = {}
    for e in entries:
        counts[e["status"]] = counts.get(e["status"], 0) + 1
    return {"generated": now.isoformat(), "data_through": {k: through[k] for k in SOURCES if k in through},
            "data_through_by_site": through_by_site, "counts": counts, "skipped_rows": skipped,
            "edits": entries, "cohorts": cohorts(cohort_entries, series_by_site, controls),
            "contamination": {"checked": sorted(sib_edits), "unknown": dict((sibling or {}).get("unknown") or {})
                              if sibling is not None else {d: "not checked" for d in domains},
                              "confounded": sum(1 for e in entries if e.get("confounded"))}}


def fdr(entries: list[dict], q_max: float = ALPHA) -> None:
    """Benjamini-Hochberg over every edit's metric verdict: with thousands of edits tested, some p < .05
    happen by chance. A regression or improvement whose q is q_max or more becomes inconclusive
    (raw_status keeps the verdict). Hard rules (a lost index) are facts, not tests: never touched."""
    tested = []  # every edit that was tested counts toward m, not only the significant ones
    for e in entries:
        if e["status"] not in ("regression", "improved", "no_change", "inconclusive") or e.get("hard_rules"):
            continue
        w = next((e["windows"][d] for d in sorted(e["windows"], key=int, reverse=True)
                  if e["windows"][d]["status"] == e["status"] and e["windows"][d].get("p") is not None), None)
        if w:
            tested.append((float(w["p"]), e))
    tested.sort(key=lambda t: t[0])
    m, running = len(tested), 1.0
    for rank in range(m, 0, -1):  # step-up: q_i = min over j >= i of p_j * m / j
        p, e = tested[rank - 1]
        running = min(running, p * m / rank)
        if e["status"] not in ("regression", "improved"):
            continue
        e["fdr_q"] = round(running, 4)
        if running >= q_max:
            e["raw_status"], e["status"] = e["status"], "inconclusive"


def write(result: dict, path: Path = LIFT) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # one edit or cohort per line: readable in a diff, and small enough for the dashboard
    compact = lambda v: json.dumps(v, separators=(",", ":"))
    parts = []
    for k, v in result.items():
        if isinstance(v, list):
            parts.append(f"{compact(k)}:[" + ",".join("\n " + compact(x) for x in v) + ("\n]" if v else "]"))
        else:
            parts.append(f"{compact(k)}:{compact(v)}")
    safeio.write_text(path, "{" + ",\n".join(parts) + "}\n")


def load(path: Path = LIFT) -> dict | None:
    try:
        raw = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def summarize(result: dict) -> str:
    counts = result.get("counts") or {}
    head = f"{len(result.get('edits', []))} edits measured: " + (", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "none")
    through = ", ".join(f"{k} {v}" for k, v in (result.get("data_through") or {}).items()) or "no weekly data yet"
    bad = [c for c in result.get("cohorts", []) if c["status"] == "regression"]
    lines = [head, f"data through: {through}"]
    lines += [f"cohort regression: {c['site']} {c['change']}: {c['detail']}" for c in bad]
    lines += [f"regression: {e['url']} ({e['change']} on {e['date']}){' ' + ','.join(e['hard_rules']) if e.get('hard_rules') else ''}"
              for e in result.get("edits", []) if e["status"] == "regression"][:50]
    return "\n".join(lines)
