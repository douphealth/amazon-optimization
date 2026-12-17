"""`ace rollback`: put a post back the way it was before one of the engine's saves.

Safety: a dry run unless apply=True. Refuses when there is no record of an engine save for the
URL, no backup for the chosen save, the post found in WordPress has another ID, the post was
edited by someone else after the engine's last save (its body no longer matches the fingerprint
recorded then, see ace/saves.py), or someone else edited it between the chosen save and a later
engine save (that save's `before` fingerprint is not the previous save's `sha`), since restoring
would drop their edit too. Every save has its own backup file, recorded with the save. Only the
post body is written; WordPress keeps the current version as a revision.

Backups hold the engine's product box only as a marker (no Amazon names or images), so a
rollback restores the article without that box and never re-renders one. When the backup had a
box, the URL leaves the box registry: the engine places a fresh box on its next run. A box an
editor removed (registry `removed_by_editor`) or the plan withdrew (registry `withdrawn_by_plan`, plan
`withdrawn`: remove-box) stays in the registry, so the engine never puts it back.
When the restored article links Amazon and shows no affiliate statement (the box carried the page's
only one), the Associates disclosure is added, as the fixer does when it takes a box down.
Undoing the save that placed the box (the backup has none) takes the box out and flags its registry
entry `removed_by_editor` (`rollback-<run>`): the owner's undo stands, the engine never puts it back.
Undoing a save that upgraded the engine's old text box brings that text box back: the URL leaves
the registry (the box stays live, so it is not flagged), and the engine may upgrade it again.
Affiliate links the undone saves added (ledger rows affiliate_link_added) are recorded in
data/affiliates/skip.json for the page, so the weekly fix never links those programs there again.
Links to a retired program the undone saves took out (ledger rows affiliate_link_removed) and the
restored body carries again are recorded there too ("retired removal rolled back"): the weekly fix
leaves them on that page from then on.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import affiliates, products, saves, transform
from .config import Config, norm_url
from .wp import WordPress

try:  # the edit ledger (data/edits.csv) is optional: recorded when the module is present
    from . import ledger
except ImportError:  # pragma: no cover - depends on which modules are installed
    ledger = None

LEDGER = Path("data/edits.csv")


@dataclass
class Result:
    status: str  # would_restore | restored | nothing_to_restore | save_had_no_effect | refused_*
    detail: str = ""
    url: str = ""
    post_id: int | None = None
    run: str = ""
    backup: str = ""

    @property
    def refused(self) -> bool:
        return self.status.startswith("refused_")


def rollback(
    cfg: Config, url: str, run: str | None = None, apply: bool = False, backups: Path = Path("backups"),
    fingerprints: Path | None = None, registry: Path | None = None, wp_factory=WordPress,
    ledger_path: Path | None = None, today: str | None = None, skip: Path | None = None, plan: Path | None = None,
    mutation: str | None = None, locker=None,
) -> Result:
    fingerprints = fingerprints or backups.parent / saves.SAVED
    plan = plan or backups.parent / products.PLAN
    record = saves.latest(fingerprints, url)
    if not record or not record.get("saves"):
        return Result("refused_no_record", f"no engine save is recorded for this URL in {fingerprints}", url)
    try:
        site = cfg.site(record["site"])
    except KeyError:
        return Result("refused_unknown_site", f"{record['site']} is not in sites.yaml", url)
    post_id, history = record["post_id"], record["saves"]
    if mutation:  # exactly one save (ace/experiment.py mutation IDs), whatever else the run did
        from .experiment import mutation_id
        chosen = [s for s in history if mutation_id(url, post_id, s) == mutation]
        if not chosen:
            return Result("refused_no_such_mutation", f"no engine save of this URL has mutation id {mutation}", url, post_id)
    else:
        chosen = [s for s in history if s["run"] == run] if run else history[-1:]
    if not chosen:
        runs = ", ".join(dict.fromkeys(s["run"] for s in history))
        return Result("refused_no_save_in_run", f"the engine did not save this post in run {run} (saves: {runs})", url, post_id)
    chosen = chosen[0]
    # Each save records its own backup; records from before that use the run's file.
    name = Path(chosen["backup"]).name if chosen.get("backup") else f"{post_id}-{chosen['run']}.html"
    backup = backups / site.domain / name
    result = Result("", "", url, post_id, chosen["run"], str(backup))
    if not backup.exists():  # moved to the access-controlled store (ace/vault.py): fetch it, hash-checked
        from . import vault
        try:
            vault.ensure([f"{backups.name}/{site.domain}/{name}"], backups.parent, backups.parent / vault.MANIFEST)
        except vault.VaultError as e:
            result.status, result.detail = "refused_no_backup", f"{backup} could not be restored from the vault: {e}"
            return result
    if not backup.exists():
        result.status, result.detail = "refused_no_backup", f"{backup} does not exist"
        return result
    later_saves = history[history.index(chosen) + 1:]
    previous = chosen
    for save in later_saves:  # the chain of engine saves after the chosen one must be unbroken
        if save.get("before") != previous["sha"]:
            result.status = "refused_edited_between_saves"
            result.detail = (f"the post may have been edited by someone else between the engine's saves in runs {previous['run']} and "
                             f"{save['run']}" + ("" if save.get("before") else " (that save did not record the body it replaced)")
                             + ": restoring would drop that edit; restore it by hand from WordPress revisions")
            return result
        previous = save
    wp = wp_factory(site.domain, site.user_agent)
    # The slug lookup misses on custom permalinks the fixer reached by title: fall back to the saved post ID.
    post = wp.find(url) or wp.find_by_id(post_id, url)
    if post is None:
        result.status, result.detail = "refused_not_in_wordpress", "no published post or page at this URL"
        return result
    if post["id"] != post_id:
        result.status, result.detail = "refused_post_id_mismatch", f"WordPress has post {post['id']} at this URL, the backup is of post {post_id}"
        return result
    if saves.fingerprint(post["raw"]) != history[-1]["sha"]:
        result.status = "refused_edited_since_save"
        result.detail = f"the post changed after the engine's last save (run {history[-1]['run']}): restore it by hand from WordPress revisions"
        return result
    text = backup.read_text(encoding="utf-8")
    from .fixer import _needs_disclosure
    unchanged = transform.restore_body(text)  # the backup as it was, before any disclosure is added
    restored, disclosed = transform.add_disclosure(unchanged, site.name) if _needs_disclosure(unchanged) else (unchanged, 0)
    boxes = transform.backup_box_asins(text)
    later = list(dict.fromkeys(s["run"] for s in later_saves))
    notes = [f"{len(post['raw'])} -> {len(restored)} characters"]
    if later:
        notes.append(f"also undoes the engine's later saves ({', '.join(later)})")
    editor_removed = registry is not None and _removed_by_editor(registry, url)
    withdrawn = not editor_removed and _withdrawn(registry, plan, url)
    if boxes:
        notes.append(f"the product box ({' '.join(','.join(b) for b in boxes)}) is not restored; "
                     + ("it stays out: the box registry says an editor removed it" if editor_removed
                        else f"it stays out: {WITHDRAWN}" if withdrawn else "the engine re-places it"))
    elif editor_removed:
        notes.append("the box registry says an editor removed this page's box: the engine will not put one back")
    elif withdrawn:
        notes.append(f"the engine will not put a box back: {WITHDRAWN}")
    if disclosed:
        notes.append("an Amazon affiliate disclosure is added: the restored article links Amazon and shows none")
    # The undone save placed the post's product box: the box goes too, and the engine leaves it out from now on.
    # When the restored body still holds the engine's old text box (the save upgraded it), that box stays
    # live: the registry forgets the entry instead, so the engine can upgrade it again.
    # A box the save left exactly as it was (the restored body has the same one) changes nothing here.
    live_box, old_box = transform.find_box(post["raw"]), transform.find_box(restored)
    had_box = not boxes and bool(live_box) and " ".join(live_box.split()) != " ".join(old_box.split())
    undone_box = had_box and not old_box
    text_box_back = had_box and bool(old_box)
    if undone_box and not editor_removed and not withdrawn:
        notes.append("the product box this save placed comes out; the engine will not put it back")
    elif text_box_back and not editor_removed and not withdrawn:
        notes.append("the engine's earlier text box comes back in place of this save's box; the engine may upgrade it again")
    result.detail = "; ".join(notes)
    # Judged on the backup itself too: a page that only lacks a disclosure is not something this undo changed.
    if saves.fingerprint(post["raw"]) in (saves.fingerprint(unchanged), saves.fingerprint(restored)):
        result.status = "nothing_to_restore"
        if disclosed and saves.fingerprint(post["raw"]) == saves.fingerprint(restored):
            result.detail = ("the post already matches the backup, with the Amazon affiliate disclosure it needs "
                             "(the article links Amazon), which stays")
        return result
    if not apply:
        result.status = "would_restore"
        return result
    from . import journal, locks, quiet
    if locks.write_blocked(apply, locker):  # fail closed: the undo is a live write like any other
        result.status, result.detail = "refused_no_lock_store", locks.NO_STORE_DETAIL
        return result
    lock = None
    if locker is not None:
        lock = locker.acquire(url, ["content", "links"], revision=locks.revision(post["raw"]), key=f"rollback:{post_id}")
        if not lock.ok:
            result.status, result.detail = "refused_locked", lock.detail
            return result
    journal_file = backups.parent / journal.JOURNAL
    try:
        if lock is not None and not locker.check(lock):
            result.status, result.detail = "refused_locked", "lost the lock before saving"
            return result
        eid = journal.intent(journal_file, run=f"rollback-{chosen['run']}", site=site.domain, url=url, post_id=post_id,
                             kind=post["kind"], before=locks.revision(post["raw"]), after=locks.revision(restored), op="rollback")
        try:  # an undo keeps the modified date where the AEO helper can (ace/quiet.py), and is never held for it
            keep = quiet.keeps_date(wp)
            stored = (wp.save(post["kind"], post["id"], restored) if keep is None
                      else wp.save(post["kind"], post["id"], restored, keep_modified=keep))
        except Exception as exc:  # a timeout or 5xx can still have applied: re-read before calling it failed
            from .fixer import _stored_despite
            try:
                stored = _stored_despite(wp, post, url, restored, exc)
            except Exception:
                journal.outcome(journal_file, eid, "failed", detail=type(exc).__name__)
                raise
        journal.outcome(journal_file, eid, "saved" if stored != post["raw"] else "no_effect", locks.revision(stored))
    finally:
        if lock is not None:
            locker.release(lock)
    if saves.fingerprint(stored) == saves.fingerprint(post["raw"]):
        result.status = "save_had_no_effect"
        return result
    result.status = "restored"
    saves.record(fingerprints, url, site.domain, post_id, f"rollback-{chosen['run']}", stored, today=today, before=post["raw"])
    if boxes and registry is not None:
        _forget_box(registry, url)
    elif undone_box and registry is not None:
        _box_undone(registry, url, f"rollback-{chosen['run']}")
    elif text_box_back and registry is not None:
        _forget_box(registry, url)
    ledger_path = ledger_path or backups.parent / LEDGER
    _opt_out(ledger_path, skip or backups.parent / affiliates.SKIP, url, restored, {chosen["run"], *later}, today, result,
             site=site.domain)
    _ledger(ledger_path, site.domain, url, post_id, chosen["run"], boxes, result.detail, today)
    return result


def _opt_out(ledger_path: Path, skip: Path, url: str, restored: str, runs: set[str], today: str | None, result: Result,
             site: str = "") -> None:
    """The owner undid saves that linked affiliate programs: record the page as an opt-out for each
    program the restored body no longer links. The owner undid saves that took a retired program's
    links out: record that too (RETIRED_UNDO_WHY), for each such program whose owner link the restored
    body carries again, so the weekly fix leaves those links on this page from now on."""
    if ledger is None:
        return
    try:
        rows = ledger.load(ledger_path)
        names = affiliates.engine_linked(rows, url, runs)
        unlinked = affiliates.engine_unlinked(rows, url, runs)
        # strict: with programs.yaml unreadable (a typo) or missing, nothing would look linked and every
        # program would be opted out for good; leave the opt-outs alone instead (the restore stands)
        programs = affiliates.default_programs() if names or unlinked else []
        if (names or unlinked) and not programs:
            raise affiliates.ProgramError(["no affiliate programs loaded"])
        gone = [n for n in sorted(names) if n not in affiliates.linked_names(restored, programs)]
        if gone:
            affiliates.add_skip(skip, url, gone, "rolled back", day=today)
            result.detail += f"; affiliate links to {', '.join(gone)} will not be added again"
        if unlinked:
            back = {p.name for p in affiliates.unlink_retired(restored, programs, site)[1]}
            kept = [n for n in sorted(unlinked) if n in back]
            if kept:
                affiliates.add_skip(skip, url, kept, affiliates.RETIRED_UNDO_WHY, day=today)
                result.detail += f"; links to retired {', '.join(kept)} will not be taken out again"
    except Exception as exc:  # the restore is done; an opt-out problem must not hide that
        print(f"rollback saved, but {skip} could not be updated: {exc}")


def _removed_by_editor(registry: Path, url: str) -> bool:
    return any(norm_url(k) == norm_url(url) and v.get("removed_by_editor") for k, v in products.load_registry(registry).items())


WITHDRAWN = ("the reviewed plan withdrew this page's box (remove-box) and the engine never places it again; "
             "to have one placed, set the page's entry in data/products/plan.json back to box: true (no withdrawn) "
             "and delete the page's entry in data/products/boxes.json (it carries withdrawn_by_plan)")


def _withdrawn(registry: Path | None, plan: Path, url: str) -> bool:
    """The page's box was taken down for good by the plan (ace withdraw / remove-box)."""
    if registry is not None and any(norm_url(k) == norm_url(url) and v.get("withdrawn_by_plan")
                                    for k, v in products.load_registry(registry).items()):
        return True
    try:
        entries = products.load_plan(plan)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):  # an unreadable plan must not block an undo
        return False
    return any(norm_url(k) == norm_url(url) and e.withdrawn for k, e in entries.items())


