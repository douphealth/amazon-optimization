"""Parse one HTML page and extract everything that affects Amazon commission."""
from __future__ import annotations

import heapq
import html as htmllib
import re
import zlib
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

from . import affiliates, htmlscan

AMAZON_TLDS = (
    r"com|ca|co\.uk|de|fr|it|es|nl|se|pl|com\.au|co\.jp|in|com\.mx|com\.br|sg|ae|sa|com\.tr|eg|com\.be"
)
AMAZON_HOST = re.compile(rf"^(?:www\.|smile\.|m\.)?amazon\.(?:{AMAZON_TLDS})$", re.I)
SHORT_HOST = re.compile(r"^(?:www\.)?(?:amzn\.to|amzn\.com|a\.co)$", re.I)
ASIN = re.compile(r"/(?:dp|gp/product|gp/aw/d|exec/obidos/ASIN|product)/([A-Z0-9]{10})(?:[/?]|$)")
CLOAK_PATH = re.compile(r"^/(?:go|recommends|recommend|out|refer|link|aff)/[^/]+/?$", re.I)
DISCLOSURE = re.compile(r"as an amazon associate", re.I)
# Any plain-language affiliate statement. A bare "Affiliate disclosure" footer link does not count.
AFFILIATE_NOTICE = re.compile(
    r"as an amazon associate|earns? from qualifying purchases"
    r"|may earn (?:a |an )?(?:small )?(?:affiliate )?commission"
    r"|commission from qualifying purchases"
    r"|(?:are|contains?|may be|includes?) affiliate links",
    re.I,
)
# Amazon's "onejs" loader serves two different products. OneLink (redirects non-US visitors to
# their own Amazon store) is the loader with an adInstanceId:
#   z-na.amazon-adsystem.com/widgets/onejs?MarketPlace=US&adInstanceId=<id>
# The current Native Shopping Ads embed has exactly the same shape (one ad instance per ad unit), so
# an adInstanceId alone does not prove OneLink: only the sites.yaml `onelink:` entry says which ad
# instance is OneLink (ace/onelink.py). The older Native Shopping Ads widget is the loader without
# adInstanceId, configured by amzn_assoc_* script variables. Only real <script> elements count.
ONEJS = re.compile(r"amazon-adsystem\.com/widgets/onejs\b[^\"'<>\s]*", re.I)
ONELINK = re.compile(r"amazon-adsystem\.com/widgets/onejs\?[^\"'<>\s]*?\badInstanceId=([\w-]+)", re.I)
NATIVE_ADS_VAR = re.compile(r"\bamzn_assoc_\w+\s*=")
NATIVE_ADS_TAG = re.compile(r"\bamzn_assoc_tracking_id\s*=\s*[\"']([^\"']*)[\"']")
# The SEO plugin that writes the page's title and meta description, from the comment or schema it prints.
SEO_PLUGINS = (
    ("yoast", re.compile(r"optimized with the Yoast SEO|yoast-schema-graph", re.I)),
    ("rankmath", re.compile(r"Search Engine Optimization by Rank Math|rank-math-schema", re.I)),
    ("squirrly", re.compile(r"SEO by Squirrly SEO|Squirrly SEO Plugin", re.I)),
    ("aioseo", re.compile(r"All in One SEO", re.I)),
    ("seopress", re.compile(r"SEOPress", re.I)),
)
COMMERCIAL = re.compile(r"\b(best|top[- ]\d+|review|reviews|vs|versus|comparison|buying guide|worth it)\b", re.I)
GENERIC_ANCHOR = re.compile(
    r"^(view|shop|check|see|buy|get|find|compare)?\b.*\b(amazon|price|prices|deal|deals|it here|now)\b.*$|^(click here|buy now|here)$",
    re.I,
)

_CODE = re.compile(r"<(script|style)\b.*?</\1\s*>", re.I | re.S)
# First-person claims of testing or owning a product ("we tested", "our testers logged", "my pair").
# Counted outside links and quotations: a linked title of someone else's article ("The Best Watches
# We've Tested") and a quoted reviewer are attributed, not the site's own claim.
EXPERIENCE_CLAIM = re.compile(
    r"\b(?:we|i)(?:'ve|\u2019ve| have| had)? (?:personally |also |extensively |rigorously |independently )?"
    r"(?:tested|wore|logged|clocked|trialed|unboxed)\b"
    r"|\bour (?:own )?(?:testers?|testing|tests|test pool|lab tests?|review units?|test units?|hands-on)\b"
    r"|\bmy (?:own )?(?:testing|tests|test unit|review unit)\b"
    r"|\bhow (?:we|i) test(?:ed)?\b|\btested by (?:us|me|our team|our editors)\b"
    r"|\b(?:we|i)(?:'ve|\u2019ve| have) been (?:wearing|running in|testing)\b"
    r"|\bafter (?:weeks|months|years) of testing\b", re.I)
