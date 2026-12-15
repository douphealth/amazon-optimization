"""Publication guard: what an engine run may commit to this (public) repository.

tools/push.sh runs it on the staged changes before every commit the workflows make.
- A staged path outside the allowlist, or on the denylist (credentials, raw Associates exports, vault
  objects), is unstaged and reported: the rest of the run's work is still committed.
- An added line that looks like a credential (API keys, tokens, private keys) stops the commit: nothing
  is committed, the run fails and says which file and which kind of secret (never the value).

Usage: python tools/publication_guard.py --staged     (exit 0 ok, 3 secret found; unstages denied paths)
"""
from __future__ import annotations

import fnmatch
import re
import subprocess
import sys

# What engine runs publish. Anything else staged by a run is a mistake, not a feature.
ALLOW = ("data/*", "reports/*", "backups/*")
# Never published, even under an allowed folder.
DENY = (
    "*.env", "*.env.*", "*credentials*", "*Credentials*", "*API-Token*", "*.pem", "*.key", "*.p12",
    "*service-account*", "*-sa.json", "*.key.json", "*secrets*",
    "data/associates/raw/*",          # per-item Associates exports (only summary.json is committed)
    "data/vault/objects/*",           # the private store's objects (only the manifest is committed)
)
SECRETS = {
    "OpenAI key": r"(?<![A-Za-z0-9])sk-(?:proj-)?[A-Za-z0-9_]{32,}",
    "GitHub token": r"\b(?:ghp|gho|ghs|ghu)_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{30,}",
    "AWS access key": r"\bAKIA[0-9A-Z]{16}\b",
    "private key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "Cloudflare token": r"\bcfat_[A-Za-z0-9_\-]{20,}",
    "Slack token": r"\bxox[baprs]-[A-Za-z0-9-]{10,}",
    "Google API key": r"\bAIza[0-9A-Za-z_\-]{35}\b",
    "service account": r'"private_key"\s*:',
    "WordPress application password": r"(?i)application[_ -]?password[\"']?\s*[:=]\s*[\"']?[a-z0-9]{4}(?: [a-z0-9]{4}){5}",
}
_SECRET_RE = {k: re.compile(v) for k, v in SECRETS.items()}


def allowed(path: str) -> bool:
    # Even aggregate earnings and reconciliation reports are private business data.
    # Keep local ingestion functional; never publish these through an automation commit.
    if path.lower().startswith("data/associates/"):
        return False
    if any(fnmatch.fnmatch(path, d) or fnmatch.fnmatch(path.rsplit("/", 1)[-1], d) for d in DENY):
        return False
    return any(fnmatch.fnmatch(path, a) for a in ALLOW)


def secrets_in(text: str) -> list[str]:
    """The kinds of credential found in `text` (never the values)."""
    return [kind for kind, rx in _SECRET_RE.items() if rx.search(text)]


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True, errors="replace").stdout


def added_lines(diff: str) -> dict[str, list[str]]:
    """{path: added lines} from a unified diff."""
    out: dict[str, list[str]] = {}
    path = None
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else None
        elif path and line.startswith("+") and not line.startswith("+++"):
            out.setdefault(path, []).append(line[1:])
    return out


def check_staged() -> int:
    staged = [p for p in _git("diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z").split("\0") if p]
    denied = [p for p in staged if not allowed(p)]
    for p in denied:
        subprocess.run(["git", "reset", "-q", "--", p], check=False)
        print(f"::warning::publication guard: {p} is not published from an engine run (unstaged)")
    found = []
    for path, lines in added_lines(_git("diff", "--cached", "-U0", "--no-color", "--text")).items():
        kinds = secrets_in("\n".join(lines))
        if kinds:
            found.append((path, kinds))
    for path, kinds in found:
        print(f"::error::publication guard: {path} adds what looks like a {', '.join(kinds)}: nothing is committed")
    return 3 if found else 0


if __name__ == "__main__":
    if sys.argv[1:] != ["--staged"]:
        print(__doc__)
        sys.exit(2)
    sys.exit(check_staged())
