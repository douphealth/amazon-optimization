"""Make the sites' own affiliate-click events attributable in GA4: register the event parameters they
already send as event-scoped custom dimensions.

The live tags on most sites fire `affiliate_click` with `affiliate_host` (and `affiliate_url`), but a
GA4 property only reports an event parameter once it is registered as a custom dimension: until then
every value reads "(not set)", `ace pull` cannot tell an Amazon click from any other and the click is
lost to attribution (ga4audit finding `affiliate_not_attributable`). Registration is not retroactive,
so each week without it is a week of clicks that can never be attributed.

`plan()` reads data/ga4/audit.json (which parameters each site's tag sends, which property it reports
to) and the property's registered dimensions (read-only), and lists what is missing. `apply()` creates
those dimensions, nothing else: it never deletes, archives or renames a dimension, never touches
streams, tags or the sites. It needs the service account as Editor on the property and the
analytics.edit scope; a property it cannot edit is reported, not retried. GA4 standard properties
allow 50 event-scoped custom dimensions; a property at the limit is reported, not changed."""
from __future__ import annotations

import json
from pathlib import Path

from . import gcp, ga4

ADMIN = ga4.ADMIN
EDIT_SCOPE = "https://www.googleapis.com/auth/analytics.edit"
AUDIT = Path("data/ga4/audit.json")
# Parameters worth a dimension: the destination host (what `ace pull` filters Amazon clicks on), the
# full destination (tracking ID and product), the merchant and the engine box's placement. link_domain
# and link_url are GA4 built-ins (linkDomain, linkUrl) and need no registration.
WANTED = ("affiliate_host", "affiliate_url", "merchant", "placement")
EVENT_LIMIT = 50
DESCRIPTION = "Registered by ACE (ace ga4-setup) so affiliate_click events are attributable."


def wanted(params) -> list[str]:
    """The parameters a site's affiliate event sends that should be dimensions; affiliate_host first,
    since `ace pull` reads Amazon clicks from it."""
    sent = set(params or [])
    return [p for p in WANTED if p in sent or p == "affiliate_host"]


def registered(session, pid: str) -> tuple[set[str], int] | None:
    """({parameter names already registered (event scope)}, number of event-scoped dimensions), or None
    when the property cannot be read."""
    names, count, token = set(), 0, None
    while True:
        resp = session.get(f"{ADMIN}/properties/{pid}/customDimensions",
                           params={"pageSize": 200, **({"pageToken": token} if token else {})}, timeout=60)
        if resp.status_code in (403, 404):
            return None
        resp.raise_for_status()
        j = resp.json()
        for d in j.get("customDimensions", []):
            if d.get("scope") == "EVENT":
                count += 1
                names.add(d.get("parameterName", ""))
        token = j.get("nextPageToken")
        if not token:
            return names, count


def plan(session, audit: dict) -> list[dict]:
    """[{site, property, event, sends, missing, state, note}] for every site whose tag sends an affiliate
    event. state: ok | missing | unreadable | at_limit | no_property."""
    out = []
    for domain, s in sorted((audit.get("sites") or {}).items()):
        page = s.get("page") if isinstance(s, dict) else None
        if not isinstance(page, dict) or not page.get("affiliate_events"):
            continue
        events, sends = list(page.get("affiliate_events") or []), list(page.get("affiliate_params") or [])
        prop = ((s.get("property") or {}).get("id") or "") if isinstance(s.get("property"), dict) else ""
        row = {"site": domain, "property": prop, "event": events, "sends": sends, "missing": [], "state": "ok", "note": ""}
        if set(events) <= {"ff_affiliate_click"}:  # reads the built-in link_domain: nothing to register
            row["note"] = "event reads GA4's built-in link_domain"
            out.append(row)
            continue
        if not prop:
            row.update(state="no_property", note="no readable GA4 property for this site's tag: grant the service account Viewer")
            out.append(row)
            continue
        reg = registered(session, prop)
        if reg is None:
            row.update(state="unreadable", note="the service account cannot read this property's dimensions")
            out.append(row)
            continue
        names, count = reg
        missing = [p for p in wanted(sends) if p not in names]
        row["missing"] = missing
        if missing and count + len(missing) > EVENT_LIMIT:
            row.update(state="at_limit", note=f"{count} event-scoped dimensions already: over GA4's {EVENT_LIMIT}")
        elif missing:
            row["state"] = "missing"
        out.append(row)
    return out


def apply(session, rows: list[dict], log=print) -> list[dict]:
    """Create the missing dimensions of rows in state `missing`. Returns [{site, property, parameter,
    result}] with result created | denied | exists | error: <status>."""
    done = []
    for row in rows:
        if row.get("state") != "missing":
            continue
        for param in row["missing"]:
            body = {"parameterName": param, "displayName": param, "scope": "EVENT", "description": DESCRIPTION}
            resp = session.post(f"{ADMIN}/properties/{row['property']}/customDimensions", json=body, timeout=60)
            if resp.ok:
                result = "created"
            elif resp.status_code == 403:
                result = "denied"
            elif resp.status_code == 409 or "already" in resp.text.lower():
                result = "exists"
            else:
                result = f"error: {resp.status_code}"
            done.append({"site": row["site"], "property": row["property"], "parameter": param, "result": result})
            log(f"{row['site']} property {row['property']}: {param} {result}")
            if result == "denied":
                break  # no edit access on this property: the rest would be denied too
    return done


def load_audit(path: Path = AUDIT) -> dict:
    try:
        doc = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def session(edit: bool = False):
    return gcp.session(EDIT_SCOPE if edit else gcp.ANALYTICS)
