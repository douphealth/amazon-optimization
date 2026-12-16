"""Optional dashboard signals, and the checks data.json must pass before it is published.

The engine's other parts write these files when they run; the dashboard shows them when they
exist and stays exactly as it was when they do not:

    data/alerts.json             open alerts (missed schedule, run that did nothing, regressions...)
    data/health.json             what the last run really did, step by step
    data/lift.json               search clicks before and after each edit
    data/edits.csv               the append-only edit ledger (weekly fixes and daily box refreshes)
    data/products/boxes.json     boxes an editor removed (never put back)
    data/actionpacks/<domain>.md copy-paste packs for sites the engine cannot edit
    data/affiliates/inventory.json  the other affiliate programs: links, pages, status (ace/affiliates.py)

`validate()` runs on every build. A data file that is malformed, too large or carries Amazon
product content (image URLs, prices beside product IDs, product names) stops the build, so the
host keeps serving the last good dashboard. Standard library only.
"""
from __future__ import annotations

import csv
import json
import re
from collections import Counter
from pathlib import Path

# Shared fix-to-issue mapping and box-not-placed statuses (stdlib-only so `ace site` never imports
# fixer/requests/wp). Re-exported by ace/fixer.py.
CLEARS = {
    "tags": {"untagged_link", "other_site_tag"},
    "rel": {"missing_rel_sponsored"},
    "disclosure": {"no_disclosure"},
    "blocked": {"blocked_product"},
    "box": {"first_link_late", "first_link_very_late", "no_amazon_links"},
    # Short links whose tag is not verified for the site stay, so no finding is sure to clear.
    "expand_short": set(),
    "affiliate_links": {"affiliate_mention_unlinked"},
    "affiliate_rel": {"affiliate_link_missing_sponsored"},
    # Checked on the live page by verification.retired_problems instead (no audit issue names it).
    "affiliate_retired": set(),
}
NOT_PLACED = {
    "hand_box_present": "box_not_placed_hand_box_present",
    "box_no_safe_place": "box_not_placed_no_safe_place",
}

SEVERITIES = ("critical", "warning", "info")
LIFT_STATUSES = ("pending", "insufficient_data", "inconclusive", "no_change", "improved", "regression")
EDIT_FIELDS = ("date", "site", "url", "post_id", "change", "asins", "run", "detail")
LIFT_INSUFFICIENT_MAX = 300  # keep newest zero-traffic rows for Activity; full totals live in lift.counts

WARN_BYTES = 1_500_000   # above this the build warns: the views that load it all get slow on a phone
MAX_BYTES = 5_000_000    # above this the build fails

# data.json may name products by ASIN only. Anything else Amazon returns stays out of the repository.
AMAZON_IMAGE = re.compile(r"(?:m\.media-amazon\.com|images-amazon\.com|ssl-images-amazon\.com)", re.I)
# B0... ASINs anywhere; book ASINs (ISBN-10) only where they name a product: in a product URL or as
# a whole quoted value, so a 10-digit number elsewhere (a timestamp, an ID) is not taken for one.
ASIN = re.compile(r"\bB0[0-9A-Z]{8}\b|(?:(?<=/dp/)|(?<=/product/)|(?<=/ASIN/)|(?<=\"))\d{9}[\dX]\b(?![^\"/?\s])")
PRICE = re.compile(r"(?:\$|US\$|USD\s?)\s?\d")
PRICE_WINDOW = 80  # characters either side of an ASIN in which a price is not allowed
PRODUCT_KEYS = {"title", "name", "display_name", "product_title", "product_name", "image", "image_url", "images",
                "price", "prices", "list_price", "savings", "features"}

REQUIRED = {"generated": str, "sites": list, "cols": list, "pages": list, "issues": dict, "attention": list,
            "fixes": list, "submissions": list, "notes": list, "history": list}
