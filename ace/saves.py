"""What the engine saved to each post, as fingerprints, so a rollback can tell whether anyone
edited the post afterwards.

data/products/saved-fingerprints.json:
    {"<norm_url>": {"site": domain, "post_id": int,
                    "saves": [{"run": str, "date": "YYYY-MM-DD", "sha": str, "before": str, "backup": path}, ...]}}

A fingerprint is a hash of the stored body (whitespace runs collapsed), never the body itself.
`before` is the fingerprint of the body the engine found just before that save: when each save's
`before` equals the previous save's `sha`, nobody else edited the post in between.

The file is only ever replaced whole (temp file + rename), and never when it cannot be read: a
damaged file is an error to fix by hand, not an empty history to start again from.

Copies written on two machines merge by URL with `merge_files`, a git merge driver:
`python -m ace.saves merge %O %A %B`.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import safeio
from .config import norm_url

SAVED = Path("data/products/saved-fingerprints.json")
KEEP = 20  # saves remembered per URL


class Unreadable(ValueError):
    """The fingerprint file exists but does not hold a valid record: it is never overwritten."""


def fingerprint(body: str) -> str:
    return hashlib.sha256(" ".join(body.split()).encode()).hexdigest()


@contextmanager
def _locked(path: Path):
    with safeio.file_lock(path):
        yield


def _read(path: Path) -> dict:
    """The file's records: {} when it is missing or empty, Unreadable when it does not parse."""
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise Unreadable(f"{path} is not valid JSON ({exc}): restore it from git before the engine saves again") from exc
    if not isinstance(data, dict):
        raise Unreadable(f"{path} does not hold a JSON object: restore it from git before the engine saves again")
    return data


def _write(path: Path, data: dict) -> None:
    """Replace the file in one step, so a killed process leaves the old file or the new one, never half of one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(dict(sorted(data.items())), indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def check(path: Path = SAVED) -> None:
    """Raise Unreadable when the file exists but cannot be read: a writer checks before its first
    save, so it never makes a live edit it could not record."""
    _read(path)


def load(path: Path = SAVED) -> dict:
    """The records; {} when the file is missing or unreadable (a reader fails safe: no record)."""
    try:
        return _read(path)
    except (Unreadable, OSError):
        return {}


def record(path: Path, url: str, site: str, post_id: int, run: str, stored: str, backup: str = "",
           today: str | None = None, before: str | None = None) -> None:
    """Remember that the engine saved `stored` to the post at `url` in `run`, over the body `before`.
    Raises Unreadable, leaving the file as it is, when the existing file cannot be read."""
    with _locked(path):
        data = _read(path)
        entry = data.setdefault(norm_url(url), {"site": site, "post_id": post_id, "saves": []})
        entry["site"], entry["post_id"] = site, post_id
        now = datetime.now(timezone.utc).replace(microsecond=0)
        save = {"run": run, "date": today or now.date().isoformat(), "saved_at": now.isoformat().replace("+00:00", "Z"),
                "sha": fingerprint(stored)}
        if before is not None:
            save["before"] = fingerprint(before)
        save["backup"] = backup
        entry["saves"].append(save)
        entry["saves"] = entry["saves"][-KEEP:]
        _write(path, data)


def latest(path: Path, url: str) -> dict | None:
    """The record for `url`, or None."""
    return load(path).get(norm_url(url))


def _order_same_day(items: list[dict]) -> list[dict]:
    """Order saves within one UTC day: follow before->sha chains first (so rollback never sees an
    inverted chain after a rebase), breaking ties by saved_at timestamp then original order."""
    if len(items) <= 1:
        return items
    by_idx = list(enumerate(items))
    shas = {s.get("sha"): i for i, s in by_idx if s.get("sha")}
    # Build successor edges: i -> j when j["before"] == i["sha"] (and i != j)
    succ: dict[int, list[int]] = {i: [] for i, _ in by_idx}
    indeg: dict[int, int] = {i: 0 for i, _ in by_idx}
    for j, s in by_idx:
        prev = shas.get(s.get("before"))
        if prev is not None and prev != j:
            succ[prev].append(j)
            indeg[j] += 1
    sort_key = lambda i: (items[i].get("saved_at") or "", i)
    ready = sorted([i for i, d in indeg.items() if d == 0], key=sort_key)
    ordered = []
    while ready:
        i = ready.pop(0)
        ordered.append(items[i])
        for nxt in succ[i]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                ready.append(nxt)
                ready.sort(key=sort_key)
    if len(ordered) < len(items):  # cycle fallback: keep timestamp/input order for remaining items
        used = {id(x) for x in ordered}
        ordered += [items[i] for i in sorted(range(len(items)), key=sort_key) if id(items[i]) not in used]
    return ordered


def merge(ours: dict, theirs: dict) -> dict:
    """Both sides' records: every URL from either side, and for a URL on both sides the saves of both,
    without duplicates, oldest first (same-day saves follow their before->sha hash chain and timestamp)."""
    out = {}
    for key in sorted(set(ours) | set(theirs)):
        a, b = ours.get(key), theirs.get(key)
        if a is None or b is None:
            out[key] = a if b is None else b
            continue
        seen, merged = set(), []
        for s in a.get("saves", []) + b.get("saves", []):
            ident = json.dumps(s, sort_keys=True)
            if ident not in seen:
                seen.add(ident)
                merged.append(s)
        by_day: dict[str, list[dict]] = {}
        for s in merged:
            by_day.setdefault(s.get("date", ""), []).append(s)
        ordered = [s for day in sorted(by_day) for s in _order_same_day(by_day[day])]
        newest = max((a, b), key=lambda e: max(((s.get("date", ""), s.get("saved_at", "")) for s in e.get("saves", [])), default=("", "")))
        out[key] = {**newest, "saves": ordered[-KEEP:]}
    return out


def merge_files(base, ours, theirs) -> int:
    """git merge driver: write the union of `ours` and `theirs` into `ours` and return 0; return 1
    (a conflict, `ours` untouched) when either side cannot be read. `base` is not needed: saves
    are only ever added, so the union is the merge."""
    try:
        a, b = _read(Path(ours)), _read(Path(theirs))
    except (Unreadable, OSError) as exc:
        print(f"ace.saves merge: {exc}", file=sys.stderr)
        return 1
    _write(Path(ours), merge(a, b))
    return 0


def main(argv: list[str]) -> int:
    if len(argv) != 4 or argv[0] != "merge":
        print("usage: python -m ace.saves merge <base> <ours> <theirs>", file=sys.stderr)
        return 2
    return merge_files(*argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
