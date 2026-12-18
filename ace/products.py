"""Choose real Amazon products for a page and render its product box.

Where the products come from, in order:
1. Products the page already links to (its own judgement), confirmed live with the Creators API:
   still sold, has an image. Dead or unsellable ones are dropped.
2. The page's product plan (data/products/plan.json): up to three product types per page, each a
   search phrase plus the words a correct product's title must contain. Amazon is searched, and
   the first results that pass every check are taken: required words present, excluded words
   absent, in stock, has an image, not a blocked ASIN, not already in the box. Among the passing
   results, Amazon's relevance order decides, nudged by sales rank and the buy box.
A page with no confirmed product gets no box. Links are the ones Amazon returns for the site's own
tracking ID, unchanged. Prices, availability and ratings are never shown, so a box can never carry a
stale price and needs no "as of" date/time stamp (Associates Program Policies).

What a box shows from Amazon is its products' names (from itemInfo.title) and image links: product
content Amazon allows on a page for 24 hours after it was fetched (amazon.PRODUCT_CONTENT_MAX_AGE).
The daily refresh confirms every live box; a box it cannot confirm in time is swapped for the
fallback box (render_fallback): the same disclosure and plain tagged links built from the ASINs
(storable indefinitely), with no name or image. The next successful check rebuilds the full box.
"""
from __future__ import annotations

import html
import json
import math
import os
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from .amazon import PRODUCT_CONTENT_MAX_AGE, AmazonError, Creators, Item
from .config import norm_url

PLAN = Path("data/products/plan.json")
# Pages where the box step found no product to show: not planned again for NO_PRODUCT_DAYS while the
# page's title stays the same (before, 109 of 115 such pages were tried again every week, up to 7 times,
# each costing an Amazon product search and a WordPress read for no change).
NO_PRODUCT = Path("data/products/no-product.json")
NO_PRODUCT_DAYS = 28
PLAN_AUTO = Path("data/products/plan-auto.json")  # written by `ace plan-new` (ace/planner.py) for unreviewed pages
REGISTRY = Path("data/products/boxes.json")
MAX_PRODUCTS = 3
BOX_VERSION = "2"
LOOK_AT = 8  # search results considered per product type

DP_LINK = re.compile(r"https?://(?:www\.)?amazon\.com/(?:[^\"'\s<>]*/)?(?:dp|gp/product)/([A-Z0-9]{10})", re.I)
# A product link (group 1: its ASIN) or an Amazon short link (group 2), in the order they appear.
OWN_LINK = re.compile(DP_LINK.pattern + r"|(https?://(?:www\.)?(?:amzn\.to|amzn\.com|a\.co)/[^\"'\s<>]+)", re.I)


@dataclass
class Pick:
    keywords: str
    index: str = "All"
    must: tuple[str, ...] = ()
    avoid: tuple[str, ...] = ()
    role: str = ""


@dataclass
class PlanEntry:
    url: str
    box: bool
    topic: str = ""
    why: str = ""
    picks: tuple[Pick, ...] = ()
    withdrawn: bool = False  # the reviewed plan took this page's box back: the engine removes its own box


@dataclass
class Product:
    item: Item
    name: str
    role: str
    source: str  # "page" or "search"


def entry_from_dict(key: str, e: dict) -> PlanEntry:
    picks = tuple(Pick(keywords=p["keywords"], index=p.get("index") or "All",
                       must=tuple(m.lower() for m in p.get("must") or ()), avoid=tuple(a.lower() for a in p.get("avoid") or ()),
                       role=p.get("role") or "") for p in e.get("picks") or [])
    return PlanEntry(url=e.get("url", key), box=bool(e.get("box")), topic=e.get("topic") or "", why=e.get("why") or "", picks=picks,
                     withdrawn=bool(e.get("withdrawn")) and not e.get("box"))


def load_plan(path: Path = PLAN) -> dict[str, PlanEntry]:
    if not path.exists():
        return {}
    return {key: entry_from_dict(key, e) for key, e in json.loads(path.read_text(encoding="utf-8")).items()}


def load_auto_plan(path: Path = PLAN_AUTO) -> dict[str, PlanEntry]:
    """The planner's entries for pages the reviewed plan does not cover, only those its critic passed.
    The critic runs again here, so a hand edit to the file cannot slip a rejected entry through."""
    from .planner import critique
    if not path.exists():
        return {}
    out = {}
    for key, e in json.loads(path.read_text(encoding="utf-8")).items():
        if (e.get("critic") or {}).get("passed") and critique(e)["passed"]:
            out[key] = entry_from_dict(key, e)
    return out


def load_auto_rejected(path: Path = PLAN_AUTO) -> set[str]:
    """Normalised URL keys in plan-auto.json whose entry failed the critic or `plan-new --verify`.
    Picker uses this so rejected entries are never resurrected from the page title."""
    from .planner import critique
    if not path.exists():
        return set()
    rejected: set[str] = set()
    for key, e in json.loads(path.read_text(encoding="utf-8")).items():
        if not isinstance(e, dict):
            continue
        if not ((e.get("critic") or {}).get("passed") and critique(e)["passed"]):
            rejected.add(key)
    return rejected


MARKS = re.compile(r"[®™©℠]")