OPTIONAL = {"editorial_review": dict, "product_verification": dict, "monetization_gaps": dict, "previous": str, "repository": str, "auto_fix": list, "trend": dict, "coverage_advice": dict,
            "last_run": dict, "pull_status": dict, "drafts": dict, "boxes": dict, "product_boxes": dict,
            "box_plan": dict, "box_blocked": dict, "alerts": dict, "health": dict, "lift": dict, "edits": list,
            "edits_total": int, "today_summary": dict, "downloads": list, "guard": dict, "experiments": dict,
            "vault": dict, "held_fixes": list, "removed_boxes": dict, "action_packs": list, "last_refresh": dict,
            "affiliates": dict, "intelligence": dict, "revenue_summary": dict}


class DataError(ValueError):
    """data.json is not fit to publish. `problems` lists every reason."""

    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def _type_name(t) -> str:
    return {str: "text", list: "a list", dict: "an object"}.get(t, t.__name__)


def _walk(value, path="data"):
    """Every dict inside value, with a readable path to it."""
    if isinstance(value, dict):
        yield path, value
        for k, v in value.items():
            yield from _walk(v, f"{path}.{k}")
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from _walk(v, f"{path}[{i}]")


def forbidden_content(data, raw: str | None = None) -> list[str]:
    """Amazon product content that must never be published: image URLs, a price written next to an
    ASIN, or a product name stored beside an ASIN."""
    raw = raw if raw is not None else json.dumps(data, separators=(",", ":"))
    problems = []
    image = AMAZON_IMAGE.search(raw)
    if image:
        problems.append(f"Amazon image URL ({image.group(0)}) at character {image.start()}")
    for m in ASIN.finditer(raw):
        near = raw[max(0, m.start() - PRICE_WINDOW):m.end() + PRICE_WINDOW]
        if PRICE.search(near):
            problems.append(f"a price next to ASIN {m.group(0)}")
            break
    for path, d in _walk(data):
        if "asin" in d or "asins" in d:
            extra = sorted(PRODUCT_KEYS & set(d))
            if extra:
                problems.append(f"{path} stores {', '.join(extra)} beside an ASIN (only ASINs may be published)")
                break
    return problems


def validate(data, raw: str | None = None) -> list[str]:
    """Check data.json before it is written. Returns warnings; raises DataError listing every problem."""
    if not isinstance(data, dict):
        raise DataError(["data.json must be an object"])
    problems: list[str] = []
    warnings: list[str] = []
    for key, t in REQUIRED.items():
        if key not in data:
            problems.append(f"missing {key}")
        elif not isinstance(data[key], t):
            problems.append(f"{key} must be {_type_name(t)}")
    for key, t in OPTIONAL.items():
        if data.get(key) is not None and not isinstance(data[key], t):
            problems.append(f"{key} must be {_type_name(t)} or absent")
    if problems:
        raise DataError(problems)

    sites, cols = data["sites"], data["cols"]
    for i, s in enumerate(sites):
        if not isinstance(s, dict) or not isinstance(s.get("domain"), str) or not isinstance(s.get("name"), str):
            problems.append(f"sites[{i}] needs a domain and a name")
        elif not isinstance(s.get("issues", {}), dict):
            problems.append(f"sites[{i}].issues must be an object")
    for i, row in enumerate(data["pages"]):
        if not isinstance(row, list) or len(row) != len(cols):
            problems.append(f"pages[{i}] has {len(row) if isinstance(row, list) else 'no'} values for {len(cols)} columns")
            break
        if "site" in cols and not (isinstance(row[cols.index("site")], int) and 0 <= row[cols.index("site")] < len(sites)):
            problems.append(f"pages[{i}] names a site that is not in sites")
            break
    for i, a in enumerate((data.get("alerts") or {}).get("alerts") or []):
        if not isinstance(a, dict) or not a.get("title") or a.get("severity") not in SEVERITIES:
            problems.append(f"alerts[{i}] needs a title and a severity of {', '.join(SEVERITIES)}")
            break
    if data.get("alerts") is not None and not isinstance(data["alerts"].get("alerts", []), list):
        problems.append("alerts.alerts must be a list")
    if data.get("health") is not None and not isinstance((data["health"].get("run") or {}).get("steps", {}), dict):
        problems.append("health.run.steps must be an object")
    aff = data.get("affiliates")
    if aff is not None:
        if not isinstance(aff.get("programs", []), list) or not isinstance(aff.get("networks", []), list):
            problems.append("affiliates.programs and affiliates.networks must be lists")
        elif any(not isinstance(p, dict) or not isinstance(p.get("name"), str) for p in aff.get("programs", []) + aff.get("networks", [])):
            problems.append("every affiliate program and network needs a name")
        if not isinstance(aff.get("pages", {}), dict):
            problems.append("affiliates.pages must be an object")
    if data.get("lift") is not None:
        for key in ("edits", "cohorts"):
            if not isinstance(data["lift"].get(key, []), list):
                problems.append(f"lift.{key} must be a list")
        for i, e in enumerate(data["lift"].get("edits") or []):
            if not isinstance(e, dict) or e.get("status") not in LIFT_STATUSES:
                problems.append(f"lift.edits[{i}] has an unknown status")
                break

    raw = raw if raw is not None else json.dumps(data, separators=(",", ":"))
    size = len(raw.encode())
    if size > MAX_BYTES:
        problems.append(f"the dashboard data is {size / 1e6:.1f} MB, over the {MAX_BYTES / 1e6:.0f} MB limit")
    elif size > WARN_BYTES:
        warnings.append(f"the dashboard data is {size / 1e6:.1f} MB in all; above {WARN_BYTES / 1e6:.1f} MB it loads slowly on a phone")
    problems += forbidden_content(data, raw)
    if problems:
        raise DataError(problems)
    return warnings


