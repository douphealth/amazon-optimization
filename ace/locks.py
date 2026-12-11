"""Atomic, shared URL + scope locks for every engine that writes to the portfolio's WordPress sites.

Why: ACE, the AEO engine and the Index Engine save the same posts (48% of AEO's saves landed 0-3
days after ACE's, docs/coordination.md in aeo-optimization). Leases in data/evidence/leases/ are
published after the fact, once a week; nothing stopped two engines from reading a post, changing
it and saving it in the same minutes, the later save dropping the earlier one's change.

Protocol (one record per URL, compare-and-swap on the record's version):

    {"url": "...", "fence": 41,
     "holders": [{"engine": "ace", "scopes": ["content", "links"], "token": 41, "key": "<idempotency key>",
                  "revision": "<sha1 of the post body the holder read>", "acquired": "...Z", "expires": "...Z"}]}

- acquire(url, scopes, revision, key): read the record; when an unexpired holder shares a scope,
  refuse (and say who holds it). Otherwise add a holder with token fence+1 (holders of other scopes
  stay: one engine may change the title while another holds the body), conditional on the version
  read: of two engines racing, exactly one write succeeds; the other re-reads and sees the winner.
  A crashed holder never blocks a page for long: its lock expires after `ttl` and is dropped.
- The token is a fencing token: it only grows for a URL. A writer checks, immediately before its
  save, that it still holds that token (`check`), and records the token with the save. WordPress
  itself cannot reject a stale token, so the remaining window is the time between `check` and the
  save; the revision check below closes the rest.
- revision: the hash of the post body the holder read. Before saving, the holder re-reads the post
  and saves only if the body still has that hash (ace/fixer.py), so a change made by someone who
  does not take locks (a person in wp-admin, a plugin) is never overwritten.
- key: an idempotency key (ACE: "<run>:<post id>"). Acquiring again with the same key, e.g. a retried
  step, returns the same token instead of failing against itself.
- release(lock): clears the holder only if the token still matches.

Stores (ACE_LOCKS_URL):
- github://<owner>/<repo>@<branch>: the GitHub contents API, one file per URL under locks/; its blob
  sha is the version (a PUT with a stale sha fails with 409, a create of an existing file with 422).
  Any engine with a token that can write that branch can take part: GitHub Actions (GITHUB_TOKEN for
  this repository), the Index Engine's PC (a fine-grained token), the AEO engine (a token secret).
- file:///<dir>: one host only (tests, a single machine): O_EXCL guard file + atomic rename.
Without ACE_LOCKS_URL, ACE makes no live write (fail closed, held_no_lock_store): dry runs and reads go
on. ACE_ALLOW_UNLOCKED_WRITES=1 lifts that for a single operator on one machine who knows nothing else
writes meanwhile; it is never set in the workflows. The workflows default to github://<this repo>@ace-locks
with their own token, so the store works without an owner secret; ACE_LOCKS_URL/ACE_LOCKS_TOKEN replace it
when other engines share one store.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import norm_url

TTL_MINUTES = 30
CAS_TRIES = 5


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(t: datetime) -> str:
    return t.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse(s: str) -> datetime:
    return datetime.fromisoformat(str(s).replace("Z", "+00:00"))


def key_for(url: str) -> str:
    """The record's name: domain + a hash of the normalised URL (http/https/www/trailing slash merged)."""
    n = norm_url(url)
    return f"{n.split('/', 1)[0]}/{hashlib.sha1(n.encode()).hexdigest()[:20]}.json"


def revision(body: str) -> str:
    return hashlib.sha1(body.encode("utf-8")).hexdigest()


# ---------- stores: read(key) -> (record | None, version); write(key, record, version) -> bool ----------