_DENIED = re.compile(r"\b(?:not|no|never|without|isn't|aren't|didn't|don't|haven't|hasn't|unless|before)\b[^.!?]{0,60}$", re.I)
_ATTRIBUTED = re.compile(r"<(a|blockquote|q|cite)\b.*?</\1\s*>", re.I | re.S)
_TAGS = re.compile(r"<[^>]+>")

# Text inside these elements is site chrome, not article content.
CHROME = {"nav", "header", "footer", "aside", "form"}
NO_TEXT = {"script", "style", "noscript", "svg", "template"}
SKETCH_SIZE = 64
HEADING_REACH = 60  # a heading names a link only when the link follows within this many words (one product card)


@dataclass
class Link:
    href: str
    kind: str  # product | search | short | other
    tag: str = ""
    asin: str = ""
    rel_ok: bool = False
    in_chrome: bool = False
    offset: int = 0  # characters of article text before this link
    text: str = ""
    alt: str = ""
    heading: str = ""  # nearest H3/H4 above a text link, e.g. the title of the product card it sits in

    @property
    def name(self) -> str:
        """Best human name for the product: a descriptive anchor, else the image alt text."""
        text = " ".join(self.text.split())
        if text and not GENERIC_ANCHOR.match(text) and len(text) > 3:
            return text
        return " ".join(self.alt.split())


@dataclass
class Page:
    url: str
    status: int = 0
    final_url: str = ""
    title: str = ""
    h1: str = ""
    meta_description: str = ""
    canonical: str = ""
    noindex: bool = False
    words: int = 0
    text_len: int = 0
    links: list[Link] = field(default_factory=list)
    cloaked_links: int = 0
    amazon_images: int = 0
    disclosure: bool = False        # the exact Amazon Associates statement is on the page
    affiliate_notice: bool = False  # some plain-language affiliate statement is in the page text
    experience_claims: int = 0      # first-person testing claims in the page's own text ("we tested", "our testers")
    onelink: bool = False           # a onejs ad instance loads (OneLink or a Native Shopping Ads unit: sites.yaml decides)
    onelink_id: str = ""            # the first adInstanceId
    onelink_ids: list[str] = field(default_factory=list)  # every adInstanceId loaded, in page order
    native_ads: bool = False        # the Native Shopping Ads widget (onejs without adInstanceId, amzn_assoc_* vars)
    native_ads_tags: list[str] = field(default_factory=list)  # amzn_assoc_tracking_id values of those widgets
    seo_plugin: str = ""            # yoast | rankmath | squirrly | aioseo | seopress, when the page says so
    has_box: bool = False           # carries a box generated by this engine (class ace-quick-picks)
    # Non-Amazon affiliate links outside site chrome: [{program, href, rel_ok}] (rel_ok: rel has
    # "sponsored"; program is a program's name from data/affiliates/programs.yaml or a network's).
    affiliate_links: list[dict] = field(default_factory=list)
    # Programs whose unlinked mention the fixer's affiliate_links fix would link (ace/affiliates.py).
    mentions: list[str] = field(default_factory=list)
    error: str = ""
    sketch: list[int] = field(default_factory=list)  # content fingerprint, see ace/dupes.py

    @property
    def content_links(self) -> list[Link]:
        """Shopping links in the article. Links to Amazon's own help or policy pages do not count."""
        return [l for l in self.links if not l.in_chrome and l.kind != "other"]

    @property
    def first_link_depth(self) -> float | None:
        """How far down the article the first Amazon link sits, 0.0 (top) to 1.0 (bottom)."""
        links = self.content_links
        if not links or not self.text_len:
            return None
        return round(min(l.offset for l in links) / self.text_len, 3)

    @property
    def commercial(self) -> bool:
        return bool(COMMERCIAL.search(f"{self.title} {urlsplit(self.url).path.replace('-', ' ')}"))