def _forget_box(registry: Path, url: str) -> None:
    """Take the URL out of the box registry, so the engine treats the page as one to box afresh.
    An entry flagged removed_by_editor or withdrawn_by_plan stays: those flags are what keep the
    engine from re-inserting a box an editor deleted or the plan withdrew."""
    from .fixer import locked
    with locked(registry):
        reg = products.load_registry(registry)
        keys = [k for k in reg if norm_url(k) == norm_url(url)
                and not reg[k].get("removed_by_editor") and not reg[k].get("withdrawn_by_plan")]
        for k in keys:
            del reg[k]
        if keys:
            products.save_registry(reg, registry)


def _box_undone(registry: Path, url: str, run: str) -> None:
    """The owner undid the save that placed the page's box: flag the entry removed_by_editor, so the
    dashboard and refresh-boxes stop treating it as live and the engine never puts it back."""
    from .fixer import locked
    with locked(registry):
        reg = products.load_registry(registry)
        keys = [k for k in reg if norm_url(k) == norm_url(url)]
        changed = False
        if keys:
            for k in keys:
                if not reg[k].get("removed_by_editor"):
                    reg[k]["removed_by_editor"] = run
                    changed = True
        else:
            site = norm_url(url).split("/", 1)[0]
            reg[url] = {"site": site, "post_id": 0, "run": run, "placed": "", "checked": "", "asins": [],
                        "sources": [], "removed_by_editor": run}
            changed = True
        if changed:
            products.save_registry(reg, registry)


def _ledger(path: Path, site: str, url: str, post_id: int, run: str, boxes, detail: str, today: str | None) -> None:
    if ledger is None:
        return
    row = {"date": today or datetime.now(timezone.utc).date().isoformat(), "site": site, "url": url,
           "post_id": post_id, "change": "rollback", "asins": " ".join(a for b in boxes for a in b),
           "run": run, "detail": detail}
    try:
        ledger.record(path, [row])
    except Exception as exc:  # the restore is done; a ledger problem must not hide that
        print(f"rollback saved, but the edit ledger could not be written: {exc}")