def fold(text: str) -> str:
    """Text as plain letters: accents dropped and trademark signs removed, so Amazon's
    "Garmin vívoactive® 5" reads "Garmin vivoactive 5" and "fēnix" stays one word. Canonical (NFD), not
    compatibility, decomposition: "10½" must not become "101⁄2", nor "m²" "m2"."""
    text = unicodedata.normalize("NFD", MARKS.sub(" ", text))
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).split())


def has_term(title: str, term: str) -> bool:
    """`term` appears in `title` at the start of a word. A short word (its last word of four letters
    or fewer) is matched whole, with an optional plural: "pen" matches "pens" and "Pen-Set", not
    "open" or "pendulum"; "mat" matches "Mats", not "Mattress". A longer stem may run on: "numerolog"
    matches "Numerology", "suppl" matches "Supplements". A number is matched whole: "enduro 3"
    matches "Enduro 3" but not "Enduro 30" or "Enduro 3.5", and "3" does not match "30mm".
    Both sides are folded first: "forerunner 165" matches "Forerunner® 165", "fenix 8" "fēnix 8"."""
    t = fold(term).lower()
    pattern = r"(?<![a-z0-9])" + re.escape(t)
    if t[:1].isdigit():
        pattern = r"(?<![0-9][.,])" + pattern
    if t[-1:].isdigit():
        pattern += r"(?![0-9])(?![.,][0-9])"
    elif re.search(r"(?:^|[^a-z0-9])[a-z]{1,4}$", t):
        pattern += r"(?:e?s)?(?![a-z0-9])"
    return re.search(pattern, fold(title).lower()) is not None


def fits(title: str, pick: "Pick") -> bool:
    return bool(pick.must) and all(has_term(title, m) for m in pick.must)


def covers(title: str, pick: "Pick") -> bool:
    """The title is of the pick's product type: it has the must words and none of the avoid words."""
    return fits(title, pick) and not any(has_term(title, a) for a in pick.avoid)


def matches(item: Item, pick: Pick, blocked: set[str] | frozenset[str] = frozenset()) -> bool:
    return (item.available and bool(item.image) and bool(item.url) and item.asin not in blocked
            and fits(item.title, pick) and not any(has_term(item.title, a) for a in pick.avoid))


def rank_key(position: int, item: Item) -> float:
    """Lower is better: Amazon's relevance position first, then popularity and the buy box."""
    popularity = math.log10(item.sales_rank) if item.sales_rank else 6.0
    return position + 0.4 * popularity - (0.5 if item.buybox else 0.0)


CUT = re.compile(r"\s*(?:,|\s[-–—|/]\s|[(\[{]|\s[–—]|;|\||(?:(?<=\bMen)|(?<=\bWomen)|(?<=\bKids)|(?<=\bAdults)|(?<=\bBoys)|(?<=\bGirls)|(?<=\bUnisex))-(?=[A-Z]))")
PACK = re.compile(r"\b(?:\d+\s*-?\s*(?:pack|pcs?|pieces|count|ct)|pack\s+of\s+\d+)\b", re.I)
# A colour pair ("Black/White") or a size or measure starts the end of the name proper.
TAIL = re.compile(r"\s+(?:[A-Za-z]+/[A-Za-z]+\b|\d+(?:\.\d+)?\s*(?:\"|''|inch(?:es)?\b|in\b(?!\s+1\b)|cm\b|mm\b|oz\b|lbs?\b|ml\b|ft\b|feet\b)|\d+(?:\.\d+)?\s*[x×]\s*\d+).*$", re.I)


def display_name(item: Item, limit: int = 60) -> str:
    """A short, clean product name from a marketplace title.

    "Mixed Media Sketchbook 9"x12" Multimedia Sketchbook, 60 Sheets" -> "Mixed Media Sketchbook";
    "Character Development Sheets: 20 Templates..." -> "Character Development Sheets"."""
    title = " ".join(item.title.split())
    parts = [x.strip() for x in CUT.split(title) if x and x.strip()]
    name = parts[0] if parts else title
    if len(name.split()) < 2 and len(parts) > 1:  # "KONG - Classic Dog Toy": a brand alone is not a name
        name = f"{name} {parts[1]}"
    if ":" in name:
        head, tail = name.split(":", 1)
        if len(head.split()) >= 2 and (len(name) > limit or re.match(r"\s*\d", tail) or len(tail.split()) <= 2):
            name = head
    name = " ".join(PACK.sub(" ", name).split())
    tail = TAIL.search(name)
    if tail and len(name[: tail.start()].split()) >= 3:
        name = name[: tail.start()].strip()
    words, seen = name.split(), {}
    for i, w in enumerate(words):  # "... Sketchbook ... Multimedia Sketchbook": stop at the first repeat
        key = re.sub(r"\W", "", w.lower())
        if len(key) > 3 and key in seen and i - seen[key] > 1:
            words = words[:seen[key] + 1]
            break
        seen.setdefault(key, i)
    name = " ".join(words)
    if len(name) > limit:
        name = name[:limit].rsplit(" ", 1)[0]
    name = re.sub(r"[\s,;:&/|–-]+(with|for|and|or|of|the|to|in|a|an|by|on)?$", "", name, flags=re.I).strip()
    if len(name) < 4:
        name = title[:limit].rsplit(" ", 1)[0]
    return name


def role_for(item: Item, picks: tuple[Pick, ...]) -> str:
    for pick in picks:
        if covers(item.title, pick):
            return pick.role
    return ""


