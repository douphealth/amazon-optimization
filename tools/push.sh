#!/usr/bin/env bash
# Commit the given paths and push them, or fail loudly.
#
#   tools/push.sh "Commit message" reports data backups
#
# What it does:
#   1. stages the paths that exist and commits them (nothing to commit: still pushes earlier commits);
#   2. fetches the remote branch and rebases onto it. data/products/boxes.json is merged by page URL
#      (ace/registry_merge.py, registered here as the "ace-registry" merge driver; .gitattributes
#      routes the file to it), data/products/saved-fingerprints.json by URL too ("ace-fingerprints",
#      `python -m ace.saves merge`), and the append-only data/edits.csv keeps both sides' rows
#      (git's built-in union merge), data/purge-queue.json by URL ("ace-purge-queue",
#      `python -m ace.purgequeue merge`), data/affiliates/skip.json (affiliate opt-outs) by page and
#      program (`python -m ace.affiliates merge`), data/products/keep-modified-posts.json by site and
#      post (the newest record wins), data/alerts.json by alert key (`python -m
#      ace.alerts merge`: this run's alerts within the scopes it checked, the branch's elsewhere, so
#      the other workflow's alerts are not dropped nor ones the branch cleared revived), and a report's fix-log.csv by page URL (a saved
#      status is never replaced by a later "nothing to do"). Files every run regenerates (run
#      records, health, pull status, data/affiliates/inventory.json) keep this run's version.
#      data/affiliates/programs.yaml is only edited by hand (runs never write it). Any other conflict
#      stops the attempt;
#   3. pushes; on failure waits (5 s, 10 s, 20 s, ...) and tries again from step 2;
#   4. exits non-zero if it could not push, so the job fails and the workflow can upload the
#      backups and the registry as an artifact instead of losing them.
#
# Settings (environment): PUSH_REMOTE (origin), PUSH_BRANCH (the current branch),
# PUSH_ATTEMPTS (5), PUSH_WAIT (5, seconds before the second attempt; doubles each time),
# PUSH_REPLAY (set when replaying an older run's commit, e.g. from a push-failed run's unpushed.bundle:
# the merged files above still merge, with the branch's fix-log row winning, and any other conflicted
# file, such as the regenerated ones, data/gsc/..., data/lift.json or a same-day report, keeps the
# branch's newer copy).
set -uo pipefail

