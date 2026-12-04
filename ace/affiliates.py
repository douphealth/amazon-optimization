"""Non-Amazon affiliate programs: the owner's programs, where they are linked, and linking mentions.

data/affiliates/programs.yaml lists the owner's own programs (link, brand regex, the sites each may be
linked on, optionally `status: paused` or `status: retired`); only the owner edits it. Whether each program's link
still works is kept in data/affiliates/inventory.json (`status`), which the weekly run rewrites.
This module:

  load()           reads and validates that file (link host on the program's domain, ID parameter
                   present, brand regex compiles and never matches an empty string), with each
                   program's active/dead status from the inventory beside it
  classify(href)   names the program (by domain and ID parameter, or by the link's host and path for
                   a program with no ID parameter; `foreign` when the ID is not the owner's) or the
                   affiliate network a link belongs to, or None
  audit_html()     the page's affiliate links [{program, href, rel_ok}] and the programs whose
                   unlinked mentions link_mentions() would link: what the audit stores (no text)
  link_mentions()  links the first plain-text mention of each allowed program a post does not link
  unlink_retired() takes the owner's own links to a retired program out of a post body (the
                   link text stays)
  check_links()    is each program's link still alive? (`ace affiliates --check`; record_status()
                   writes the answer to the inventory)
  skipped()        the programs never to link again on a page (data/affiliates/skip.json): an
                   engine-added link an editor removed, or a save `ace rollback` undid
  discover()       data/affiliates/inventory.json from a saved audit (`ace affiliates --discover`)

Mentions are only linked in paragraph, list-item and table-cell text a reader sees: never in
headings, existing links, comments, scripts, styles, code, shortcodes (an enclosing shortcode's
content included: it renders as a button, tab or caption), the engine's own
box or disclosure, site chrome, or blocks another plugin owns. Nothing here contacts WordPress.
"""
from __future__ import annotations

import fcntl
import html as htmllib
import json
import os
import re
import sys
import time
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from itertools import accumulate
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import yaml

from . import safeio
from . import htmlscan
from .config import norm_url

PROGRAMS = Path("data/affiliates/programs.yaml")
INVENTORY = Path("data/affiliates/inventory.json")
SKIP = Path("data/affiliates/skip.json")  # per page, programs the engine must never link again (opt-outs)
STATUSES = ("active", "dead", "paused", "retired")
OFF = ("paused", "retired")  # the owner's choice in programs.yaml: no new links, no link check
REL = "sponsored nofollow noopener"
REL_TOKENS = tuple(REL.split())
MAX_PROGRAMS = 3   # a post links at most this many of the programs allowed on its site
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# Pages about the site itself (about, contact, the disclosure, legal and editorial policies) never get
# program links: a referral link there reads as an advert inside a trust page. A slug is such a page
# when it opens with trust words (TRUST_WORDS, at least one of TRUST_CORE) and what follows is nothing,
# the site's own name ("review-methodology-affiliate-marketing-for-success") or a person and their
# role ("about-alexios-lead-researcher-editor"). An article that only starts with such a word
# ("affiliate-disclosure-examples", "legal-ai-tools-for-lawyers", "about-face") is not one.
TRUST_CORE = {"about", "contact", "privacy", "terms", "cookie", "cookies", "legal", "imprint", "accessibility",
              "editorial", "disclosure", "disclosures", "disclaimer", "methodology", "refund", "refunds", "returns",
              "shipping"}
TRUST_WORDS = TRUST_CORE | {"affiliate", "amazon", "ftc", "our", "review", "reviews", "us", "me", "of", "and",
                            "service", "use", "conditions", "policy", "policies", "notice", "statement",
                            "guidelines", "standards", "process", "page", "info", "information"}
ROLE_WORDS = {"us", "me", "our", "the", "team", "author", "authors", "editor", "editors", "editorial", "researcher",
              "lead", "founder", "cofounder", "co", "owner", "writer", "writers", "staff", "chief", "in", "and", "of"}


def utility_page(url: str) -> bool:
    """True for a page about the site itself (about, contact, disclosure, legal, editorial policy,
    author archive); False for an article whose slug merely starts with one of those words."""
    split = urlsplit(url)
    parts = [p for p in split.path.lower().split("/") if p]
    if not parts:
        return False
    if parts[0] == "author":
        return True
    words = [w for w in parts[-1].split("-") if w]
    site = (split.hostname or "").lower().removeprefix("www.").split(".")[0]
    for cut in range(1, len(words) + 1):
        head, tail = words[:cut], words[cut:]
        if not all(w in TRUST_WORDS for w in head):
            break
        if not TRUST_CORE.intersection(head):
            continue
        if not tail or "".join(tail) == site:
            return True
        unknown = [w for w in tail if w not in ROLE_WORDS]
        if len(unknown) <= 1 and len(tail) > len(unknown) and head[0] == "about":
            return True  # about-<name>-<role>: the author's page
    return False


class ProgramError(ValueError):
    """programs.yaml is not fit to use. `problems` lists every reason."""

    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def brand_pattern(brand: str) -> re.Pattern:
    """The brand regex as Program matches it: whole words only, not inside a longer word, a
    hostname, an email address or a hyphenated word."""
    return re.compile(rf"(?<![\w./@-])(?:{brand})(?![\w@-]|\.\w)")


@dataclass(eq=False)
class Program:
    name: str
    domain: str
    id_param: str
    link: str
    brand: str
    sites: list[str] = field(default_factory=list)
    status: str = "active"
    checked: str = ""
    tracking_host: str = ""   # the owner's link is on this tracking/short-link host, outside `domain`
    pattern: re.Pattern = field(init=False, repr=False)

    def __post_init__(self):
        try:
            self.pattern = brand_pattern(self.brand)
        except re.error as exc:  # e.g. a global (?i) flag, valid alone but not inside the wrapper
            raise ProgramError([f"{self.name}: brand is not a valid regex ({exc})"]) from exc

    @property
    def owner_id(self) -> str:
        """The owner's ID: the value of id_param in the owner's link; with no id_param (a
        path-identified program), the link's path (/ar/f112...)."""
        if not self.id_param:
            return _path(self.link)
        return (parse_qs(urlsplit(self.link).query).get(self.id_param) or [""])[0]

    def on_domain(self, host: str) -> bool:
        """True when host is the program's domain or a subdomain of it."""
        host = host.lower().split(":")[0]
        return host == self.domain or host.endswith("." + self.domain)

    def owns(self, host: str) -> bool:
        """True when a link on this host goes to the program: its domain, or its tracking host."""
        return self.on_domain(host) or (bool(self.tracking_host) and host.lower().split(":")[0] == self.tracking_host)

    def match(self, href: str) -> str:
        """"owner" when href is the owner's link to the program, "foreign" when it is a link of the
        same shape that carries someone else's ID, else "" (a plain link to the program, or none).

        Query programs: the value of id_param on the program's hosts. Path programs (no id_param):
        the owner's when its host is the link's host and its path the link's path (trailing slash and
        query ignored); someone else's when the path differs but shares the first segment (/ar/...)
        or, on a tracking host, is any other path but the root."""
        try:
            parts = urlsplit((href or "").strip())
            host = (parts.hostname or "").lower()
        except ValueError:
            return ""
        if self.id_param:
            value = (parse_qs(parts.query).get(self.id_param) or [""])[0]
            if not (self.owns(host) and value):
                return ""
            return "foreign" if value != self.owner_id else "owner"
        if not host or host != _host(self.link):
            return ""
        path, mine = parts.path.rstrip("/"), self.owner_id
        if path == mine:
            return "owner"
        first = lambda p: p.strip("/").split("/")[0]
        if path and (first(path) == first(mine) or host == self.tracking_host):
            return "foreign"
        return ""

    def allowed_on(self, site: str) -> bool:
        """True when the engine may add a link to this program on `site` today."""
        return self.status == "active" and site in self.sites


