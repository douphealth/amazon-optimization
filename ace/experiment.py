"""Randomized holdout experiments on new engine content, judged on Amazon clicks and commission.

ace/lift.py reads every edit against matched unedited pages: observational, so a page the planner picked
because it was rising can look like a win. An experiment removes that bias. The owner starts one for a
site and a new-content fix (`ace experiment start --site D --fix box --share 0.2`); from then on, every
page the planner would give that fix is assigned at random, by a secret salt drawn at the start, to
`treat` (the fix goes ahead as usual) or `holdout` (the fix is withheld while the experiment runs).
Compliance fixes (rel, disclosure, blocked or retired links) are never withheld, and nothing runs
unless the owner started an experiment: with no data/experiments.json the planner is unchanged.

Files
    data/experiments.json              the experiments (id, site, fix, share, salt, start, stop)
    data/experiments/exposures.csv     append-only: the first day each page was eligible, and its arm
    data/experiments/results.json      the last evaluation (private: the vault keeps it)

Mutation IDs. Every engine save already records the fingerprint of the body it replaced (`before`)
and of the body it stored (`sha`, ace/saves.py). A mutation ID is a hash of the URL, post, run and both
fingerprints: it never changes, two saves never share one, and `ace rollback --mutation <id>` undoes
exactly that save (refusing, as every rollback does, when the post changed after it).

Evaluation (intention to treat: a treated page the cap or guard held back stays in `treat`):
    unit outcome   GA4 Amazon clicks in the whole weeks after the first exposure minus the same number of
                   weeks before it (ace/lift.py's windows, the exposure's week left out)
    effect         mean outcome of treat minus mean outcome of holdout, per page per window
    p              two-sided permutation test on the random assignment (PERMUTATIONS, seeded by the
                   experiment id, so a re-run gives the same p)
    contamination  a unit is left out when, between its before window's first day and its after
                   window's last, another engine edited it (aeo's published edit claims), someone outside
                   the engine edited it (a save's `before` is not the previous save's `sha`), the engine
                   made a different, non-upkeep edit to it, or (holdout) the engine gave it the fix
                   anyway. Arms whose contamination rates differ by more than CONTAMINATION_GAP make the
                   result `contaminated`: what is left is no longer a random split.
    commission     est. = effect x treated pages x the site's EPC (ace/value.py) where a current
                   Associates report gives one; otherwise unvalued. Never stated as earned.
Status: `no_telemetry` when the site's GA4 does not measure Amazon clicks, `pending` while too few units
have a complete after window, `insufficient_data` under MIN_UNITS per arm, else `improved`,
`regression` at ALPHA; otherwise `no_change` only when the 90% interval of the effect lies within
EQUIVALENCE of the pages' baseline clicks (two one-sided tests), else `inconclusive`.
"""
from __future__ import annotations

import csv
import hashlib
import json
import random
import secrets
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

from . import lift, safeio, saves
from .config import norm_url

REGISTRY = Path("data/experiments.json")
EXPOSURES = Path("data/experiments/exposures.csv")
RESULTS = Path("data/experiments/results.json")
EXPOSURE_FIELDS = ["date", "experiment", "url", "arm", "run"]
FIXES = {"box": "box_added", "affiliate_links": "affiliate_link_added"}   # new content only
MAX_SHARE = 0.5
WINDOW_DAYS = 28
MIN_UNITS = 20
PERMUTATIONS = 2000
ALPHA = 0.05
CONTAMINATION_GAP = 0.10


# ---------- mutation IDs ----------

def mutation_id(url: str, post_id, save: dict) -> str:
    parts = [norm_url(url), str(post_id or ""), str(save.get("run", "")), str(save.get("before", "")), str(save.get("sha", ""))]
    return "m-" + hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


def mutations(path: Path = saves.SAVED) -> dict[str, dict]:
    """{mutation id: {url, site, post_id, run, date, sha, before, backup}} for every recorded engine save."""
    out = {}
    for url, rec in saves.load(path).items():
        for s in rec.get("saves") or []:
            out[mutation_id(url, rec.get("post_id"), s)] = {"url": url, "site": rec.get("site"), "post_id": rec.get("post_id"), **s}
    return out