_IMAGE_SESSION = None


def image_loads(url: str) -> bool | None:
    """True when Amazon's image server answers the image URL with an image, False when it answers
    plainly that there is none (404/410, or a page that is not an image), and None when there was
    no answer to go by (a timeout, a network error, 401/403/429 or a server error): unknown is not broken."""
    import requests
    global _IMAGE_SESSION
    if _IMAGE_SESSION is None:  # one connection pool for every check: no new TLS handshake per image
        _IMAGE_SESSION = requests.Session()
    try:
        r = _IMAGE_SESSION.head(url, timeout=15, allow_redirects=True)
        if r.status_code not in (200, 404, 410):  # a server that will not answer HEAD: ask for the image
            r = _IMAGE_SESSION.get(url, timeout=15, stream=True)
        status, ctype = r.status_code, r.headers.get("Content-Type", "")
        r.close()
    except requests.RequestException:
        return None
    if status == 200:
        return ctype.startswith("image/")
    return False if status in (404, 410) else None


def own_asins(page_or_html, short_cache: dict | None = None) -> list[str]:
    """ASINs a page links to, in order of first appearance (a Page, or a post body as text),
    including the products behind its resolved amzn.to short links (data/products/shortlinks.json)."""
    from . import shortlinks
    cache = shortlinks.load() if short_cache is None else short_cache

    def behind(href: str) -> str:
        entry = cache.get(shortlinks.key(href)) or {}
        return entry.get("asin", "").upper() if entry.get("status") == "resolved" else ""

    if isinstance(page_or_html, str):
        found = (m.group(1).upper() if m.group(1) else behind(m.group(2)) for m in OWN_LINK.finditer(page_or_html))
    else:
        found = (l.asin.upper() if l.kind == "product" else behind(l.href)
                 for l in page_or_html.content_links if (l.kind == "product" and l.asin) or l.kind == "short")
    return list(dict.fromkeys(a for a in found if a))


# Titles that name what readers came to buy. Anything else waits for a reviewed plan entry.
BEST = re.compile(r"^(?:the\s+)?(?:\d+\s+)?(?:best|top(?:\s+\d+)?)\s+(?P<thing>.+?)(?:\s+(?:of|in|for)\s+(?:20\d\d)\b|\s+20\d\d\b|\s*[:(|]|\s[–—-]\s|$)", re.I)
REVIEW = re.compile(r"^(?P<thing>.+?)\s+review(?:ed)?\s*(?:[:(|]|[–—-]\s|\d{4}\b|$)", re.I)
FILLER = re.compile(r"\b(?:20\d\d|reviewed|tested|ranked|guide|picks?|options?|choices?|deals?|budget|cheap|affordable|expert|ultimate|complete)\b", re.I)


# Things a "best ..." title can name that are not products to buy.
NOT_PRODUCTS = set("""time times way ways place places age day days month months year exercise exercises workout workouts
stretch stretches tip tips idea ideas app apps website websites site sites software plugin plugins platform platforms
program programs strategy strategies method methods technique techniques practice practices position positions sport
sports routine routines course courses job jobs career careers niche niches network networks affiliate affiliates
number numbers meaning meanings sign signs prompt prompts tool tools service services insurance alternative alternatives
framework frameworks""".split())
# Heads of informational listicles: "Top 5 Benefits of Rowing Machines" and "Top 10 Kettlebell Mistakes"
# are articles about a product, not lists of products to buy.
INFORMATIONAL = set("""benefits reasons mistakes facts myths uses questions signs things lessons rules habits ways tips
ideas examples""".split())


# Words whose final "s" is not a plural ending (brands and singular nouns).
KEEP_S = {"adidas", "asics", "canvas", "pajamas", "christmas", "gas", "lens", "atlas", "bias", "chaos", "kudos"}


def stem(word: str) -> str:
    """A substring every singular or plural form contains: boots -> boot, supplies -> suppl, boxes -> box.
    "adidas" stays "adidas"."""
    w = word.lower()
    if w in KEEP_S:
        return w
    if w.endswith(("xes", "ches", "shes", "sses", "zes")):
        return w[:-2]
    if w.endswith("ies") and len(w) > 4:
        return w[:-3]
    if w.endswith("s") and not w.endswith(("ss", "us", "is")):
        return w[:-1]
    return w


# "Garmin Lily 2 Active vs Garmin Vivoactive 6: Which ..." and "Brooks Cascadia 20 (2026)".
VS = re.compile(r"^(?:the\s+)?(?P<a>.+?)\s+(?:vs\.?|versus)\s+(?P<b>.+?)(?:\s*[:(|?!]|\s[–—-]\s|,\s*which\b|\s+review\b|\s+20\d\d\b|$)", re.I)
MODEL = re.compile(r"^(?P<thing>[^:|()?]+?)\s*\(\s*20\d\d\s*\)\s*(?:[:|–—-].*)?$")
QUESTION = re.compile(r"^(?:how|why|what|when|where|which|who|can|could|do|does|did|is|are|should|will|would|your|my|our)\b", re.I)
SITE_SUFFIX = re.compile(r"\s+[|–—]\s+[^|–—]{2,40}$")
GENDER = {"men", "mens", "men's", "women", "womens", "women's", "kids", "kid's", "unisex", "boys", "girls"}
# A size, weight, power, year, pack count or style code is a spec, not a model number: "2.25HP",
# "30mm", "2-in-1", "1171925".
UNITS = "hp|mm|cm|m|in|inch|inches|oz|lbs?|pounds?|kg|g|ml|l|ft|feet|gb|tb|mah|w|watts?|v|volts?|pack|pcs?|pieces|pk|ct|count|sheets"
SPEC = re.compile(rf"\d+(?:[.,]\d+)?-?(?:{UNITS})|"
                  r"\d+-in-\d+|\d+x\d+|(?:19|20)\d\d|\d+(?:st|nd|rd|th)|\d+%|\d+/\d+|\d{5,}", re.I)