# ---------- optional sections ----------

def _json(path: Path):
    """The file's JSON, or None when it is missing or unreadable (a broken optional file must not
    cost the whole dashboard)."""
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        print(f"dashboard: ignoring {path}: {exc}")
        return None


def _str(v) -> str:
    return "" if v is None else str(v)


ALERT_URLS = 6  # app.js alertList links this many pages per alert


def load_alerts(root: Path = Path("data")) -> dict | None:
    raw = _json(root / "alerts.json")
    if not isinstance(raw, dict):
        return None
    alerts = []
    for a in raw.get("alerts") or []:
        if not isinstance(a, dict) or not a.get("title"):
            continue
        sev = a.get("severity") if a.get("severity") in SEVERITIES else "warning"
        urls = [_str(u) for u in a.get("urls") or [] if u]
        # The dashboard links the first ALERT_URLS pages and counts the rest ("and N more"), and alerts are on
        # the first load (data.json), so only those pages travel with it; urls_total keeps the full count.
        alerts.append({"key": _str(a.get("key")), "severity": sev, "title": _str(a["title"]), "body": _str(a.get("body")),
                       "urls": urls[:ALERT_URLS], "urls_total": len(urls), "since": _str(a.get("since"))})
    alerts.sort(key=lambda a: SEVERITIES.index(a["severity"]))
    return {"generated": _str(raw.get("generated")), "alerts": alerts}


def load_health(root: Path = Path("data")) -> dict | None:
    raw = _json(root / "health.json")
    if not isinstance(raw, dict):
        return None
    run = raw.get("run") if isinstance(raw.get("run"), dict) else {}
    steps = run.get("steps") if isinstance(run.get("steps"), dict) else {}
    out = {"generated": _str(raw.get("generated")),
           "run": {"workflow": _str(run.get("workflow")), "event": _str(run.get("event")),
                   "steps": {_str(k): _str(v) for k, v in steps.items()}},
           "did_work": bool(raw.get("did_work")), "breaker_tripped": bool(raw.get("breaker_tripped")),
           "stale_sources": [_str(s) for s in raw.get("stale_sources") or []],
           "creators_calls": int(raw.get("creators_calls") or 0)}
    if isinstance(raw.get("site_guard_open"), dict) and raw["site_guard_open"]:
        out["site_guard_open"] = {_str(k): _str(v) for k, v in raw["site_guard_open"].items()}
    if raw.get("affiliate_programs_error"):
        out["affiliate_programs_error"] = _str(raw.get("affiliate_programs_error"))[:500]
    if isinstance(raw.get("revenue"), dict):
        rev = raw["revenue"]
        out["revenue"] = {
            "as_of": _str(rev.get("as_of")),
            "stale_days": rev.get("stale_days"),
            "sites": {_str(k): _str(v) for k, v in (rev.get("sites") or {}).items()} if isinstance(rev.get("sites"), dict) else {},
        }
    return out