def classify(href: str) -> Link | None:
    """Return a Link if href points at Amazon, else None."""
    try:
        parts = urlsplit(href.strip())
    except ValueError:
        return None
    host = parts.netloc.lower()
    if SHORT_HOST.match(host):
        return Link(href=href, kind="short")
    if not AMAZON_HOST.match(host):
        return None
    tag = (parse_qs(parts.query).get("tag") or [""])[0]
    asin = ASIN.search(parts.path)
    if asin:
        return Link(href=href, kind="product", tag=tag, asin=asin.group(1))
    if parts.path.rstrip("/") in ("/s", "/gp/search") or parts.path.startswith("/s/"):
        return Link(href=href, kind="search", tag=tag)
    return Link(href=href, kind="other", tag=tag)


class _Parser(HTMLParser):
    def __init__(self, page: Page, skip_chrome: bool):
        super().__init__(convert_charrefs=True)
        self.page = page
        self.skip_chrome = skip_chrome
        self.chrome = 0
        self.no_text = 0
        self.cur: Link | None = None
        self.heading: list[str] | None = None  # text of the H3/H4 being read
        self.last_heading = ("", 0)            # (text, words of article read when it ended)
        self.in_title = False
        self.in_h1 = False
        self.tokens: list[str] = []
        self.own_host = urlsplit(page.url).netloc.lower().removeprefix("www.")

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        p = self.page
        if tag in NO_TEXT:
            self.no_text += 1
        elif tag in CHROME:
            self.chrome += 1
        elif tag == "title" and not self.no_text:  # an inline <svg><title> is an icon label, not the page title
            self.in_title = True
        elif tag == "h1" and not p.h1:
            self.in_h1 = True
        elif tag in ("h3", "h4"):
            self.heading = []
        elif tag == "h2":
            self.last_heading = ("", 0)
        elif tag == "meta":
            name = a.get("name", "").lower()
            if name == "description":
                p.meta_description = a.get("content", "").strip()
            elif name in ("robots", "googlebot") and "noindex" in a.get("content", "").lower():
                p.noindex = True
        elif tag == "link" and "canonical" in a.get("rel", "").lower():
            p.canonical = a.get("href", "").strip()
        elif tag == "a":
            if self.cur is not None:  # previous <a> was never closed: keep it
                p.links.append(self.cur)
                self.cur = None
            href = a.get("href", "")
            link = classify(href)
            if link:
                rel = a.get("rel", "").lower()
                link.rel_ok = "sponsored" in rel or "nofollow" in rel
                link.in_chrome = self.skip_chrome and self.chrome > 0
                link.offset = p.text_len
                if self.last_heading[0] and p.words - self.last_heading[1] <= HEADING_REACH:
                    link.heading = self.last_heading[0]
                self.cur = link
            else:
                try:
                    parts = urlsplit(href)
                except ValueError:  # a malformed href (https://[affiliate link]) is not a cloaked link
                    parts = None
                same_site = parts is not None and parts.netloc.lower().removeprefix("www.") in ("", self.own_host)
                if same_site and CLOAK_PATH.match(parts.path):
                    p.cloaked_links += 1
        elif tag == "img":
            if self.cur is not None and not self.cur.alt:
                self.cur.alt = a.get("alt", "")
            if "media-amazon.com" in a.get("src", "") or "ssl-images-amazon.com" in a.get("src", ""):
                p.amazon_images += 1

    def handle_endtag(self, tag):
        if tag in NO_TEXT:
            self.no_text = max(0, self.no_text - 1)
        elif tag in CHROME:
            self.chrome = max(0, self.chrome - 1)
        elif tag == "title":
            self.in_title = False
        elif tag == "h1":
            self.in_h1 = False
        elif tag in ("h3", "h4") and self.heading is not None:
            self.last_heading = (" ".join(" ".join(self.heading).split()), self.page.words)
            self.heading = None
        elif tag == "a" and self.cur is not None:
            if not self.cur.text.strip():  # an image link often sits above the heading of its own card
                self.cur.heading = ""
            self.page.links.append(self.cur)
            self.cur = None

    def handle_data(self, data):
        p = self.page
        if self.in_title:
            p.title += data
            return
        if self.no_text:
            return
        if self.in_h1:
            p.h1 += data
        if self.heading is not None:
            self.heading.append(data)
        if self.cur is not None:
            self.cur.text += data
        if self.skip_chrome and self.chrome:
            return
        stripped = data.strip()
        if stripped:
            words = stripped.split()
            p.text_len += len(stripped)
            p.words += len(words)
            self.tokens.extend(words)


