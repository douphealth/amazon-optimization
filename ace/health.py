"""What a workflow run really did: data/health.json and the run records the dashboard reads.

GitHub marks a step green when its script exits 0, including a step that found no credentials and
did nothing. This module turns step outcomes into one of three truthful states:

    "ran"                 the step did its work
    "skipped: <why>"      it did not run, or ran and declared that it skipped (no credentials ...)
    "failed: <why>"       it failed or was cancelled

and adds what the step outcome cannot show: whether the pull really pulled anything
(data/pull-status.json), whether the Amazon circuit breaker tripped and how many Creators API calls
the run made (data/amazon-breaker.json, written by `ace plan-new --verify`, `ace fix` and
`ace refresh-boxes`), and which data sources are stale. `did_work` is false when every data or fix
step skipped.

data/health.json:
    {"generated": iso, "run": {"workflow": str, "event": str, "steps": {name: state}},
     "did_work": bool, "breaker_tripped": bool, "stale_sources": [names], "creators_calls": int,
     "revenue": {"as_of", "stale_days", "sites": {domain: missing|stale|measured_zero|measured},
                 "tags": {tracking ID: state}} (Associates revenue state, ace/associates.py),
     "tracking_ids": {tracking ID: confirmed|unconfirmed} (registered to the account: associates.registration),
     "affiliate_programs_error": str (only when data/affiliates/programs.yaml does not load: the
     audit and the fixer then use no other affiliate program at all),
     "site_guard_open": {domain: "since <day>: <reasons>"} (only when a site's circuit breaker is
     open in data/guard.json: new boxes and affiliate links paused there, see ace/guard.py)}
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime, timezone
from pathlib import Path

HEALTH = Path("data/health.json")
PULL_STATUS = Path("data/pull-status.json")
BREAKER = Path("data/amazon-breaker.json")
WORK_STEPS = ("pull", "fix", "submit", "refresh")   # steps that pull data or change sites
STALE_DAYS = 10
DATA_SOURCES = ("gsc", "ga4", "bing")                # folders under data/ with per-site meta.json
NOT_REACHED = "skipped: not reached (an earlier step failed or the run was cancelled)"


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    except (ValueError, OSError):
        return None


def _write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, indent=1) + "\n", encoding="utf-8")
    tmp.replace(path)


# ---------- written by the commands that call Amazon ----------

def record_creators(client, command: str, out: Path, path: Path | None = None, now: datetime | None = None) -> None:
    """Note this command's Creators API use: calls made and whether the circuit breaker tripped
    (three failed calls in a row stop the run calling Amazon). `client` is an amazon.Creators or None.
    Several commands of one run (plan-new --verify, then fix) each have their own client: the file
    keeps each command's numbers under `commands`, and the totals cover the whole run."""
    path = path or BREAKER  # read at call time, so a test (or a caller) can point it elsewhere
    now = now or _now()
    run_id, run = os.environ.get("GITHUB_RUN_ID", ""), Path(out).name
    previous = _read_json(path)
    same_run = isinstance(previous, dict) and (
        previous.get("run_id") == run_id if run_id else
        (not previous.get("run_id") and previous.get("date") == now.date().isoformat() and previous.get("run") == run))
    commands = dict(previous.get("commands") or {}) if same_run else {}
    mine = {"credentials": client is not None,
            "creators_calls": int(getattr(client, "calls", 0) or 0),
            "failures_in_a_row": int(getattr(client, "failures", 0) or 0),
            "breaker_tripped": bool(getattr(client, "broken", False))}
    commands[command] = mine  # a command that records twice (refresh-boxes) reports its client's running total
    _write_json(path, {
        "command": command, "run": run, "run_id": run_id,
        "date": now.date().isoformat(), "written": now.isoformat(),
        "credentials": mine["credentials"],
        "creators_calls": sum(int(c.get("creators_calls") or 0) for c in commands.values()),
        "failures_in_a_row": mine["failures_in_a_row"],
        "breaker_tripped": any(bool(c.get("breaker_tripped")) for c in commands.values()),
        "commands": commands,
    })


# ---------- step states ----------

