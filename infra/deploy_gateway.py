"""Deploy the dashboard's email-code front door: a Cloudflare Worker behind Cloudflare Access.

Open https://<WORKER_NAME>.<account subdomain>.workers.dev, enter an allowed email address, type the
6-digit code Cloudflare emails you, and you stay signed in for 30 days. The Worker
(infra/gateway/worker.js) verifies Access's signed token itself and only then fetches the
dashboard, signing in to it with the dashboard password (a Worker secret).

    read -rs CF_API_TOKEN && export CF_API_TOKEN          # Access + Workers + Workers KV edit on the account
    read -rs DASHBOARD_PASSWORD && export DASHBOARD_PASSWORD
    read -rs GATEWAY_GITHUB_TOKEN && export GATEWAY_GITHUB_TOKEN      # optional: the dashboard's buttons
    read -rs GATEWAY_CF_PURGE_TOKEN && export GATEWAY_CF_PURGE_TOKEN  # optional: the 10-minute cache purge
    python infra/deploy_gateway.py you@example.com         # or --owner-emails: reuse the addresses
                                                            # the account's other Access apps allow

CF_ACCOUNT_ID  default: the account with the owner's Zero Trust team
ORIGIN         default: https://amazon-optimization.pages.dev (the dashboard)
WORKER_NAME    default: commission-engine
GITHUB_REPO    default: douphealth/amazon-optimization (the repository the buttons start runs in)

The remote control (infra/gateway/worker.js: /api/status, /api/action, the scheduled purge) needs:
GATEWAY_GITHUB_TOKEN, a fine-grained token on the repository with Actions read and write and
Contents read; GATEWAY_CF_PURGE_TOKEN, a Cloudflare token with Zone > Cache Purge and Zone > Zone
Read on the sites' zones. Each becomes a Worker secret; when its variable is empty the secret
already on the Worker is kept (none at first: the buttons stay off, nothing is purged). The KV
namespace "ace-gateway" (created once) is bound as ACE_KV, SITE_DOMAINS comes from sites.yaml, and
the cron trigger runs the purge every 10 minutes.

Order, so the address never serves anything without the email code: Access application and allowed
addresses first, then the Worker (which refuses requests without a valid Access token anyway),
then the workers.dev address and the cron trigger, then a check that Cloudflare answers the address
with the sign-in page. Safe to run again.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

import requests

HERE = Path(__file__).parent
spec = importlib.util.spec_from_file_location("setup_access", HERE / "setup_access.py")
sa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sa)

API = "https://api.cloudflare.com/client/v4"
COMPATIBILITY_DATE = "2025-06-01"
KV_TITLE = "ace-gateway"
CONTROL_CLASS = "AceControl"
CONTROL_TAG = "ace-control-v1"
CRON = "*/10 * * * *"
REPO = "douphealth/amazon-optimization"
SECRETS_FROM_ENV = {"GITHUB_TOKEN": "GATEWAY_GITHUB_TOKEN", "CF_PURGE_TOKEN": "GATEWAY_CF_PURGE_TOKEN"}


def owner_emails(cf) -> list[str]:
    """The addresses the account's existing Access applications allow."""
    found = set()
    for app in cf.call("GET", "/access/apps") or []:
        for policy in cf.call("GET", f"/access/apps/{app['id']}/policies") or []:
            if policy.get("decision") == "allow":
                found |= {i["email"]["email"].lower() for i in policy.get("include", []) if "email" in i}
    return sorted(found)


def site_domains(path: Path = HERE.parent / "sites.yaml") -> list[str]:
    """The sites in sites.yaml: the only hosts the gateway acts on or purges."""
    import yaml
    raw = yaml.safe_load(path.read_text()) or {}
    return [str(s["domain"]).lower() for s in raw.get("sites") or [] if s.get("domain")]


def ensure_kv(cf, title: str = KV_TITLE) -> str:
    """The id of the account's KV namespace `title`, created when missing."""
    for ns in sa.list_all(cf, "/storage/kv/namespaces"):
        if ns.get("title") == title:
            return ns["id"]
    return cf.call("POST", "/storage/kv/namespaces", json={"title": title})["id"]


def build_bindings(env: dict, team: str, aud: str, origin: str, password: str, kv_id: str, domains: list[str]) -> list[dict]:
    """The Worker's bindings. A remote-control secret whose variable is empty is left out, and the
    upload keeps the secret already on the Worker (keep_bindings), so a re-run never wipes it."""
    bindings = [
        {"type": "plain_text", "name": "ACCESS_TEAM_DOMAIN", "text": team},
        {"type": "plain_text", "name": "ACCESS_AUD", "text": aud},
        {"type": "plain_text", "name": "ORIGIN", "text": origin},
        {"type": "plain_text", "name": "GITHUB_REPO", "text": env.get("GITHUB_REPO") or REPO},
        {"type": "plain_text", "name": "SITE_DOMAINS", "text": ",".join(domains)},
        {"type": "kv_namespace", "name": "ACE_KV", "namespace_id": kv_id},
        {"type": "durable_object_namespace", "name": "ACE_CONTROL", "class_name": CONTROL_CLASS},
        {"type": "secret_text", "name": "DASHBOARD_PASSWORD", "text": password},
    ]
    for name, var in SECRETS_FROM_ENV.items():
        if env.get(var):
            bindings.append({"type": "secret_text", "name": name, "text": env[var]})
    return bindings


