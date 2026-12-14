"""Access-controlled storage for backups and private analytics (the migration's first half).

The repository is public. backups/ (each post body before an engine save, theme and snippet copies)
and the analytics pulls (data/gsc, data/ga4, data/bing, data/evidence, data/lift.json,
data/edits.csv, reports/) are the owner's private business data. This module:

1. copies them to an access-controlled object store, content-addressed (objects/<sha256>), written
   create-only so a stored copy never changes;
2. records what is there in data/vault/manifest.json (path, sha256, size, uploaded, verified): paths
   and hashes only, no content;
3. proves each copy restores byte for byte (`verify` downloads it and compares the sha256);
4. lets `ace rollback` and `ace seo-copy --rollback` fetch a backup that is no longer in the checkout
   (`ensure`), checked against the manifest's hash before use.

Nothing here deletes a tracked file or rewrites history: `untrack_plan` lists the files whose
verified copy matches the checkout, and the owner decides when they leave it (and whether to purge
history or flip the repository private, which only the owner may authorize).

Store (ACE_VAULT_URL):
- gs://<bucket>[/<prefix>]: Google Cloud Storage JSON API with a service account (ACE_VAULT_SA_JSON,
  else GSC_SERVICE_ACCOUNT_JSON); the bucket should use uniform bucket-level access with public
  access prevention enforced.
- file:///<path>: a local or mounted folder (tests, an offline copy).
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit
from urllib.request import url2pathname

MANIFEST = Path("data/vault/manifest.json")
PRIVATE = ("backups/*", "data/gsc/*", "data/ga4/*", "data/bing/*", "data/evidence/*",
           "data/lift.json", "data/edits.csv", "reports/*", "data/experiments/results.json", "data/associates/summary.json", "data/search-health.json",
           "data/monetization-gaps.json", "data/seo/drafts.csv")
RETRIES = 3


class VaultError(RuntimeError):
    pass


# ---------- stores ----------

class FileStore:
    def __init__(self, root: Path):
        self.root = Path(root)

    def put(self, key: str, body: bytes) -> bool:
        """Create-only: False when the object already exists (content-addressed, so it is the same)."""
        path = self.root / key
        if path.exists():
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        tmp.write_bytes(body)
        tmp.replace(path)
        return True

    def get(self, key: str) -> bytes | None:
        path = self.root / key
        return path.read_bytes() if path.exists() else None


class GCSStore:
    API = "https://storage.googleapis.com"

    def __init__(self, bucket: str, prefix: str = "", session=None):
        self.bucket, self.prefix = bucket, prefix.strip("/")
        self.session = session or _gcs_session()
        self._privacy_checked = False

    def assert_private(self) -> None:
        if self._privacy_checked:
            return
        response = self._call("GET", f"{self.API}/storage/v1/b/{self.bucket}",
                              params={"fields": "iamConfiguration"})
        if response.status_code != 200:
            raise VaultError("Cannot verify vault bucket privacy; upload refused")
        iam = response.json().get("iamConfiguration") or {}
        if iam.get("publicAccessPrevention") != "enforced" or not (iam.get("uniformBucketLevelAccess") or {}).get("enabled"):
            raise VaultError("Vault requires enforced public access prevention and uniform bucket-level access")
        self._privacy_checked = True

    def _name(self, key: str) -> str:
        return f"{self.prefix}/{key}" if self.prefix else key

    def _call(self, method: str, url: str, **kw):
        import requests
        last_exc: Exception | None = None
        for attempt in range(RETRIES):
            try:
                r = self.session.request(method, url, timeout=60, **kw)
                if r.status_code not in (429, 500, 502, 503, 504):
                    return r
                last_exc = VaultError(f"{method} {url}: HTTP {r.status_code}")
            except requests.RequestException as exc:
                last_exc = VaultError(f"{method} {url}: {exc}")
            if attempt < RETRIES - 1:
                time.sleep(2 ** attempt)
        if last_exc:
            raise last_exc
        return r

    def put(self, key: str, body: bytes) -> bool:
        self.assert_private()
        r = self._call("POST", f"{self.API}/upload/storage/v1/b/{self.bucket}/o",
                       params={"uploadType": "media", "name": self._name(key), "ifGenerationMatch": "0"},
                       data=body, headers={"Content-Type": "application/octet-stream"})
        if r.status_code == 412:  # already there: create-only keeps the first copy
            return False
        if r.status_code >= 300:
            raise VaultError(f"upload {key}: HTTP {r.status_code}")
        return True

    def get(self, key: str) -> bytes | None:
        r = self._call("GET", f"{self.API}/storage/v1/b/{self.bucket}/o/{quote(self._name(key), safe='')}",
                       params={"alt": "media"})
        if r.status_code == 404:
            return None
        if r.status_code >= 300:
            raise VaultError(f"download {key}: HTTP {r.status_code}")
        return r.content


def _gcs_session():
    from google.oauth2 import service_account
    from google.auth.transport.requests import AuthorizedSession
    raw = os.environ.get("ACE_VAULT_SA_JSON") or os.environ.get("GSC_SERVICE_ACCOUNT_JSON")
    if not raw:
        raise VaultError("no service account: set ACE_VAULT_SA_JSON (or GSC_SERVICE_ACCOUNT_JSON)")
    info = json.loads(Path(raw).read_text() if not raw.lstrip().startswith("{") else raw)
    creds = service_account.Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/devstorage.read_write"])
    return AuthorizedSession(creds)


def store_from(url: str | None = None):
    """The store ACE_VAULT_URL names, or None when none is configured."""
    url = url if url is not None else os.environ.get("ACE_VAULT_URL", "")
    if not url:
        return None
    if url.startswith("gs://"):
        bucket, _, prefix = url[5:].partition("/")
        return GCSStore(bucket, prefix)
    if url.startswith("file://"):
        raw = url[7:]
        if len(raw) >= 3 and raw[0].isalpha() and raw[1] == ":" and raw[2] in ("/", "\\"):
            return FileStore(Path(raw))
        return FileStore(Path(url2pathname(urlsplit(url).path)))
    raise VaultError(f"ACE_VAULT_URL must start with gs:// or file:// (got {url.split(':', 1)[0]}:)")


# ---------- manifest ----------

def sha256(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def object_key(digest: str) -> str:
    return f"objects/{digest[:2]}/{digest}"


def load(path: Path = MANIFEST) -> dict:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) and isinstance(doc.get("files"), dict) else {"files": {}}
    except (OSError, ValueError):
        return {"files": {}}


def write(doc: dict, path: Path = MANIFEST) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc["files"] = dict(sorted(doc["files"].items()))
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    tmp.replace(path)


def private(rel: str, patterns=PRIVATE) -> bool:
    return any(fnmatch.fnmatch(rel, p) for p in patterns)


def collect(root: Path = Path("."), patterns=PRIVATE) -> list[str]:
    """Private files present on disk in the checkout (tracked AND newly created untracked ones,
    excluding temp/lock files), so `vault push` before `git add` never skips fresh backups."""
    root = Path(root)
    names: set[str] = set()
    # Walk only top-level roots mentioned in patterns to stay fast and avoid scanning .git/.venv.
    roots = {p.split("/", 1)[0] for p in patterns}
    for top in sorted(roots):
        target = root / top
        if target.is_file():
            names.add(top)
        elif target.is_dir():
            for p in target.rglob("*"):
                if p.is_file() and not p.name.endswith((".tmp", ".part", ".lock")):
                    names.add(p.relative_to(root).as_posix())
    return sorted(n for n in names if private(n, patterns) and (root / n).is_file())


# ---------- push / verify / restore ----------

@dataclass
class Report:
    uploaded: int = 0
    present: int = 0          # already in the store with the same hash (idempotent re-run)
    verified: int = 0
    failed: list = field(default_factory=list)

    def line(self) -> str:
        s = f"vault: {self.uploaded} uploaded, {self.present} already stored, {self.verified} verified"
        return s + (f", {len(self.failed)} FAILED: " + "; ".join(self.failed[:5]) if self.failed else "")


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def push(store, root: Path = Path("."), manifest: Path = MANIFEST, paths: list[str] | None = None) -> Report:
    """Copy each private file to the store (skipping ones whose current hash is already stored)."""
    root, doc, rep = Path(root), load(manifest), Report()
    for rel in paths if paths is not None else collect(root):
        target = (root / rel).resolve()
        if Path(rel).is_absolute() or ".." in Path(rel).parts or not target.is_relative_to(root.resolve()):
            rep.failed.append("Unsafe vault source path")
            continue
        body = target.read_bytes()
        digest = sha256(body)
        entry = doc["files"].get(rel) or {}
        if entry.get("sha256") == digest and entry.get("uploaded"):
            rep.present += 1
            continue
        try:
            created = store.put(object_key(digest), body)
        except VaultError as e:
            rep.failed.append(str(e))
            continue
        rep.uploaded += created
        rep.present += not created
        doc["files"][rel] = {"sha256": digest, "size": len(body), "uploaded": _now(), "verified": None}
    write(doc, manifest)
    return rep


def verify(store, manifest: Path = MANIFEST, paths: list[str] | None = None,
           only_unverified: bool = False, workers: int = 8) -> Report:
    """Download recorded copies and check their sha256: restore is proven before anything leaves the checkout.
    With `only_unverified=True`, entries already verified in the manifest are skipped (fast weekly runs)."""
    doc, rep = load(manifest), Report()
    targets = paths if paths is not None else list(doc["files"])
    todo = []
    for rel in targets:
        entry = doc["files"].get(rel)
        if not entry:
            rep.failed.append(f"{rel}: not in the manifest")
            continue
        if only_unverified and entry.get("verified"):
            rep.present += 1
            continue
        todo.append((rel, entry))

    def _check(item):
        rel, entry = item
        try:
            body = store.get(object_key(entry["sha256"]))
        except VaultError as e:
            return rel, entry, None, str(e)
        return rel, entry, body, "missing from the store"

    results = list(ThreadPoolExecutor(max_workers=max(1, min(workers, len(todo)))).map(_check, todo)) if len(todo) > 1 else [_check(x) for x in todo]
    for rel, entry, body, why in results:
        if body is None or sha256(body) != entry["sha256"]:
            entry["verified"] = None
            rep.failed.append(f"{rel}: {why if body is None else 'hash differs'}")
            continue
        entry["verified"] = _now()
        rep.verified += 1
    write(doc, manifest)
    return rep


def restore(store, rel: str, root: Path = Path("."), manifest: Path = MANIFEST) -> Path | None:
    """Write `rel` back into the checkout from the store, only if its bytes match the manifest."""
    root = Path(root)
    if Path(rel).is_absolute() or ".." in Path(rel).parts or not (root / rel).resolve().is_relative_to(root.resolve()):
        raise VaultError("Unsafe vault restore path")
    entry = load(manifest)["files"].get(rel)
    if not entry or store is None:
        return None
    body = store.get(object_key(entry["sha256"]))
    if body is None or sha256(body) != entry["sha256"]:
        raise VaultError(f"{rel}: the stored copy is missing or does not match the manifest")
    path = Path(root) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(body)
    tmp.replace(path)
    return path


def ensure(rels: list[str], root: Path = Path("."), manifest: Path = MANIFEST, store=None) -> list[Path]:
    """Restore whichever of `rels` is missing locally but recorded in the manifest (no store: no-op)."""
    root = Path(root)
    files = load(manifest)["files"]
    missing = [r for r in rels if not (root / r).exists() and r in files]
    if not missing:
        return []
    store = store if store is not None else store_from()
    return [p for p in (restore(store, r, root, manifest) for r in missing) if p]


def ensure_glob(pattern: str, root: Path = Path("."), manifest: Path = MANIFEST, store=None) -> list[Path]:
    """`ensure` for every manifest path matching a glob (e.g. backups/<domain>/*-seo-*.json)."""
    return ensure([r for r in load(manifest)["files"] if fnmatch.fnmatch(r, pattern)], root, manifest, store)


def untrack_plan(root: Path = Path("."), manifest: Path = MANIFEST) -> dict:
    """Which private files could leave the checkout: only those whose verified copy matches the file now."""
    root, files = Path(root), load(manifest)["files"]
    ready, blocked = [], []
    for rel in collect(root):
        entry = files.get(rel) or {}
        same = entry.get("sha256") == sha256((root / rel).read_bytes())
        (ready if same and entry.get("verified") else blocked).append(rel)
    return {"ready": ready, "blocked": blocked}