def step_state(value: str) -> str:
    """'<outcome>[:<reason>]' from the workflow -> ran / skipped: why / failed: why.
    The outcome is GitHub's steps.<id>.outcome; the reason is what the step wrote to its `skip` output."""
    outcome, _, reason = (value or "").partition(":")
    outcome, reason = outcome.strip().lower(), reason.strip()
    if outcome == "success":
        return f"skipped: {reason}" if reason else "ran"
    if outcome == "skipped":
        return f"skipped: {reason or 'condition not met (not requested for this run)'}"
    if outcome == "failure":
        return f"failed: {reason or 'the step failed'}"
    if outcome == "cancelled":
        return "failed: cancelled"
    if outcome in ("ran",) or outcome.startswith(("skipped", "failed")):
        return value.strip()  # already a state
    return NOT_REACHED


def _pull_state(state: str, pull_status: dict | None, today: str) -> str:
    """A green pull step that skipped every source did nothing: say so."""
    if not pull_status or pull_status.get("pulled") != today or state.startswith("skipped"):
        return state
    sources = pull_status.get("sources") or {}
    if sources and all(str(v).startswith("skipped") for v in sources.values()):
        reasons = sorted({str(v).partition(":")[2].strip() or "skipped" for v in sources.values()})
        return f"skipped: {'; '.join(reasons)} for every source"
    return state


# ---------- stale data ----------

def _newest_pull(source: str, data_root: Path) -> str:
    dates = []
    for meta in sorted((data_root / source).glob("*/meta.json")):
        found = _read_json(meta) or {}
        if isinstance(found, dict) and found.get("pulled"):
            dates.append(str(found["pulled"])[:10])
    return max(dates, default="")


def stale_details(pull_status: dict | None = None, data_root: Path = Path("data"), today: date | None = None,
                  max_age: int = STALE_DAYS) -> dict[str, str]:
    """{source: why it is stale} for sources the last pull skipped or failed, or whose newest data
    was pulled more than `max_age` days ago."""
    today = today or _now().date()
    if pull_status is None:
        pull_status = _read_json(data_root / "pull-status.json")
    out: dict[str, list[str]] = {}
    for name, value in ((pull_status or {}).get("sources") or {}).items():
        if not str(value).startswith("ok"):
            out.setdefault(name, []).append(f"last pull: {str(value)[:200]}")
    for source in DATA_SOURCES:
        newest = _newest_pull(source, data_root)
        if not newest:
            if (data_root / source).exists() and any((data_root / source).glob("*/*.csv")):
                out.setdefault(source, []).append("no pull date recorded")
            continue
        try:
            age = (today - date.fromisoformat(newest)).days
        except ValueError:
            continue
        if age > max_age:
            out.setdefault(source, []).append(f"newest data pulled {newest} (more than {max_age} days ago)")
        elif source in out:
            out[source].append(f"newest data pulled {newest}")
    return {k: "; ".join(v) for k, v in sorted(out.items())}


# ---------- health.json ----------

def build(steps: dict[str, str], workflow: str, event: str, pull_status: dict | None = None,
          breaker: dict | None = None, run_id: str = "", now: datetime | None = None,
          work_steps=WORK_STEPS, data_root: Path = Path("data"), programs_error: str = "",
          revenue: dict | None = None) -> dict:
    now = now or _now()
    today = now.date().isoformat()
    states: dict[str, str] = {}
    for name, value in steps.items():  # in workflow order
        state = step_state(value)
        outcome, _, reason = (value or "").partition(":")
        if outcome.strip().lower() == "skipped" and not reason.strip() and any(s.startswith("failed") for s in states.values()):
            state = NOT_REACHED  # GitHub skips the steps after a failure; a step skipped on purpose says why
        states[name] = state
    if "pull" in states:
        states["pull"] = _pull_state(states["pull"], pull_status, today)
    work = [n for n in states if n in work_steps]
    did_work = any(states[n] == "ran" for n in work)
    mine = bool(breaker) and ((breaker.get("run_id") == run_id) if run_id else (breaker.get("date") == today))
    out = {
        "generated": now.isoformat(),
        "run": {"workflow": workflow, "event": event, "steps": states},
        "did_work": did_work,
        "breaker_tripped": bool(mine and breaker.get("breaker_tripped")),
        "stale_sources": sorted(stale_details(pull_status, data_root, now.date())),
        "creators_calls": int(breaker.get("creators_calls") or 0) if mine else 0,
    }
    if revenue:  # associates.revenue_states: states only, never amounts
        out["revenue"] = {"as_of": revenue.get("as_of"), "stale_days": revenue.get("stale_days"),
                          "sites": {d: s["state"] for d, s in (revenue.get("sites") or {}).items()},
                          "tags": {t: s["state"] for t, s in (revenue.get("tags") or {}).items()}}
        # Whether each tracking ID is known to be registered to the account (associates.registration).
        out["tracking_ids"] = {t: r["status"] for t, r in (revenue.get("registration") or {}).items()}
    if programs_error:
        out["affiliate_programs_error"] = programs_error[:1000]
    guard = (_read_json(Path(data_root) / "guard.json") or {}).get("sites")
    tripped = {d: s for d, s in (guard or {}).items() if isinstance(s, dict) and s.get("state") == "open"}
    if tripped:
        out["site_guard_open"] = {d: f"since {s.get('since', '')}: " + "; ".join(map(str, s.get("reasons") or []))
                                  for d, s in sorted(tripped.items())}
    return out