def set_schedule(cf, name: str, cron: str = CRON) -> None:
    """The cron trigger that runs the Worker's scheduled purge."""
    cf.call("PUT", f"/workers/scripts/{name}/schedules", json=[{"cron": cron}])


def control_migration(cf, name: str) -> dict | None:
    """Discover the existing class before adding it. Never replay a migration or delete a namespace."""
    namespaces = sa.list_all(cf, "/workers/durable_objects/namespaces")
    if any(n.get("script") == name and n.get("class") == CONTROL_CLASS for n in namespaces):
        return None
    if any(n.get("script") == name for n in namespaces):
        raise sa.CloudflareError("Unexpected existing Durable Object classes: review migrations before deployment.")
    return {"new_tag": CONTROL_TAG, "new_sqlite_classes": [CONTROL_CLASS]}


def upload_worker(token: str, account: str, name: str, bindings: list[dict], put=None, migration=None) -> None:
    worker = (HERE / "gateway" / "worker.js").read_text()
    check = (HERE.parent / "functions" / "_middleware.js").read_text()
    metadata = {"main_module": "worker.mjs", "compatibility_date": COMPATIBILITY_DATE, "bindings": bindings,
                "keep_bindings": ["secret_text"]}
    if migration:
        metadata["migrations"] = migration
    resp = (put or requests.put)(
        f"{API}/accounts/{account}/workers/scripts/{name}", headers={"Authorization": f"Bearer {token}"},
        files={"metadata": (None, json.dumps(metadata), "application/json"),
               "worker.mjs": ("worker.mjs", worker, "application/javascript+module"),
               "_middleware.mjs": ("_middleware.mjs", check, "application/javascript+module")},
        timeout=120)
    body = resp.json()
    if not body.get("success"):
        raise sa.CloudflareError("upload: " + "; ".join(f"{e.get('code')}: {e.get('message')}" for e in body.get("errors", [])))


def password_accepted(origin: str, password: str, session=requests) -> bool | None:
    """Whether the dashboard at `origin` accepts the gateway's password (True/False), or None when it
    could not be asked. A refused password would make the gateway answer every visitor with a 502."""
    import base64
    auth = "Basic " + base64.b64encode(("gateway:" + password).encode("utf-8")).decode("ascii")
    try:
        resp = session.get(origin.rstrip("/") + "/data.json", headers={"Authorization": auth}, allow_redirects=False, timeout=30)
    except requests.RequestException:
        return None
    return resp.status_code == 200


def main(argv: list[str]) -> int:
    token, password = os.environ.get("CF_API_TOKEN"), os.environ.get("DASHBOARD_PASSWORD")
    if not token or not password:
        print(__doc__)
        return 2
    account = os.environ.get("CF_ACCOUNT_ID", "5dc0401c38d9de0c6947fee40a210937")
    origin = os.environ.get("ORIGIN", "https://amazon-optimization.pages.dev")
    name = os.environ.get("WORKER_NAME", "commission-engine")
    if "\n" in password or password != password.strip():
        print("DASHBOARD_PASSWORD has spaces or line breaks around it: give the password alone.")
        return 2
    if password_accepted(origin, password) is False:  # unknown (network) is not refused: deploy goes on
        print(f"The dashboard at {origin} refuses this DASHBOARD_PASSWORD: nothing deployed. Use the value of the "
              "DASHBOARD_PASSWORD secret on the Pages project.")
        return 2
    cf = sa.Client(token, account)
    emails = owner_emails(cf) if "--owner-emails" in argv else [a.strip().lower() for a in argv if "@" in a]
    if not emails:
        print("No allowed email address: give one or more, or --owner-emails.")
        return 2
    team = sa.ensure_organization(cf, os.environ.get("ACCESS_TEAM"))
    otp = sa.ensure_otp(cf)
    host = f"{name}.{cf.call('GET', '/workers/subdomain')['subdomain']}.workers.dev"
    app = sa.ensure_app(cf, host, otp)
    sa.ensure_policy(cf, app["id"], emails)
    kv_id = ensure_kv(cf)
    bindings = build_bindings(os.environ, team, app["aud"], origin, password, kv_id, site_domains())
    migration = control_migration(cf, name)
    upload_worker(token, account, name, bindings, migration=migration)
    secrets = [b["name"] for b in bindings if b["type"] == "secret_text"]
    kept = [n for n, v in SECRETS_FROM_ENV.items() if not os.environ.get(v)]
    print(f"Worker deployed: {name} (KV {KV_TITLE}, secrets set: {', '.join(secrets)}"
          + (f"; kept as they were: {', '.join(kept)}" if kept else "") + ")")
    cf.call("POST", f"/workers/scripts/{name}/subdomain", json={"enabled": True, "previews_enabled": False})
    print(f"Address on: https://{host}/ (preview addresses off)")
    set_schedule(cf, name)
    print(f"Cache purge scheduled: {CRON}")
    if not sa.access_enforced(host, team):
        print("Cloudflare does not answer the address with the sign-in page yet. The Worker refuses every request "
              "without a valid sign-in in the meantime. Run this again in a few minutes to confirm.")
        return 1
    print(f"Done. Open https://{host}/ : enter your email, Cloudflare sends a 6-digit code.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