def _lift_windows(windows) -> dict:
    """An edit's windows as the dashboard shows them: empty values left out, and a window still
    waiting for data with nothing measured dropped (a ledger of ~1,000 pending edits would otherwise
    add half a megabyte to data.json)."""
    if not isinstance(windows, dict):
        return {}
    out = {}
    for days, w in windows.items():
        if not isinstance(w, dict):
            out[days] = w
            continue
        kept = {k: v for k, v in w.items() if v is not None and v != ""}
        if kept.get("status") == "pending" and set(kept) <= {"status", "metric"}:
            continue
        # The edit retains its insufficient-data status, while raw lift.json retains every window.
        # Omit only windows with zero baseline and no completed after measurement or statistical evidence.
        if kept.get("status") == "insufficient_data" and kept.get("before") == 0 and set(kept) <= {"status", "metric", "before"}:
            continue
        out[days] = kept
    return out


def load_lift(root: Path = Path("data"), compact: bool = False) -> dict | None:
    raw = _json(root / "lift.json")
    if not isinstance(raw, dict):
        return None
    edits = []
    for e in raw.get("edits") or []:
        if isinstance(e, dict) and e.get("url"):
            row = {"url": _str(e["url"]), "site": _str(e.get("site")), "date": _str(e.get("date")),
                   "change": _str(e.get("change")),
                   "status": e.get("status") if e.get("status") in LIFT_STATUSES else "pending",
                   "windows": _lift_windows(e.get("windows"))}
            if e.get("undone"):
                row["undone"] = True
            if isinstance(e.get("hard_rules"), list) and e["hard_rules"]:
                row["hard_rules"] = [_str(r) for r in e["hard_rules"]]
            if e.get("later_edit"):
                row["later_edit"] = True
            if e.get("external"):
                row["external"] = _str(e.get("external"))
            edits.append(row)
    counts = dict(Counter(e["status"] for e in edits))
    if compact and len(edits) > LIFT_INSUFFICIENT_MAX:
        # Keep every active/decided/pending edit plus the newest zero-traffic insufficient_data rows;
        # full status totals stay exact in `counts`.
        keep, ins = [], []
        for e in edits:
            (ins if e["status"] == "insufficient_data" and not e.get("hard_rules") else keep).append(e)
        if len(ins) > LIFT_INSUFFICIENT_MAX:
            ins.sort(key=lambda r: r["date"], reverse=True)
            ins = ins[:LIFT_INSUFFICIENT_MAX]
        edits = keep + ins
    cohorts = []
    for c in raw.get("cohorts") or []:
        if not isinstance(c, dict):
            continue
        item = {"site": _str(c.get("site")), "change": _str(c.get("change")), "n": int(c.get("n") or 0),
                "status": c.get("status") if c.get("status") in LIFT_STATUSES else "pending", "detail": _str(c.get("detail"))}
        if c.get("control"):
            item["control"] = _str(c.get("control"))
        if c.get("metric"):
            item["metric"] = _str(c.get("metric"))
        cohorts.append(item)
    through = raw.get("data_through") if isinstance(raw.get("data_through"), dict) else {}
    out = {"generated": _str(raw.get("generated")), "data_through": {k: _str(v) for k, v in through.items()},
           "edits": edits, "cohorts": cohorts}
    if compact:
        out["counts"] = counts
    return out


def load_last_refresh(path: Path = Path("data/last-refresh.json")) -> dict | None:
    """When the daily product box check last finished, and how it went (data/last-refresh.json).
    Only the fields the dashboard shows: the run's address, its trigger, when it finished and
    whether it did any work."""
    raw = _json(path)
    if not isinstance(raw, dict) or not raw.get("finished"):
        return None
    return {"finished": _str(raw.get("finished")), "url": _str(raw.get("url")), "event": _str(raw.get("event")),
            "result": _str(raw.get("refresh")), "did_work": bool(raw.get("did_work"))}


