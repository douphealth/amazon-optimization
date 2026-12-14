"""Expected incremental value of an action, for ordering the fixer's work (and the index queue).

    expected = visits x amazon_click_rate x uplift x (1 - risk)  -  risk x clicks_at_stake
    profit   = expected x EPC                                   (only where revenue is measured)
    priority = expected clicks x relative EPC, per minute of execution

One unit for every action: click-equivalents, i.e. expected Amazon clicks weighted by the site's EPC
relative to the portfolio's (1.0 where the EPC is unknown). Dollars (`profit`) are reported only where
earnings are measured and never mixed into the ranking with clicks. Nothing here invents money.

- amazon_click_rate: the page's own rate, shrunk toward its site's rate (empirical Bayes, RATE_PRIOR
  visits of weight), so a page with 3 visits and 1 click does not outrank one with 300 and 40.
- telemetry: a site whose Analytics records no outbound clicks (data.amazon_click_telemetry) has no
  measured Amazon clicks; its pages get the portfolio rate of measured sites, never a measured zero.
- uplift: conservative: the lower 95% bound of an Amazon-click cohort for (site, change)
  from data/lift.json. Visibility-only outcomes, missing metric/interval provenance and inconclusive
  cohorts leave the prior in UPLIFT_PRIOR. Control-adjusted estimates require qualified coverage.
  Raw observational lift is not causal evidence. Several fixes on one
  page compose multiplicatively, (1+u1)(1+u2)-1, as they act on the same clicks.
- risk: regressions (hard rule or statistical) / decided edits of that change type in lift.json,
  smoothed toward RISK_PRIOR; several fixes combine as 1 - prod(1 - r). A regression costs the clicks
  the page already produces.
- confidence: "measured" when every monetising fix's uplift was measured and the site's telemetry is,
  "mixed" when some were, "prior" when none, "no_telemetry" when the site's clicks are not measured.
- EPC: per site, earnings / clicks from the current Associates reports, shrunk toward the portfolio
  EPC (EPC_PRIOR_CLICKS clicks of weight); None when no current report covers the site. A tracking ID
  on several sites (configured or seen live: reconcile.site_tags_for) counts once in the portfolio EPC
  and in no site's own EPC: nothing is attributed to a site that cannot be told apart.
- cost: minutes of execution per fix (COST_MINUTES), including the purge and check.
"""
from __future__ import annotations

from dataclasses import dataclass
import math

RATE_PRIOR = 50.0          # visits of weight pulling a page's Amazon click rate toward its site's
EPC_PRIOR_CLICKS = 100.0   # clicks of weight pulling a site's EPC toward the portfolio's
RISK_PRIOR, RISK_WEIGHT = 0.02, 50.0
# Relative change in Amazon clicks a fix is assumed to cause before lift has measured it. Assumptions.
UPLIFT_PRIOR = {"box": 0.20, "affiliate_links": 0.10, "expand_short": 0.0, "tags": 0.0}
COST_MINUTES = {"box": 1.5, "affiliate_links": 1.0, "tags": 0.5}
COMPLIANCE = {"rel", "disclosure", "blocked", "affiliate_rel", "affiliate_retired"}
CHANGE_OF = {"box": "box_added", "affiliate_links": "affiliate_link_added"}


@dataclass
class Value:
    expected_clicks: float
    profit: float | None     # dollars, only where the site's EPC is measured; never used to rank
    confidence: str          # measured | mixed | prior | no_telemetry
    risk: float
    minutes: float
    weight: float = 1.0      # the site's EPC relative to the portfolio's (1.0 when unknown)

    @property
    def per_minute(self) -> float:
        """Click-equivalents per minute: one unit for every action, whatever is measured where."""
        return self.expected_clicks * self.weight / max(self.minutes, 0.1)


def site_rates(rows, telemetry: dict[str, str] | None = None) -> dict[str, float]:
    """{domain: Amazon clicks per visit}. Only sites whose telemetry is `measured` (default: all) give a
    rate of their own; the others, and measured sites without visits, get the measured portfolio rate."""
    measured = lambda d: telemetry is None or telemetry.get(d) == "measured"
    clicks, visits = {}, {}
    for r in rows:
        d = r.site.domain
        clicks[d] = clicks.get(d, 0.0) + r.amazon_clicks
        visits[d] = visits.get(d, 0.0) + r.visits
    total = sum(v for d, v in visits.items() if measured(d))
    if total:
        portfolio = sum(c for d, c in clicks.items() if measured(d)) / total
    else:  # no site measured: the clicks seen anywhere are the only (lower-bound) evidence
        everywhere = sum(visits.values())
        portfolio = sum(clicks.values()) / everywhere if everywhere else 0.0
    return {d: (clicks[d] / visits[d] if measured(d) and visits[d] else portfolio) for d in clicks}


def smoothed_rate(row, site_rate: float, measured: bool = True) -> float:
    """The page's Amazon click rate shrunk toward its site's. Without measured telemetry the page's own
    zero clicks are no evidence: the site (portfolio) rate stands alone."""
    if not measured:
        return site_rate
    return (row.amazon_clicks + RATE_PRIOR * site_rate) / (row.visits + RATE_PRIOR)