if [ $# -lt 2 ]; then
  echo "usage: tools/push.sh MESSAGE PATH..." >&2
  exit 2
fi
message=$1
shift

remote=${PUSH_REMOTE:-origin}
branch=${PUSH_BRANCH:-$(git rev-parse --abbrev-ref HEAD)}
attempts=${PUSH_ATTEMPTS:-5}
wait_s=${PUSH_WAIT:-5}
python_bin=${PYTHON:-python}
# Files the run writes from scratch every time: on a conflict this run's copy is the truth.
regenerated="data/last-run.json data/last-refresh.json data/last-control.json data/control-health.json data/health.json data/alerts.json data/pull-status.json data/amazon-breaker.json data/amazon-cooldown.json data/amazon-usage.json data/affiliates/inventory.json data/guard.json data/lift.json data/experiments/results.json data/products/plan-auto.json data/products/shortlinks.json data/evidence/sites.json data/evidence/urls.csv data/evidence/index-opportunities.csv data/evidence/leases/ace.json"

git config merge.ace-registry.name "product-box registry merge by URL"
git config merge.ace-registry.driver "$python_bin -m ace.registry_merge %O %A %B"
# data/purge-queue.json (the gateway Worker's purge list) is merged by URL by ace.purgequeue.
git config merge.ace-purge-queue.name "purge queue merge by URL"
git config merge.ace-purge-queue.driver "$python_bin -m ace.purgequeue merge %O %A %B"
# saved-fingerprints.json is merged by URL by ace.saves. Registered only when that module has the
# merge: a driver that does nothing and exits 0 would silently keep one side and lose the other's
# saves, while without a driver git falls back to its text merge and a conflict stops the push.
if "$python_bin" -c 'import sys, ace.saves as s; sys.exit(0 if callable(getattr(s, "merge_files", None)) else 1)' >/dev/null 2>&1; then
  git config merge.ace-fingerprints.name "saved-fingerprints merge by URL"
  git config merge.ace-fingerprints.driver "$python_bin -m ace.saves merge %O %A %B"
else
  git config --unset-all merge.ace-fingerprints.driver >/dev/null 2>&1 || true
fi

paths=()
for p in "$@"; do
  if [ -e "$p" ] || git ls-files --error-unmatch -- "$p" >/dev/null 2>&1; then paths+=("$p"); fi
done
if [ ${#paths[@]} -gt 0 ]; then
  git add -A -- "${paths[@]}"
fi
# What a run may publish to this public repository (tools/publication_guard.py): denied paths are
# unstaged, a credential in an added line stops the commit.
if ! git diff --cached --quiet; then
  if ! "$python_bin" "$(dirname "$0")/publication_guard.py" --staged; then
    git reset -q
    echo "push.sh: the publication guard found a credential in the staged changes; nothing was committed" >&2
    exit 3
  fi
fi
if ! git diff --cached --quiet; then
  git commit -q -m "$message" || { echo "push.sh: commit failed" >&2; exit 1; }
fi

# data/alerts.json: the branch's alerts outside the scopes this run checked, this run's within them.
# The base (the file this run started from) tells an alert the run merely carried over, which the
# branch may since have cleared, from one it raised. Returns 1 (and the caller keeps this run's
# copy, as for the other regenerated files) if it fails.
merge_alerts() {
  local f=$1 a
  a=$(mktemp -d)
  git show ":1:$f" >"$a/base" 2>/dev/null || : >"$a/base"
  git show ":2:$f" >"$a/upstream" 2>/dev/null || : >"$a/upstream"
  git show ":3:$f" >"$a/mine" 2>/dev/null || : >"$a/mine"
  if ! "$python_bin" -m ace.alerts merge "$a/base" "$a/upstream" "$a/mine"; then
    rm -rf "$a"
    return 1
  fi
  cp "$a/upstream" "$f"
  rm -rf "$a"
}

# reports/<run>/fix-log.csv written by two attempts of a run (or two runs on one day): every page of
# both, this run's row winning unless the branch saved the page and this run did not (as write_log).
# Under PUSH_REPLAY the replayed commit is the older run, so the roles swap: the branch's row wins
# unless the replayed run saved the page and the branch did not.
merge_fix_log() {
  local f=$1 l
  l=$(mktemp -d)
  git show ":2:$f" >"$l/upstream" 2>/dev/null || : >"$l/upstream"
  git show ":3:$f" >"$l/mine" 2>/dev/null || : >"$l/mine"
  if ! "$python_bin" - "$l/upstream" "$l/mine" "$f" "${PUSH_REPLAY:-}" <<'PY'
import csv, sys
from ace.verification import SAVED
def read(path):
    with open(path, newline="") as fh:
        r = csv.DictReader(fh)
        return list(r.fieldnames or []), {row["url"]: row for row in r}
up_fields, rows = read(sys.argv[1])
my_fields, mine = read(sys.argv[2])
if sys.argv[4]:  # replaying an older run: the branch's rows are the newer ones
    up_fields, rows, my_fields, mine = my_fields, mine, up_fields, rows
for url, row in mine.items():
    old = rows.get(url)
    if not (old and old.get("status") in SAVED and row.get("status") not in SAVED):
        rows[url] = row
fields = my_fields or up_fields
with open(sys.argv[3], "w", newline="") as fh:
    w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
    w.writeheader()
    w.writerows(rows.values())
PY
  then
    rm -rf "$l"
    return 1
  fi
  rm -rf "$l"
}

merge_json_map() {
  local f=$1 mode=$2 tmp
  tmp=$(mktemp -d)
  git show ":2:$f" >"$tmp/upstream" 2>/dev/null || : >"$tmp/upstream"
  git show ":3:$f" >"$tmp/mine" 2>/dev/null || : >"$tmp/mine"
  if ! "$python_bin" - "$tmp/upstream" "$tmp/mine" "$f" "$mode" <<'PY'
import json, sys
from pathlib import Path
def load(p):
    raw = Path(p).read_text(encoding="utf-8").strip()
    return json.loads(raw) if raw else {}
up, mine, out, mode = load(sys.argv[1]), load(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]
if mode == "vault":
    files = dict(up.get("files") or {})
    for k, v in (mine.get("files") or {}).items():
        cur = files.get(k)
        if not cur or (v.get("uploaded") or "") > (cur.get("uploaded") or ""):
            files[k] = v
        elif v.get("sha256") == cur.get("sha256") and v.get("verified") and not cur.get("verified"):
            files[k] = v
    merged = {"files": dict(sorted(files.items()))}
elif mode == "movers":  # keep-modified-posts.json: domain -> post id -> record; the newest day wins
    merged = {d: dict(v) for d, v in up.items() if isinstance(v, dict)}
    for d, posts in mine.items():
        for pid, rec in (posts or {}).items():
            cur = merged.setdefault(d, {}).get(pid)
            if not cur or str(rec.get("day", "")) >= str(cur.get("day", "")):
                merged[d][pid] = rec
    merged = {d: dict(sorted(v.items())) for d, v in sorted(merged.items())}
else:  # no-product.json: url -> newest ISO date string
    merged = dict(up)
    for k, v in mine.items():
        if str(v) >= str(merged.get(k, "")):
            merged[k] = v
    merged = dict(sorted(merged.items()))
out.write_text(json.dumps(merged, indent=1) + "\n", encoding="utf-8")
PY
  then
    rm -rf "$tmp"
    return 1
  fi
  rm -rf "$tmp"
}

# Resolve the conflicts of the rebase step that just stopped. Returns 1 if one cannot be resolved.
resolve() {
  local f conflicted
  conflicted=$(git diff --name-only --diff-filter=U)
  [ -z "$conflicted" ] && return 1
  for f in $conflicted; do
    if [ "$f" = "data/affiliates/skip.json" ]; then
      local o
      o=$(mktemp -d)
      git show ":2:$f" >"$o/upstream" 2>/dev/null || : >"$o/upstream"
      git show ":3:$f" >"$o/mine" 2>/dev/null || : >"$o/mine"
      if ! "$python_bin" -m ace.affiliates merge /dev/null "$o/upstream" "$o/mine"; then
        rm -rf "$o"
        return 1
      fi
      cp "$o/upstream" "$f"
      rm -rf "$o"
      git add -- "$f"
    elif [ "$f" = "data/purge-queue.json" ]; then
      local q
      q=$(mktemp -d)
      git show ":2:$f" >"$q/upstream" 2>/dev/null || : >"$q/upstream"
      git show ":3:$f" >"$q/mine" 2>/dev/null || : >"$q/mine"
      if ! "$python_bin" -m ace.purgequeue merge /dev/null "$q/upstream" "$q/mine"; then
        rm -rf "$q"
        return 1
      fi
      cp "$q/upstream" "$f"
      rm -rf "$q"
      git add -- "$f"
    elif [ "$f" = "data/products/boxes.json" ]; then
      # The driver normally merges this already; this covers a git without the driver configured.
      local tmp
      tmp=$(mktemp -d)
      git show ":1:$f" >"$tmp/base" 2>/dev/null || : >"$tmp/base"
      git show ":2:$f" >"$tmp/upstream" 2>/dev/null || : >"$tmp/upstream"
      git show ":3:$f" >"$tmp/mine" 2>/dev/null || : >"$tmp/mine"
      if ! "$python_bin" -m ace.registry_merge "$tmp/base" "$tmp/upstream" "$tmp/mine" "$f"; then
        rm -rf "$tmp"
        return 1
      fi
      rm -rf "$tmp"
      git add -- "$f"
    elif [ "$f" = "data/vault/manifest.json" ]; then
      merge_json_map "$f" vault || return 1
      git add -- "$f"
    elif [ "$f" = "data/products/no-product.json" ]; then
      merge_json_map "$f" noproduct || return 1
      git add -- "$f"
    elif [ "$f" = "data/products/keep-modified-posts.json" ]; then
      merge_json_map "$f" movers || return 1
      git add -- "$f"
    elif [ -n "${PUSH_REPLAY:-}" ] && { [ "$f" = "data/alerts.json" ] || [[ " $regenerated " == *" $f "* ]]; }; then
      # Replaying an older run's commit (the push-failed restore): its run records, health and alerts
      # are older than the branch's, so the branch's copy stays. During a rebase "ours" is the branch.
      git checkout --ours -- "$f" 2>/dev/null || git rm -q -- "$f"
      git add -- "$f" 2>/dev/null || true
    elif [ "$f" = "data/alerts.json" ] && merge_alerts "$f"; then
      git add -- "$f"
    elif [[ "$f" == reports/*/fix-log.csv ]]; then
      merge_fix_log "$f" || return 1
      git add -- "$f"
    elif [[ " $regenerated " == *" $f "* ]]; then
      # During a rebase "theirs" is the commit being replayed, i.e. this run's version.
      git checkout --theirs -- "$f" 2>/dev/null || git rm -q -- "$f"
      git add -- "$f" 2>/dev/null || true
    elif [ -n "${PUSH_REPLAY:-}" ] && [ "$f" != "data/products/saved-fingerprints.json" ] && [ "$f" != "data/edits.csv" ] && [ "$f" != "data/products/plan.json" ] && [ "$f" != "data/experiments/exposures.csv" ]; then
      # Replaying an older run: everything else it wrote (data/gsc/..., data/lift.json, a same-day
      # report) was rewritten by a later run, so the branch's newer copy stays. The ledger and the
      # saved fingerprints are merged by their drivers; a conflict there still stops the push.
      git checkout --ours -- "$f" 2>/dev/null || git rm -q -- "$f"
      git add -- "$f" 2>/dev/null || true
    else
      echo "push.sh: cannot merge $f automatically" >&2
      return 1
    fi
  done
  return 0
}

rebase_onto_remote() {
  git -c rebase.autoStash=true rebase -q "$remote/$branch" >/dev/null 2>&1 && return 0
  local steps=0
  while [ -d "$(git rev-parse --git-path rebase-merge)" ] || [ -d "$(git rev-parse --git-path rebase-apply)" ]; do
    steps=$((steps + 1))
    if [ $steps -gt 200 ] || ! resolve; then
      git rebase --abort >/dev/null 2>&1
      return 1
    fi
    GIT_EDITOR=true git -c core.editor=true rebase --continue >/dev/null 2>&1 || true
  done
  return 0
}

for i in $(seq 1 "$attempts"); do
  if git fetch -q "$remote" "+refs/heads/$branch:refs/remotes/$remote/$branch" 2>/dev/null; then
    if git rev-parse -q --verify "refs/remotes/$remote/$branch" >/dev/null && ! rebase_onto_remote; then
      echo "push.sh: attempt $i: could not rebase onto $remote/$branch" >&2
    elif git push -q "$remote" "HEAD:$branch"; then
      echo "push.sh: pushed to $remote/$branch"
      exit 0
    else
      echo "push.sh: attempt $i: push rejected" >&2
    fi
  else
    # A branch the remote does not have yet: push creates it.
    if git push -q "$remote" "HEAD:$branch" 2>/dev/null; then
      echo "push.sh: pushed to $remote/$branch"
      exit 0
    fi
    echo "push.sh: attempt $i: could not reach $remote" >&2
  fi
  if [ "$i" -lt "$attempts" ]; then
    sleep "$wait_s"
    wait_s=$((wait_s * 2))
  fi
done
echo "push.sh: could not push after $attempts attempts; the commit is only on this runner" >&2
exit 1
