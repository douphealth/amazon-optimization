"""P0-D (Dec 11): live writes fail closed without the shared lock store, a newer edit that lands between
the re-read and the save is put back (proven from WordPress revisions), every write is journaled
(intent before, outcome after), and an intent left without an outcome is reconciled by the next run."""
import base64
import json

import pytest
import requests

from ace import fixer, journal, locks, rollback, saves, seocopy
from ace.config import Config, Site
from ace.page import Page
from ace.score import Row

DOMAIN = "example.com"
SITE = Site(domain=DOMAIN, name="Ex")
CFG = Config("papalex", "www.amazon.com", [SITE], auto_fix=["rel"])
URL = f"https://{DOMAIN}/rel/"
BODY = '<p>See <a href="https://www.amazon.com/dp/B0TEST0001?tag=papalex-20">this</a>.</p>' + "<p>" + "w " * 60 + "</p>"
HUMAN = BODY + "<p>a sentence the owner added in wp-admin</p>"


class RevWP:
    """A post with WordPress-like revisions (newest first). `human_during_save`: someone saves between
    the fixer's re-read and its save, so our save lands on top of their edit. `fail_save`: the save
    raises after (applied=True) or without (applied=False) changing the post."""

    def __init__(self, raw=BODY, revisions=None, human_during_save=False, fail_save=None):
        self.raw, self.saved, self.reads = raw, [], 0
        self.revs = [{"id": 1, "raw": raw}] if revisions is None else revisions
        self.human_during_save, self.fail_save = human_during_save, fail_save

    def _post(self, url):
        return {"kind": "posts", "id": 5, "link": url, "modified": "", "raw": self.raw}

    def find(self, url, title=""):
        self.reads += 1
        return self._post(url)

    def find_by_id(self, post_id, url, kind=None):
        self.reads += 1
        return self._post(url)

    def _store(self, content):
        self.raw = content
        self.revs.insert(0, {"id": len(self.revs) + 1, "raw": content})

    def save(self, kind, post_id, content):
        if self.human_during_save:
            self.human_during_save = False
            self._store(HUMAN)
        self.saved.append(content)
        if self.fail_save is not None:
            applied, self.fail_save = self.fail_save, None
            if applied:
                self._store(content)
            raise requests.Timeout("read timed out")
        self._store(content)
        return content

    def revisions(self, kind, post_id, per_page=5):
        return [dict(r) for r in self.revs[:per_page]]


def _row():
    return Row(site=SITE, page=Page(url=URL, status=200, h1="T"), gsc=None, issues=["missing_rel_sponsored"])


def _run(tmp_path, wp, name="r", apply=True, locker=None):
    [a] = fixer.run(CFG, [_row()], tmp_path / name, apply=apply, programs=[], wp_factory=lambda d, ua: wp, leases={},
                    locker=locker, verify=lambda u, s: Page(url=u, status=200), log=lambda *a: None,
                    backups=tmp_path / "backups")
    return a


def _journal(tmp_path):
    return journal.load(tmp_path / "data" / "write-journal.jsonl")


# ---------- fail closed without the lock store ----------

def test_no_lock_store_holds_every_live_write_but_dry_runs_go_on(tmp_path, monkeypatch):
    monkeypatch.delenv("ACE_ALLOW_UNLOCKED_WRITES")
    wp = RevWP()
    a = _run(tmp_path, wp)
    assert a.status == locks.HELD_NO_STORE and wp.saved == [] and "ACE_LOCKS_URL" in a.detail
    assert _journal(tmp_path) == []                                   # nothing was attempted
    assert _run(tmp_path, RevWP(), "dry", apply=False).status == "would_change"   # read-only degradation


def test_the_override_and_a_configured_store_both_allow_the_write(tmp_path, monkeypatch):
    monkeypatch.delenv("ACE_ALLOW_UNLOCKED_WRITES")
    monkeypatch.setenv("ACE_LOCKS_URL", (tmp_path / "locks").as_uri())
    wp = RevWP()
    a = _run(tmp_path, wp, locker=locks.locker_from())
    assert len(wp.saved) == 1 and "lock token 1" in a.detail and a.status != locks.HELD_NO_STORE
    assert locks.write_blocked(True, None) and not locks.write_blocked(False, None)
    monkeypatch.setenv("ACE_ALLOW_UNLOCKED_WRITES", "1")
    assert not locks.write_blocked(True, None)