# ---------- registry and assignment ----------

def load(path: Path = REGISTRY) -> list[dict]:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    return list(doc.get("experiments") or [])


def _save(exps: list[dict], path: Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"experiments": exps}, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def start(site: str, fix: str, share: float, day: date, path: Path = REGISTRY, note: str = "") -> dict:
    if fix not in FIXES:
        raise ValueError(f"only new-content fixes can be held out: {', '.join(sorted(FIXES))}")
    if not 0 < share <= MAX_SHARE:
        raise ValueError(f"share must be above 0 and at most {MAX_SHARE}")
    exps = load(path)
    if any(e["site"] == site and e["fix"] == fix and not e.get("stop") for e in exps):
        raise ValueError(f"an experiment on {fix} at {site} is already running")
    exp = {"id": f"x-{site}-{fix}-{day.isoformat()}", "site": site, "fix": fix, "share": share,
           "salt": secrets.token_hex(16), "start": day.isoformat(), "stop": "", "note": note}
    _save(exps + [exp], path)
    return exp


def stop(exp_id: str, day: date, path: Path = REGISTRY) -> dict:
    exps = load(path)
    for e in exps:
        if e["id"] == exp_id and not e.get("stop"):
            e["stop"] = day.isoformat()
            _save(exps, path)
            return e
    raise ValueError(f"no running experiment {exp_id}")


def arm(exp: dict, url: str) -> str:
    """`holdout` or `treat`: uniform from the secret salt, fixed for the experiment's life."""
    h = int(hashlib.sha256(f"{exp['salt']}|{norm_url(url)}".encode()).hexdigest()[:15], 16) / 16 ** 15
    return "holdout" if h < float(exp["share"]) else "treat"


def running(exps: list[dict], day: date) -> list[dict]:
    d = day.isoformat()
    return [e for e in exps if e["start"] <= d and (not e.get("stop") or d < e["stop"])]


def split(exps: list[dict], domain: str, url: str, wanted: list[str], new: set[str]) -> tuple[list[str], list[tuple[str, str, str]]]:
    """(the fixes that go ahead, [(experiment id, url, arm)]) for one page. Only a fix that would put new
    content on the page (`new`) is assigned; a holdout loses exactly that fix."""
    kept, seen = list(wanted), []
    for e in exps:
        if e["site"] == domain and e["fix"] in new and e["fix"] in kept:
            a = arm(e, url)
            seen.append((e["id"], url, a))
            if a == "holdout":
                kept.remove(e["fix"])
    return kept, seen


@contextmanager
def _locked(path: Path):
    with safeio.file_lock(path):
        yield


