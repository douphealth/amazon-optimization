"""Load sites.yaml into plain dataclasses."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import yaml


@dataclass
class Site:
    domain: str
    name: str
    gsc_property: str = ""
    tags: list[str] = field(default_factory=list)
    sitemaps: list[str] = field(default_factory=list)
    user_agent: str = "Mozilla/5.0"
    max_urls: int = 1500
    concurrency: int = 4
    skip_sitemaps: str = ""
    wordpress: bool = True   # False: the fixer leaves this site alone
    skip_fix: str = ""      # regex of URL paths the fixer must not touch (non-WordPress sections)
    noindex_ok: str = ""    # regex of URL paths that are meant to be noindex (no alert when one turns noindex)
    ga4_properties: list[str] = field(default_factory=list)  # Google Analytics 4 property IDs, first with data wins
    bing_site: str = ""     # Bing Webmaster site URL; found automatically when empty
    max_fixes_per_run: int = 0   # 0 = no limit; a small number spreads edits over runs for a fragile server
    fix_pause: float = 0.0       # seconds to wait after each save on this site (0 = the run's default)
    # OneLink as the owner set it up in Associates Central (ace/onelink.py checks it, never writes it):
    # {ad_instance_id: str, regional_tags: {<country code>: <tracking id>}, verified: "YYYY-MM-DD"}
    onelink: dict = field(default_factory=dict)
    cloudflare_zone: str = ""          # Cloudflare zone id; looked up by domain when empty (ace/cdn.py)
    purge: bool = False                # purge this site's Cloudflare cache for a changed URL (ace/cdn.py)
    purge_everything_ok: bool = False  # if a URL stays stale after its own purge, purge the whole zone once
    default_tag_ok: bool = False       # the action pack may offer default_tag for this site's untagged links
    guard: bool | str = True           # `guard: off`: no circuit breaker or expansion cap on this site (ace/guard.py)
    # The owner's pause of this engine's optional edits on the site, with the reason (and date): another
    # engine owns its posts for now. The scheduled weekly fix then makes compliance fixes and Amazon's
    # 24-hour fallback box only; seo-copy saves nothing there. Never paused: the daily box upkeep,
    # heal/rollback and pages the owner names (dashboard actions, --url). See paused() below.
    edits_paused: bool | str = ""


@dataclass
class Config:
    account_tag_prefix: str
    marketplace: str
    sites: list[Site]
    # {ASIN: search phrase to link instead, or None to reuse the link's own text}
    blocked_asins: dict[str, str | None] = field(default_factory=dict)
    auto_fix: list[str] = field(default_factory=list)
    box_min_clicks: int = 1
    box_needs_demand: bool = False  # new boxes only where the page is indexed or shows demand (score.has_demand)
    repository: str = ""   # owner/name on GitHub, for the dashboard's action links
    default_tag: str = ""  # tracking ID for product boxes on sites with no tag of their own
    # {tracking ID: "YYYY-MM-DD"}: the day the owner saw it listed in Associates Central > Manage Tracking IDs.
    # An imported Associates export that lists the ID confirms it too (associates.registration).
    tracking_ids_verified: dict[str, str] = field(default_factory=dict)

    def site(self, domain: str) -> Site:
        for s in self.sites:
            if s.domain == domain:
                return s
        raise KeyError(f"{domain} is not in sites.yaml")


def pause_reason(site) -> str:
    """Why the owner paused this engine's optional edits on `site` ('' when not paused). `edits_paused: true`
    pauses without a reason; false, no, off, 0 and an empty value do not pause."""
    value = getattr(site, "edits_paused", "")
    if value is True:
        return "paused in sites.yaml"
    text = "" if value in (None, False) else str(value).strip()
    return "" if text.lower() in ("", "false", "no", "off", "0") else text


def paused(cfg: "Config", only_sites: list[str] | None = None) -> dict[str, str]:
    """{domain: reason} for the sites (all, or `only_sites`) whose owner paused this engine's optional edits."""
    return {s.domain: f"edits paused in sites.yaml: {why}" for s in cfg.sites
            if (not only_sites or s.domain in only_sites) and (why := pause_reason(s))}


def load(path: str | Path = "sites.yaml") -> Config:
    raw = yaml.safe_load(Path(path).read_text())
    defaults = raw.get("defaults", {})
    sites = []
    for entry in raw["sites"]:
        merged = {**defaults, **entry}
        merged.setdefault("name", entry["domain"])
        sites.append(Site(**merged))
    return Config(
        account_tag_prefix=raw.get("account_tag_prefix", ""),
        marketplace=raw.get("marketplace", "www.amazon.com"),
        sites=sites,
        blocked_asins=_blocked(raw.get("blocked_asins")),
        auto_fix=list(raw.get("auto_fix") or []),
        box_min_clicks=int(raw.get("box_min_clicks", 1)),
        box_needs_demand=bool(raw.get("box_needs_demand", False)),
        repository=str(raw.get("repository") or ""),
        default_tag=str(raw.get("default_tag") or ""),
        tracking_ids_verified={str(k): str(v) for k, v in (raw.get("tracking_ids_verified") or {}).items() if v},
    )


def _blocked(value) -> dict[str, str | None]:
    """Accept either a list of ASINs or a mapping of ASIN to replacement search phrase."""
    if isinstance(value, dict):
        return {str(k): (str(v) if v else None) for k, v in value.items()}
    return {str(k): None for k in (value or [])}


def norm_url(url: str) -> str:
    """Join key for a page: host without www, path without trailing slash, no query or fragment."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:  # malformed page-supplied URL (https://[site-url]/post/): normalise by hand
        rest = url.strip().split("#", 1)[0].split("?", 1)[0]
        rest = rest.split("://", 1)[1] if "://" in rest else rest.removeprefix("//")
        host, _, path = rest.partition("/")
        return f"{host.lower().removeprefix('www.')}{('/' + path).rstrip('/') if path else ''}"
    host = parts.netloc.lower().removeprefix("www.")
    path = parts.path.rstrip("/")
    return f"{host}{path}"