UNIT_WORD = re.compile(rf"(?:{UNITS})\.?", re.I)
MODEL_AVOID = ("compatible", "replacement", "protector")  # accessories for a named model, not the model


def model_token(word: str, position: int) -> bool:
    """A word that names a model: a number ("27", "X1", "v5", "2.0") or a lone letter ("Skyward X 2")."""
    w = word.lower().strip(".,")
    if not w or SPEC.fullmatch(w):
        return False
    if re.search(r"\d", w):
        return True
    return len(w) == 1 and w.isalpha() and w not in "ai" and position > 0


def model_must(words: list[str]) -> tuple[str, ...]:
    """Required words for a named model, or () when the words name no model.

    The model number is kept with the word before it as one phrase, so "Enduro 3" cannot pass as
    "Enduro 2" or "Enduro 30"; every other word of the name must also appear, so "PUMA Fast-R Nitro
    Elite 3" cannot pass as "PUMA Deviate Nitro Elite 3". ["HOKA", "Skyward", "X", "2"] ->
    ("hoka", "skyward x 2"). Words under three letters other than the model ("On") are left out."""
    words = [w.strip(".,") for w in words if w.strip(".,") and w.lower().strip(".,") not in GENDER]
    words = [w for i, w in enumerate(words)  # "15 LB": a weight, not model 15
             if not (re.fullmatch(r"\d+(?:[.,]\d+)?", w) and i + 1 < len(words) and UNIT_WORD.fullmatch(words[i + 1]))
             and not (i > 0 and UNIT_WORD.fullmatch(w) and re.fullmatch(r"\d+(?:[.,]\d+)?", words[i - 1]))]
    words = [w for w in words if not SPEC.fullmatch(w.lower())]
    marks = [i for i, w in enumerate(words) if model_token(w, i)]
    if not marks:
        return ()
    last = marks[-1]
    start = last
    while start > 0 and model_token(words[start - 1], start - 1):
        start -= 1
    if start > 0:
        start -= 1  # the family name the number belongs to
    phrase = " ".join(w.lower() for w in words[start:last + 1])
    before = [w.lower() for w in words[:start] if len(w) >= 3]
    after = [stem(w) for w in words[last + 1:] if len(w) >= 3]
    return tuple(dict.fromkeys(before + [phrase] + after))


def name_words(text: str) -> list[str]:
    """The words of a name, keeping "Gel-Nimbus", "2.0", "X1" and "Men's" whole."""
    return re.findall(r"[A-Za-z0-9][A-Za-z0-9'.+-]*[A-Za-z0-9+]|[A-Za-z0-9]", fold(text))


def model_pick(name: str, role: str = "") -> Pick | None:
    """A pick for a named model ("Garmin Enduro 3"), or None when the name carries no model number."""
    words = name_words(name)
    if not 1 <= len(words) <= 7 or any(w.lower() in NOT_PRODUCTS for w in words):
        return None
    must = model_must(words)
    if not must:
        return None
    return Pick(keywords=" ".join(name.split()), index="All", must=must, avoid=MODEL_AVOID, role=role)


def _clean_side(text: str) -> str:
    text = re.split(r"\s*[:(|?!]|\s[–—-]\s|,", text, maxsplit=1)[0]
    text = re.sub(r"\b(?:review(?:ed)?|20\d\d|compared?|comparison)\b", " ", text, flags=re.I)
    return " ".join(text.split()).strip(" ,.-")


def _vs_entry(url: str, title: str) -> PlanEntry | None:
    """"X vs Y" between two named products: one pick for each."""
    m = VS.match(title)
    if not m:
        return None
    a, b = _clean_side(m.group("a")), _clean_side(m.group("b"))
    wa, wb = name_words(a), name_words(b)
    if not (1 <= len(wa) <= 6 and 1 <= len(wb) <= 6) or QUESTION.match(a):
        return None
    numbered = any(model_token(w, i) for ws in (wa, wb) for i, w in enumerate(ws))
    same_brand = len(wa) >= 2 and len(wb) >= 2 and wa[0].lower() == wb[0].lower()
    if not numbered and not same_brand:
        return None  # "Cardio vs Strength Training" compares ideas, not products
    picks = []
    for side, ws in ((a, wa), (b, wb)):
        if any(w.lower() in NOT_PRODUCTS for w in ws):
            return None
        pick = model_pick(side)
        if pick is None:  # no model number: every word of the name is required
            must = tuple(w.lower() if i == 0 else stem(w) for i, w in enumerate(ws) if len(w) > 2)
            if len(must) < 2:
                return None
            pick = Pick(keywords=side, index="All", must=must, avoid=MODEL_AVOID)
        picks.append(pick)
    return PlanEntry(url=url, box=True, topic=f"{a} vs {b}".lower()[:60], why="auto: comparison title", picks=tuple(picks))