class FileCAS:
    def __init__(self, root: Path):
        self.root = Path(root)

    def read(self, key: str):
        path = self.root / key
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            return None, None
        return json.loads(raw), hashlib.sha1(raw).hexdigest()

    GUARD_TTL = 60  # seconds after which a crashed process's .guard file is treated as stale

    def write(self, key: str, record: dict, version) -> bool:
        path = self.root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        guard = path.with_name(path.name + ".guard")
        try:
            fd = os.open(guard, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                if time.time() - guard.stat().st_mtime > self.GUARD_TTL:
                    guard.unlink(missing_ok=True)
                    fd = os.open(guard, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                else:
                    return False
            except OSError:
                return False
        try:
            current = hashlib.sha1(path.read_bytes()).hexdigest() if path.exists() else None
            if current != version:
                return False
            tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(record, sort_keys=True), encoding="utf-8")
            tmp.replace(path)
            return True
        finally:
            os.close(fd)
            guard.unlink(missing_ok=True)


class GitHubCAS:
    API = "https://api.github.com"

    def __init__(self, repo: str, branch: str, token: str | None = None, session=None):
        import requests
        self.repo, self.branch = repo, branch
        self.session = session or requests.Session()
        token = token or os.environ.get("ACE_LOCKS_TOKEN") or os.environ.get("GITHUB_TOKEN", "")
        if token:
            self.session.headers["Authorization"] = f"Bearer {token}"
        self.session.headers["Accept"] = "application/vnd.github+json"

    def _url(self, key: str) -> str:
        return f"{self.API}/repos/{self.repo}/contents/locks/{key}"

    def read(self, key: str):
        r = self.session.get(self._url(key), params={"ref": self.branch}, timeout=20)
        if r.status_code == 404:
            return None, None
        r.raise_for_status()
        body = r.json()
        return json.loads(base64.b64decode(body["content"])), body["sha"]

    def _missing_branch(self, r) -> bool:
        try:
            msg = str(r.json().get("message", ""))
        except ValueError:
            return False
        return "branch" in msg.lower() and ("not found" in msg.lower() or "does not exist" in msg.lower())

    def _create_branch(self) -> bool:
        """Create the lock branch from the default branch's head (the first lock in a new store)."""
        repo = self.session.get(f"{self.API}/repos/{self.repo}", timeout=20)
        repo.raise_for_status()
        default = repo.json()["default_branch"]
        head = self.session.get(f"{self.API}/repos/{self.repo}/git/ref/heads/{default}", timeout=20)
        head.raise_for_status()
        r = self.session.post(f"{self.API}/repos/{self.repo}/git/refs", timeout=20,
                              json={"ref": f"refs/heads/{self.branch}", "sha": head.json()["object"]["sha"]})
        return r.status_code in (201, 422)  # 422: another run created it meanwhile

    def write(self, key: str, record: dict, version) -> bool:
        payload = {"message": f"lock {record.get('url', key)} fence {record.get('fence')}", "branch": self.branch,
                   "content": base64.b64encode(json.dumps(record, sort_keys=True).encode()).decode()}
        if version:
            payload["sha"] = version
        r = self.session.put(self._url(key), json=payload, timeout=20)
        if r.status_code in (404, 422) and not version and self._missing_branch(r) and self._create_branch():
            r = self.session.put(self._url(key), json=payload, timeout=20)  # first lock ever: the branch now exists
        if r.status_code in (409, 422):  # stale sha, or created by someone else meanwhile
            return False
        r.raise_for_status()
        return True


HELD_NO_STORE = "held_no_lock_store"
NO_STORE_DETAIL = ("no lock store (ACE_LOCKS_URL is unset): live writes are held; set it, or "
                   "ACE_ALLOW_UNLOCKED_WRITES=1 for a single-operator run")


def unlocked_writes_allowed() -> bool:
    return os.environ.get("ACE_ALLOW_UNLOCKED_WRITES", "").strip().lower() in ("1", "true", "yes")


def locker_from(url: str | None = None):
    """The Locker for ACE_LOCKS_URL, or None when it is unset."""
    store = store_from(url)
    return Locker(store) if store is not None else None


def write_blocked(apply: bool, locker) -> bool:
    """True when a live write must be held: apply mode, no lock store, and no explicit override."""
    return bool(apply) and locker is None and not unlocked_writes_allowed()


def store_from(url: str | None = None):
    url = url if url is not None else os.environ.get("ACE_LOCKS_URL", "")
    if not url:
        return None
    if url.startswith("file://"):
        raw = url[7:]
        if len(raw) >= 3 and raw[0].isalpha() and raw[1] == ":" and raw[2] in ("/", "\\"):
            return FileCAS(Path(raw))
        from urllib.parse import urlsplit
        from urllib.request import url2pathname
        return FileCAS(Path(url2pathname(urlsplit(url).path)))
    if url.startswith("github://"):
        repo, _, branch = url[9:].partition("@")
        return GitHubCAS(repo, branch or "locks")
    raise ValueError("ACE_LOCKS_URL must start with github:// or file://")


# ---------- the protocol ----------

@dataclass
class Lock:
    ok: bool
    url: str
    token: int = 0
    scopes: list = field(default_factory=list)
    key: str = ""
    revision: str = ""
    detail: str = ""


class Locker:
    def __init__(self, store, engine: str = "ace", ttl_minutes: int = TTL_MINUTES, now=_now, sleep=time.sleep):
        self.store, self.engine, self.ttl = store, engine, timedelta(minutes=ttl_minutes)
        self.now, self.sleep = now, sleep

    def _live(self, holder: dict | None) -> bool:
        try:
            return bool(holder) and _parse(holder["expires"]) > self.now()
        except (KeyError, ValueError):
            return False

    def acquire(self, url: str, scopes: list[str], revision: str = "", key: str = "") -> Lock:
        k = key_for(url)
        for attempt in range(CAS_TRIES):
            try:
                record, version = self.store.read(k)
            except Exception as exc:  # the store is down: no lock, so no write (fail closed)
                return Lock(False, url, detail=f"lock store unreachable: {type(exc).__name__}")
            record = record or {"url": url, "fence": 0, "holders": []}
            live = [h for h in record.get("holders") or [] if self._live(h)]
            for h in live:
                if h.get("engine") == self.engine and key and h.get("key") == key:
                    return Lock(True, url, h["token"], h.get("scopes", []), key, h.get("revision", ""),
                                "already held (same idempotency key)")
            clash = next((h for h in live if set(h.get("scopes") or []) & set(scopes)), None)
            if clash:
                return Lock(False, url, detail=f"locked by {clash.get('engine')} until {clash.get('expires')} "
                                               f"({', '.join(clash.get('scopes') or [])}, token {clash.get('token')})")
            now = self.now()
            fence = int(record.get("fence") or 0) + 1
            holder = {"engine": self.engine, "scopes": sorted(scopes), "token": fence, "key": key,
                      "revision": revision, "acquired": _iso(now), "expires": _iso(now + self.ttl)}
            new = {"url": url, "fence": fence, "holders": live + [holder]}
            try:
                if self.store.write(k, new, version):
                    return Lock(True, url, fence, sorted(scopes), key, revision)
            except Exception as exc:
                return Lock(False, url, detail=f"lock store unreachable: {type(exc).__name__}")
            self.sleep(0.2 * (attempt + 1))  # lost the race: re-read and see who won
        return Lock(False, url, detail="lost every compare-and-swap attempt")

    def check(self, lock: Lock) -> bool:
        """True while `lock` is still a live holder of the record (its token is there and unexpired)."""
        try:
            record, _ = self.store.read(key_for(lock.url))
        except Exception:
            return False
        return any(self._live(h) and h.get("token") == lock.token and h.get("engine") == self.engine
                   for h in (record or {}).get("holders") or [])

    def release(self, lock: Lock) -> bool:
        if not lock.ok:
            return False
        k = key_for(lock.url)
        for attempt in range(CAS_TRIES):
            try:
                record, version = self.store.read(k)
            except Exception:
                return False
            holders = (record or {}).get("holders") or []
            if not any(h.get("token") == lock.token for h in holders):
                return False  # expired and dropped by someone else: nothing of ours to release
            kept = [h for h in holders if h.get("token") != lock.token and self._live(h)]
            try:
                if self.store.write(k, {**record, "holders": kept}, version):
                    return True
            except Exception:
                return False
            self.sleep(0.2 * (attempt + 1))
        return False