def load_exposures(path: Path = EXPOSURES) -> dict[str, dict[str, dict]]:
    """{experiment: {norm url: first exposure row}}: the first row of a page wins, later ones are ignored."""
    out: dict[str, dict[str, dict]] = {}
    try:
        with Path(path).open(newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                out.setdefault(r["experiment"], {}).setdefault(norm_url(r["url"]), r)
    except FileNotFoundError:
        pass
    return out


def record(seen: list[tuple[str, str, str]], day: date, run: str, path: Path = EXPOSURES) -> int:
    """Append first exposures; a page already exposed in an experiment is never rewritten."""
    path = Path(path)
    with _locked(path):
        known = load_exposures(path)
        rows, added = [], set()
        for exp_id, url, a in seen:
            k = (exp_id, norm_url(url))
            if norm_url(url) in known.get(exp_id, {}) or k in added:
                continue
            added.add(k)
            rows.append({"date": day.isoformat(), "experiment": exp_id, "url": url, "arm": a, "run": run})
        if rows:
            new = not path.exists() or path.stat().st_size == 0
            with path.open("a", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=EXPOSURE_FIELDS)
                if new:
                    w.writeheader()
                w.writerows(rows)
    return len(rows)


# ---------- evaluation ----------

def permutation_p(treat: list[float], hold: list[float], seed: str, n: int = PERMUTATIONS) -> float:
    pool = treat + hold
    obs = abs(sum(treat) / len(treat) - sum(hold) / len(hold))
    rng = random.Random(seed)
    k, hits = len(treat), 0
    for _ in range(n):
        rng.shuffle(pool)
        t, h = pool[:k], pool[k:]
        if abs(sum(t) / len(t) - sum(h) / len(h)) >= obs - 1e-12:
            hits += 1
    return (hits + 1) / (n + 1)


# Compliance changes automatically paired with a new-content save (e.g. adding a disclosure or rel
# attribute alongside affiliate links/boxes): not separate edits contaminating the treatment arm.
COMPANION_COMPLIANCE = {"disclosure_added", "rel_added", "affiliate_rel_added"}


def contamination(exp: dict, unit: dict, lo: date, hi: date, edits: list[dict] | dict[str, list[dict]],
                  history: dict, sibling: dict) -> str:
    """Why a unit no longer measures the fix alone, or "" when it still does."""
    key = norm_url(unit["url"])
    within = lambda d: lo.isoformat() <= str(d)[:10] <= hi.isoformat()
    if any(within(d) for d in sibling.get(key, [])):
        return "edited_by_another_engine"
    rec = history.get(key) or {}
    prev = None
    for s in rec.get("saves") or []:
        if prev is not None and within(s.get("date", "")) and s.get("before") and s["before"] != prev.get("sha"):
            return "edited_outside_the_engine"
        prev = s
    own = FIXES[exp["fix"]]
    rows = edits.get(key, []) if isinstance(edits, dict) else [e for e in edits if norm_url(e.get("url", "")) == key]
    for e in rows:
        if not within(e.get("date", "")) or lift.upkeep(e):
            continue
        if unit["arm"] == "holdout":
            if e.get("change") in COMPANION_COMPLIANCE:
                continue
            return "holdout_received_an_engine_edit"
        if e.get("change") != own and e.get("change") not in COMPANION_COMPLIANCE:
            return "other_engine_edit"
    return ""


EQUIVALENCE = 0.25


def effect_interval(t: list[float], h: list[float], z: float) -> tuple[float, float]:
    """Normal interval for mean(t) - mean(h) with unequal variances (Welch)."""
    def var(x):
        m = sum(x) / len(x)
        return sum((v - m) ** 2 for v in x) / (len(x) - 1) if len(x) > 1 else 0.0
    d = sum(t) / len(t) - sum(h) / len(h)
    se = (var(t) / len(t) + var(h) / len(h)) ** 0.5
    return d - z * se, d + z * se


def evaluate(exp: dict, units: dict[str, dict], series, telemetry: str, edits: list[dict], history: dict,
             sibling: dict, epc: float | None, today: date) -> dict:
    out = {"id": exp["id"], "site": exp["site"], "fix": exp["fix"], "share": exp["share"], "start": exp["start"],
           "stop": exp.get("stop", ""), "units": {"treat": 0, "holdout": 0}, "excluded": {}, "pending": 0}
    for u in units.values():
        out["units"][u["arm"]] += 1
    if telemetry != "measured" or series is None:
        return {**out, "status": "no_telemetry", "detail": f"GA4 Amazon click telemetry is {telemetry}"}
    edits_by_url: dict[str, list[dict]] = {}
    for e in edits:
        if e.get("url"):
            edits_by_url.setdefault(norm_url(e["url"]), []).append(e)
    outcomes: dict[str, list[float]] = {"treat": [], "holdout": []}
    baselines: list[float] = []
    dirty = {"treat": 0, "holdout": 0}
    for u in units.values():
        first = date.fromisoformat(u["date"])
        (b0, b1), (a0, a1) = series.windows(first, WINDOW_DAYS)
        why = contamination(exp, u, b0, a1, edits_by_url, history, sibling)
        if why:
            dirty[u["arm"]] += 1
            out["excluded"][why] = out["excluded"].get(why, 0) + 1
            continue
        if b0 < series.start:
            out["excluded"]["before_window_not_stored"] = out["excluded"].get("before_window_not_stored", 0) + 1
            continue
        if a1 > series.end:
            out["pending"] += 1
            continue
        key = norm_url(u["url"])
        before = series.total(key, "amazon_clicks", b0, b1)
        baselines.append(before)
        outcomes[u["arm"]].append(series.total(key, "amazon_clicks", a0, a1) - before)
    rates = {a: dirty[a] / out["units"][a] for a in dirty if out["units"][a]}
    out["contamination"] = {a: round(r, 3) for a, r in rates.items()}
    t, h = outcomes["treat"], outcomes["holdout"]
    out["complete"] = {"treat": len(t), "holdout": len(h)}
    if len(rates) == 2 and abs(rates["treat"] - rates["holdout"]) > CONTAMINATION_GAP:
        return {**out, "status": "contaminated", "detail": "contamination differs between arms: the split is no longer random"}
    if min(len(t), len(h)) < MIN_UNITS:
        return {**out, "status": "pending" if out["pending"] else "insufficient_data",
                "detail": f"{len(t)} treated and {len(h)} held-out pages with complete windows; {MIN_UNITS} per arm needed"}
    effect = sum(t) / len(t) - sum(h) / len(h)
    p = permutation_p(list(t), list(h), exp["id"])
    lo90, hi90 = effect_interval(t, h, 1.6449)
    lo95, hi95 = effect_interval(t, h, 1.96)
    baseline = sum(baselines) / len(baselines) if baselines else 0.0
    margin = EQUIVALENCE * baseline  # "no change" = within 25% of a page's usual clicks, shown by TOST
    if p < ALPHA:
        status = "improved" if effect > 0 else "regression"
    elif baseline > 0 and -margin <= lo90 and hi90 <= margin:
        status = "no_change"
    else:
        status = "inconclusive"  # nonsignificant is not "no change", and never a win
    clicks = effect * len(t)
    return {**out, "status": status, "metric": "amazon_clicks", "window_days": WINDOW_DAYS,
            "effect_per_page": round(effect, 3), "p": round(p, 4),
            "ci95_low_per_page": round(lo95, 3), "ci95_high_per_page": round(hi95, 3),
            "equivalence_margin_per_page": round(margin, 3),
            "est_incremental_clicks": round(clicks, 1),
            "est_commission": None if epc is None else round(clicks * epc, 2),
            "commission_basis": "unvalued: no current Associates report for the site" if epc is None
            else f"est.: clicks x site EPC {epc:.3f} (ace/value.py); not earnings"}


def build(edits: list[dict], today: date, data_root: Path = Path("data"), registry: Path = REGISTRY,
          exposures: Path = EXPOSURES, fingerprints: Path = saves.SAVED, sibling_edits=None, epc: dict | None = None,
          telemetry=None) -> dict:
    from . import data
    telemetry = telemetry or (lambda d: data.amazon_click_telemetry(d, Path(data_root) / "ga4", today))
    exposed = load_exposures(exposures)
    history = saves.load(fingerprints) if Path(fingerprints).exists() else {}
    results = []
    for exp in load(registry):
        series = lift.load_series("ga4", exp["site"], Path(data_root), today)
        sibling = sibling_edits(exp["site"]) if sibling_edits else {}
        results.append(evaluate(exp, exposed.get(exp["id"], {}), series, telemetry(exp["site"]), edits, history,
                                sibling, (epc or {}).get(exp["site"]), today))
    return {"evaluated": today.isoformat(), "experiments": results}


def write(result: dict, path: Path = RESULTS) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(result, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def summarize(result: dict) -> str:
    lines = []
    for r in result["experiments"]:
        u = r["units"]
        line = f"{r['id']}: {r['status']} (treat {u['treat']}, holdout {u['holdout']}"
        if "effect_per_page" in r:
            line += f"; {r['effect_per_page']:+} Amazon clicks/page/{r['window_days']}d, p={r['p']}"
            line += f"; est. {r['est_incremental_clicks']:+} clicks" + (f", est. ${r['est_commission']:+}" if r.get("est_commission") is not None else ", unvalued")
        if r.get("excluded"):
            line += "; excluded " + ", ".join(f"{k} {v}" for k, v in sorted(r["excluded"].items()))
        lines.append(line + ")")
    return "\n".join(lines) or "no experiments"