def _legacy(state: str) -> str:
    """The value the dashboard's run card reads per step: success / failure / cancelled, or the
    skipped state itself, so a skipped step is never shown as a success."""
    if state == "ran":
        return "success"
    if state == "failed: cancelled":
        return "cancelled"
    if state.startswith("failed"):
        return "failure"
    return state


# A catch-up run (started by the gateway when GitHub had not started the scheduled one) is that slot's run.
SCHEDULED = ("schedule", "catch_up")


def _is_preview(steps: dict) -> bool:
    """True when this weekly run intentionally skipped fixes/submissions (manual preview)."""
    return any("not requested" in str(steps.get(k, "")).lower() for k in ("fix", "submit"))


def run_record(health: dict, previous: dict | None, run_number=None, url: str = "", finished: str = "") -> dict:
    """data/last-run.json (weekly) or data/last-refresh.json (daily)."""
    run = health["run"]
    finished = finished or health["generated"]
    last_scheduled = finished if run["event"] in SCHEDULED else (previous or {}).get("last_scheduled")
    prev_full = (previous or {}).get("last_full") or (previous or {}).get("finished")
    last_full = prev_full if _is_preview(run["steps"]) and prev_full else finished
    record = {"run_number": run_number, "url": url, "event": run["event"], "workflow": run["workflow"], "finished": finished}
    record.update({name: _legacy(state) for name, state in run["steps"].items()})
    record.update({"steps": run["steps"], "did_work": health["did_work"], "last_scheduled": last_scheduled, "last_full": last_full})
    return record


def write(health: dict, path: Path = HEALTH) -> None:
    _write_json(path, health)


def write_record(record: dict, path: Path) -> None:
    _write_json(path, record)


def summarize(health: dict) -> str:
    steps = health["run"]["steps"]
    lines = [f"{name}: {state}" for name, state in steps.items()]
    lines.append(f"did work: {'yes' if health['did_work'] else 'NO (every data and fix step skipped)'}")
    if health["breaker_tripped"]:
        lines.append("Amazon circuit breaker TRIPPED")
    lines.append(f"Creators API calls: {health['creators_calls']}")
    if health["stale_sources"]:
        lines.append(f"stale data: {', '.join(health['stale_sources'])}")
    for domain, why in (health.get("site_guard_open") or {}).items():
        lines.append(f"site guard OPEN on {domain} (new boxes and affiliate links paused): {why}")
    if health.get("revenue"):
        counts: dict[str, int] = {}
        for state in health["revenue"]["sites"].values():
            counts[state] = counts.get(state, 0) + 1
        lines.append("revenue state per site: " + ", ".join(f"{n} {k}" for k, n in sorted(counts.items())))
    if health.get("affiliate_programs_error"):
        lines.append(f"affiliate programs OFF, programs.yaml does not load: {health['affiliate_programs_error']}")
    return "\n".join(lines)


def weekly_overdue(record: dict | None, now: datetime | None = None, days: int = 8) -> bool:
    """True when the weekly run's record (data/last-run.json) is older than `days`, or missing.
    A report-only preview run (apply_fixes/submit off) does not reset the 8-day clock once `last_full`
    is recorded. GitHub does not guarantee scheduled runs (the Monday schedule has been skipped), so
    the daily job starts the weekly run itself when it is overdue."""
    now = now or _now()
    rec = record or {}
    finished = rec.get("last_full") or rec.get("finished") or ""
    if not rec.get("last_full") and _is_preview(rec.get("steps") or {}) and rec.get("last_scheduled"):
        finished = rec["last_scheduled"]
    try:
        when = datetime.fromisoformat(finished.replace("Z", "+00:00"))
    except ValueError:
        return True
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return (now - when).total_seconds() > days * 86400