_NOUNS = None


def _product_noun(text: str) -> bool:
    """`text` names a generic product noun from the hand-reviewed lexicon ("Treadmill")."""
    global _NOUNS
    if _NOUNS is None:
        from .planner import load_lexicon
        _NOUNS = load_lexicon()
    return _NOUNS.find(text) is not None


def auto_entry(url: str, title: str) -> PlanEntry | None:
    """A plan for a page nobody has planned yet, from its title, only when the title plainly names a
    product to buy ("Best Compression Boots of 2026", "Top 10 Running Shoes for Flat Feet",
    "Theragun Prime Review", "Garmin Enduro 3 vs Coros Vertix 2", "Brooks Cascadia 20 (2026)").
    Required words: the product noun, or every word of a named model with its number kept whole,
    so a wrong product cannot pass."""
    title = SITE_SUFFIX.sub("", " ".join(title.split()))
    vs = _vs_entry(url, title)
    if vs:
        return vs
    model = None if BEST.match(title) else MODEL.match(title)  # "7 Best Protein for CrossFit (2026)" is a list, not a model
    if model and not QUESTION.match(model.group("thing")):
        thing = " ".join(model.group("thing").split()).strip(" ,.-")
        pick = model_pick(thing)
        if pick and len(name_words(thing)) >= 2:
            return PlanEntry(url=url, box=True, topic=thing.lower()[:60], why="auto: product page title", picks=(pick,))
    m = BEST.match(title.strip()) or REVIEW.match(title.strip())
    if not m:
        return None
    thing = " ".join(FILLER.sub(" ", m.group("thing")).split()).strip(" ,.-")
    thing = re.split(r"\s+(?:that|which|you|to|we|i|actually|worth)\b", thing, maxsplit=1, flags=re.I)[0].strip(" ,.-")
    head = re.split(r"\s+(?:for|with|under|on|in|from|by)\s+", thing, maxsplit=1, flags=re.I)[0]
    words = name_words(head)
    if not 1 <= len(words) <= 6 or len(thing.split()) > 9 or any(w.lower() in NOT_PRODUCTS for w in words):
        return None
    if m.re is BEST and any(w.lower() in INFORMATIONAL for w in words):
        return None  # "Top 5 Benefits of Rowing Machines": an article, not a list of products
    avoid: tuple[str, ...] = ()
    if m.re is REVIEW:  # a named model: every word of the name must be in the product title
        must = model_must(words)
        if must:
            avoid = MODEL_AVOID
        else:
            must = tuple(stem(w) for w in words if len(w) > 1)
            if len(must) < 2 and not _product_noun(head):
                return None  # "INK Review", "Canva Review": a brand alone names nothing to search Amazon for
            if len(must) >= 2:
                avoid = MODEL_AVOID  # "Theragun Prime Review" names the gun, as in _vs_entry: not its spare heads
        # "Screen Protector Review", "Theragun Replacement Heads Review": the accessory is the product itself
        avoid = tuple(a for a in avoid if not has_term(head, a))
    else:
        must = (stem(words[-1]),)
    if not must or (len(must[-1]) < 3 and not re.search(r"\d", must[-1])):
        return None
    return PlanEntry(url=url, box=True, topic=thing.lower()[:60], why="auto: commercial title",
                     picks=(Pick(keywords=thing, index="All", must=must, avoid=avoid, role=""),))