def today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _path(url: str) -> str:
    """The URL's path without its trailing slash ("" for the root)."""
    try:
        return urlsplit(url.strip()).path.rstrip("/")
    except ValueError:
        return ""


def check_entry(entry, known_sites: set[str] | None = None) -> list[str]:
    """Problems with one programs.yaml entry ([] when it is fit to use)."""
    if not isinstance(entry, dict):
        return ["an entry is not a mapping"]
    name = str(entry.get("name") or "?")
    problems = [f"{name}: missing {k}" for k in ("name", "domain", "link", "brand", "sites")
                if not entry.get(k)]
    if problems:
        return problems
    domain, link, param = str(entry["domain"]).lower(), str(entry["link"]), str(entry.get("id_param") or "")
    tracking = str(entry.get("tracking_host") or "").lower()
    parts = urlsplit(link)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https":
        problems.append(f"{name}: link must be https")
    on_domain = host == domain or host.endswith("." + domain)
    if tracking and (tracking == domain or tracking.endswith("." + domain)):
        problems.append(f"{name}: tracking_host {tracking} is on {domain}: leave it out")
    elif tracking and host != tracking:
        problems.append(f"{name}: link host {host or '(none)'} is not the tracking_host {tracking}")
    elif not on_domain and not tracking:
        problems.append(f"{name}: link host {host or '(none)'} is not {domain} or a subdomain of it")
    if param and not (parse_qs(parts.query).get(param) or [""])[0]:
        problems.append(f"{name}: link does not carry the program's ID parameter {param}=")
    elif not param and not parts.path.strip("/"):
        problems.append(f"{name}: link has no id_param and no path to identify the owner")
    try:
        brand = re.compile(str(entry["brand"]))
        brand_pattern(str(entry["brand"]))  # also as Program wraps it: a global flag such as (?i) fails only there
        if brand.fullmatch("") or brand.search(""):
            problems.append(f"{name}: brand matches an empty string")
    except re.error as exc:
        problems.append(f"{name}: brand is not a valid regex ({exc})")
    if entry.get("status", "active") not in STATUSES:
        problems.append(f"{name}: status must be one of {', '.join(STATUSES)}")
    checked = str(entry.get("checked") or "")
    if checked and not DATE.match(checked):
        problems.append(f"{name}: checked must be a YYYY-MM-DD date")
    sites = entry["sites"]
    if not isinstance(sites, list) or not all(isinstance(s, str) for s in sites):
        problems.append(f"{name}: sites must be a list of domains")
    elif known_sites is not None:
        problems += [f"{name}: site {s} is not in sites.yaml" for s in sites if s not in known_sites]
    return problems


def parse_programs(raw, known_sites: set[str] | None = None) -> list[Program]:
    """Programs from the parsed YAML document. Raises ProgramError listing every problem."""
    entries = (raw or {}).get("programs") if isinstance(raw, dict) else None
    if not isinstance(entries, list):
        raise ProgramError(["programs.yaml needs a `programs:` list"])
    problems: list[str] = []
    for entry in entries:
        problems += check_entry(entry, known_sites)
    names = Counter(str(e.get("name")) for e in entries if isinstance(e, dict))
    domains = Counter(str(e.get("domain")).lower() for e in entries if isinstance(e, dict))
    problems += [f"{n}: name used twice" for n, c in names.items() if c > 1]
    problems += [f"{d}: domain used twice" for d, c in domains.items() if c > 1]
    if problems:
        raise ProgramError(problems)
    return [Program(name=str(e["name"]), domain=str(e["domain"]).lower(), id_param=str(e.get("id_param") or ""), link=str(e["link"]),
                    brand=str(e["brand"]), sites=list(e["sites"]), status=str(e.get("status") or "active"),
                    checked=str(e.get("checked") or ""), tracking_host=str(e.get("tracking_host") or "").lower())
            for e in entries]


def load(path: str | Path = PROGRAMS, known_sites: set[str] | None = None, inventory: str | Path | None = None) -> list[Program]:
    """The programs in programs.yaml ([] when the file does not exist), each with the status the
    last link check recorded in the inventory (default: inventory.json beside the file). A program
    the owner paused or retired in programs.yaml stays so whatever the check says."""
    path = Path(path)
    if not path.exists():
        return []
    programs = parse_programs(yaml.safe_load(path.read_text()), known_sites)
    apply_status(programs, load_inventory(path.parent / INVENTORY.name if inventory is None else inventory))
    return programs


def apply_status(programs: list[Program], inventory: dict | None) -> None:
    """Set each program's status (active | dead) and checked day from inventory["status"]."""
    recorded = (inventory or {}).get("status")
    if not isinstance(recorded, dict):
        return
    for program in programs:
        entry = recorded.get(program.name)
        if program.status in OFF or not isinstance(entry, dict) or entry.get("status") not in ("active", "dead"):
            continue
        program.status = entry["status"]
        checked = str(entry.get("checked") or "")
        program.checked = checked if DATE.match(checked) else program.checked


_CACHE: dict = {}


def default_programs(path: str | Path = PROGRAMS) -> list[Program]:
    """programs.yaml as it is now, read again only when the file changes."""
    path = Path(path)
    try:
        key = (str(path.resolve()), path.stat().st_mtime_ns)
    except OSError:
        return []
    inventory = path.parent / INVENTORY.name
    key += (inventory.stat().st_mtime_ns if inventory.exists() else 0,)
    if key not in _CACHE:
        _CACHE.clear()
        _CACHE[key] = load(path)
    return _CACHE[key]


def load_problem(path: str | Path = PROGRAMS, known_sites: set[str] | None = None) -> str:
    """Why programs.yaml does not load ("" when it does, or when there is no such file): what
    `ace health` writes into data/health.json, since a broken file switches the feature off."""
    try:
        load(path, known_sites)
    except ProgramError as exc:
        return "; ".join(exc.problems)
    except (yaml.YAMLError, OSError) as exc:
        return f"{type(exc).__name__}: {exc}"
    return ""


