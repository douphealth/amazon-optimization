"""Site circuit breakers and bounded expansion: data/guard.json, read by the fixer's plan.

Written by `ace lift` from what it just measured (data/lift.json), the edit ledger and sites.yaml.
Per site:

    open     new automatic content is paused on the site: no new product box is placed and no
             affiliate link is inserted (fixer.NEW_CONTENT). It opens when, in the last 28 days
             (WINDOW_DAYS, by edit date), HARD_RULE_LIMIT (2) or more pages lost Google's index,
             turned noindex or lost their Amazon links after an engine edit (lift's hard rules),
             or when a cohort of the site's content edits (site x change type) is a `regression`
             on its control-adjusted ratio (lift `control: "matched"`). It closes on the first
             `ace lift` that finds neither.
    closed   no such sign.
    off      the owner switched the guard off for the site (`guard: off` in sites.yaml): neither
             the breaker nor the expansion cap applies.

Never paused, open or not: compliance fixes (rel, disclosure, blocked, affiliate_rel,
affiliate_retired), boxes already on a page being kept current or withdrawn, hand-written boxes,
`ace heal` and `ace rollback`.

Bounded expansion. A change that puts new content on pages (box_added, affiliate_link_added) goes on
at most EXPANSION_CAP (10) new pages per site and run, highest priority first, until the site's
cohort for that change has a control-adjusted verdict of `no_change` or `improved`. While the cohort
is pending, has too little data, or could only be read without matched controls, it stays capped: a
change is spread only once unedited pages show the site-wide trend it is measured against. A
control-adjusted `regression` opens the breaker instead.

    {"generated": iso, "lift_generated": iso, "window_days": 28, "hard_rule_limit": 2, "expansion_cap": 10,
     "sites": {domain: {"state": "open"|"closed"|"off", "since": "YYYY-MM-DD", "reasons": [str],
                        "expansion": {change: {"allowed": bool, "reason": str}}}}}

`since`: the first day of the current state, carried over from the previous guard.json.
"""
from __future__ import annotations

import json
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import lift, safeio

GUARD = Path("data/guard.json")
WINDOW_DAYS = 28
HARD_RULE_LIMIT = 2
EXPANSION_CAP = 10
# fixer fix -> the ledger change (and lift cohort) it adds
EXPANSION = {"box": "box_added", "affiliate_links": "affiliate_link_added"}
# Cohorts of these changes never open the breaker: they take something down or undo an edit.
UNDOING = lift.REMOVALS | {"seo_copy_rolled_back"}
HELD_OPEN = "held_site_guard_open"
HELD_CAP = "left_for_next_run_expansion_cap"


def enabled(site) -> bool:
    """False when the owner wrote `guard: off` (YAML reads it as false) for the site in sites.yaml."""
    value = getattr(site, "guard", True)
    return not (value is False or str(value).strip().lower() in ("off", "false", "no", "0"))