def smoothed_epc(tag_stats: dict, tags_by_site: dict[str, list[str]], *,
                 require_complete: bool = False) -> dict[str, float | None]:
    """{domain: EPC} shrunk toward the portfolio EPC; None where no current report counts clicks for the
    site. By default this estimates the exclusive, usable subset for diagnostic compatibility.
    Set require_complete=True for money-based decisions: every expected/live ID must be exclusive,
    current, comparable and have positive finite clicks. Partial or shared coverage is not a
    site-wide EPC. The portfolio prior counts each usable ID once."""
    usable = {t: s for t, s in tag_stats.items()
              if getattr(s, "current", True) and math.isfinite(s.clicks)
              and math.isfinite(s.earnings) and s.clicks > 0}
    owners: dict[str, int] = {}
    for tags in tags_by_site.values():
        for t in set(tags):
            owners[t] = owners.get(t, 0) + 1
    # A tracking ID on several sites says nothing about any one of them: its clicks and earnings are
    # never split or copied between sites (they still count, once, in the portfolio EPC).
    stats = {d: [usable[t] for t in dict.fromkeys(tags) if t in usable and owners[t] == 1]
             for d, tags in tags_by_site.items()}
    if require_complete:
        stats = {d: values if len(values) == len(set(tags_by_site[d])) else []
                 for d, values in stats.items()}
    unique = {t: usable[t] for tags in tags_by_site.values() for t in tags if t in usable}
    all_clicks = sum(s.clicks for s in unique.values())
    portfolio = sum(s.earnings for s in unique.values()) / all_clicks if all_clicks else None
    out = {}
    for d, v in stats.items():
        c, e = sum(s.clicks for s in v), sum(s.earnings for s in v)
        out[d] = None if not v or portfolio is None else (e + EPC_PRIOR_CLICKS * portfolio) / (c + EPC_PRIOR_CLICKS)
    return out


def epc_weights(epc: dict[str, float | None]) -> dict[str, float]:
    """{domain: site EPC / mean known EPC}; 1.0 where the EPC is unknown (no evidence either way)."""
    known = [v for v in epc.values() if v is not None]
    mean = sum(known) / len(known) if known else 0.0
    # Net refunds can make a site's EPC negative; a weight below 0 would invert the ranking, so floor it.
    return {d: (max(v, 0.0) / mean if v is not None and mean > 0 else 1.0) for d, v in epc.items()}


def evidence(lift: dict | None) -> tuple[dict, dict]:
    """({(site, change): measured uplift}, {change: smoothed regression risk}) from lift.json."""
    uplift, decided, bad = {}, {}, {}
    for c in (lift or {}).get("cohorts") or []:
        if c.get("status") in ("improved", "no_change", "regression"):
            w = next((c["windows"][d] for d in sorted(c.get("windows") or {}, key=int, reverse=True)
                      if (c["windows"][d] or {}).get("status") == c["status"]), None) or {}
            # Search clicks and impressions are useful visibility evidence, not Amazon-click lift.
            metric = w.get("metric", c.get("metric"))
            if metric != "amazon_clicks" or c.get("metric", metric) != metric:
                continue
            adjusted = w.get("control") == "matched"
            if adjusted:
                from .lift import CONTROL_MIN_COVERAGE
                if not isinstance(w.get("coverage"), (int, float)) or not CONTROL_MIN_COVERAGE <= w["coverage"] <= 1:
                    continue
            # An adjusted ratio can be present even when the matched sample is too small.
            # In that case the raw verdict and raw interval are the only applicable evidence.
            ratio = w.get("adjusted_ratio" if adjusted else "ratio")
            low = w.get("adjusted_ci95_low" if adjusted else "ci95_low")
            if not all(isinstance(v, (int, float)) and math.isfinite(v) and v >= 0 for v in (ratio, low)):
                continue
            uplift[(c["site"], c["change"])] = min(float(ratio), float(low)) - 1
    for e in (lift or {}).get("edits") or []:
        if e.get("status") in ("improved", "no_change", "regression") and not e.get("undone"):
            decided[e["change"]] = decided.get(e["change"], 0) + 1
            bad[e["change"]] = bad.get(e["change"], 0) + (1 if e.get("status") == "regression" else 0)
    risk = {ch: (bad.get(ch, 0) + RISK_PRIOR * RISK_WEIGHT) / (n + RISK_WEIGHT) for ch, n in decided.items()}
    return uplift, risk


def estimate(row, fixes: list[str], site_rate: float, epc: float | None, uplift: dict, risk: dict,
             telemetry: str = "measured", weight: float = 1.0) -> Value:
    measured_clicks = telemetry == "measured"
    rate = smoothed_rate(row, site_rate, measured_clicks)
    at_stake = row.visits * rate
    factor, survive, minutes, measured, priors = 1.0, 1.0, 0.0, 0, 0
    for f in fixes:
        if f in COMPLIANCE:
            minutes += 0.5
            continue
        change = CHANGE_OF.get(f, f)
        u = uplift.get((row.site.domain, change))
        if u is None:
            u = UPLIFT_PRIOR.get(f, 0.0)
            priors += 1
        else:
            measured += 1
        factor *= 1 + u
        survive *= 1 - risk.get(change, RISK_PRIOR)
        minutes += COST_MINUTES.get(f, 1.0)
    worst = 1 - survive
    expected = at_stake * (factor - 1) * (1 - worst) - worst * at_stake
    if not measured_clicks:
        confidence = "no_telemetry"
    elif measured and not priors:
        confidence = "measured"
    elif measured:
        confidence = "mixed"
    else:
        confidence = "prior"
    return Value(round(expected, 4), None if epc is None else round(expected * epc, 4),
                 confidence, round(worst, 4), minutes or 0.5, weight)
