"""OneLink and Native Shopping Ads: detect and report, never change.

OneLink sends a visitor from outside the US to their own Amazon store, where the owner's regional
tracking ID earns the commission. It works only when the page loads Amazon's loader with the
owner's ad instance id (`onejs?MarketPlace=US&adInstanceId=...`, see ace/page.py). The current
Native Shopping Ads embed uses the same loader with its own ad instance id, so the HTML cannot tell
them apart: the `ad_instance_id` in sites.yaml says which ad instance is OneLink. Until it is
recorded, pages with ad instances are reported as "onejs ad instances present", not as OneLink.

The scripts are added by the render-time snippets on each site, so this module only reports:

- per page: `native_ads_other_site_tag` (warning: a widget's amzn_assoc_tracking_id is one of the
  owner's IDs, but not this site's: the clicks are credited to that ID in Associates reports, no
  commission is lost), `native_ads_foreign_tag` (critical: the ID is empty or outside the owner's
  account, so commission is at risk) and `onelink_config_mismatch` (the page loads ad instances, none
  of them the one sites.yaml records). The split mirrors other_site_tag / foreign_tag for links in
  ace/score.py;
- per site: `onelink_not_set_up` (info: no page loads OneLink), `onelink_not_recorded` (info: pages
  load onejs ad instances but sites.yaml has no `onelink:` entry to say which one is OneLink) and `onelink_config_invalid` (warning: the
  `onelink:` entry in sites.yaml is malformed, e.g. a regional tag that is not a tracking ID).

sites.yaml, per site (all optional, filled in by the owner from Associates Central > Tools > OneLink):

    onelink:
      ad_instance_id: "1a2b3c4d-..."
      regional_tags: {GB: papalex-21, DE: papalex0b-21, CA: papalex0c-20}
      verified: "2026-12-01"
"""
from __future__ import annotations

import re
from collections.abc import Iterable

from .config import Config, Site
from .page import Page

# Associates tracking IDs: letters, digits and hyphens, ending in the store suffix (-20 US/CA/MX/BR,
# -21 UK/DE/FR/IT/ES/IN, -22 JP/AU and so on).
TRACKING_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*-2\d$")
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


def page_issues(page: Page, site: Site, cfg: Config) -> list[str]:
    """Issue codes for one page (added to ace/score.py page_issues)."""
    issues = []
    if page.native_ads:
        found = {native_tag_issue(t, site, cfg) for t in page.native_ads_tags}
        issues += [c for c in ("native_ads_foreign_tag", "native_ads_other_site_tag") if c in found]
    configured, ids = configured_id(site), ad_instances(page)
    if configured and ids and configured not in ids:  # another ad instance, and not the OneLink one
        issues.append("onelink_config_mismatch")
    return issues


def validate_config(site: Site) -> list[str]:
    """Problems with the site's `onelink:` entry in sites.yaml, in words. Empty when it is fine or absent."""
    conf = site.onelink or {}
    if not conf:
        return []
    if not isinstance(conf, dict):
        return ["`onelink` must be a mapping with ad_instance_id, regional_tags and verified"]
    problems = []
    known = {"ad_instance_id", "regional_tags", "verified"}
    for key in sorted(set(conf) - known):
        problems.append(f"unknown key `{key}`")
    ad = str(conf.get("ad_instance_id") or "")
    if not ad:
        problems.append("`ad_instance_id` is missing")
    elif not AD_INSTANCE.match(ad):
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
        with_ids = [p for p in ok if ad_instances(p)]
        # Which ad instance is OneLink is known only from sites.yaml; without it, OneLink is unknown.
        loading = [p for p in with_ids if configured in ad_instances(p)] if configured else []
        native = [p for p in ok if p.native_ads]
        unknown = bool(with_ids) and not configured
        mismatched = [p for p in with_ids if configured and configured not in ad_instances(p)]
        if not loading and not unknown and not mismatched and any(p.content_links for p in ok):
            if configured:
                body = (f"No page loads the OneLink ad instance recorded in sites.yaml ({configured}), so visitors from"
                        " outside the US land on amazon.com.")
            else:
                body = "No page loads the OneLink script (Amazon's onejs loader with an adInstanceId), so visitors from outside the US land on amazon.com."
            if native:
                body += f" {len(native)} pages load the Native Shopping Ads widget, which is not OneLink."
            if configured:
                verified = conf.get("verified") or "not yet"
                body += f" sites.yaml records an ad instance (verified {verified}): add the script to the render-time snippet."
            else:
                body += (" Join the regional programs (Associates Central > Tools > OneLink), add the script to the"
                         " render-time snippet and record the ad instance and regional tags under `onelink:` in sites.yaml.")
            found.append(_finding("onelink_not_set_up", "info", site, "OneLink is not set up", body))
        if unknown:
            ids = sorted({i for p in with_ids for i in ad_instances(p)})
            found.append(_finding("onelink_not_recorded", "info", site, "onejs ad instances present, OneLink not recorded in sites.yaml",
                                  f"{len(with_ids)} pages load onejs ad instance(s) {', '.join(ids)}. Each may be OneLink or a Native Shopping"
                                  " Ads unit: the page cannot tell. If one is OneLink, record its ad instance under `onelink:` in sites.yaml"
                                  " with the regional tags and the date you checked them.", [p.url for p in with_ids]))
        if mismatched:
            ids = sorted({i for p in mismatched for i in ad_instances(p)})
            found.append(_finding("onelink_config_mismatch", "warning", site, "OneLink ad instance differs from sites.yaml",
                                  f"{len(mismatched)} pages load ad instance {', '.join(ids)}, sites.yaml says {configured}. "
                                  "Regional clicks may be credited to another account or not at all.", [p.url for p in mismatched]))
    return found


def summary_lines(findings: list[dict]) -> list[str]:
    """Markdown bullets for one site's block in summary.md."""
    return [f"- {f['short']}. {f['body']}" for f in findings]