def build(cfg, result: dict | None, previous: dict | None = None, today: date | None = None,
          now: datetime | None = None) -> dict:
    """The contents of data/guard.json from lift's result (None when there is none)."""
    today = today or date.today()
    now = now or datetime.now(timezone.utc).replace(microsecond=0)
    result = result or {}
    since_day = (today - timedelta(days=WINDOW_DAYS)).isoformat()
    hard: dict[str, set[str]] = {}
    for e in result.get("edits") or []:
        if (e.get("status") == "regression" and e.get("hard_rules") and e.get("change") not in UNDOING
                and str(e.get("date", "")) >= since_day):
            hard.setdefault(e.get("site", ""), set()).add(e.get("url", ""))
    cohorts = {(c.get("site"), c.get("change")): c for c in result.get("cohorts") or []}
    before = (previous or {}).get("sites") or {}
    sites = {}
    for site in cfg.sites:
        if not site.wordpress:
            continue
        reasons = []
        if len(hard.get(site.domain, ())) >= HARD_RULE_LIMIT:
            reasons.append(f"{len(hard[site.domain])} pages broke a hard rule (lost index, noindex or Amazon links gone) "
                           f"after an engine edit since {since_day}")
        for (domain, change), c in sorted(cohorts.items()):
            if domain == site.domain and change not in UNDOING and c.get("status") == "regression" and c.get("control") == "matched":
                reasons.append(f"cohort {change} regressed against matched controls: {c.get('detail', '')}")
        state = "off" if not enabled(site) else "open" if reasons else "closed"
        expansion = {}
        for change in EXPANSION.values():
            c = cohorts.get((site.domain, change))
            if state == "off":
                expansion[change] = {"allowed": True, "reason": "guard: off in sites.yaml"}
            elif c is None:
                expansion[change] = {"allowed": False, "reason": "no measured edits yet"}
            elif c.get("control") == "matched" and c.get("status") in ("no_change", "improved"):
                expansion[change] = {"allowed": True, "reason": f"{c['status']} against matched controls: {c.get('detail', '')}"}
            elif c.get("status") in ("no_change", "improved", "regression"):
                expansion[change] = {"allowed": False, "reason": f"{c['status']} without matched controls"}
            else:
                expansion[change] = {"allowed": False, "reason": str(c.get("status") or "pending")}
        old = before.get(site.domain) or {}
        sites[site.domain] = {"state": state, "since": old.get("since") if old.get("state") == state and old.get("since") else today.isoformat(),
                              "reasons": reasons, "expansion": expansion}
    return {"generated": now.isoformat(), "lift_generated": result.get("generated", ""), "window_days": WINDOW_DAYS,
            "hard_rule_limit": HARD_RULE_LIMIT, "expansion_cap": EXPANSION_CAP, "sites": sites}


def write(doc: dict, path: Path = GUARD) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    safeio.write_text(path, json.dumps(doc, indent=1) + "\n")


def load(path: Path = GUARD) -> dict:
    """data/guard.json, or an empty guard (every site closed, every expansion capped) when it is
    missing or unreadable: no evidence is never a reason to spread a change."""
    try:
        raw = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        raw = None
    return raw if isinstance(raw, dict) and isinstance(raw.get("sites"), dict) else {"sites": {}}


def hold(actions: list, doc: dict) -> list:
    """Take new content (each action's `new` fixes) off the actions the guard holds back, in the
    given (priority) order: everything on an open site, and past EXPANSION_CAP pages per site and
    change while the change has no control-adjusted verdict. An action left with no fix keeps its
    place with a held status (the fix log says why); other fixes on the page go ahead."""
    used: Counter = Counter()
    for action in actions:
        site = action.row.site
        entry = (doc.get("sites") or {}).get(site.domain) or {}
        for fix in [f for f in action.fixes if f in action.new]:
            if not enabled(site):
                continue
            change = EXPANSION.get(fix, fix)
            if entry.get("state") == "open":
                why = HELD_OPEN
            elif not ((entry.get("expansion") or {}).get(change) or {}).get("allowed") and used[(site.domain, fix)] >= EXPANSION_CAP:
                why = HELD_CAP
            else:
                used[(site.domain, fix)] += 1
                continue
            action.fixes.remove(fix)
            action.held.append(f"{fix}:{why}")
            if not action.fixes:
                action.status = why
    return actions


def summarize(doc: dict) -> str:
    lines = []
    for domain, s in sorted((doc.get("sites") or {}).items()):
        capped = [c for c, e in (s.get("expansion") or {}).items() if not e.get("allowed")]
        line = f"guard {domain}: {s['state']} since {s.get('since', '')}"
        if s["state"] != "off" and capped:
            line += f"; capped at {doc.get('expansion_cap', EXPANSION_CAP)} new pages a run: {', '.join(capped)}"
        lines.append(line)
        lines += [f"  {r}" for r in s.get("reasons") or []]
    return "\n".join(lines) or "guard: no WordPress sites"