class Picker:
    def __init__(self, client: Creators, plan: dict[str, PlanEntry] | None = None,
                 blocked: set[str] | frozenset[str] = frozenset(), log=print, image_check=None,
                 auto_plan: dict[str, PlanEntry] | None = None, auto_rejected: set[str] | None = None):
        self.client, self.plan, self.blocked, self.log = client, plan if plan is not None else load_plan(), set(blocked), log
        # Planner entries for unreviewed pages (critic passed). Read from disk only with the default plan.
        self.auto_plan = auto_plan if auto_plan is not None else (load_auto_plan() if plan is None else {})
        self.auto_rejected = set(auto_rejected) if auto_rejected is not None else (load_auto_rejected() if plan is None and auto_plan is None else set())
        self.image_check = image_check if image_check is not None else image_loads
        self._images: dict[str, bool | None] = {}
        self.failed = False  # the last choose() hit an Amazon outage: keep the page as it is
        self.known: set[str] = set()  # pages whose box is in the registry: the daily refresh keeps those current
        self.left_out: set[str] = set()  # pages whose registered box an editor removed: never boxed again
        self.registered: set[str] = set()  # pages with a live registered box
        self.excluded: dict[str, set[str]] = {}  # per page: products another editor took out of the box (ace/integrity.py)

    def image_state(self, url: str) -> bool | None:
        """True: the image loads; False: it is broken; None: it could not be checked (an outage)."""
        if url not in self._images:
            got = self.image_check(url) if url else False
            self._images[url] = None if got is None else bool(got)
        return self._images[url]

    def image_ok(self, url: str) -> bool:
        """The image loads. An image that could not be checked is not used, and marks the choice
        failed, so an image-server outage leaves a page's box as it is instead of removing it."""
        state = self.image_state(url)
        if state is None:
            self.failed = True
        return bool(state)

    def entry(self, url: str, title: str = "") -> PlanEntry | None:
        """The reviewed plan first, then the planner's entry (critic passed), then a plan from the
        title, used only when the critic passes it too (and plan-auto did not already reject it)."""
        key = norm_url(url)
        hit = self.plan.get(key)
        if hit is None:
            hit = self.auto_plan.get(key)
        if hit is None and key in self.auto_rejected:
            return None
        if hit is None and title:
            from .planner import critique
            hit = auto_entry(url, title)
            if hit and not critique(hit, title)["passed"]:
                hit = None
            if hit:
                self.plan[key] = hit
        return hit

    def withdrawn(self, url: str) -> bool:
        """The reviewed plan withdrew this page's box (e.g. a medical topic): take the engine's box down."""
        e = self.plan.get(norm_url(url))
        return bool(e and e.withdrawn)

    def wants_box(self, url: str, title: str = "") -> bool:
        e = self.entry(url, title)
        return bool(e and e.box)

    def choose(self, url: str, asins: list[str], tag: str, title: str = "") -> list[Product]:
        """Up to three products, the page's main product type first.

        1. The page's own products of the plan's first (main) type, as many as fit; if the page links
           none that are still sold, the best search result for that type.
        2. One product for each further planned type: the page's own if it has one, else searched.
        3. Any remaining slots: the page's other products, in the order the article links them.
        Without a plan (or a plan saying no box) the box holds the page's own products only."""
        entry = self.entry(url, title)
        picks = entry.picks if entry and entry.box else ()
        own: list[Product] = []
        self.failed = False
        taken_out = self.excluded.get(url, set())
        if asins:
            wanted = [a for a in dict.fromkeys(asins) if a not in self.blocked and a not in taken_out][:10]
            try:
                found = self.client.get_items(wanted, tag)
            except AmazonError as exc:
                self.log(f"getItems {wanted}: {exc}")
                self.failed = True
                return []
            for asin in wanted:
                item = found.get(asin)
                # The plan's excluded words apply to the article's own products too: the box is the
                # engine's content (e.g. a medicated product the article links stays out of the box).
                # A product of a planned type stays when one pick it fits accepts it: one pick's avoid
                # word ("spray" for a chew toy) must not drop the page's own product of another pick
                # (a bitter chew spray). A product of no planned type answers to every pick's avoid words.
                fitting = [p for p in picks if fits(item.title, p)] if item else []
                excluded = (not any(covers(item.title, p) for p in fitting) if fitting
                            else any(has_term(item.title, a) for p in picks for a in p.avoid)) if item else False
                if item and not excluded and item.available and item.image and item.url and self.image_ok(item.image):
                    own.append(Product(item, display_name(item), role_for(item, picks), "page"))
        fits_ = lambda p, pick: covers(p.item.title, pick)
        chosen: list[Product] = []
        seen: set[str] = set()

        def add(product: Product) -> None:
            if len(chosen) < MAX_PRODUCTS and product.item.asin not in seen:
                chosen.append(product)
                seen.add(product.item.asin)

        for n, pick in enumerate(picks):
            if len(chosen) == MAX_PRODUCTS:
                break
            mine = [p for p in own if fits_(p, pick) and p.item.asin not in seen]
            if mine:
                for product in (mine if n == 0 else mine[:1]):
                    add(product)
                continue
            if any(fits_(p, pick) for p in chosen):
                continue  # this product type is already in the box
            best = self._search(pick, tag, seen | {p.item.asin for p in own} | taken_out)
            if best:
                add(Product(best, display_name(best), pick.role, "search"))
        for product in own:
            add(product)
        return chosen

    def _search(self, pick: Pick, tag: str, seen: set[str]) -> Item | None:
        for index in dict.fromkeys([pick.index or "All", "All"]):
            try:
                results = self.client.search(pick.keywords, tag, index=index)
            except AmazonError as exc:
                self.log(f"search '{pick.keywords}' in {index}: {exc}")
                if "ValidationException" not in str(exc):  # a bad index is an answer; anything else is an outage
                    self.failed = True
                    break  # do not issue a second search into an outage / tripped breaker
                continue
            candidates = [(i, it) for i, it in enumerate(results[:LOOK_AT])
                          if it.asin not in seen and matches(it, pick, self.blocked)]
            candidates.sort(key=lambda p: rank_key(*p))
            for _, it in candidates:
                if self.image_ok(it.image):
                    return it
        return None

    def box(self, url: str, asins: list[str], tag: str, site_name: str, title: str = "") -> tuple[str, list[Product]]:
        products = self.choose(url, asins, tag, title)
        if not products:
            return "", []
        entry = self.entry(url, title)
        return render(products, entry.topic if entry else "", site_name), products


# ---------- the box ----------

