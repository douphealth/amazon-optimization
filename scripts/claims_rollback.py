"""Undo the December 2026 GearUpToFit testing-claims and expert-quote rewrites for given post IDs (or 'all').
Restores content, title, excerpt and the Yoast fields from backups/gearuptofit.com/<id>-claims[2|3|4]-2026-12-*.json.gz
(site pages, then pass 3, 2 and 1, so a post touched by both ends at its original state).
Needs WP_AUTH_GEARUPTOFIT_COM="user:app-password". Usage: python3 scripts/claims_rollback.py all|<id> [<id> ...]
After running: clear the Seraphinite cache and purge Cloudflare for the restored URLs.
The undo is not a content change either: every save carries the AEO helper's keep_modified (ace/quiet.py), and
the script stops before its first save when the site's helper does not offer it (ALLOW_DATE_MOVE=1 overrides)."""
import glob, gzip, json, os, re, secrets, sys, requests
user, pw = os.environ["WP_AUTH_GEARUPTOFIT_COM"].split(":", 1)
s = requests.Session(); s.auth = (user, pw); s.headers["User-Agent"] = "Mozilla/5.0 ace-maintenance"
ping = s.get("https://gearuptofit.com/wp-json/aeo/v1/ping", params={"ace_nc": secrets.token_hex(6)}, timeout=30)
keep = ping.status_code == 200 and "keep_modified" in ((ping.json() if ping.headers.get("content-type", "").startswith("application/json") else {}) or {}).get("features", [])
if not keep and os.environ.get("ALLOW_DATE_MOVE") != "1":
    sys.exit("the AEO helper's keep_modified is not available on gearuptofit.com: nothing restored (ALLOW_DATE_MOVE=1 moves the dates)")
files = [f for tag in ("claims4", "claims3", "claims2", "claims") for f in sorted(glob.glob(f"backups/gearuptofit.com/*-{tag}-2026-12-*.json.gz"))]  # newest pass first
ids = None if sys.argv[1:] == ["all"] else set(sys.argv[1:])
for f in files:
    pid = re.match(r".*/(\d+)-claims\d?-", f).group(1)
    if ids is not None and pid not in ids: continue
    b = json.load(gzip.open(f, "rt"))
    body = {"content": b["content"], "excerpt": b["excerpt"]}
    if "title" in b: body["title"] = b["title"]
    if b.get("meta"): body["meta"] = b["meta"]
    if keep: body["aeo_keep_modified"] = True
    r = s.post(f"https://gearuptofit.com/wp-json/wp/v2/{b.get('kind', 'posts')}/{pid}", json=body, timeout=90)
    print(pid, r.status_code)
