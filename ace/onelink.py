"""OneLink, oneTag and the legacy Amazon widgets: detect and report, never change.

What Amazon documents (Associates Central help and Resource Center; the pages could not be fetched
from the engine's sessions, see README "OneLink, cache purge and the Action Pack" for the URLs):
- OneLink sends a visitor from outside the US to their own Amazon store, where the owner's regional
  tracking ID (or a store ID set to "earn globally") earns the commission. It is set up in Associates
  Central (Tools > OneLink: link the stores and pick a default tracking ID for each, or configure the
  store ID to earn globally) and "does not require any specific changes on your site". Whether it is
  on therefore cannot be seen from the pages: only the owner's `onelink:` entry in sites.yaml says so.
- The ad-instance loader z-na.amazon-adsystem.com/widgets/onejs?MarketPlace=US&adInstanceId=<id> is
  Amazon's current script form (oneTag / OneLink script). A page that loads it carries an ad instance;
  sites.yaml `ad_instance_id` says which one is the owner's.
- Native Shopping Ads (amzn_assoc_* settings, the onejs loader without adInstanceId, the older
  widgets/q?...Operation=GetScript&ID=OneJS loader) has an Amazon deprecation notice; the
  link-enhancement widget (amzn_assoc_ad_type "link_enhancement_widget") uses the same legacy loader.

Per page (added to ace/score.py page_issues):
  amazon_script_unfilled     warning: an Amazon script setting is still a template placeholder
                             (amzn_assoc_linkid = "{{link_id}}") or a widget has no tracking ID
  amazon_widget_legacy       warning: a legacy widget loads (Native Shopping Ads, link enhancement)
  native_ads_foreign_tag     critical: a widget's amzn_assoc_tracking_id is empty or outside the account
  native_ads_other_site_tag  warning: it is one of the owner's IDs, not this site's (attribution only)
  onelink_config_mismatch    warning: the page loads ad instances, none the one sites.yaml records
Per site (site_findings): amazon_script_unfilled, amazon_widget_legacy (the same, with the pages),
onelink_not_set_up (info: OneLink not confirmed in sites.yaml and no ad-instance script),
onelink_not_recorded (info: ad-instance scripts, no `onelink:` entry), onelink_config_mismatch and
onelink_config_invalid (warning: the `onelink:` entry is malformed).

Each site has one OneLink state (site_state): broken > legacy > onelink (confirmed in sites.yaml) >
script_unrecorded (an ad-instance script, no entry) > none.

sites.yaml, per site (filled in by the owner from Associates Central > Tools > OneLink):

    onelink:
      global_earning: true                  # the store ID is set to earn globally, or ...
      regional_tags: {GB: papalex-21, DE: papalex0b-21, CA: papalex0c-20}   # ... each linked store's default ID
      ad_instance_id: "1a2b3c4d-..."        # only if a page loads the onejs script with this adInstanceId
      verified: "2026-12-01"                # the day the owner checked Associates Central
"""
from __future__ import annotations

import re
from collections.abc import Iterable

from .config import Config, Site
from .page import Page

# Associates tracking IDs: letters, digits and hyphens, ending in the store suffix (-20 US/CA/MX/BR,
# -21 UK/DE/FR/IT/ES/IN, -22 JP/AU and so on).
TRACKING_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*-2\d$")
DOCS = {
    "onelink_setup": "https://affiliate-program.amazon.com/help/node/topic/G62UTXAN2H3MRGJL",
    "onelink_global": "https://affiliate-program.amazon.com/resource-center/onelink/",
    "onelink_no_site_change": "https://affiliate-program.amazon.com/resource-center/onelink-launch",
    "onetag_script": "https://affiliate-program.amazon.com/help/node/topic/GZ2P5RSW6AMWWKTM",
    "nsa_deprecation": "https://affiliate-program.amazon.com/help/node/topic/G5X698A7EQ8DURAB",
}
STATES = ("broken", "legacy", "onelink", "script_unrecorded", "none")
# What the owner does about each state (shown in summary.md, the dashboard and the Action Pack).
STATE_ACTION = {
    "broken": "An Amazon script on the site is half set up (a template placeholder or no tracking ID). Remove it from the"
              " render-time snippet, or fill it in from Associates Central; this engine never edits it.",
    "legacy": "A legacy Amazon widget (Native Shopping Ads or link enhancement) loads. Amazon has published a deprecation"
              " notice for Native Shopping Ads; remove the widget from the render-time snippet. It is not OneLink.",
    "onelink": "OneLink is recorded in sites.yaml as set up in Associates Central. Re-check it there now and then and update `verified`.",
    "script_unrecorded": "A onejs ad-instance script loads, but sites.yaml has no `onelink:` entry: check in Associates Central"
                         " that the ad instance is yours, then record it.",
    "none": "Nothing on the pages and nothing in sites.yaml says OneLink is set up. OneLink needs no change on the site:"
            " set it up in Associates Central > Tools > OneLink and record it under `onelink:` in sites.yaml.",
}
PROBLEM_WORDS = {"no_tracking_id": "a widget with no amzn_assoc_tracking_id"}