LINK = 'href="{url}" rel="sponsored nofollow noopener" target="_blank"'
BOX = (
    '<div class="ace-quick-picks" data-ace-box="{version}" data-asins="{asins}" style="border:1px solid #e5e7eb;'
    'border-radius:12px;background:#fff;padding:16px 16px 12px;margin:22px 0;box-shadow:0 1px 3px rgba(16,24,40,.06)">\n'
    '<p style="margin:0 0 2px;font-size:12px;line-height:1.4;letter-spacing:.06em;text-transform:uppercase;color:#6b7280;font-weight:600">{label}</p>\n'
    '<p style="margin:0 0 6px;font-size:18px;line-height:1.3;font-weight:700;color:#111827">{heading}</p>\n'
    '<p style="margin:0 0 4px;font-size:12px;line-height:1.5;color:#6b7280">As an Amazon Associate, {site} earns from qualifying purchases.</p>\n'
    '<ul style="list-style:none;margin:0;padding:0">\n{items}\n</ul>\n'
    '</div>'
)
ITEM = (
    '<li style="display:flex;gap:14px;align-items:center;margin:0;padding:12px 0;border-top:1px solid #f1f2f4;list-style:none">'
    '<a {link} style="flex:0 0 84px;display:block;line-height:0">'
    '<img src="{img}" width="84" height="84" alt="{alt}" loading="lazy" decoding="async" '
    'style="width:84px;height:84px;max-width:84px;object-fit:contain;border-radius:8px;margin:0;border:0;box-shadow:none"></a>'
    '<span style="flex:1 1 auto;min-width:0;display:block">'
    # The name is plain text: some themes restyle every text link to Amazon as a big button.
    '<span style="display:block;font-size:16px;line-height:1.35;font-weight:700;color:#111827">{name}</span>'
    '{role}'
    '<a {link} style="display:inline-block;margin-top:8px;background:#ff9900;color:#111;font-size:14px;line-height:1;font-weight:700;'
    'padding:10px 14px;border-radius:8px;text-decoration:none">Check price on Amazon</a>'
    '</span></li>'
)
ROLE = '<span style="display:block;margin-top:3px;font-size:14px;line-height:1.45;color:#4b5563">{role}</span>'


SMALL = {"a", "an", "and", "as", "at", "but", "by", "for", "in", "of", "on", "or", "the", "to", "vs", "with", "your", "from"}


def title_case(text: str) -> str:
    """"asics gel-nimbus 27" -> "Asics Gel-Nimbus 27"; small words stay lower; words already capitalised keep their case."""
    words = text.split()
    out = []
    for i, w in enumerate(words):
        if w != w.lower() or (i and w in SMALL):
            out.append(w)
        else:
            out.append("-".join(part[:1].upper() + part[1:] for part in w.split("-")))
    return " ".join(out)


def render(products: list[Product], topic: str, site_name: str) -> str:
    items = []
    for p in products[:MAX_PRODUCTS]:
        link = LINK.format(url=html.escape(p.item.url, quote=True))
        items.append(ITEM.format(link=link, img=html.escape(p.item.image, quote=True), alt=html.escape(p.name, quote=True),
                                 name=html.escape(p.name), role=ROLE.format(role=html.escape(p.role)) if p.role else ""))
    from_page = all(p.source == "page" for p in products)
    topic = title_case(" ".join(topic.split())[:60])
    label = "Quick picks"
    if from_page:
        heading = "Featured in this guide"
    else:
        heading = f"Helpful picks for {topic}" if topic else "Helpful picks for this guide"
    return BOX.format(version=BOX_VERSION, asins=",".join(p.item.asin for p in products[:MAX_PRODUCTS]),
                      label=label, heading=html.escape(heading), items="\n".join(items), site=html.escape(site_name))


# ---------- the fallback box: no Amazon product content ----------

# How often the daily refresh confirms every live box (.github/workflows/daily-boxes.yml runs once a day).
BOX_CHECK_INTERVAL = 24 * 3600
# The grace period before a box that could not be confirmed is degraded: the refresh waits this long and
# asks Amazon once more (a short outage or throttling burst should not take every box down).
FALLBACK_RETRY_WAIT = 300
# More boxes due for the fallback in one run than this is an Amazon outage or lost credentials, not a
# few dead products. They are still all degraded (Amazon's 24-hour limit on product content is not
# optional), soonest deadline first, and the run raises a critical alert (alerts.fallback_alerts).
FALLBACK_MAX_PER_RUN = 25
FALLBACK_MARK = 'data-ace-fallback="1"'
FALLBACK_BOX = (
    '<div class="ace-quick-picks" data-ace-box="{version}" ' + FALLBACK_MARK + ' data-asins="{asins}" style="border:1px solid #e5e7eb;'
    'border-radius:12px;background:#fff;padding:16px 16px 12px;margin:22px 0">\n'
    '<p style="margin:0 0 6px;font-size:18px;line-height:1.3;font-weight:700;color:#111827">{heading}</p>\n'
    '<p style="margin:0 0 4px;font-size:12px;line-height:1.5;color:#6b7280">As an Amazon Associate, {site} earns from qualifying purchases.</p>\n'
    '<ul style="list-style:none;margin:0;padding:0">\n{items}\n</ul>\n'
    '</div>'
)
FALLBACK_ITEM = ('<li style="margin:0;padding:10px 0;border-top:1px solid #f1f2f4;list-style:none">'
                 '<a {link} style="font-size:16px;line-height:1.4;font-weight:600">{text}</a></li>')


def product_link(asin: str, tag: str, marketplace: str = "www.amazon.com") -> str:
    """A product link built from the ASIN and the site's tracking ID: a self-made Special Link (the
    Associates ID as a URL parameter), with nothing in it that came from Amazon's product data."""
    return f"https://{marketplace or 'www.amazon.com'}/dp/{asin}/?tag={tag}"


