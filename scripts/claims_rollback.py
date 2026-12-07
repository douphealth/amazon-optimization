"""Undo the December 2026 GearUpToFit testing-claims and expert-quote rewrites for given post IDs (or 'all').
Restores content, title, excerpt and the Yoast fields from backups/gearuptofit.com/<id>-claims[2|3|4]-2026-12-*.json.gz
(site pages, then pass 3, 2 and 1, so a post touched by both ends at its original state).
Needs WP_AUTH_GEARUPTOFIT_COM="user:app-password". Usage: python3 scripts/claims_rollback.py all|<id> [<id> ...]
After running: clear the Seraphinite cache and purge Cloudflare for the restored URLs."""
import glob, gzip, json, os, re, sys, requests
user, pw = os.environ["WP_AUTH_GEARUPTOFIT_COM"].split(":", 1)
s = requests.Session(); s.auth = (user, pw); s.headers["User-Agent"] = "Mozilla/5.0 ace-maintenance"
files = [f for tag in ("claims4", "claims3", "claims2", "claims") for f in sorted(glob.glob(f"backups/gearuptofit.com/*-{tag}-2026-12-*.json.gz"))]  # newest pass first
ids = None if sys.argv[1:] == ["all"] else set(sys.argv[1:])
for f in files:
    pid = re.match(r".*/(\d+)-claims\d?-", f).group(1)
    if ids is not None and pid not in ids: continue
    b = json.load(gzip.open(f, "rt"))
    body = {"content": b["content"], "excerpt": b["excerpt"]}
    if "title" in b: body["title"] = b["title"]
    if b.get("meta"): body["meta"] = b["meta"]
    r = s.post(f"https://gearuptofit.com/wp-json/wp/v2/{b.get('kind', 'posts')}/{pid}", json=body, timeout=90)
    print(pid, r.status_code)
