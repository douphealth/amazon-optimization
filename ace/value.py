"""Expected incremental value of an action, for ordering the fixer's work (and the index queue).

    expected = visits x amazon_click_rate x uplift x (1 - risk)  -  risk x clicks_at_stake
    profit   = expected x EPC                                   (only where revenue is measured)
    priority = profit (or expected clicks) per minute of execution

Units are Amazon clicks per 28 days unless EPC is measured, then dollars. Nothing here invents
money: without a measured EPC the profit is None and the ranking uses clicks.

- amazon_click_rate: the page's own rate, shrunk toward its site's rate (empirical Bayes, RATE_PRIOR
  visits of weight), so a page with 3 visits and 1 click does not outrank one with 300 and 40.
- uplift: the measured cohort ratio for (site, change) from data/lift.json when lift decided one,
  else the prior in UPLIFT_PRIOR (confidence "prior"). Priors are assumptions, said as such.
- risk: hard-rule regressions / decided edits of that change type in lift.json, smoothed toward
  RISK_PRIOR. A regression costs the clicks the page already produces.
- EPC: per site, earnings / clicks from the Associates reports, shrunk toward the portfolio EPC
  (EPC_PRIOR_CLICKS clicks of weight); None when no report covers the site.
- cost: minutes of execution per fix (COST_MINUTES), including the purge and check.
"""
from __future__ import annotations

from dataclasses import dataclass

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
    profit: float | None
    confidence: str          # "measured" when the uplift came from lift, else "prior"
    risk: float
    minutes: float

    @property
    def per_minute(self) -> float:
        return (self.profit if self.profit is not None else self.expected_clicks) / max(self.minutes, 0.1)


def site_rates(rows) -> dict[str, float]:
    """{domain: Amazon clicks per visit} over the rows, with the portfolio rate for a site without visits."""
    clicks, visits = {}, {}
    for r in rows:
        d = r.site.domain
        clicks[d] = clicks.get(d, 0.0) + r.amazon_clicks
        visits[d] = visits.get(d, 0.0) + r.visits
    total = sum(visits.values())
    portfolio = sum(clicks.values()) / total if total else 0.0
    return {d: (clicks[d] / visits[d] if visits[d] else portfolio) for d in clicks}


def smoothed_rate(row, site_rate: float) -> float:
    return (row.amazon_clicks + RATE_PRIOR * site_rate) / (row.visits + RATE_PRIOR)


def smoothed_epc(tag_stats: dict, tags_by_site: dict[str, list[str]]) -> dict[str, float | None]:
    """{domain: EPC} shrunk toward the portfolio EPC; None where no current report counts clicks for the
    site (a missing or stale export is unknown, never $0: see associates.revenue_states)."""
    usable = {t: s for t, s in tag_stats.items() if getattr(s, "current", True)}
    stats = {d: [usable[t] for t in tags if t in usable] for d, tags in tags_by_site.items()}
    all_clicks = sum(s.clicks for v in stats.values() for s in v)
    portfolio = sum(s.earnings for v in stats.values() for s in v) / all_clicks if all_clicks else None
    out = {}
    for d, v in stats.items():
        c, e = sum(s.clicks for s in v), sum(s.earnings for s in v)
        out[d] = None if not v or portfolio is None else (e + EPC_PRIOR_CLICKS * portfolio) / (c + EPC_PRIOR_CLICKS)
    return out


def evidence(lift: dict | None) -> tuple[dict, dict]:
    """({(site, change): measured uplift}, {change: smoothed regression risk}) from lift.json."""
    uplift, decided, bad = {}, {}, {}
    for c in (lift or {}).get("cohorts") or []:
        if c.get("status") in ("improved", "no_change", "regression"):
            w = next((c["windows"][d] for d in sorted(c.get("windows") or {}, key=int, reverse=True)
                      if (c["windows"][d] or {}).get("status") == c["status"]), None)
            ratio = (w or {}).get("adjusted_ratio") or (w or {}).get("ratio")
            if ratio:
                uplift[(c["site"], c["change"])] = ratio - 1
    for e in (lift or {}).get("edits") or []:
        if e.get("status") in ("improved", "no_change", "regression"):
            decided[e["change"]] = decided.get(e["change"], 0) + 1
            bad[e["change"]] = bad.get(e["change"], 0) + (1 if e.get("hard_rules") else 0)
    risk = {ch: (bad.get(ch, 0) + RISK_PRIOR * RISK_WEIGHT) / (n + RISK_WEIGHT) for ch, n in decided.items()}
    return uplift, risk


def estimate(row, fixes: list[str], site_rate: float, epc: float | None, uplift: dict, risk: dict) -> Value:
    rate = smoothed_rate(row, site_rate)
    at_stake = row.visits * rate
    gain, minutes, worst, measured = 0.0, 0.0, 0.0, False
    for f in fixes:
        if f in COMPLIANCE:
            minutes += 0.5
            continue
        change = CHANGE_OF.get(f, f)
        u = uplift.get((row.site.domain, change))
        measured = measured or u is not None
        gain += at_stake * (u if u is not None else UPLIFT_PRIOR.get(f, 0.0))
        worst = max(worst, risk.get(change, RISK_PRIOR))
        minutes += COST_MINUTES.get(f, 1.0)
    expected = gain * (1 - worst) - worst * at_stake
    return Value(round(expected, 4), None if epc is None else round(expected * epc, 4),
                 "measured" if measured else "prior", round(worst, 4), minutes or 0.5)