_WARNED: set = set()


def usable_programs(path: str | Path = PROGRAMS) -> list[Program]:
    """default_programs(), or none at all (said once) when programs.yaml does not load: a mistake in
    that file must not stop the audit or the Amazon fixes. `ace affiliates` and the tests refuse it."""
    try:
        return default_programs(path)
    except (ProgramError, yaml.YAMLError) as exc:
        if str(path) not in _WARNED:
            _WARNED.add(str(path))
            print(f"{path} does not load, so no other affiliate program is used: {exc}")
        return []


# ---------- classify ----------

# Tracking links of the affiliate networks, matched against "host/path?query". Each pattern names
# the network's redirect host or link shape, never its homepage: an article that links awin.com or
# impact.com to talk about the network is not an affiliate link.
_SUB = r"^(?:[\w-]+\.)*"
NETWORKS = [
    ("impact", _SUB + r"(?:sjv\.io|pxf\.io|7eer\.net|ojrq\.net|evyy\.net|r9cb\.net|vxf\.io|ttcm\.net|hfme\.net|uqhv\.net)/"),
    ("shareasale", r"^(?:www\.)?shareasale\.com/r\.cfm|" + _SUB + r"shrsl\.com/"),
    ("awin", _SUB + r"(?:awin1\.com|zenaps\.com)/"),
    ("cj", _SUB + r"(?:anrdoezrs|dpbolvw|jdoqocy|kqzyfj|tkqlhce|qksrv|emjcd|lduhtrp|afcyhf|ftjcfx|awltovhc|apmebf|tqlkg|yceml|vofzpwh|xkojdo)\.(?:net|com)/"),
    ("rakuten", _SUB + r"linksynergy\.com/"),
    ("clickbank", _SUB + r"hop\.clickbank\.net/"),
    ("skimlinks", r"^go\.skimresources\.com/"),
    ("sovrn", r"^(?:redirect\.)?viglink\.com/|" + _SUB + r"sovrn\.co/"),
    ("partnerstack", _SUB + r"grsm\.io/|[?&]ps_partner_key="),
    ("avantlink", r"^(?:www\.)?avantlink\.com/click\.php"),
    ("flexoffers", _SUB + r"(?:flexlinkspro\.com|flexlinks\.com)/"),
    ("refersion", _SUB + r"refersion\.com/l/|[?&]rfsn="),
    ("digistore", r"^(?:www\.)?digistore24\.com/redir/"),
    ("ebay", r"^rover\.ebay\.com/|^(?:www\.)?ebay\.(?:com|us)/.*[?&]campid="),
    ("walmart", r"^goto\.walmart\.com/"),
    ("target", r"^goto\.target\.com/"),
    ("bestbuy", r"^bestbuy\.7tiv\.net/"),
    ("impact", r"^[^/]+/c/\d+/\d+/\d+(?:[/?]|$)"),  # an Impact link on a brand's own tracking domain (checked last)
]
NETWORK_RES = [(name, re.compile(pattern, re.I)) for name, pattern in NETWORKS]
ID_PARAMS = re.compile(r"^(?:tid|ref|ref_id|refid|aff|affid|aff_id|affiliate|affiliate_id|via|fpr|irclickid|partner|partner_id|"
                       r"aid|a_aid|sscid|clickref|subid|u1|campid|ps_partner_key|rfsn)$", re.I)


@dataclass
class Hit:
    kind: str                  # program | network
    name: str                  # the program's name, or the network's
    host: str
    ids: dict[str, str] = field(default_factory=dict)
    foreign: bool = False      # a program link carrying an ID that is not the owner's (someone else earns)


