"""`ace heal`: undo engine edits that a hard rule says made a page worse, without waiting for the owner.

Reads data/lift.json (written by `ace lift`). An edit qualifies when its status is `regression`
through a rule that needs no statistics (HEAL_RULES: the page dropped out of Google's index after
the edit; a noindex is set outside the engine, lift.EXTERNAL_RULES, and never healed), it is an engine edit (HEAL_CHANGES), and the page has not been
rolled back or had its box withdrawn since. A product box is taken off with `ace withdraw` (only the
box goes; the plan entry becomes withdrawn, so no later run places it again: the page is held; the
fixer keeps the backup, ledger row and fix-log line the purge queue reads). Added affiliate links
are undone with ace/rollback.py, which refuses when someone edited the post after the engine.

At most `limit` pages per run (default 3): a wave of index losses is more likely Google than the
engine, and the owner should see it in the alert before more is undone. A dry run unless apply=True.
Whether the edit caused the drop is not known (Google drops pages without edits too); undoing it is
the cheap, reversible side of that bet, and lift keeps measuring the page afterwards.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

from .config import Config, norm_url

LIFT = Path("data/lift.json")
HEAL_RULES = {"lost_index"}   # noindex is set outside the engine (lift.EXTERNAL_RULES): never healed
HEAL_CHANGES = {"box_added", "box_updated", "affiliate_link_added"}  # never compliance fixes (disclosure, rel, blocked)


BOX_CHANGES = {"box_added", "box_updated"}
# A mutation counts as done only once the PUBLIC page shows it (verification.FIXED). A save the page
# cache still hides is pending: the purge queue's worker purges it and checks the page again.
DONE = {"box_withdrawn", "would_withdraw_box"}


def public_status(fixer_status: str | None, apply: bool) -> str:
    """Heal's word for the fixer's per-page outcome of a withdrawal."""
    if not apply:
        return "would_withdraw_box" if fixer_status in ("would_change", "planned", None) else fixer_status
    if fixer_status == "fixed":
        return "box_withdrawn"
    if fixer_status in ("live_stale_cache", "live_unverified", "saved_but_live_page_unchanged"):
        return "saved_pending_public"
    return "not_done" if fixer_status in (None, "planned", "nothing_to_change") else "error"


def candidates(lift: dict, ledger_path: Path, withdrawn: set[str] = frozenset()) -> list[dict]:
    """Regression edits to undo, newest first, one per page, skipping pages undone since."""
    undone: dict[str, str] = {}
    if ledger_path.exists():
        with ledger_path.open(newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if r.get("change") in ("rollback", "box_removed"):
                    key = norm_url(r.get("url", ""))
                    undone[key] = max(undone.get(key, ""), r.get("date", ""))
    out, seen = [], set()
    for e in sorted(lift.get("edits") or [], key=lambda e: e.get("date", ""), reverse=True):
        key = norm_url(e.get("url", ""))
        if (e.get("status") == "regression" and HEAL_RULES & set(e.get("hard_rules") or [])
                and e.get("change") in HEAL_CHANGES and key not in seen and key not in withdrawn
                and undone.get(key, "") < e.get("date", "")):
            seen.add(key)
            out.append(e)
    return out


def run(cfg: Config, apply: bool = False, limit: int = 3, lift_path: Path = LIFT, ledger_path: Path | None = None,
        withdraw=None, undo=None, withdrawn: set[str] | None = None, log=print,
        queue_path: Path | None = None) -> list[tuple[str, str, str]]:
    """[(url, status, detail)] per page. `withdraw(urls)` takes boxes off (cli.cmd_withdraw in a real
    run); `undo(url) -> rollback.Result` undoes other edits. Both are injectable for tests."""
    from . import ledger, products, purgequeue, rollback
    queue: list[dict] = []
    ledger_path = ledger_path or ledger.EDITS
    if not Path(lift_path).exists():
        return []
    if withdrawn is None:
        plan = json.loads(products.PLAN.read_text()) if products.PLAN.exists() else {}
        withdrawn = {k for k, v in plan.items() if isinstance(v, dict) and v.get("withdrawn")}
    todo = candidates(json.loads(Path(lift_path).read_text(encoding="utf-8")), Path(ledger_path), withdrawn)
    if undo is None:
        from . import locks
        locker = locks.locker_from()
        undo = (lambda url: rollback.rollback(cfg, url, apply=apply, registry=products.REGISTRY,
                                              wp_factory=rollback.WordPress, ledger_path=Path(ledger_path), locker=locker))
    why = lambda e: f"{e['change']} on {e['date']} ({', '.join(sorted(HEAL_RULES & set(e['hard_rules'])))})"
    act, out = todo[:limit], []
    boxes = [e for e in act if e["change"] in BOX_CHANGES]
    if boxes:
        try:
            seen = {norm_url(u): s for u, s in (withdraw([e["url"] for e in boxes]) or {}).items()}
            for e in boxes:
                status = public_status(seen.get(norm_url(e["url"])), apply)
                out.append((e["url"], status, why(e) + ("" if status in DONE else f": fixer said {seen.get(norm_url(e['url'])) or 'nothing'}")))
        except (Exception, SystemExit) as exc:  # the fixer reports per page; a failure is said, never raised
            out += [(e["url"], "error", f"{why(e)}: {type(exc).__name__}: {exc}"[:240]) for e in boxes]
    for e in act:
        if e in boxes:
            continue
        try:
            r = undo(e["url"])
            # rollback.py saves and checks WordPress, not the public page: the purge worker confirms that.
            status = "saved_pending_public" if r.status == "restored" else r.status
            out.append((e["url"], status, f"{why(e)}: {r.detail}".strip()))
            if apply and r.status == "restored":
                queue.append(purgequeue.entry(cfg, e["url"], "", f"heal-rollback-{e['date']}"))
        except Exception as exc:
            out.append((e["url"], "error", f"{why(e)}: {type(exc).__name__}: {exc}"[:240]))
    if queue:
        purgequeue.add(queue, queue_path or purgequeue.QUEUE)
    out += [(e["url"], "waiting", f"{why(e)}: over this run's limit of {limit}") for e in todo[limit:]]
    for url, status, detail in out:
        log(f"{status:20} {url}  ({detail})")
    return out