def render_fallback(asins: list[str], tag: str, site_name: str, marketplace: str = "www.amazon.com",
                    roles: list[str] | tuple = (), from_page: bool = False) -> str:
    """The box shown while its products cannot be confirmed with Amazon: no product name, image, price
    or rating, only the disclosure and one tagged text link per ASIN, labelled with the plan's own role
    text (the engine's words) when it is known."""
    asins = [a for a in asins if a][:MAX_PRODUCTS]
    items = []
    for n, asin in enumerate(asins):
        role = (list(roles) + [""] * MAX_PRODUCTS)[n].strip()
        text = f"{role}: see it on Amazon" if role else ("See it on Amazon" if len(asins) == 1 else f"See pick {n + 1} on Amazon")
        items.append(FALLBACK_ITEM.format(link=LINK.format(url=html.escape(product_link(asin, tag, marketplace), quote=True)),
                                          text=html.escape(text)))
    heading = "Featured in this guide" if from_page else "Helpful picks for this guide"
    return FALLBACK_BOX.format(version=BOX_VERSION, asins=",".join(asins), heading=heading, items="\n".join(items),
                               site=html.escape(site_name))


def is_fallback(box_html: str) -> bool:
    return FALLBACK_MARK in (box_html or "")


def confirmed_at(rec: dict) -> float:
    """When a registered box's product content was last fetched from Amazon (epoch seconds). Older
    records carry only the `checked` (or `placed`) day: its start (UTC) is taken, the earlier bound."""
    from datetime import datetime, timezone
    value = rec.get("confirmed_at")
    if value:
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    for key in ("checked", "placed"):
        day = str(rec.get(key) or "")[:10]
        try:
            return datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
    return 0.0


def fallback_due(rec: dict, now: float) -> bool:
    """A box this run could not confirm must lose its product content now: its content would pass
    Amazon's 24-hour limit before the next scheduled check could confirm it. With the daily schedule
    that is every unconfirmed box; a box already in fallback has nothing left to take down."""
    return deadline_due(rec, now, BOX_CHECK_INTERVAL)


def deadline_due(rec: dict, now: float, horizon: float = 8 * 3600) -> bool:
    """Fail closed for unknown/future confirmation times and upcoming content deadlines."""
    # lost_in_rewrite: the post holds no engine box any more (ace/integrity.py), so no content to expire
    if any(rec.get(k) for k in ("fallback", "removed_by_editor", "withdrawn_by_plan", "lost_in_rewrite")):
        return False
    stamp = confirmed_at(rec)
    return not 0 < stamp <= now or stamp + PRODUCT_CONTENT_MAX_AGE <= now + horizon


def deadline_resolved(rec: dict | None, live_box: str, now: float) -> bool:
    """A page the deadline sweep listed is settled when the public page shows no expiring content:
    no engine box or the fallback box, or the full box with exactly the products the registry holds
    confirmed inside Amazon's window (refresh-boxes rebuilt it since). Anything else stays unresolved."""
    if is_fallback(live_box) or 'data-ace-box="' not in live_box:
        return True
    if not rec or deadline_due(rec, now) or any(rec.get(k) for k in ("fallback", "removed_by_editor", "withdrawn_by_plan", "lost_in_rewrite")):
        return False
    return sorted(box_asins(live_box)) == sorted(rec.get("asins") or []) != []


def box_asins(box_html: str) -> list[str]:
    m = re.search(r'data-asins="([A-Z0-9,]*)"', box_html)
    return [a for a in (m.group(1).split(",") if m else []) if a]


def same_box(a: str, b: str) -> bool:
    return " ".join(a.split()) == " ".join(b.split())


# ---------- registry of live boxes ----------

def fingerprint(text: str) -> str:
    """A short hash: lets the refresh notice a changed name or image without storing Amazon's content."""
    import hashlib
    return hashlib.sha256(text.encode()).hexdigest()[:12] if text else ""


def load_registry(path: Path = REGISTRY) -> dict:
    return json.loads(path.read_text()) if path.exists() else {}


def save_registry(registry: dict, path: Path = REGISTRY) -> None:
    """Replace the registry in one step (temp file + rename), so a killed run leaves the old file or
    the new one, never an empty or half-written one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with tmp.open("w") as f:
            f.write(json.dumps(dict(sorted(registry.items())), indent=1, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


# ---------- pages with no product to show ----------

def _title_key(title: str) -> str:
    import hashlib
    return hashlib.sha1(" ".join((title or "").lower().split()).encode()).hexdigest()[:12]


def load_no_product(path: Path = NO_PRODUCT) -> dict[str, dict]:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def record_no_product(path: Path, url: str, title: str, why: str, day: str) -> None:
    """Remember that the box step found nothing for this page today (one file, replaced whole)."""
    path = Path(path)
    data = load_no_product(path)
    data[norm_url(url)] = {"day": day, "title": _title_key(title), "why": why}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def no_product_hold(data: dict[str, dict], url: str, title: str, today: str, days: int = NO_PRODUCT_DAYS) -> bool:
    """True while a page's last "no product" result is under `days` old and its title is unchanged."""
    from datetime import date, timedelta
    e = data.get(norm_url(url))
    if not e or e.get("title") != _title_key(title):
        return False
    try:
        return date.fromisoformat(e["day"]) + timedelta(days=days) > date.fromisoformat(today)
    except (KeyError, ValueError):
        return False
