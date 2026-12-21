"""Site circuit breakers and bounded expansion: data/guard.json, read by the fixer's plan.

Written by `ace lift` from what it just measured (data/lift.json), the edit ledger and sites.yaml.
Per site:

    open     new automatic content is paused on the site: no new product box is placed and no
             affiliate link is inserted (fixer.NEW_CONTENT). It opens when, in the last 28 days
             (WINDOW_DAYS, by edit date), HARD_RULE_LIMIT (2) or more pages lost Google's index,
             turned noindex or lost their Amazon links after an engine edit (lift's hard rules),
             or when a cohort of the site's content edits (site x change type) is a `regression`
             on its control-adjusted ratio (lift `control: "matched"`). Hard-rule incidents stay
             open until fresh affirmative recovery evidence exists (ace/incidents.py); missing or
             aged-out rows are not recovery. (Lost Amazon links on a URL that now redirects are settled:
             the page is gone, not its links.) Statistical cohort holds keep their existing behavior.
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

Fail closed. New content (fixer.NEW_CONTENT) needs evidence; every other fix goes ahead. It is held
(HELD_NO_EVIDENCE) when guard.json is missing, unreadable or has no `generated` time; when it is older
than MAX_AGE_DAYS (a failed `ace lift` leaves last week's file behind); when lift produced no result;
when the site has no entry; and when the site's own evidence is not fresh: Search Console (which
regressions and index losses are read from) missing or pulled more than EVIDENCE_STALE_DAYS ago, or
Analytics missing or stale (`evidence` per site, see data.amazon_click_telemetry; `unmeasured`
telemetry is allowed but stays capped, because lift then reads search clicks).
"""
from __future__ import annotations

import json
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import incidents, lift, safeio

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
HELD_NO_EVIDENCE = "held_no_fresh_evidence"
MAX_AGE_DAYS = 8          # the weekly run writes it; a day of slack for a late start
EVIDENCE_STALE_DAYS = 10  # the same limit as every other source


def site_evidence(domain: str, data_root: Path = Path("data"), today: date | None = None) -> dict:
    """{"gsc": fresh|stale|missing, "ga4": measured|unmeasured|stale|missing} for one site."""
    from . import data
    today = today or date.today()
    try:
        meta = json.loads((data_root / "gsc" / domain / "meta.json").read_text(encoding="utf-8"))
        age = (today - date.fromisoformat(str(meta.get("pulled", ""))[:10])).days
        gsc = "fresh" if 0 <= age <= EVIDENCE_STALE_DAYS else "stale"
    except (OSError, ValueError, TypeError, AttributeError):
        gsc = "missing"
    return {"gsc": gsc, "ga4": data.amazon_click_telemetry(domain, data_root / "ga4", today)}


def evidence_ok(ev: dict | None) -> bool:
    return bool(ev) and ev.get("gsc") == "fresh" and ev.get("ga4") in ("measured", "unmeasured")


def blocked(doc: dict | None, domain: str, now: datetime | None = None) -> str:
    """Why new content may not go on `domain` now ('' when it may): the fail-closed checks above."""
    now = now or datetime.now(timezone.utc)
    if not isinstance(doc, dict) or not isinstance(doc.get("sites"), dict) or not doc.get("generated"):
        return "no guard.json (run ace lift)"
    try:
        made = datetime.fromisoformat(str(doc["generated"]).replace("Z", "+00:00"))
        made = made if made.tzinfo else made.replace(tzinfo=timezone.utc)
    except ValueError:
        return "guard.json has no valid generated time"
    if made > now:
        return "guard.json has a future generated time"
    if now - made > timedelta(days=MAX_AGE_DAYS):
        return f"guard.json is from {made.date()}, over {MAX_AGE_DAYS} days old"
    if not doc.get("lift_generated"):
        return "ace lift produced no result"
    entry = doc["sites"].get(domain)
    if not isinstance(entry, dict):
        return "the site has no guard entry"
    if "evidence" in entry and not evidence_ok(entry["evidence"]):
        ev = entry["evidence"]
        return f"evidence not fresh (Search Console {ev.get('gsc')}, Analytics {ev.get('ga4')})"
    return ""


def enabled(site) -> bool:
    """False when the owner wrote `guard: off` (YAML reads it as false) for the site in sites.yaml."""
    value = getattr(site, "guard", True)
    return not (value is False or str(value).strip().lower() in ("off", "false", "no", "0"))