def classify(href: str, programs: list[Program] | None = None) -> Hit | None:
    """The owner's program (its domain and ID parameter, or its link's host and path) or the affiliate
    network an absolute link belongs to; None for any other link. A program link whose ID is not the owner's is still the
    program's, marked `foreign`. Amazon is handled by ace/page.py, not here."""
    try:
        parts = urlsplit((href or "").strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https", "") or not host:
        return None
    query = parse_qs(parts.query)
    for program in usable_programs() if programs is None else programs:
        if not program.id_param:  # path-identified (and tracking-host) programs
            kind = program.match(href)
            if kind:
                return Hit("program", program.name, host, {"path": parts.path.rstrip("/")}, foreign=kind == "foreign")
            continue
        value = (query.get(program.id_param) or [""])[0]
        if program.owns(host) and value:
            return Hit("program", program.name, host, {program.id_param: value}, foreign=value != program.owner_id)
    target = f"{host}{parts.path or '/'}" + (f"?{parts.query}" if parts.query else "")
    for name, pattern in NETWORK_RES:
        if pattern.search(target):
            return Hit("network", name, host, {k: v[0] for k, v in query.items() if ID_PARAMS.match(k)})
    return None


def rel_ok(rel: str | None) -> bool:
    return "sponsored" in (rel or "").lower().split()


# ---------- where text may be linked ----------

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr", "param"}
# Never link text inside these.
EXCLUDE = {"h1", "h2", "h3", "h4", "h5", "h6", "a", "code", "pre", "kbd", "samp", "var", "button", "select", "label",
           "svg", "math", "nav", "header", "footer", "aside", "form", "figcaption"}
CHROME = {"nav", "header", "footer", "aside", "form"}
EXCLUDE_CLASSES = {"ace-quick-picks", "ace-disclosure", "comments-area", "comment-list", "comment-content", "comment-body"}
# The article inside a whole rendered page, in the markup WordPress themes use. A post body has none.
CONTENT_CLASSES = {"entry-content", "post-content", "td-post-content", "article-content", "single-content", "the-content"}
CONTAINERS = {"p", "li", "td"}
# Phrasing elements: text inside them, at the top level of a classic post, is still a paragraph wpautop wraps.
INLINE = {"a", "abbr", "b", "bdi", "bdo", "big", "cite", "code", "data", "del", "dfn", "em", "font", "i", "ins", "kbd", "mark",
          "q", "s", "samp", "small", "span", "strike", "strong", "sub", "sup", "time", "tt", "u", "var"}
P_CLOSERS = {"address", "article", "aside", "blockquote", "details", "div", "dl", "fieldset", "figcaption", "figure", "footer",
             "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "main", "nav", "ol", "p", "pre", "section", "table", "ul"}
P_PARENT_ENDS = {"div", "li", "td", "th", "blockquote", "section", "article", "body", "main", "figure", "details", "ul", "ol", "table"}
_CLOSING_SHORTCODE = re.compile(r"\[/[a-zA-Z_][\w-]*\]")


def _classes(tag: htmlscan.StartTag) -> set[str]:
    attr = tag.attr("class")
    return set((attr.value or "").split()) if attr is not None and attr.value else set()


def _close(tokens: list, k: int, end: int) -> int:
    """Where the element opened by tokens[k] ends (after its end tag), counting nested elements of
    the same name. An element that never closes runs to `end`: excluded text stays excluded."""
    name, depth = tokens[k].name, 1
    for j in range(k + 1, len(tokens)):
        tok = tokens[j]
        if isinstance(tok, htmlscan.StartTag) and tok.name == name and not tok.self_closing:
            if name == "a":   # anchors do not nest: a new <a> closes the open one
                return tok.start
            depth += 1
        elif isinstance(tok, htmlscan.EndTag) and tok.name == name:
            depth -= 1
            if not depth:
                return tok.end
    return end


def _container_end(tokens: list, k: int, end: int) -> int:
    """Where a <p>, <li> or <td> ends, including the end tags HTML lets an author leave out."""
    name = tokens[k].name
    if name == "p":
        for j in range(k + 1, len(tokens)):
            tok = tokens[j]
            if isinstance(tok, htmlscan.EndTag) and (tok.name == "p" or tok.name in P_PARENT_ENDS):
                return tok.start
            if isinstance(tok, htmlscan.StartTag) and tok.name in P_CLOSERS:
                return tok.start
        return end
    lists, siblings = ({"ul", "ol"}, {"li"}) if name == "li" else ({"table"}, {"td", "th", "tr"})
    depth = 0
    for j in range(k + 1, len(tokens)):
        tok = tokens[j]
        if isinstance(tok, htmlscan.StartTag) and not tok.self_closing:
            if tok.name in lists:
                depth += 1
            elif tok.name in siblings and not depth:
                return tok.start
        elif isinstance(tok, htmlscan.EndTag):
            if tok.name in lists:
                if not depth:
                    return tok.start
                depth -= 1
            elif (tok.name == name or tok.name in siblings) and not depth:
                return tok.end if tok.name == name else tok.start
    return end


class _Spans:
    """Ranges [start, end) of the document; `at in spans` in O(log n), nested or overlapping ranges included."""

    def __init__(self, spans):
        spans = sorted(spans)
        self.starts = [s for s, _ in spans]
        self.reach = list(accumulate((e for _, e in spans), max))  # the furthest end among ranges starting so far

    def __contains__(self, at: int) -> bool:
        i = bisect_right(self.starts, at)
        return i > 0 and self.reach[i - 1] > at


class _Doc:
    """A post body or a rendered page, read once: its anchors, and (when a mention is looked for)
    the text a mention may be linked in. Only a rendered page (`page`, from audit_html) has an
    article root (CONTENT_CLASSES): a post body is the article itself, so a wrapper of the same
    class inside it never narrows it (anchors outside the wrapper still count as linked)."""

    def __init__(self, html: str, page: bool = False):
        self.html = html
        self.tokens = list(htmlscan.scan(html))
        n, chrome, self.root = len(html), [], None
        for k, tok in enumerate(self.tokens):
            if not isinstance(tok, htmlscan.StartTag) or tok.self_closing or tok.name in VOID:
                continue
            if tok.name in CHROME:
                chrome.append((tok.start, _close(self.tokens, k, n)))
            if page and self.root is None and _classes(tok) & CONTENT_CLASSES:
                self.root = (tok.start, _close(self.tokens, k, n))
        self.chrome = _Spans(chrome)
        self.anchors: list[tuple[str, str, bool]] = []  # (href, rel, in site chrome) of every anchor in the article
        for tok in self.tokens:
            if isinstance(tok, htmlscan.StartTag) and tok.name == "a" and self.in_root(tok.start):
                href, rel = tok.attr("href"), tok.attr("rel")
                self.anchors.append((htmllib.unescape(href.value or "") if href is not None else "",
                                     (rel.value or "") if rel is not None else "", tok.start in self.chrome))
        self._segments: list[tuple[int, int]] | None = None

    def in_root(self, at: int) -> bool:
        return self.root is None or self.root[0] <= at < self.root[1]

    @property
    def segments(self) -> list[tuple[int, int]]:
        """Text a mention may be linked in, in document order: inside <p>, <li> or <td>, outside
        every excluded element, raw text, shortcode and block another plugin owns. In a classic
        post body (no block markup, not a whole page), text at the top level, outside every block
        element, counts too: WordPress's wpautop turns those blank-line-separated runs into the
        <p> paragraphs the audit sees on the live page."""
        if self._segments is None:
            self._segments = self._read_segments()
        return self._segments

    def _read_segments(self) -> list[tuple[int, int]]:
        html, tokens, n = self.html, self.tokens, len(self.html)
        excluded, containers = [], []
        for k, tok in enumerate(tokens):
            if not isinstance(tok, htmlscan.StartTag) or tok.self_closing or tok.name in VOID:
                continue
            ident = tok.attr("id")
            if tok.name in EXCLUDE or _classes(tok) & EXCLUDE_CLASSES or (ident is not None and ident.value == "comments"):
                excluded.append((tok.start, _close(tokens, k, n)))
            if tok.name in CONTAINERS:
                containers.append((tok.start, _container_end(tokens, k, n)))
        excluded, containers = _Spans(excluded), _Spans(containers)
        shortcodes = _shortcode_spans(html)
        segments: list[tuple[int, int]] = []
        blocks: list[str] = []
        pos, raw = 0, False
        classic = self.root is None and not any(isinstance(t, htmlscan.Comment) and htmlscan.BLOCK.match(t.text) for t in tokens)
        open_elements: list[str] = []  # block-level elements open at this point (classic bodies only)

        def gap(start: int, end: int) -> None:
            if (end <= start or raw or any(not htmlscan.core_block(b) for b in blocks) or not self.in_root(start)
                    or not (start in containers or (classic and not open_elements)) or start in excluded):
                return
            segments.extend(shortcodes.outside(start, end))

        for tok in tokens:
            gap(pos, tok.start)
            if classic:
                _track(open_elements, tok)
            if isinstance(tok, htmlscan.Comment):
                block = htmlscan.BLOCK.match(tok.text)
                if block:
                    closing, name, self_closing = block.groups()
                    if closing and name in blocks:
                        del blocks[len(blocks) - 1 - blocks[::-1].index(name):]
                    elif not closing and not self_closing:
                        blocks.append(name)
            raw = isinstance(tok, htmlscan.StartTag) and tok.name in htmlscan.RAW_TEXT and not tok.self_closing
            pos = tok.end
        gap(pos, n)
        return segments

    def mentions(self, program: "Program"):
        """(start, end) of every mention of the program in linkable text, in document order."""
        segments = self.segments
        if not segments:
            return
        starts = [s for s, _ in segments]
        for m in program.pattern.finditer(self.html):
            i = bisect_right(starts, m.start()) - 1
            if i >= 0 and m.end() <= segments[i][1] and not _in_reference(self.html, m.start(), m.end()):
                yield m.start(), m.end()


_REFERENCE = re.compile(r"&(?:#[0-9]+|#[xX][0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]*);?")
_REF_CHAR = re.compile(r"[#A-Za-z0-9]")


def _in_reference(html: str, start: int, end: int) -> bool:
    """True when html[start:end] starts or ends inside an HTML character reference (&amp;, &gt;,
    &mdash;, &#038;, &Delta; ...): a brand named like an entity must never be wrapped inside one."""
    i = start
    while i > 0 and start - i < 32 and _REF_CHAR.match(html, i - 1):
        i -= 1
    if i > 0 and html[i - 1] == "&" and _REFERENCE.match(html, i - 1):
        return True
    amp = html.rfind("&", start, end)
    if amp >= 0:
        ref = _REFERENCE.match(html, amp)
        if ref and ref.end() > end:
            return True
    return False


def _track(open_elements: list[str], tok) -> None:
    """Keep the stack of block-level elements open after `tok` (end tags left out are tolerated)."""
    if isinstance(tok, htmlscan.StartTag):
        if tok.self_closing or tok.name in VOID or tok.name in INLINE:
            return
        if open_elements and open_elements[-1] == "p" and tok.name in P_CLOSERS:
            open_elements.pop()
        if open_elements and tok.name == open_elements[-1] and tok.name in {"li", "td", "th", "tr", "dt", "dd"}:
            open_elements.pop()
        open_elements.append(tok.name)
    elif isinstance(tok, htmlscan.EndTag) and tok.name in open_elements:
        del open_elements[len(open_elements) - 1 - open_elements[::-1].index(tok.name):]


def _read(html: str, page: bool = False) -> _Doc:
    return _Doc(html, page)


class _Cuts:
    """Sorted, merged ranges [start, end) of the document a mention is never linked in."""

    def __init__(self, spans):
        merged: list[list[int]] = []
        for start, end in sorted(spans):
            if merged and start <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        self.starts = [s for s, _ in merged]
        self.ends = [e for _, e in merged]

    def outside(self, start: int, end: int):
        """The parts of [start, end) outside every range."""
        at = start
        for i in range(bisect_right(self.ends, start), len(self.starts)):
            s, e = self.starts[i], self.ends[i]
            if s >= end:
                break
            if s > at:
                yield (at, s)
            at = max(at, e)
        if end > at:
            yield (at, end)


_SHORTCODE_OPEN = re.compile(r"\[(/)?([a-zA-Z_][\w-]*)")


def _shortcode_spans(html: str) -> _Cuts:
    """Every shortcode in a post body: a self-closing one ([name attr="..."]) is its tag, an
    enclosing one is the whole span from [name ...] to its matching [/name], content included.
    The content is what the shortcode renders (a button, a tab, a caption, a heading): a link put
    there would sit inside the shortcode's own link or markup. As in WordPress, an opening tag
    encloses up to the first [/name] after it."""
    spans: list[tuple[int, int]] = []
    open_tags: dict[str, list[tuple[int, int]]] = {}
    i = 0
    while True:
        m = _SHORTCODE_OPEN.search(html, i)
        if not m:
            break
        at, closing, name = m.start(), m.group(1), m.group(2)
        if closing:
            close = _CLOSING_SHORTCODE.match(html, at)
            if not close:
                i = at + 1
                continue
            spans.append((at, close.end()))
            stack = open_tags.get(name)
            if stack:
                spans.append((stack[0][0], close.end()))  # the earliest open tag encloses everything up to here
                stack.clear()
            i = close.end()
            continue
        end = htmlscan._shortcode_end(html, at)
        if end < 0:
            i = at + 1
            continue
        spans.append((at, end))
        if not html[at:end].endswith("/]"):
            open_tags.setdefault(name, []).append((at, end))
        i = end
    return _Cuts(spans)


def _foreign(href: str, program: Program) -> bool:
    """True when href is a link to the program carrying someone else's ID."""
    if not program.id_param:
        return program.match(href) == "foreign"
    try:
        value = (parse_qs(urlsplit(href.strip()).query).get(program.id_param) or [""])[0]
    except ValueError:
        return False
    return bool(value) and value != program.owner_id


def _linked(doc: _Doc, program: Program) -> bool:
    """True when the post links the program as the owner's: a link on its domain that carries the
    owner's ID or no ID. A link with someone else's ID (affiliate_foreign_id) is not the owner's."""
    return any(program.owns(_host(href)) and not _foreign(href, program) for href, _, _ in doc.anchors)


def _plan(html: str, programs: list[Program], site: str, max_programs: int = MAX_PROGRAMS,
          doc: _Doc | None = None, skip=frozenset()) -> list[tuple[Program, int, int]]:
    """(program, start, end) of each mention link_mentions() links: the first mention, in the text
    a reader sees, of each active program allowed on `site` that the post does not link yet, earliest
    first, while the post links fewer than `max_programs` of the programs allowed on the site.
    Programs named in `skip` (opted out on this page, see skipped()) are never linked."""
    mine = [p for p in programs if site in p.sites]
    if not mine:
        return []
    doc = doc or _read(html)
    linked = {p.name for p in mine if _linked(doc, p)}
    slots = max_programs - len(linked)
    wanted = [p for p in mine if p.allowed_on(site) and p.name not in linked and p.name not in skip]
    if slots <= 0 or not wanted:
        return []
    found = [(start, end, program) for program in wanted for start, end in doc.mentions(program)]
    chosen: list[tuple[Program, int, int]] = []
    for start, end, program in sorted(found, key=lambda f: (f[0], -f[1])):
        if len(chosen) == slots:
            break
        if any(p is program or (start < e and s < end) for p, s, e in chosen):
            continue
        chosen.append((program, start, end))
    return chosen


def linked_programs(html: str, programs: list[Program], site: str) -> set[str]:
    """Names of the programs allowed on `site` that the HTML links with an <a> (any ID)."""
    mine = [p for p in programs if site in p.sites]
    if not mine:
        return set()
    doc = _read(html)
    return {p.name for p in mine if _linked(doc, p)}


RENDER_REMOVED = "affiliate_link_removed_at_render"


def render_removed(reports: str | Path = "reports") -> dict[str, list[str]]:
    """Pages whose newest affiliate verdict in the weekly fix-logs (reports/YYYY-MM-DD/fix-log.csv) is
    RENDER_REMOVED: the post links the program, the page a reader gets does not (a plugin or snippet
    removes it when the page is shown). {url: [program names]}. The engine never fights that layer."""
    import csv
    latest: dict[str, tuple[str, list[str]]] = {}
    for log in sorted(Path(reports).glob("*/fix-log.csv")):
        if not DATE.match(log.parent.name):
            continue
        try:
            with log.open(newline="") as f:
                for r in csv.DictReader(f):
                    status, url = r.get("status") or "", r.get("url") or ""
                    linking = {"affiliate_links", "affiliate_rel"} & set((r.get("fixes") or "").split())  # not affiliate_retired
                    if status == RENDER_REMOVED or linking or status == "no_linkable_mention_in_post_body":
                        names = (r.get("changes") or "").split("programs: ", 1)
                        latest[url] = (status, [n.strip() for n in names[1].split(",") if n.strip()] if len(names) > 1 else [])
        except (OSError, csv.Error):
            continue
    return {url: names for url, (status, names) in sorted(latest.items()) if status == RENDER_REMOVED}


def would_link(html: str, programs: list[Program], site: str, max_programs: int = MAX_PROGRAMS, skip=frozenset()) -> list[Program]:
    """The programs link_mentions() would link in this post body (none: it has no linkable mention)."""
    return [p for p, _, _ in sorted(_plan(html, programs, site, max_programs, skip=skip), key=lambda c: c[1])]


def anchor_open(program: Program) -> str:
    """The start tag link_mentions() writes for a program."""
    return f'<a href="{htmllib.escape(program.link, quote=True)}" rel="{REL}" target="_blank">'


def first_added(html: str, linked: list[Program]) -> int | None:
    """Where the first link link_mentions() added for these programs starts, or None."""
    found = [at for at in (html.find(anchor_open(p)) for p in linked) if at >= 0]
    return min(found) if found else None


def link_mentions(html: str, programs: list[Program], site: str, max_programs: int = MAX_PROGRAMS,
                  skip=frozenset()) -> tuple[str, list[Program]]:
    """Link the first unlinked mention of each allowed program, as
    <a href="LINK" rel="sponsored nofollow noopener" target="_blank">mention</a>.
    Returns (html, programs linked). The html is returned as it was when nothing is linked, and a
    second run links nothing more (a linked program counts as linked, and toward max_programs)."""
    chosen = _plan(html, programs, site, max_programs, skip=skip)
    if not chosen:
        return html, []
    out = html
    for program, start, end in sorted(chosen, key=lambda c: c[1], reverse=True):
        anchor = f"{anchor_open(program)}{html[start:end]}</a>"
        out = out[:start] + anchor + out[end:]
    return out, [p for p, _, _ in sorted(chosen, key=lambda c: c[1])]


def audit_html(html: str, programs: list[Program] | None, site: str, max_programs: int = MAX_PROGRAMS,
               skip=frozenset()) -> tuple[list[dict], list[str]]:
    """What the audit stores about a crawled page: its affiliate links outside site chrome
    [{program, href, rel_ok}] (program is the network's name for network links; a link to one of the
    owner's programs carrying someone else's ID also has id_ok: false), and the programs
    link_mentions() would link on it. No article text."""
    programs = usable_programs() if programs is None else programs
    doc = _read(html, page=True)
    links = []
    for href, rel, in_chrome in doc.anchors:
        if in_chrome:
            continue
        hit = classify(href, programs)
        if hit is not None:
            links.append({"program": hit.name, "href": href, "rel_ok": rel_ok(rel), **({"id_ok": False} if hit.foreign else {})})
    mentions = [p.name for p, _, _ in _plan(html, programs, site, max_programs, doc, skip=skip)]
    return links, mentions


# ---------- retired programs: the owner's own links taken out ----------

RETIRED_AT_RENDER = "retired_link_added_at_render"
# The owner rolled back the engine's removal of a retired program's links on this page: never again.
RETIRED_KEPT = "retired_link_kept_after_rollback"
RETIRED_UNDO_WHY = "retired removal rolled back"


def retired(programs: list[Program], site: str) -> list[Program]:
    """The programs the owner retired (programs.yaml `status: retired`) that may be linked on `site`."""
    return [p for p in programs if p.status == "retired" and site in p.sites]


def _owner_program(href: str, programs: list[Program]) -> Program | None:
    return next((p for p in programs if p.match(href) == "owner"), None)


RETIRED_IN_PLUGIN_BLOCK = "retired_link_in_plugin_block"
_LINK_ATTRS = ("href", "rel", "target")


def _button(tag) -> bool:
    """The anchor is a core/button block's own link (the block saves an <a class="wp-block-button__link">
    with or without a url)."""
    return bool(tag.blocks) and tag.blocks[-1] in ("button", "core/button")


def unlink_retired(html: str, programs: list[Program], site: str, skip=(), stats=None) -> tuple[str, list[Program], int]:
    """Unwrap every <a> of the post body that is the owner's own link (the owner's ID, or a path
    program's link path) to a program retired on `site`: the start and end tags go, the inner HTML
    stays exactly as it was. A link carrying someone else's ID and a plain link to the program's site
    are left alone, and so are programs named in `skip` (the owner rolled their removal back on
    this page). Returns (html, programs whose links were removed, links removed); the html is
    returned as it was when there is nothing to remove.

    The block editor's own markup stays valid: a core/button block's link loses only its href (and
    the rel and target that came with it), since the block always saves an <a>; a link inside a
    block another plugin owns is left as it is (editing that HTML makes the editor reject the block,
    or the plugin re-render over it) and counted in stats["retired_left_in_plugin_block"]."""
    gone = [p for p in retired(programs, site) if p.name not in set(skip or ())]
    if not gone:
        return html, [], 0
    edits, hit, removed = [], [], 0
    for tag, inner_start, inner_end, close_end in htmlscan.anchors(html):
        href = tag.attr("href")
        program = _owner_program(htmllib.unescape(href.value or "") if href is not None else "", gone)
        if program is None:
            continue
        if tag.in_foreign_block:
            if stats is not None:
                stats["retired_left_in_plugin_block"] += 1
            continue
        if _button(tag):
            for attr in (a for a in tag.attrs if a.name in _LINK_ATTRS):
                start = attr.start
                while start > tag.start and html[start - 1].isspace():
                    start -= 1
                edits.append((start, attr.end, ""))
        else:
            edits.append((tag.start, close_end, html[inner_start:inner_end]))
        removed += 1
        if program not in hit:
            hit.append(program)
    out = html
    for start, end, text in sorted(edits, reverse=True):
        out = out[:start] + text + out[end:]
    return out, hit, removed


def retired_links(links, programs: list[Program], site: str) -> list[str]:
    """Names of the retired programs (on `site`) whose owner link is among these hrefs, in order."""
    gone, names = retired(programs, site), []
    for href in links:
        program = _owner_program(htmllib.unescape(str(href or "")), gone)
        if program is not None and program.name not in names:
            names.append(program.name)
    return names


def retired_on_page(html: str, programs: list[Program], site: str) -> list[str]:
    """Names of the retired programs whose owner link a rendered page still carries in its article
    (site chrome left out, as the audit does)."""
    return retired_links((href for href, _, in_chrome in _read(html, page=True).anchors if not in_chrome), programs, site)


def retired_pages(inventory: dict | None, programs: list[Program]) -> dict[str, list[str]]:
    """{page url: [retired program names]} for the pages data/affiliates/inventory.json lists with an
    owner link to a program retired on the page's site."""
    out: dict[str, list[str]] = {}
    pages = (inventory or {}).get("pages")
    for url, links in (pages.items() if isinstance(pages, dict) else ()):
        hrefs = [l[1] for l in links if isinstance(l, list) and len(l) >= 2] if isinstance(links, list) else []
        names = retired_links(hrefs, programs, _host(url).removeprefix("www."))
        if names:
            out[norm_url(url)] = names
    return out


# ---------- opt-outs: links the engine added that someone took out ----------

_PROGRAMS_NOTE = re.compile(r"programs: ([^|;]+)")


def load_skip(path: str | Path = SKIP) -> list[dict]:
    """data/affiliates/skip.json: [{url, program, date, why}] ([] when missing or unreadable)."""
    path = Path(path)
    try:
        data = json.loads(path.read_text()) if path.exists() else []
    except (OSError, ValueError):
        return []
    return [e for e in data if isinstance(e, dict) and e.get("url") and e.get("program")] if isinstance(data, list) else []


_SKIP_CACHE: dict = {}


def skipped(url: str, path: str | Path = SKIP) -> set[str]:
    """The programs never to link again on this page."""
    path = Path(path)
    try:
        key = (str(path.resolve()), path.stat().st_mtime_ns)
    except OSError:
        return set()
    if key not in _SKIP_CACHE:
        _SKIP_CACHE.clear()
        by: dict[str, set[str]] = defaultdict(set)
        for e in load_skip(path):
            by[norm_url(str(e["url"]))].add(str(e["program"]))
        _SKIP_CACHE[key] = by
    return set(_SKIP_CACHE[key].get(norm_url(url), ()))


def _merged(*lists) -> list[dict]:
    """Entries by (page, program), the earliest kept."""
    out: dict[tuple[str, str], dict] = {}
    for e in (e for entries in lists for e in entries):
        k = (norm_url(str(e["url"])), str(e["program"]))
        if k not in out or str(e.get("date", "")) < str(out[k].get("date", "")):
            out[k] = e
    return sorted(out.values(), key=lambda e: (norm_url(str(e["url"])), str(e["program"])))


def _write_skip(path: Path, entries: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(entries, indent=1) + "\n")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def retired_kept(url: str, path: str | Path = SKIP) -> set[str]:
    """The retired programs whose removal the owner rolled back on this page (skip.json entries
    `ace rollback` wrote with RETIRED_UNDO_WHY): their links stay."""
    return {str(e["program"]) for e in load_skip(path)
            if e.get("why") == RETIRED_UNDO_WHY and norm_url(str(e["url"])) == norm_url(url)}


def engine_unlinked(ledger_rows, url: str, runs: set[str] | None = None) -> set[str]:
    """The retired programs the edit ledger says the engine took the owner's links to out of this
    page (affiliate_link_removed rows; only in these runs, when given)."""
    names: set[str] = set()
    for row in ledger_rows:
        if row.get("change") != "affiliate_link_removed" or norm_url(row.get("url", "")) != norm_url(url):
            continue
        if runs is not None and row.get("run") not in runs:
            continue
        note = _PROGRAMS_NOTE.search(row.get("detail") or "")
        if note:
            names.update(n.strip() for n in note.group(1).split(",") if n.strip())
    return names


def add_skip(path: str | Path, url: str, programs, why: str, day: str | None = None) -> list[str]:
    """Record that these programs must never be linked again on this page. Returns the names new to the file."""
    path, names = Path(path), [str(getattr(p, "name", p)) for p in programs]
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + ".lock"), "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            entries = load_skip(path)
            have = {(norm_url(str(e["url"])), str(e["program"])) for e in entries}
            new = [n for n in dict.fromkeys(names) if (norm_url(url), n) not in have]
            if new:
                _write_skip(path, _merged(entries, [{"url": url, "program": n, "date": day or today(), "why": why} for n in new]))
            return new
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def engine_linked(ledger_rows, url: str, runs: set[str] | None = None) -> set[str]:
    """The programs the edit ledger (data/edits.csv rows) says the engine linked on this page
    (only in these runs, when given)."""
    names: set[str] = set()
    for row in ledger_rows:
        if row.get("change") != "affiliate_link_added" or norm_url(row.get("url", "")) != norm_url(url):
            continue
        if runs is not None and row.get("run") not in runs:
            continue
        note = _PROGRAMS_NOTE.search(row.get("detail") or "")
        if note:
            names.update(n.strip() for n in note.group(1).split(",") if n.strip())
    return names


def linked_names(html: str, programs: list[Program]) -> set[str]:
    """The programs this body links as the owner's (see _linked)."""
    doc = _read(html)
    return {p.name for p in programs if _linked(doc, p)}


def removed_links(ledger_rows, url: str, raw: str, programs: list[Program]) -> list[str]:
    """Programs the engine linked on this page (per the ledger) that the post body no longer links:
    an editor took the link out, or a rollback restored the body from before it. Opt-outs. A retired
    program is not one: the engine took its links out itself, and never links it again anyway."""
    names = engine_linked(ledger_rows, url) - {p.name for p in programs if p.status == "retired"}
    if not names:
        return []
    return sorted(names - linked_names(raw, programs))


def merge_files(base, ours, theirs) -> int:
    """git merge: both sides' skip.json entries, written into `ours`."""
    try:
        a = json.loads(Path(ours).read_text() or "[]")
        b = json.loads(Path(theirs).read_text() or "[]")
    except (OSError, ValueError) as exc:
        print(f"ace.affiliates merge: {exc}", file=sys.stderr)
        return 1
    keep = lambda d: [e for e in d if isinstance(e, dict) and e.get("url") and e.get("program")] if isinstance(d, list) else []
    _write_skip(Path(ours), _merged(keep(a), keep(b)))
    return 0


# ---------- link checks ----------

BLOCKED = {401, 403, 429}  # a bot wall, not proof the link is dead: the status is left as it is


def check_links(programs: list[Program], get, tries: int = 2, pause: float = 1.0) -> dict[str, dict]:
    """{program name: {result, code, final_host, status}} for each program that is not paused or retired.

    alive: HTTP 200 after redirects, ending on the program's domain (a tracking host is not enough) -> status active
    dead:  any other answer (an error page, a redirect off the program's domain, no answer) -> dead
    blocked: 401/403/429 (a bot wall) -> status left as it is
    `get(url)` returns a response with .status_code and .url (requests.get with redirects on)."""
    out: dict[str, dict] = {}
    for program in programs:
        if program.status in OFF:
            out[program.name] = {"result": program.status, "code": None, "final_host": "", "status": program.status}
            continue
        code, final, error = None, "", ""
        for attempt in range(tries):
            try:
                response = get(program.link)
                code, final, error = response.status_code, _host(response.url or program.link), ""
                if code == 200 or code in BLOCKED:
                    break
            except Exception as exc:  # no answer at all: try once more, then count it as dead
                code, final, error = None, "", type(exc).__name__
            if attempt < tries - 1 and pause:
                time.sleep(pause)
        if code in BLOCKED:
            result, status = "blocked", program.status
        elif code == 200 and program.on_domain(final):
            result, status = "alive", "active"
        else:
            result, status = "dead", "dead"
        out[program.name] = {"result": result, "code": code, "final_host": final, "status": status, **({"error": error} if error else {})}
    return out


def record_status(path: str | Path, results: dict[str, dict], day: str | None = None) -> list[str]:
    """Write the link check's answers into the inventory's `status` block ({name: {status,
    checked}}): alive -> active, dead -> dead, each with today's date; a bot wall or a paused
    program leaves the entry as it was. programs.yaml is never written. Returns the programs whose
    status changed (no earlier entry counts as active)."""
    path, day = Path(path), day or today()
    inv = load_inventory(path) or {}
    recorded = inv.get("status") if isinstance(inv.get("status"), dict) else {}
    changed = []
    for name, result in results.items():
        if result.get("result") not in ("alive", "dead"):
            continue
        before = (recorded.get(name) or {}).get("status", "active")
        recorded[name] = {"status": result["status"], "checked": day}
        if result["status"] != before:
            changed.append(name)
    inv["status"] = dict(sorted(recorded.items()))
    path.parent.mkdir(parents=True, exist_ok=True)
    safeio.write_text(path, json.dumps(inv, indent=1) + "\n")
    return changed


# ---------- inventory ----------

def build_inventory(rows, programs: list[Program], mentions: dict[str, list[str]] | None = None,
                    check: dict | None = None, source: str = "", day: str | None = None, status: dict | None = None,
                    removed: dict[str, list[str]] | None = None) -> dict:
    """The inventory from link rows {page, site, href, rel_ok}: per program and per network, how
    many links, on which pages and sites, which IDs, and how many lack rel="sponsored". Hrefs,
    URLs and counts only: no article text."""
    by: dict[tuple[str, str], dict] = {}
    pages: dict[str, list] = defaultdict(list)
    for r in rows:
        hit = classify(r["href"], programs)
        if hit is None:
            continue
        b = by.setdefault((hit.kind, hit.name), {"links": 0, "pages": set(), "sites": set(), "ids": Counter(), "missing_sponsored": 0,
                                                 "foreign_id": 0})
        b["links"] += 1
        b["foreign_id"] += hit.foreign
        b["pages"].add(r["page"])
        b["sites"].add(r["site"])
        for k, v in hit.ids.items():
            b["ids"][f"{k}={v}"] += 1
        b["missing_sponsored"] += not r["rel_ok"]
        pages[r["page"]].append([hit.name, r["href"], bool(r["rel_ok"])])
    mention_pages: Counter = Counter(name for names in (mentions or {}).values() for name in names)

    def stats(kind: str, name: str) -> dict:
        b = by.get((kind, name), {"links": 0, "pages": set(), "sites": set(), "ids": Counter(), "missing_sponsored": 0, "foreign_id": 0})
        return {"links": b["links"], "pages": len(b["pages"]), "sites": sorted(b["sites"]),
                "ids": dict(b["ids"].most_common(6)), "missing_sponsored": b["missing_sponsored"],
                **({"foreign_id": b["foreign_id"]} if kind == "program" else {})}

    return {
        "generated": day or today(), "source": source,
        "programs": [{"name": p.name, "domain": p.domain, "status": p.status, "checked": p.checked, "allowed_sites": list(p.sites),
                      **stats("program", p.name), "mention_pages": mention_pages.get(p.name, 0)} for p in programs],
        "networks": sorted(({"name": name, **stats(kind, name)} for kind, name in by if kind == "network"),
                           key=lambda n: (-n["links"], n["name"])),
        "pages": dict(sorted(pages.items())),
        "mentions": {url: names for url, names in sorted((mentions or {}).items()) if names},
        "removed_at_render": {url: names for url, names in sorted((removed or {}).items())},
        "check": check or {},
        "status": status or {},  # each program's link check: {name: {status: active|dead, checked}} (record_status)
    }


def discover(cfg, report_dir: str | Path, programs: list[Program] | None = None, out: str | Path = INVENTORY,
             sites: list[str] | None = None, check: dict | None = None) -> dict:
    """Write data/affiliates/inventory.json from the audit saved in report_dir (audit.json). An
    audit saved before the audit recorded affiliate links is refused, so it never empties a good
    inventory. The last link check and the recorded statuses are kept unless `check` replaces the check."""
    report_dir, out = Path(report_dir), Path(out)
    programs = default_programs() if programs is None else programs
    payload = json.loads((report_dir / "audit.json").read_text())
    domains = {s.domain for s in cfg.sites} if cfg is not None else None
    rows, mentions, recorded, shown_removed = [], {}, False, {}
    removed = render_removed(Path(report_dir).parent)
    for domain, pages in payload.get("pages", {}).items():
        if (sites and domain not in sites) or (domains is not None and domain not in domains):
            continue
        for p in pages:
            if "affiliate_links" not in p:
                continue
            recorded = True
            if p.get("status") != 200:
                continue
            rows += [{"page": p["url"], "site": domain, "href": l["href"], "rel_ok": l["rel_ok"]} for l in p["affiliate_links"]]
            if p.get("mentions") and not utility_page(p["url"]):  # never linked there (utility_page)
                if p["url"] in removed:  # linked in the post, removed when shown: nothing to link
                    shown_removed[p["url"]] = removed[p["url"]]
                else:
                    mentions[p["url"]] = list(p["mentions"])
    if not recorded:
        raise ValueError(f"{report_dir}/audit.json predates affiliate links in the audit: run `python -m ace audit` first")
    previous = load_inventory(out) or {}
    if check is None:
        check = previous.get("check") or {}
    inventory = build_inventory(rows, programs, mentions, check, source=f"{report_dir.as_posix()}/audit.json",
                                status=previous.get("status") if isinstance(previous.get("status"), dict) else {},
                                removed=shown_removed)
    out.parent.mkdir(parents=True, exist_ok=True)
    safeio.write_text(out, json.dumps(inventory, indent=1) + "\n")
    return inventory


def load_inventory(path: str | Path = INVENTORY) -> dict | None:
    path = Path(path)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


if __name__ == "__main__":  # python -m ace.affiliates merge BASE OURS THEIRS (tools/push.sh, for skip.json)
    if len(sys.argv) == 5 and sys.argv[1] == "merge":
        sys.exit(merge_files(*sys.argv[2:]))
    sys.exit("usage: python -m ace.affiliates merge BASE OURS THEIRS")
