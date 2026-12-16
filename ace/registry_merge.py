"""Merge two versions of the product-box registry (data/products/boxes.json) by page URL.

Two runs (the weekly audit, the daily refresh, a working session) can each add or rebuild boxes
and then push. A line-based git merge of the JSON conflicts on adjacent additions, and resolving
it by hand loses entries. This merges by key instead:

- the result holds every URL either side holds (union), except one that a side removed while the
  other left it as it was in the common ancestor apart from its `checked` date (the daily
  refresh confirmed the box) - a real removal, e.g. no product left;
- for a URL only one side changed beyond its `checked` date, that side's record wins, with the
  later `checked` date of the two;
- for a URL both sides changed, the newer record wins: the later of its `checked` and `run` dates
  (`run` is a report folder name such as "2026-11-28" or "refresh-2026-11-29"); a tie goes to
  the incoming side;
- `removed_by_editor` is never dropped: a record that has it on any side keeps it, and such a
  record is never deleted, so the engine never puts back a box an editor took out.

As a git merge driver (registered by tools/push.sh and the workflows, see .gitattributes):

    git config merge.ace-registry.name "product-box registry merge by URL"
    git config merge.ace-registry.driver "python -m ace.registry_merge %O %A %B"

git passes the ancestor, the current version and the other version; the result is written over
the current version (%A). Exit status 0 means merged, 1 means a conflict git must report (a side
that is not valid JSON).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
KEEP = "removed_by_editor"
KEEP_FLAGS = ("removed_by_editor", "withdrawn_by_plan")  # decisions to take a box down are never lost
BOOKKEEPING = ("checked", "confirmed_at")  # written by the daily check (ledger.mark_checked); `run` changes only on a save


def _newest_date(rec: dict) -> tuple[str, str]:
    """(latest YYYY-MM-DD, confirmed_at ISO timestamp) for tie-breaking two records from the same day."""
    found = [m for field in ("checked", "run", "placed", "confirmed_at") for m in DATE.findall(str(rec.get(field) or ""))]
    return max(found, default=""), str(rec.get("confirmed_at") or "")


def _substance(rec: dict) -> dict:
    """The record without its bookkeeping (`checked`): a daily check that found the box current
    changes only that, which must not undo the other side's removal."""
    return {k: v for k, v in rec.items() if k not in BOOKKEEPING}


def _latest_checked(chosen: dict, other: dict) -> dict:
    """`chosen` with the later of the two sides' `checked` dates (and `confirmed_at` times)."""
    # Never attach the other run's verification to different active display values.
    if not chosen.get("fallback") and any(chosen.get(k) != other.get(k) for k in
                                           ("asins", "name_fp", "image_fp", "link_fp", "post_id", "site", "fallback")):
        return chosen
    for key in BOOKKEEPING:
        latest = max(str(chosen.get(key) or ""), str(other.get(key) or ""))
        if latest and latest != chosen.get(key):
            chosen = {**chosen, key: latest}
    return chosen


def _pick(base: dict | None, a: dict, b: dict) -> dict:
    """One record for a URL both sides hold."""
    if a == b:
        chosen = a
    elif base is not None and _substance(a) == _substance(base):
        chosen = _latest_checked(b, a)  # only b changed it (a at most re-checked it)
    elif base is not None and _substance(b) == _substance(base):
        chosen = _latest_checked(a, b)  # only a changed it (b at most re-checked it)
    else:
        chosen = a if _newest_date(a) > _newest_date(b) else b
    for key in KEEP_FLAGS:
        if not chosen.get(key):
            flag = a.get(key) or b.get(key)
            if flag:
                chosen = {**chosen, key: flag}
    return chosen


def merge(base: dict, ours: dict, theirs: dict) -> dict:
    """Three-way merge of registries keyed by page URL (see the module docstring for the rules)."""
    out: dict = {}
    for url in dict.fromkeys([*ours, *theirs]):
        a, b, was = ours.get(url), theirs.get(url), base.get(url)
        if a is not None and b is not None:
            out[url] = _pick(was, a, b)
            continue
        present = a if a is not None else b
        if was is not None and _substance(present) == _substance(was) and not any(present.get(k) for k in KEEP_FLAGS):
            continue  # one side removed it and the other only re-checked it (or did not touch it): a real removal
        out[url] = present  # new on one side, changed on one side, or carries removed_by_editor
    # A URL both sides dropped stays dropped: nothing left to disagree about.
    return dict(sorted(out.items()))


def dumps(registry: dict) -> str:
    """Same layout as products.save_registry, so a merged file diffs cleanly against a saved one."""
    return json.dumps(dict(sorted(registry.items())), indent=1, ensure_ascii=False) + "\n"


def _load(path: Path) -> dict:
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    return json.loads(text) if text.strip() else {}


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) not in (3, 4):
        print("usage: python -m ace.registry_merge BASE OURS THEIRS [OUT]   (OUT defaults to OURS)", file=sys.stderr)
        return 2
    base_path, ours_path, theirs_path = map(Path, args[:3])
    out_path = Path(args[3]) if len(args) == 4 else ours_path
    try:
        base, ours, theirs = _load(base_path), _load(ours_path), _load(theirs_path)
    except ValueError as exc:  # not JSON (e.g. conflict markers): let git report a conflict
        print(f"registry merge: {exc}", file=sys.stderr)
        return 1
    if base and (not ours or not theirs):  # an emptied side is a broken write, never "every box removed"
        print("registry merge: one side is empty while the base is not; leaving it to git as a conflict", file=sys.stderr)
        return 1
    out_path.write_text(dumps(merge(base, ours, theirs)), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