def problem_words(problem: str) -> str:
    """"placeholder:amzn_assoc_linkid" -> "amzn_assoc_linkid is an unfilled placeholder"."""
    if problem.startswith("placeholder:"):
        return f"{problem.split(':', 1)[1]} is an unfilled placeholder"
    return PROBLEM_WORDS.get(problem, problem)
COUNTRY = re.compile(r"^[A-Za-z]{2}$")
AD_INSTANCE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def native_tag_ok(tag: str, site: Site, cfg: Config) -> bool:
    """Same rule as link tags (ace/score.py): the account's prefix, and the site's own ID when
    sites.yaml lists any."""
    if not tag:
        return False
    prefix = cfg.account_tag_prefix
    if prefix and not tag.startswith(prefix):
        return False
    return not site.tags or tag in site.tags


def owned_tag(tag: str, cfg: Config) -> bool:
    """A tracking ID of the owner's Associates account: it starts with account_tag_prefix, or sites.yaml
    names it (any site's `tags`, or `default_tag`). An empty ID is nobody's."""
    if not tag:
        return False
    if cfg.account_tag_prefix and tag.startswith(cfg.account_tag_prefix):
        return True
    return tag == cfg.default_tag or any(tag in s.tags for s in cfg.sites)


def native_tag_issue(tag: str, site: Site, cfg: Config) -> str:
    """The issue code for one widget tracking ID, "" when it is this site's (or acceptable)."""
    if native_tag_ok(tag, site, cfg):
        return ""
    return "native_ads_other_site_tag" if owned_tag(tag, cfg) else "native_ads_foreign_tag"


def ad_instances(page: Page) -> list[str]:
    """Every onejs ad instance the page loads (audits saved before onelink_ids kept only the first)."""
    return list(page.onelink_ids or ([page.onelink_id] if page.onelink_id else []))


def configured_id(site: Site) -> str:
    conf = site.onelink or {}
    return str(conf.get("ad_instance_id") or "") if isinstance(conf, dict) else ""


def page_state(page: Page) -> str:
    """broken | legacy | ad_instance | none: the worst Amazon script state of one page."""
    if getattr(page, "script_problems", None):
        return "broken"
    if page.native_ads:
        return "legacy"
    return "ad_instance" if ad_instances(page) else "none"


def recorded(site: Site) -> bool:
    """The owner recorded OneLink as set up in Associates Central (global earning or linked stores)."""
    conf = site.onelink if isinstance(site.onelink, dict) else {}
    return bool(conf.get("global_earning") is True or conf.get("regional_tags"))


def site_state(site: Site, pages: Iterable[Page]) -> str:
    """One of STATES for a site: the worst page state first, then what sites.yaml records."""
    states = {page_state(p) for p in pages if p.status == 200}
    if "broken" in states:
        return "broken"
    if "legacy" in states:
        return "legacy"
    if recorded(site) or (configured_id(site) and "ad_instance" in states):
        return "onelink"
    return "script_unrecorded" if "ad_instance" in states else "none"


def page_issues(page: Page, site: Site, cfg: Config) -> list[str]:
    """Issue codes for one page (added to ace/score.py page_issues)."""
    issues = []
    if page.native_ads:
        found = {native_tag_issue(t, site, cfg) for t in page.native_ads_tags}
        issues += [c for c in ("native_ads_foreign_tag", "native_ads_other_site_tag") if c in found]
    configured, ids = configured_id(site), ad_instances(page)
    if configured and ids and configured not in ids:  # another ad instance, and not the OneLink one
        issues.append("onelink_config_mismatch")
    if getattr(page, "script_problems", None):
        issues.append("amazon_script_unfilled")
    if page.native_ads:
        issues.append("amazon_widget_legacy")
    return issues


def validate_config(site: Site) -> list[str]:
    """Problems with the site's `onelink:` entry in sites.yaml, in words. Empty when it is fine or absent."""
    conf = site.onelink or {}
    if not conf:
        return []
    if not isinstance(conf, dict):
        return ["`onelink` must be a mapping with ad_instance_id, regional_tags and verified"]
    problems = []
    known = {"ad_instance_id", "regional_tags", "verified", "global_earning"}
    for key in sorted(set(conf) - known):
        problems.append(f"unknown key `{key}`")
    ad = str(conf.get("ad_instance_id") or "")
    if "global_earning" in conf and not isinstance(conf["global_earning"], bool):
        problems.append("`global_earning` must be true or false")
    if not ad and not conf.get("regional_tags") and conf.get("global_earning") is not True:
        problems.append("say how OneLink is set up: `global_earning: true`, `regional_tags`, or the `ad_instance_id` of the script")
    elif ad and not AD_INSTANCE.match(ad):
        problems.append("`ad_instance_id` is not an ad instance id (letters, digits and hyphens)")
    tags = conf.get("regional_tags") or {}
    if not isinstance(tags, dict):
        problems.append("`regional_tags` must map a country code to a tracking ID")
        tags = {}
    for country, tag in tags.items():
        if not COUNTRY.match(str(country)):
            problems.append(f"regional tag key `{country}` is not a two-letter country code")
        if not TRACKING_ID.match(str(tag or "")):
            problems.append(f"regional tag for {country} (`{tag}`) is not a tracking ID ending in -20, -21, -22 ...")
    verified = str(conf.get("verified") or "")
    if verified and not DATE.match(verified):
        problems.append("`verified` must be a date, YYYY-MM-DD")
    return problems