def _experiments(data_root: Path) -> dict[tuple[str, str], dict]:
    """Latest evaluated holdout experiment per (site, ledger change) from data/experiments/results.json."""
    try:
        raw = json.loads((Path(data_root) / "experiments" / "results.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[tuple[str, str], dict] = {}
    for exp in (raw.get("experiments") if isinstance(raw, dict) else None) or []:
        if not isinstance(exp, dict):
            continue
        change = EXPANSION.get(exp.get("fix", ""))
        site = exp.get("site")
        if site and change:
            prev = out.get((site, change))
            if prev is None or str(exp.get("start", "")) >= str(prev.get("start", "")):
                out[(site, change)] = exp
    return out


def build(cfg, result: dict | None, previous: dict | None = None, today: date | None = None,
          now: datetime | None = None, data_root: Path = Path("data"),
          experiments: dict | None = None, reports_root: Path | None = None) -> dict:
    """The contents of data/guard.json from lift's result (None when there is none)."""
    today = today or date.today()
    now = now or datetime.now(timezone.utc).replace(microsecond=0)
    result = result or {}
    since = today - timedelta(days=WINDOW_DAYS)
    since_day = since.isoformat()
    evidence = incidents.Evidence(data_root, reports_root or Path(data_root).parent / "reports", today)
    cohorts = {(c.get("site"), c.get("change")): c for c in result.get("cohorts") or []}
    exps = _experiments(Path(data_root)) if experiments is None else experiments
    before = (previous or {}).get("sites") or {}
    sites = {}
    for site in cfg.sites:
        if not site.wordpress:
            continue
        reasons = []
        old = before.get(site.domain) or {}
        active = incidents.active_for_site(result.get("edits") or [], site.domain, since, today, UNDOING)
        affected = {key for key, _ in active}
        held = incidents.reconcile(site.domain, active, old.get("hard_incidents"), evidence, today, HARD_RULE_LIMIT)
        if len(affected) >= HARD_RULE_LIMIT:
            reasons.append(f"{len(affected)} pages broke a hard rule (lost index, noindex or Amazon links gone) "
                           f"after an engine edit since {since_day}")
        if held:
            reasons.append(f"{len(held)} unresolved hard-rule incidents; fresh recovery evidence required")
        for (domain, change), c in sorted(cohorts.items()):
            if domain == site.domain and change not in UNDOING and c.get("status") == "regression" and c.get("control") == "matched":
                reasons.append(f"cohort {change} regressed against matched controls: {c.get('detail', '')}")
        for (domain, change), exp in sorted(exps.items()):
            if domain == site.domain and change not in UNDOING and exp.get("status") == "regression":
                reasons.append(f"experiment {exp.get('id', change)} regressed: {exp.get('detail', '')}".strip())
        state = "off" if not enabled(site) else "open" if reasons else "closed"
        expansion = {}
        for change in EXPANSION.values():
            c = cohorts.get((site.domain, change))
            exp = exps.get((site.domain, change))
            if state == "off":
                expansion[change] = {"allowed": True, "reason": "guard: off in sites.yaml"}
            elif state == "open":
                expansion[change] = {"allowed": False, "reason": "site incident or regression unresolved"}
            elif exp is not None and exp.get("status") in ("no_change", "improved"):
                expansion[change] = {"allowed": True, "reason": f"experiment {exp.get('id', change)}: {exp['status']}"}
            elif c is None:
                expansion[change] = {"allowed": False, "reason": "no measured edits yet"}
            elif c.get("control") == "matched" and c.get("status") in ("no_change", "improved"):
                expansion[change] = {"allowed": True, "reason": f"{c['status']} against matched controls: {c.get('detail', '')}"}
            elif c.get("status") in ("no_change", "improved", "regression"):
                expansion[change] = {"allowed": False, "reason": f"{c['status']} without matched controls"}
            else:
                expansion[change] = {"allowed": False, "reason": str(c.get("status") or "pending")}
        sites[site.domain] = {"state": state, "since": old.get("since") if old.get("state") == state and old.get("since") else today.isoformat(),
                              "reasons": reasons, "expansion": expansion,
                              "hard_incidents": held,
                              "evidence": site_evidence(site.domain, Path(data_root), today)}
    return {"generated": now.isoformat(), "lift_generated": result.get("generated", ""), "window_days": WINDOW_DAYS,
            "hard_rule_limit": HARD_RULE_LIMIT, "expansion_cap": EXPANSION_CAP, "sites": sites}


def write(doc: dict, path: Path = GUARD) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    safeio.write_text(path, json.dumps(doc, indent=1) + "\n")


def load(path: Path = GUARD) -> dict:
    """data/guard.json, or an empty guard when it is missing or unreadable; `blocked` then holds every
    new box and affiliate link (fail closed): no evidence is never a reason to spread a change."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = None
    return raw if isinstance(raw, dict) and isinstance(raw.get("sites"), dict) else {"sites": {}}


def expansion_capped(doc: dict | None, site, fix: str) -> bool:
    """True when `fix` (new content) is subject to EXPANSION_CAP on `site`."""
    if doc is None or not enabled(site):
        return False
    entry = (doc.get("sites") or {}).get(site.domain) or {}
    change = EXPANSION.get(fix, fix)
    return not ((entry.get("expansion") or {}).get(change) or {}).get("allowed")


def hold(actions: list, doc: dict, *, cap: bool = True) -> list:
    """Take new content (each action's `new` fixes) off the actions the guard holds back, in the
    given (priority) order: everything on an open site, and (when `cap` is True) past EXPANSION_CAP
    pages per site and change while the change has no control-adjusted verdict. `fixer.run()` passes
    `cap=False` and enforces EXPANSION_CAP on real/would-be saves instead, so unplaceable or
    no-product pages never burn expansion slots. An action left with no fix keeps its place with a
    held status (the fix log says why); other fixes on the page go ahead."""
    used: Counter = Counter()
    why_blocked: dict[str, str] = {}
    limit = int((doc or {}).get("expansion_cap") or EXPANSION_CAP)
    for action in actions:
        site = action.row.site
        entry = (doc.get("sites") or {}).get(site.domain) or {}
        for fix in [f for f in action.fixes if f in action.new]:
            if not enabled(site):
                continue
            change = EXPANSION.get(fix, fix)
            if site.domain not in why_blocked:
                why_blocked[site.domain] = blocked(doc, site.domain)
            if why_blocked[site.domain]:
                why = HELD_NO_EVIDENCE
            elif entry.get("state") == "open":
                why = HELD_OPEN
            elif cap and not ((entry.get("expansion") or {}).get(change) or {}).get("allowed") and used[(site.domain, fix)] >= limit:
                why = HELD_CAP
            else:
                if cap:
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
