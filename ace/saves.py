"""What the engine saved to each post, as fingerprints, so a rollback can tell whether anyone
edited the post afterwards.

data/products/saved-fingerprints.json:
    {"<norm_url>": {"site": domain, "post_id": int,
                    "saves": [{"run": str, "date": "YYYY-MM-DD", "sha": str, "backup": path}, ...]}}

A fingerprint is a hash of the stored body (whitespace runs collapsed), never the body itself.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .config import norm_url

SAVED = Path("data/products/saved-fingerprints.json")
KEEP = 20  # saves remembered per URL


def fingerprint(body: str) -> str:
    return hashlib.sha256(" ".join(body.split()).encode()).hexdigest()


@contextmanager
def _locked(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + ".lock"), "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def load(path: Path = SAVED) -> dict:
    try:
        return json.loads(path.read_text()) if path.exists() else {}
    except ValueError:
        return {}


def record(path: Path, url: str, site: str, post_id: int, run: str, stored: str, backup: str = "",
           today: str | None = None) -> None:
    """Remember that the engine saved `stored` to the post at `url` in `run`."""
    with _locked(path):
        data = load(path)
        entry = data.setdefault(norm_url(url), {"site": site, "post_id": post_id, "saves": []})
        entry["site"], entry["post_id"] = site, post_id
        entry["saves"].append({"run": run, "date": today or datetime.now(timezone.utc).date().isoformat(),
                               "sha": fingerprint(stored), "backup": backup})
        entry["saves"] = entry["saves"][-KEEP:]
        path.write_text(json.dumps(dict(sorted(data.items())), indent=1) + "\n")


def latest(path: Path, url: str) -> dict | None:
    """The record for `url`, or None."""
    return load(path).get(norm_url(url))