def load_edits(path: Path = Path("data/edits.csv")) -> list[dict]:
    """The edit ledger, newest first. Uses ace.ledger when it is present, else reads the CSV itself."""
    if not path.exists():
        return []
    rows = None
    try:
        from . import ledger  # written by the edit-ledger part of the engine
        rows = list(ledger.load(path))
    except Exception:
        rows = None
    if rows is None:
        with path.open(newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
    out = [{k: _str(r.get(k)) for k in EDIT_FIELDS} for r in rows if isinstance(r, dict) and r.get("url")]
    out.sort(key=lambda r: r["date"], reverse=True)  # stable: same-day rows keep the ledger's order
    return out


AFFILIATE_PROGRAM_KEYS = ("name", "domain", "links", "pages", "sites", "missing_sponsored", "mention_pages", "allowed_sites")
AFFILIATE_NETWORK_KEYS = ("name", "links", "pages", "sites", "missing_sponsored")


def load_affiliates(inventory: Path = Path("data/affiliates/inventory.json"),
                    programs: Path = Path("data/affiliates/programs.yaml")) -> dict | None:
    """The other affiliate programs for the dashboard: per program its status (programs.yaml, with
    active/dead from the inventory's last link check), links, pages and sites, links missing rel="sponsored" and pages with a mention to
    link; per network the same counts; and per page its affiliate links [program, href, rel_ok].
    Counts, names and hrefs only: the inventory holds no article text. None when neither file exists."""
    from . import affiliates
    inv = _json(inventory)
    try:
        listed = affiliates.load(programs)
    except (affiliates.ProgramError, OSError, ValueError) as exc:
        print(f"dashboard: ignoring {programs}: {exc}")
        listed = []
    if not isinstance(inv, dict) and not listed:
        return None
    inv = inv if isinstance(inv, dict) else {}
    counted = {p.get("name"): p for p in inv.get("programs") or [] if isinstance(p, dict)}
    check = inv.get("check") if isinstance(inv.get("check"), dict) else {}
    results = check.get("results") if isinstance(check.get("results"), dict) else {}
    conf = {p.name: p for p in listed}
    out_programs = []
    for name in list(conf) or [n for n in counted if n]:
        c, p = counted.get(name, {}), conf.get(name)
        entry = {k: c.get(k, 0 if k in ("links", "pages", "missing_sponsored", "mention_pages") else []) for k in AFFILIATE_PROGRAM_KEYS}
        result = results.get(name)
        entry.update({"name": _str(name), "domain": p.domain if p else _str(c.get("domain")),
                      "status": p.status if p else _str(c.get("status")), "checked": p.checked if p else _str(c.get("checked")),
                      "allowed_sites": list(p.sites) if p else list(entry["allowed_sites"] or []),
                      "check": _str(result.get("result")) if isinstance(result, dict) else ""})
        out_programs.append(entry)
    networks = [{k: n.get(k, 0 if k in ("links", "pages", "missing_sponsored") else []) for k in AFFILIATE_NETWORK_KEYS}
                for n in inv.get("networks") or [] if isinstance(n, dict) and n.get("name")]
    pages = {}
    for url, links in (inv.get("pages") or {}).items():
        if isinstance(links, list):
            pages[_str(url)] = [[_str(l[0]), _str(l[1]), bool(l[2])] for l in links if isinstance(l, list) and len(l) >= 3][:40]
    return {"generated": _str(inv.get("generated")), "checked": _str(check.get("date")), "programs": out_programs,
            "networks": networks, "pages": pages,
            "mentions": {_str(u): [_str(n) for n in names] for u, names in (inv.get("mentions") or {}).items() if isinstance(names, list)},
            "removed_at_render": {_str(u): [_str(n) for n in names] for u, names in (inv.get("removed_at_render") or {}).items() if isinstance(names, list)}}


def load_associates_summary(path: Path = Path("data/associates/summary.json")) -> dict | None:
    """Per tracking ID totals from `ace associates` (clicks, earnings, which report each came from and
    the period), for measured EPC. Aggregates only, never product rows. None when nothing was imported."""
    from . import associates
    path = associates.root_for(Path(path).parent) / Path(path).name
    raw = _json(path)
    if not isinstance(raw, dict) or not isinstance(raw.get("tags"), dict):
        return None
    tags = {}
    for tag, t in raw["tags"].items():
        if not isinstance(t, dict):
            continue
        sources = t.get("sources") if isinstance(t.get("sources"), dict) else {}
        entry = {"sources": {_str(k): _str(v) for k, v in sources.items()},
                 "period_start": _str(t.get("period_start")), "period_end": _str(t.get("period_end"))}
        for key in ("earnings_period_start", "earnings_period_end", "earnings_recent_start"):  # real report periods
            if t.get(key):
                entry[key] = _str(t.get(key))
        # Preserve provenance: two different periods must never become a valid EPC on the dashboard.
        for key in ("same_report", "named_only_by_file"):
            if key in t:
                entry[key] = t[key] is True
        for metric in ("clicks", "earnings", "earnings_recent"):
            if metric == "earnings_recent" and metric not in t:
                continue
            figure = associates._figure(t.get(metric))
            entry[metric] = figure
            if figure is None:
                entry["sources"].pop(metric, None)  # missing/invalid is not measured
        # returns are shown only when an export had a Returns column (else unknown, never 0)
        if t.get("items_returned") not in (None, "") and "items_returned" in (t.get("sources") or {"items_returned": 1}):
            try:
                entry["items_returned"] = int(float(t.get("items_returned") or 0))
            except (TypeError, ValueError):
                pass
        tags[_str(tag)] = entry
    if not tags:
        return None
    out = {"generated": _str(raw.get("generated")), "tags": tags}
    if isinstance(raw.get("validation"), dict):
        v = raw["validation"]
        files_val = v.get("files")
        out["validation"] = {
            "files": len(files_val) if isinstance(files_val, list) else int(files_val or 0),
            "duplicate_days_dropped": int(v.get("duplicate_days_dropped") or 0),
            "overlapping_records_dropped": int(v.get("overlapping_records_dropped") or 0),
            "notes": [_str(n)[:240] for n in (v.get("notes") or [])][:10],
        }
    return out


def source_check(path: Path = Path("data/products/deadline-health.json")) -> dict | None:
    """Only summary counts; do not send the full unresolved list to the first screen."""
    raw = _json(path)
    if (not isinstance(raw, dict) or raw.get("mode") != "source-verification-only"
            or not isinstance(raw.get("checked"), str) or not isinstance(raw.get("unresolved"), dict)
            or any(type(raw.get(k)) is not int or raw[k] < 0 for k in ("verified", "due", "candidates"))
            or raw["verified"] > raw["candidates"]):
        return None
    return {**{k: raw[k] for k in ("checked", "verified", "due", "candidates")},
            "unresolved": len(raw["unresolved"])}


def load_guard(root: Path = Path("data")) -> dict | None:
    """Per-site circuit breaker and expansion-cap states from data/guard.json."""
    raw = _json(root / "guard.json")
    if not isinstance(raw, dict) or not isinstance(raw.get("sites"), dict):
        return None
    sites = {}
    for domain, s in raw["sites"].items():
        if not isinstance(s, dict):
            continue
        exp = {}
        for ch, ev in (s.get("expansion") or {}).items():
            if isinstance(ev, dict):
                exp[_str(ch)] = {"allowed": bool(ev.get("allowed")), "reason": _str(ev.get("reason"))}
        sites[_str(domain)] = {
            "state": _str(s.get("state") or "closed"),
            "since": _str(s.get("since")),
            "reasons": [_str(r) for r in (s.get("reasons") or [])][:10],
            "expansion": exp,
        }
    return {"generated": _str(raw.get("generated")), "sites": sites} if sites else None


def load_experiments(root: Path = Path("data")) -> dict | None:
    """Randomized holdout experiments from data/experiments/results.json (or active data/experiments.json)."""
    raw = _json(root / "experiments" / "results.json")
    if isinstance(raw, dict) and isinstance(raw.get("experiments"), list):
        items = []
        for e in raw["experiments"]:
            if not isinstance(e, dict) or not e.get("id"):
                continue
            items.append({
                "id": _str(e.get("id")), "site": _str(e.get("site")), "fix": _str(e.get("fix")),
                "share": float(e.get("share") or 0), "started": _str(e.get("started")), "stopped": _str(e.get("stopped")),
                "status": _str(e.get("status") or "pending"), "detail": _str(e.get("detail")),
                "treated": int(e.get("treated") or e.get("n_treated") or 0),
                "holdout": int(e.get("holdout") or e.get("n_holdout") or 0),
            })
        return {"generated": _str(raw.get("generated")), "experiments": items} if items else None
    reg = _json(root / "experiments.json")
    if isinstance(reg, dict) and isinstance(reg.get("experiments"), list) and reg["experiments"]:
        items = [{
            "id": _str(e.get("id")), "site": _str(e.get("site")), "fix": _str(e.get("fix")),
            "share": float(e.get("share") or 0), "started": _str(e.get("started")), "stopped": _str(e.get("stopped")),
            "status": "stopped" if e.get("stopped") else "running", "detail": "", "treated": 0, "holdout": 0,
        } for e in reg["experiments"] if isinstance(e, dict) and e.get("id")]
        return {"generated": "", "experiments": items} if items else None
    return None


def load_vault(root: Path = Path("data")) -> dict | None:
    """Aggregate backup-vault status from data/vault/manifest.json (counts only, never file paths)."""
    raw = _json(root / "vault" / "manifest.json")
    if not isinstance(raw, dict) or not isinstance(raw.get("files"), dict):
        return None
    files = raw["files"]
    verified = [str(v.get("verified")) for v in files.values() if isinstance(v, dict) and v.get("verified")]
    total_bytes = sum(int(v.get("size") or 0) for v in files.values() if isinstance(v, dict))
    return {"files": len(files), "verified": len(verified), "unverified": len(files) - len(verified),
            "bytes": total_bytes, "latest_verified": max(verified, default="")}


def load_ga4_audit(path: Path = Path("data/ga4/audit.json")) -> dict:
    """{domain: {generated, findings: [{code, severity, fact, fix}]}} from `ace ga4-audit`
    (data/ga4/audit.json); {} without it. Facts and fixes only, no raw event rows."""
    raw = _json(path)
    if not isinstance(raw, dict) or not isinstance(raw.get("sites"), dict):
        return {}
    out = {}
    for domain, site in raw["sites"].items():
        if not isinstance(site, dict):
            continue
        findings = [{k: _str(f.get(k))[:600] for k in ("code", "severity", "fact", "fix")}
                    for f in site.get("findings") or [] if isinstance(f, dict) and f.get("code")]
        out[_str(domain)] = {"generated": _str(raw.get("generated")), "window": _str(raw.get("window")), "findings": findings[:20]}
    return out


def load_gaps(path: Path = Path("data/monetization-gaps.json"), top: int = 15) -> dict | None:
    """data/monetization-gaps.json for the Today page: counts by reason and site, the top pages by demand."""
    raw = _json(path)
    if not isinstance(raw, dict) or not isinstance(raw.get("pages"), list):
        return None
    ints = lambda d: {_str(k): int(v) for k, v in (d or {}).items() if isinstance(v, int)}
    pages = [{"url": _str(p.get("url")), "site": _str(p.get("site")), "reason": _str(p.get("reason")),
              "detail": _str(p.get("detail"))[:200], "owner": _str(p.get("owner")),
              "impressions": int(p.get("impressions") or 0), "clicks": int(p.get("clicks") or 0)}
             for p in raw["pages"][:top] if isinstance(p, dict)]
    return {"generated": _str(raw.get("generated")), "report": _str(raw.get("report")), "total": int(raw.get("total") or 0),
            "owner_actions": int(raw.get("owner_actions") or 0), "by_reason": ints(raw.get("by_reason")),
            "sites": {_str(s): ints(r) for s, r in (raw.get("sites") or {}).items() if isinstance(r, dict)},
            "text": {_str(k): _str(v) for k, v in (raw.get("text") or {}).items()}, "pages": pages}


def removed_boxes(registry: Path = Path("data/products/boxes.json")) -> dict:
    """Boxes an editor took out of a post. The engine never puts them back."""
    reg = _json(registry)
    if not isinstance(reg, dict):
        return {}
    return {url: {"asins": list(r.get("asins") or []), "run": _str(r.get("run")), "removed": _str(r.get("removed_by_editor"))}
            for url, r in reg.items() if isinstance(r, dict) and r.get("removed_by_editor")}


def action_packs(root: Path = Path("data/actionpacks")) -> list[dict]:
    """[{domain, path, title}] for every action pack in the repository (linked, never inlined)."""
    if not root.is_dir():
        return []
    index = _json(root / "index.json")
    index = index if isinstance(index, dict) else {}
    # actionpack.build writes {"generated", "audit", "sites": [{"domain", "generated", ...}]}
    sites = {e.get("domain"): e for e in index.get("sites") or [] if isinstance(e, dict)}
    out = []
    for f in sorted(root.glob("*.md")):
        first = next((line for line in f.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()), "")
        meta = sites.get(f.stem) or {}
        out.append({"domain": f.stem, "path": f.as_posix(), "title": first.lstrip("# ").strip()[:160] or f.stem,
                    "generated": _str(meta.get("generated") or index.get("generated"))})
    return out


def site_options(path: Path = Path("sites.yaml")) -> dict[str, dict]:
    """Per-site options read straight from sites.yaml, so the dashboard does not depend on which
    of them the config loader knows yet (onelink, noindex_ok, cloudflare_zone, purge)."""
    if not path.exists():
        return {}
    try:
        import yaml
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}
    return {e["domain"]: e for e in raw.get("sites") or [] if isinstance(e, dict) and e.get("domain")}