def _finding(code: str, severity: str, site: Site, short: str, body: str, urls: Iterable[str] = ()) -> dict:
    return {"key": f"{code}:{site.domain}", "code": code, "severity": severity, "site": site.domain,
            "title": f"{site.name}: {short}", "short": short, "body": body, "urls": sorted(urls)}


def site_findings(cfg: Config, pages_by_site: dict[str, list[Page]]) -> list[dict]:
    """Readiness findings per site. Each is shaped like a data/alerts.json alert (key, severity,
    title, body, urls) plus `code` and `site`. Only public facts: URLs, counts, sites.yaml keys."""
    found = []
    for site in cfg.sites:
        ok = [p for p in pages_by_site.get(site.domain, []) if p.status == 200]
        conf = site.onelink if isinstance(site.onelink, dict) else {}
        configured = configured_id(site)
        problems = validate_config(site)
        if problems:
            found.append(_finding("onelink_config_invalid", "warning", site, "OneLink entry in sites.yaml is malformed",
                                  "; ".join(problems) + "."))
        if not ok:
            continue
        broken = [p for p in ok if getattr(p, "script_problems", None)]
        if broken:
            what = sorted({problem_words(x) for p in broken for x in p.script_problems})
            found.append(_finding("amazon_script_unfilled", "warning", site, "Amazon script half set up",
                                  f"{len(broken)} pages load an Amazon script with {'; '.join(what)}. " + STATE_ACTION["broken"],
                                  [p.url for p in broken]))
        native = [p for p in ok if p.native_ads]
        if native:
            kinds = sorted({k for p in native for k in getattr(p, "legacy_widgets", []) or []})
            found.append(_finding("amazon_widget_legacy", "warning", site, "Legacy Amazon widget loads",
                                  f"{len(native)} pages load a legacy Amazon widget ({', '.join(kinds) or 'amzn_assoc settings'}). "
                                  + STATE_ACTION["legacy"], [p.url for p in native]))
        with_ids = [p for p in ok if ad_instances(p)]
        # Which ad instance is the owner's is known only from sites.yaml.
        loading = [p for p in with_ids if configured in ad_instances(p)] if configured else []
        unknown = bool(with_ids) and not configured
        mismatched = [p for p in with_ids if configured and configured not in ad_instances(p)]
        if not recorded(site) and not loading and not unknown and not mismatched and any(p.content_links for p in ok):
            if configured:
                body = (f"sites.yaml records ad instance {configured} (verified {conf.get('verified') or 'not yet'}), but no page"
                        " loads it and the entry does not say OneLink is set up in Associates Central (`global_earning` or"
                        " `regional_tags`). Check Associates Central > Tools > OneLink and complete the entry.")
            else:
                body = ("Nothing says OneLink is set up: sites.yaml has no `onelink:` entry and no page loads Amazon's"
                        " ad-instance script. OneLink needs no change on the site, so the pages cannot show it either way."
                        " Set it up (or confirm it) in Associates Central > Tools > OneLink, then record it under"
                        " `onelink:` in sites.yaml (global_earning or regional_tags, and verified).")
            if native:
                body += f" {len(native)} pages load the Native Shopping Ads widget, which is not OneLink."
            found.append(_finding("onelink_not_set_up", "info", site, "OneLink not confirmed", body))
        if unknown:
            ids = sorted({i for p in with_ids for i in ad_instances(p)})
            found.append(_finding("onelink_not_recorded", "info", site, "onejs ad instances present, OneLink not recorded in sites.yaml",
                                  f"{len(with_ids)} pages load onejs ad instance(s) {', '.join(ids)} (Amazon's oneTag / OneLink"
                                  " script, or an old Native Shopping Ads unit). Check in Associates Central that the ad instance is yours, then record it under"
                                  " `onelink:` in sites.yaml with how OneLink is set up and the date you checked.",
                                  [p.url for p in with_ids]))
        if mismatched:
            ids = sorted({i for p in mismatched for i in ad_instances(p)})
            found.append(_finding("onelink_config_mismatch", "warning", site, "OneLink ad instance differs from sites.yaml",
                                  f"{len(mismatched)} pages load ad instance {', '.join(ids)}, sites.yaml says {configured}. "
                                  "Regional clicks may be credited to another account or not at all.", [p.url for p in mismatched]))
    return found


def summary_lines(findings: list[dict]) -> list[str]:
    """Markdown bullets for one site's block in summary.md."""
    return [f"- {f['short']}. {f['body']}" for f in findings]