def _run(url: str, html: str, skip_chrome: bool) -> tuple[Page, list[str]]:
    page = Page(url=url)
    parser = _Parser(page, skip_chrome)
    parser.feed(html)
    parser.close()
    if parser.cur is not None:
        page.links.append(parser.cur)
    return page, parser.tokens


def sketch(tokens: list[str]) -> list[int]:
    """Bottom-k sketch of the page's 3-word shingles: the 64 smallest shingle hashes.
    Two pages' sketches estimate how much of their text is shared (ace/dupes.py)."""
    words = [t.lower() for t in tokens]
    if len(words) < 3:
        return []
    hashes = {zlib.crc32(" ".join(words[i:i + 3]).encode()) for i in range(len(words) - 2)}
    return heapq.nsmallest(SKETCH_SIZE, hashes)


def experience_claims(html: str) -> int:
    """How many first-person testing claims the page makes in its own voice (see EXPERIENCE_CLAIM)."""
    own = htmllib.unescape(" ".join(_TAGS.sub(" ", _ATTRIBUTED.sub(" ", _CODE.sub(" ", html))).split())).replace("\u2019", "'")
    # "this is not a claim that we tested it", "we have not tested these": a denial is not a claim
    return sum(1 for m in EXPERIENCE_CLAIM.finditer(own) if not _DENIED.search(own[max(0, m.start() - 80):m.start()]))


def parse(url: str, html: str, programs: list | None = None) -> Page:
    """Parse html into a Page. Falls back to counting all text if chrome-skipping ate the article
    (a theme with an unclosed <nav> or <aside> would otherwise hide every link). `programs` are the
    affiliate programs to look for (default: data/affiliates/programs.yaml)."""
    page, tokens = _run(url, html, skip_chrome=True)
    if page.words < 80:
        retry, retry_tokens = _run(url, html, skip_chrome=False)
        if retry.words > 3 * max(page.words, 1):
            page, tokens = retry, retry_tokens
    page.sketch = sketch(tokens)
    page.title = " ".join(page.title.split())
    page.h1 = " ".join(page.h1.split())
    page.disclosure = bool(DISCLOSURE.search(html))
    visible = " ".join(_TAGS.sub(" ", _CODE.sub(" ", html)).split())
    page.affiliate_notice = bool(AFFILIATE_NOTICE.search(visible))
    page.experience_claims = experience_claims(html)
    amazon_scripts(page, html)
    page.seo_plugin = seo_plugin(html)
    page.has_box = 'class="ace-quick-picks"' in html
    site = urlsplit(url).netloc.lower().removeprefix("www.")
    page.affiliate_links, page.mentions = affiliates.audit_html(html, programs, site, skip=affiliates.skipped(url))
    return page


def amazon_scripts(page: Page, html: str) -> None:
    """Set the OneLink and Native Shopping Ads fields from the page's HTML. Detection only: the
    render-time snippets own these scripts, this engine never adds or edits them. Only real <script>
    elements count (their src and their code), never visible, escaped or commented-out text such as
    a tutorial's code sample."""
    parts, codes = [], []  # every script's src and code, in page order; the code alone
    for tag in htmlscan.start_tags(html, "script"):
        src = tag.attr("src")
        if src and src.value:
            parts.append(htmllib.unescape(src.value))
        if not tag.self_closing:
            close = re.compile(r"</script[\s/>]", re.I).search(html, tag.end)
            codes.append(html[tag.end:close.start() if close else len(html)].replace("&amp;", "&"))
            parts.append(codes[-1])
    text = "\n".join(parts)
    loaders = ONEJS.findall(text)
    ids = list(dict.fromkeys(m.group(1) for m in ONELINK.finditer(text)))
    page.onelink = bool(ids)
    page.onelink_id = ids[0] if ids else ""
    page.onelink_ids = ids
    script = "\n".join(codes)
    bare_loader = any("adinstanceid=" not in l.lower() for l in loaders)
    page.native_ads = bare_loader or bool(NATIVE_ADS_VAR.search(script))
    page.native_ads_tags = sorted({t.strip() for t in NATIVE_ADS_TAG.findall(script)})


def seo_plugin(html: str) -> str:
    for name, pattern in SEO_PLUGINS:
        if pattern.search(html):
            return name
    return ""