def _yes(v) -> bool:
    return v is True or str(v).strip().lower() in ("1", "true", "yes")


def _tags(v) -> list[str]:
    if isinstance(v, (list, tuple)):
        return [str(t) for t in v if t]
    return [t for t in re.split(r"[\s,;]+", str(v or "")) if t]


def onelink_status(rows: list[dict], config: dict | None) -> dict:
    """What the audit saw of OneLink and Amazon's widgets on one site, and what sites.yaml says.
    Read from pages.csv's onelink, onelink_ids, native_ads, native_ads_tags, legacy_widgets and
    script_problems columns, never from audit.json (not kept in the repository, so absent on every
    hosted or CI build). `checked` is False when this report carries no such columns (older reports).
    With an `ad_instance_id` in sites.yaml, `pages` counts the pages that load that instance; without
    one it counts pages that load any onejs ad instance. `state` is the site's OneLink state
    (ace/onelink.py STATES): broken, legacy, onelink (recorded in sites.yaml), script_unrecorded or none."""
    seen = [r for r in rows if "onelink" in r or "native_ads" in r]
    tags = sorted({t for r in seen for t in _tags(r.get("native_ads_tags"))})
    cfg = config if isinstance(config, dict) else None
    configured = _str(cfg.get("ad_instance_id")) if cfg else ""

    def loads(r: dict) -> bool:
        return configured in _tags(r.get("onelink_ids")) if configured else _yes(r.get("onelink"))
    broken = sum(1 for r in seen if _tags(r.get("script_problems")))
    native = sum(1 for r in seen if _yes(r.get("native_ads")))
    pages = sum(1 for r in seen if loads(r))
    recorded = bool(cfg) and (cfg.get("global_earning") is True or bool(cfg.get("regional_tags")))
    state = ("broken" if broken else "legacy" if native else "onelink" if recorded or (configured and pages)
             else "script_unrecorded" if any(_yes(r.get("onelink")) for r in seen) else "none")
    return {
        "checked": bool(seen),
        "state": state if seen or cfg else "",
        "pages": pages,
        "native_ads": native,
        "native_ads_tags": tags,
        "legacy_widgets": sorted({w for r in seen for w in _tags(r.get("legacy_widgets"))}),
        "broken": broken,
        "script_problems": sorted({x for r in seen for x in _tags(r.get("script_problems"))}),
        "config": None if not cfg else {
            "ad_instance_id": _str(cfg.get("ad_instance_id")),
            "global_earning": cfg.get("global_earning") is True,
            "regional_tags": {_str(k): _str(v) for k, v in (cfg.get("regional_tags") or {}).items()},
            "verified": _str(cfg.get("verified")),
        },
    }