def test_rollback_and_seo_copy_refuse_without_the_lock_store(tmp_path, monkeypatch):
    monkeypatch.delenv("ACE_ALLOW_UNLOCKED_WRITES")
    # rollback: a recorded save and its backup, so the only reason left to refuse is the lock store
    cfg = Config("papalex", "www.amazon.com", [SITE])
    (tmp_path / "backups" / DOMAIN).mkdir(parents=True)
    (tmp_path / "backups" / DOMAIN / "5-r1.html").write_text(BODY, encoding="utf-8")
    fp = tmp_path / "data" / "fp.json"
    saves.record(fp, URL, DOMAIN, 5, "r1", HUMAN, str(tmp_path / "backups" / DOMAIN / "5-r1.html"), before=BODY)
    wp = RevWP(raw=HUMAN)
    r = rollback.rollback(cfg, URL, apply=True, backups=tmp_path / "backups", fingerprints=fp,
                          wp_factory=lambda d, ua: wp, ledger_path=tmp_path / "data" / "edits.csv")
    assert r.status == "refused_no_lock_store" and r.refused and wp.saved == []
    # seo-copy rollback: a backup exists; the write is still held
    seo = tmp_path / "seo"
    (seo / DOMAIN).mkdir(parents=True)
    (seo / DOMAIN / "5-seo-2026-12-01.json").write_text(json.dumps({"url": URL, "kind": "posts", "post_id": 5,
                                                                    "meta": {"_yoast_wpseo_title": "x"}}))
    res = seocopy.rollback(cfg, URL, apply=True, backups=seo,
                           wp_factory=lambda d: pytest.fail("no WordPress client for a held write"))
    assert res.status == locks.HELD_NO_STORE


# ---------- the write boundary: an edit that lands between the re-read and the save ----------

def test_a_human_edit_between_reread_and_save_is_put_back_and_journaled(tmp_path):
    wp = RevWP(human_during_save=True)
    a = _run(tmp_path, wp)
    assert a.status == fixer.CONCURRENT_EDIT_RESTORED
    assert wp.raw == HUMAN                                   # the owner's edit is live again; ours waits for next run
    outcomes = [r for r in _journal(tmp_path) if r["type"] == "outcome"]
    assert [o["status"] for o in outcomes] == ["restored_concurrent_edit"]
    assert outcomes[0]["stored"] == locks.revision(HUMAN)


@pytest.mark.parametrize("revs,expected", [
    ([], None),                                                        # revisions off: no proof, nothing restored
    ([{"raw": "ours"}, {"raw": "base"}], None),                        # the save followed what it read
    ([{"raw": "theirs"}, {"raw": "ours"}, {"raw": "base"}], None),     # someone saved after us: theirs stands
    ([{"raw": "ours"}, {"raw": "theirs"}], None),                      # the base is not there: order unproven
    ([{"raw": "ours"}, {"raw": "theirs"}, {"raw": "base"}], "theirs"),
    ([{"raw": "ours"}, {"raw": "t2"}, {"raw": "t1"}, {"raw": "base"}], "t2"),   # the newest of several
])
def test_intervening_edit_needs_the_order_base_then_theirs_then_ours(revs, expected):
    assert fixer.intervening_edit(revs, "base", "ours") == expected


def test_a_normal_save_is_journaled_intent_then_outcome(tmp_path):
    wp = RevWP()
    _run(tmp_path, wp)
    lines = _journal(tmp_path)
    assert [r["type"] for r in lines] == ["intent", "outcome"] and lines[1]["status"] == "saved"
    assert lines[0]["before"] == locks.revision(BODY) and lines[0]["after"] == locks.revision(wp.raw)
    assert lines[0]["id"] == lines[1]["id"] and journal.pending(tmp_path / "data" / "write-journal.jsonl") == []


# ---------- a lost response ----------

def test_a_lost_response_after_the_save_applied_counts_as_saved(tmp_path):
    wp = RevWP(fail_save=True)
    a = _run(tmp_path, wp)
    assert a.status not in ("error",) and wp.raw != BODY
    assert [r.get("status") for r in _journal(tmp_path) if r["type"] == "outcome"] == ["saved"]


def test_a_lost_response_that_did_not_apply_is_an_error_with_a_failed_outcome(tmp_path):
    wp = RevWP(fail_save=False)
    a = _run(tmp_path, wp)
    assert a.status == "error" and wp.raw == BODY
    assert [r.get("status") for r in _journal(tmp_path) if r["type"] == "outcome"] == ["failed"]


# ---------- reconciliation of an intent a killed run left behind ----------

def _orphan(tmp_path, after):
    journal.intent(tmp_path / "data" / "write-journal.jsonl", run="killed", site=DOMAIN, url=URL, post_id=5,
                   kind="posts", before=locks.revision(BODY), after=after)


