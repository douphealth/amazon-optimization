"""The write journal: an intent line before every live WordPress write, an outcome line after it.

A run killed between the two (a runner timeout, a lost connection) leaves an intent with no outcome.
The next run that writes to the same site reconciles it first, by reading the post back:
- its body is the one the write sent (revision `after`): the write landed -> "applied (reconciled)";
- its body is still the one the write replaced (`before`): it never landed -> "not_applied (reconciled)";
- anything else: someone else changed the post since -> "diverged (reconciled)"; that post is left alone
  for this run and the owner sees it in the run's output;
- the post cannot be read: the intent stays pending and that post is held for this run.

Lines are JSON, appended under an exclusive file lock; the file is data/write-journal.jsonl (committed by
the workflows with the rest of the run's state). Nothing secret is written: URL, post id, two hashes.
"""
from __future__ import annotations

import fcntl
import json
import os
from datetime import datetime, timezone
from pathlib import Path

JOURNAL = Path("data/write-journal.jsonl")


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _append(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            f.write(json.dumps(record, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def entry_id(run: str, site: str, post_id, after: str) -> str:
    return f"{run}:{site}:{post_id}:{after[:12]}"


def intent(path: Path, *, run: str, site: str, url: str, post_id, kind: str, before: str, after: str,
           op: str = "content") -> str:
    """Record that a write is about to be sent. Returns the entry id for outcome()."""
    eid = entry_id(run, site, post_id, after)
    _append(path, {"id": eid, "type": "intent", "at": _now(), "run": run, "site": site, "url": url,
                   "post_id": post_id, "kind": kind, "op": op, "before": before, "after": after})
    return eid


def outcome(path: Path, eid: str, status: str, stored: str = "", detail: str = "") -> None:
    _append(path, {"id": eid, "type": "outcome", "at": _now(), "status": status, "stored": stored,
                   "detail": detail[:300]})


def load(path: Path) -> list[dict]:
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:  # a line torn by a crash mid-write: the rest of the journal still counts
            continue
    return out


def pending(path: Path, site: str | None = None) -> list[dict]:
    """Intents with no outcome yet (optionally for one site), oldest first."""
    records = load(path)
    done = {r["id"] for r in records if r.get("type") == "outcome"}
    return [r for r in records if r.get("type") == "intent" and r["id"] not in done
            and (site is None or r.get("site") == site)]


def reconcile(path: Path, site: str, read, revision) -> tuple[list[dict], set]:
    """Resolve the site's pending intents. `read(record) -> raw body | None` reads the post now;
    `revision(body) -> hash`. Returns (resolved outcomes, {(site, post_id)} to hold this run)."""
    resolved, hold = [], set()
    for rec in pending(path, site):
        try:
            body = read(rec)
        except Exception as exc:  # noqa: BLE001 - unreadable now: keep it pending and keep away from that post
            hold.add((rec["site"], rec["post_id"]))
            resolved.append({**rec, "status": "pending", "detail": f"could not read the post: {type(exc).__name__}"})
            continue
        if body is None:
            status = "post_missing"
        else:
            rev = revision(body)
            status = "applied" if rev == rec["after"] else "not_applied" if rev == rec["before"] else "diverged"
        detail = "reconciled at the start of a later run"
        outcome(path, rec["id"], f"{status}_reconciled", detail=detail)
        if status in ("diverged", "post_missing"):
            hold.add((rec["site"], rec["post_id"]))
        resolved.append({**rec, "status": f"{status}_reconciled", "detail": detail})
    return resolved, hold