def test_an_orphaned_intent_that_landed_is_reconciled_as_applied(tmp_path):
    _orphan(tmp_path, locks.revision(BODY))   # the post now holds exactly what the killed run sent
    _run(tmp_path, RevWP())
    out = [r for r in _journal(tmp_path) if r["type"] == "outcome"]
    assert out[0]["status"] == "applied_reconciled"


def test_an_orphaned_intent_on_a_post_that_diverged_holds_that_post_this_run(tmp_path):
    _orphan(tmp_path, "f" * 40)
    wp = RevWP(raw=HUMAN)                      # neither the before nor the after body: someone else changed it
    a = _run(tmp_path, wp)
    assert a.status == fixer.JOURNAL_HELD and wp.saved == []
    assert [r["status"] for r in _journal(tmp_path) if r["type"] == "outcome"] == ["diverged_reconciled"]
    assert _run(tmp_path, wp, "next").status != fixer.JOURNAL_HELD   # resolved: the next run goes on


def test_an_unreadable_post_keeps_its_intent_pending(tmp_path):
    _orphan(tmp_path, "f" * 40)

    class Down(RevWP):
        def find_by_id(self, *a, **k):
            raise requests.ConnectionError("down")
    a = _run(tmp_path, Down())
    assert a.status == fixer.JOURNAL_HELD
    assert len(journal.pending(tmp_path / "data" / "write-journal.jsonl")) == 1


def test_a_torn_journal_line_is_skipped(tmp_path):
    path = tmp_path / "j.jsonl"
    eid = journal.intent(path, run="r", site=DOMAIN, url=URL, post_id=5, kind="posts", before="a", after="b")
    with open(path, "a") as f:
        f.write('{"id": "torn')
    assert [r["id"] for r in journal.pending(path)] == [eid]


# ---------- the default store in the workflows: GitHub, branch created on first use ----------

class BranchlessGitHub:
    """Contents API on a repository whose lock branch does not exist yet."""
    def __init__(self):
        self.files, self.headers, self.branches, self.n = {}, {}, {"main"}, 0

    def _r(self, code, body=None):
        return type("R", (), {"status_code": code, "json": lambda s: body or {},
                              "raise_for_status": lambda s: None if code < 400 else (_ for _ in ()).throw(RuntimeError(code))})()

    def get(self, url, params=None, timeout=None):
        if url.endswith("/repos/o/r"):
            return self._r(200, {"default_branch": "main"})
        if url.endswith("/git/ref/heads/main"):
            return self._r(200, {"object": {"sha": "abc"}})
        if (params or {}).get("ref") not in self.branches or url not in self.files:
            return self._r(404, {"message": "Not Found"})
        body, sha = self.files[url]
        return self._r(200, {"content": base64.b64encode(body).decode(), "sha": sha})

    def post(self, url, json=None, timeout=None):
        assert url.endswith("/git/refs") and json["ref"] == "refs/heads/ace-locks" and json["sha"] == "abc"
        self.branches.add("ace-locks")
        return self._r(201)

    def put(self, url, json=None, timeout=None):
        if json["branch"] not in self.branches:
            return self._r(404, {"message": "Branch ace-locks not found"})
        self.n += 1
        self.files[url] = (base64.b64decode(json["content"]), f"sha{self.n}")
        return self._r(201)


def test_the_first_lock_creates_the_lock_branch(tmp_path):
    gh = BranchlessGitHub()
    lk = locks.Locker(locks.GitHubCAS("o/r", "ace-locks", token="x", session=gh), sleep=lambda s: None)
    lock = lk.acquire(URL, ["content"])
    assert lock.ok and "ace-locks" in gh.branches and lk.check(lock)


def test_every_workflow_write_step_has_a_lock_store_by_default():
    from pathlib import Path

    import yaml
    for wf in ("daily-boxes.yml", "weekly-audit.yml", "control.yml"):
        doc = yaml.safe_load(Path(".github/workflows", wf).read_text())
        for job in doc["jobs"].values():
            for step in job.get("steps", []):
                run = step.get("run") or ""
                if "--apply" in run and any(c in run for c in ("ace fix", "refresh-boxes", "rollback", "seo-copy", "heal",
                                                               "withdraw", "control")):
                    env = step.get("env") or {}
                    assert "github://" in env.get("ACE_LOCKS_URL", ""), (wf, step.get("name"))
                    assert "github.token" in env.get("ACE_LOCKS_TOKEN", ""), (wf, step.get("name"))
                    assert "ACE_ALLOW_UNLOCKED_WRITES" not in env, (wf, step.get("name"))
