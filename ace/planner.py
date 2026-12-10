"""Plan product boxes for pages the reviewed plan does not cover yet, without an LLM.

`ace plan-new` reads the latest audit and, for every live page that is not in
data/products/plan.json, builds a candidate plan entry from what the page itself says:

1. its title or H1 ("Best Treadmills for Home", "HOKA Skyward X 2 Review", "Garmin Lily 2 Active vs
   Garmin Vivoactive 6", "Brooks Cascadia 20 (2026)"), through products.auto_entry;
2. the Amazon searches it links to (the k= of its own search links), the text of its Amazon links
   and the headings just above them;
3. the searches people reach it with (Search Console and Bing queries for the page);
4. a hand-reviewed lexicon (data/products/lexicon.yaml) that maps generic product nouns to an
   Amazon search index and the word a correct product title must contain.

A phrase becomes a product type only when it names a model ("ProForm Pro 9000", "Enduro 3") or a
noun from the lexicon; anything else is ignored, so an unknown phrase can never put a box on a page.

Every entry then goes through the critic, a pure function that also checks the reviewed plan. It
rejects medical wording, superlatives, price claims, low-intent pages, software-only topics, required
words too short to mean anything and avoid words that rule out the required ones. The result is
written to data/products/plan-auto.json for review; the picker uses only the entries the critic
passed, and only for pages the reviewed plan does not cover.
"""
from __future__ import annotations

import csv
import html
import json
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, unquote_plus, urlsplit

import yaml

from . import products
from .config import Config, Site, norm_url
from .page import GENERIC_ANCHOR, Link, Page
from .products import INFORMATIONAL, NOT_PRODUCTS, Pick, PlanEntry, has_term, model_must, model_token, name_words, stem
from . import safeio

LEXICON = Path("data/products/lexicon.yaml")
PLAN_AUTO = products.PLAN_AUTO
MAX_PICKS = products.MAX_PRODUCTS
QUERIES_PER_PAGE = 10

WEIGHT = {"title": 0, "search link": 3, "link text": 2, "heading": 1, "query": 1}
MIN_WEIGHT = 2  # a product type needs a search link, a link's text, or two weaker mentions

# ---------- the critic ----------

# Medical conditions and claims. Pet treats are a product, not a treatment.
PET_TREATS = re.compile(r"\b(?:dog|cat|pet|puppy|kitten|training|chew|dental|jerky|bully|freeze-dried|calming|lick|reward|soft|"
                        r"high-value)\s+treats?\b|\btreats?\s+(?:pouch|bag|dispenser|ball|toy|puzzle|mat|jar)\b|\btrick or treat\b", re.I)
PET = re.compile(r"\b(?:dogs?|pupp(?:y|ies)|cats?|kittens?|pets?|bulldogs?|frenchies|frenchie|canine|feline)\b", re.I)
MEDICAL = re.compile(
    r"\b(?:anxiety|anxious|depression|depressed|kidney|kidneys|diabetes|diabetic|cancer|tumou?r|cures?|cured|curing|"
    r"treats?|treating|treatments?|heal|heals|healing|weight[- ]loss pills?|diet pills?|fat burners?|arthritis|adhd|autism|"
    r"insomnia|dementia|alzheimer'?s?|asthma|covid|infections?|diseases?|disorders?|hypertension|blood pressure|"
    r"cholesterol|migraines?|ptsd|detox|thyroid|inflammation|anti-inflammatory|immune[- ]boost\w*|relieves? pain|"
    r"pain relief|"
    # Conditions and health claims. "Recovery" alone is gear (compression boots); "recovery from" is a condition.
    r"(?:back|lower back|neck|knee|joint|hip|shoulder|foot|feet|heel|ankle|wrist|elbow|leg|muscle|nerve|arch|"
    r"chest|stomach|period|menstrual|chronic|sciatic|tooth|jaw|head)s? pain|plantar fasciitis|fasciitis|sciatica|"
    r"neuropathy|apnea|allerg(?:y|ies|ic)|injur(?:y|ies|ed)|varicose|bunions?|glucose|blood sugar|utis?|gut health|"
    r"weight[- ]loss|fat[- ]loss|lose weight|belly fat|sleep aids?|melatonin|cbd|probiotics?|menopause|pregnan(?:cy|t)|"
    r"eczema|acne|psoriasis|symptoms?|relief|therap(?:y|ies|eutic)(?![- ](?:bands?|balls?|putty))|recovery from)\b", re.I)
TOP_OK = re.compile(r"\b(?:tank|crop|tube|halter|table|desk|bench|counter|hard|soft|flip|roll)[ -]tops?\b|"
                    r"\btop[ -](?:load\w*|coat|soil|dressing|handle|rail|mount\w*|layer|cover|grain)\b", re.I)
# The head of a pick's keywords, before the words that qualify it ("Benefits" in "Benefits of Rowing Machines").
HEAD_CUT = re.compile(r"\s+(?:for|with|of|about|to|that|you|in|on|from|by|under)\s+", re.I)
LEAD_WORDS = re.compile(r"^(?:(?:the|best|top|\d+)\s+)+", re.I)


def informational(keywords: str) -> str:
    """The listicle word heading `keywords` ("mistakes", "benefits"), or "" when it names a product."""
    head = LEAD_WORDS.sub("", HEAD_CUT.split(keywords.strip(), maxsplit=1)[0].strip())
    words = re.findall(r"[a-z']+", head.lower())
    # Its first word, or the last of a short head ("Kettlebell Mistakes"); a longer search phrase
    # may end on its subject ("astrology book zodiac signs").
    for w in words[:1] + words[-1:] * (len(words) <= 3):
        if w in INFORMATIONAL:
            return w
    return ""


SUPERLATIVE = re.compile(r"\b(?:best|top|most|ultimate|perfect|guaranteed|greatest|finest|unbeatable|number one|no\.? ?1)\b|(?<!\w)#\s?1\b", re.I)
PRICE = re.compile(r"(?<!\w)\$\s?\d|\b\d+\s?(?:dollars|usd|bucks)\b|\b\d+\s?%\s?off\b|\bunder\s+\$?\d+|"
                   r"\b(?:cheap|cheaper|cheapest|affordable|inexpensive|budget|bargain|discount(?:ed)?|on sale|clearance|"
                   r"lowest price|prices?|priced|deals?|coupons?|free shipping)\b", re.I)
SOFTWARE = re.compile(r"\b(?:apps?|software|plugins?|saas|chatgpt|gpt|ai tools?|ai prompts?|wordpress|web hosting|hosting|vpn|"
                      r"website builder|online courses?|crm|browser extension|chrome extension|api)\b", re.I)
PHYSICAL = re.compile(r"\b(?:books?|journal|notebook|planner|cards|deck|workbook|poster|stand|mount|keyboard|mouse|webcam|"
                      r"microphone|headphones?|laptop|monitor|desk|tablet|phone|watch)\b", re.I)
LOW_INTENT = [
    (re.compile(r"^/?$"), "home page"),
    (re.compile(r"(?:^|/)(?:privacy(?:-policy)?|terms(?:-[a-z-]+)?|disclaimer|cookies?(?:-policy)?|legal|"
                r"(?:affiliate-)?disclosure|accessibility|editorial-policy|dmca)(?:/|$)"), "legal page"),
    (re.compile(r"(?:^|/)(?:about(?:-us|-me)?|contact(?:-us|-me)?|write-for-us|advertise|our-team|team)(?:/|$)"), "about or contact page"),
    (re.compile(r"(?:^|/)(?:category|tag|tags|author|page/\d+|feed|search|sitemap[^/]*)(?:/|$)"), "category, tag or author archive"),
    (re.compile(r"(?:^|/)(?:[a-z0-9-]*-)?hubs?(?:/|$)|(?:^|/)(?:start-here|resources|archives?)(?:/|$)"), "hub page"),
    # The page itself is a calculator (its own slug says so), not an article in a calculators section.
    (re.compile(r"(?:^|/)[a-z0-9-]*(?:calculators?|calculation-tool|-calc)(?:-[a-z0-9-]*)?$"), "calculator page"),
    (re.compile(r"(?:^|/)(?:news|press)(?:/|$)"), "news page"),
]


def low_intent(url: str) -> str:
    """Why a URL is a page readers do not come to buy from, or "" if it is not one."""
    path = urlsplit(url if "://" in url else f"https://{url}").path.lower().strip("/")
    for pattern, why in LOW_INTENT:
        if pattern.search(path):
            return why
    return ""


def _field(obj, name, default=None):
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def critique(entry, title: str = "") -> dict:
    """Check one plan entry (a plan.json / plan-auto.json dict or a PlanEntry). Pure: no I/O.
    `title`, when known, is the page's own title: a page about a condition gets no box, whatever
    product the entry names ("Best Vitamins That Help With Anxiety" plans "vitamins").

    Returns {"passed": bool, "reasons": [str]}. An entry that places no box passes: there is
    nothing to place."""
    reasons: list[str] = []

    def flag(why: str) -> None:
        if why not in reasons:
            reasons.append(why)

    if not _field(entry, "box"):
        return {"passed": True, "reasons": []}
    url = _field(entry, "url", "") or ""
    topic = _field(entry, "topic", "") or ""
    picks = list(_field(entry, "picks", ()) or ())
    why = low_intent(url)
    if why:
        flag(f"low-intent page: {why}")
    if not picks:
        flag("box planned with no product type")
    texts = [("topic", topic)]
    for p in picks:
        texts += [("keywords", _field(p, "keywords", "") or ""), ("role", _field(p, "role", "") or "")]
    slug = " ".join(urlsplit(url if "://" in url else f"https://{url}").path.replace("-", " ").replace("/", " ").split())
    pets = PET.search(" ".join([url, topic] + [_field(p, "keywords", "") or "" for p in picks]))

    def medical(text: str):
        text = PET_TREATS.sub(" ", text)
        if pets:  # on a dog page, "treats" are food
            text = re.sub(r"\btreats?\b", " ", text, flags=re.I)
        return MEDICAL.search(text)

    for where, text in (("page URL", slug), ("page title", title)):
        m = medical(text or "")
        if m:  # "best-vitamins-that-help-with-anxiety": the page is about a condition, whatever the box says
            flag(f"medical wording in {where}: '{m.group(0).lower()}'")
    for where, text in texts:
        if not text:
            continue
        m = medical(text)
        if m:
            flag(f"medical wording in {where}: '{m.group(0).lower()}'")
        m = SUPERLATIVE.search(TOP_OK.sub(" ", text))
        if m:
            flag(f"superlative in {where}: '{m.group(0).lower()}'")
        m = PRICE.search(text)
        if m:
            flag(f"price claim in {where}: '{m.group(0).lower()}'")
    for p in picks:
        keywords = _field(p, "keywords", "") or ""
        index = _field(p, "index", "All") or "All"
        if SOFTWARE.search(keywords) and not PHYSICAL.search(keywords) and index != "Books":
            flag(f"software-only product type: '{keywords}'")
        word = informational(keywords)
        if word:  # "Benefits of Stationary Recumbent Bikes": an article, not a product to search for
            flag(f"informational listicle, not a product: '{word}' in '{keywords}'")
        must = [m.lower() for m in _field(p, "must", ()) or ()]
        avoid = [a.lower() for a in _field(p, "avoid", ()) or ()]
        if not must:
            flag(f"no required words for '{keywords}'")
        for m in must:
            if len(m.strip()) < 3 and not re.search(r"\d", m):
                flag(f"required word '{m}' is under 3 letters")
        for a in avoid:
            for m in must:
                if a == m or has_term(m, a):
                    flag(f"avoid '{a}' rules out required '{m}'")
    if SOFTWARE.search(topic) and not PHYSICAL.search(topic) and not any(
            (_field(p, "index", "") == "Books" or PHYSICAL.search(_field(p, "keywords", "") or "")) for p in picks):
        flag(f"software-only topic: '{topic}'")
    return {"passed": not reasons, "reasons": reasons}


# ---------- the lexicon ----------

def _norm(word: str) -> str:
    """Singular and plural share this: shoes/shoe -> shoe, supplies/supply -> suppl."""
    w = stem(word)
    return w[:-1] if w.endswith("y") and len(w) > 3 else w


def _tokens(text: str) -> list[str]:
    return [_norm(w) for w in re.findall(r"[a-z0-9]+", text.lower())]


@dataclass
class Noun:
    phrase: str
    index: str
    must: str
    avoid: tuple[str, ...] = ()
    role: str = ""
    tokens: tuple[str, ...] = ()


@dataclass
class Lexicon:
    nouns: list[Noun] = field(default_factory=list)

    def find(self, text: str) -> Noun | None:
        """The product noun a phrase names: longest match, the last one in the phrase's head
        ("running shoes for flat feet" -> running shoes), else anywhere in the phrase."""
        head = re.split(r"\s+(?:for|with|under|on|in|from|by|to|of|vs|versus)\s+", text.lower(), maxsplit=1)[0]
        for part in (head, text):
            toks = _tokens(part)
            best, best_key = None, None
            for noun in self.nouns:
                n = len(noun.tokens)
                for i in range(len(toks) - n + 1):
                    if tuple(toks[i:i + n]) == noun.tokens:
                        key = (n, i + n)
                        if best_key is None or key > best_key:
                            best, best_key = noun, key
            if best:
                return best
        return None


def load_lexicon(domain: str = "", path: Path = LEXICON) -> Lexicon:
    """The nouns that apply to a site: its niches plus `common`. Without a domain, every niche."""
    if not path.exists():
        return Lexicon()
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    nouns: dict[str, Noun] = {}
    for niche in (raw.get("niches") or {}).values():
        sites = niche.get("sites")
        if domain and sites != "all" and domain not in (sites or []):
            continue
        for phrase, spec in (niche.get("nouns") or {}).items():
            spec = spec or {}
            nouns[phrase.lower()] = Noun(phrase=phrase.lower(), index=spec.get("index") or "All", must=str(spec.get("must") or stem(phrase.split()[-1])).lower(),
                                         avoid=tuple(str(a).lower() for a in spec.get("avoid") or ()), role=spec.get("role") or "",
                                         tokens=tuple(_tokens(phrase)))
    return Lexicon(list(nouns.values()))


# ---------- what the page says ----------

CTA = re.compile(r"\b(?:check|shop|buy|view|see|get|find|compare|click|read|order)\b.*\b(?:amazon|price|prices|deal|deals|here|now|today|more)\b|"
                 r"\bamazon\b|\bprice\b", re.I)
LEAD = re.compile(r"^(?:(?:shop|buy|get|see|view|grab|check out)\s+)?(?:the\s+)?(?:\d+\s+)?(?:(?:best|top(?:\s+\d+)?|our|my)\s+)?", re.I)
NOISE = re.compile(r"\b(?:20\d\d|review(?:ed|s)?|rated|editor'?s? (?:choice|pick)|our pick|pick|winner|overall|"
                   r"budget|cheap|cheapest|affordable|premium|upgrade|runner[- ]up)\b", re.I)


def search_phrase(href: str) -> str:
    """The k= (or field-keywords=) of an Amazon search link."""
    q = parse_qs(urlsplit(href).query)
    return unquote_plus((q.get("k") or q.get("field-keywords") or [""])[0]).strip()


def clean_phrase(text: str) -> str:
    """A link text, heading or query reduced to the thing it names: "🛒 Best Folding Treadmill
    (Editor's Pick)" -> "Folding Treadmill"."""
    text = html.unescape(text or "")
    text = re.split(r"\s*[:(|]|\s[–—-]\s|\s*,\s", text, maxsplit=1)[0]
    text = re.sub(r"[^\w\s.'+&/-]", " ", text)
    text = re.sub(r"^\s*\d+[.)]\s+", " ", text)  # "3. Folding Treadmill"
    text = LEAD.sub("", " ".join(text.split()))
    text = NOISE.sub(" ", text)
    text = SUPERLATIVE.sub(" ", text)  # "protein for crossfit best picks" -> a phrase the critic accepts
    return " ".join(text.split()).strip(" .-&/")


@dataclass
class Candidate:
    pick: Pick
    key: tuple
    noun: str
    weight: int = 0
    first: int = 0
    sources: set = field(default_factory=set)


def _outside(words: list[str], noun: Noun | None) -> list[str]:
    """The words not inside an occurrence of the lexicon noun: "exercise" in "exercise bike" names
    the product, while "workouts" in "exercise bike workouts" still marks an article."""
    if not noun or not noun.tokens:
        return words
    norm, n, inside = [_norm(w.lower()) for w in words], len(noun.tokens), set()
    for i in range(len(words) - n + 1):
        if tuple(norm[i:i + n]) == noun.tokens:
            inside.update(range(i, i + n))
    return [w for i, w in enumerate(words) if i not in inside]


def make_pick(phrase: str, lexicon: Lexicon, named: bool = True) -> tuple[Pick, tuple, str] | None:
    """A product type from one phrase, or None. A named model ("Nike Vaporfly 4 running shoes")
    requires its model words; a lexicon noun ("folding treadmill") requires the noun's word.
    With named=False (the text of a link, which may repeat a marketplace title) only the generic
    noun is taken, and the noun itself is the search phrase."""
    text = clean_phrase(phrase)
    if not text or re.search(r"\b(?:vs\.?|versus)\b", text, re.I):
        return None
    words = name_words(text)
    noun = lexicon.find(text)
    if not 1 <= len(words) <= 8 or any(w.lower() in NOT_PRODUCTS for w in _outside(words, noun)):
        return None
    if named and any(model_token(w, i) for i, w in enumerate(words)):
        name = text
        if noun:  # "Nike Vaporfly 4 running shoes" -> the model is "Nike Vaporfly 4"
            toks = [w for w in words]
            n = len(noun.tokens)
            if n and len(toks) > n and tuple(_norm(w) for w in toks[-n:]) == noun.tokens:
                name = " ".join(toks[:-n])
        must = model_must(name_words(name))
        if noun:  # the product noun is not part of the model's name: "... Adjustable Dumbbells 52.5 lb"
            must = tuple(m for m in must if " " in m or _norm(m) not in noun.tokens)
        if must and (len(must) >= 2 or " " in must[0]):
            avoid = tuple(a for a in dict.fromkeys((noun.avoid if noun else ()) + products.MODEL_AVOID)
                          if not any(a == m or has_term(m, a) for m in must))
            return Pick(keywords=text, index=noun.index if noun else "All", must=must, avoid=avoid, role=""), ("model", must), noun.phrase if noun else ""
    if noun:
        head = re.split(r"\s+(?:for|with|under|on|in|from|by|to)\s+", text, maxsplit=1, flags=re.I)[0]
        keywords = head if named and 1 <= len(name_words(head)) <= 5 and lexicon.find(head) is noun else noun.phrase
        return Pick(keywords=keywords, index=noun.index, must=(noun.must,), avoid=noun.avoid, role=noun.role), ("noun", noun.phrase), noun.phrase
    return None


def slug_title(url: str) -> str:
    """A title from the URL when the audit has none: /review/hoka-skyward-x-2/ -> "hoka skyward x 2 review"."""
    parts = [p for p in urlsplit(url).path.lower().split("/") if p]
    if not parts:
        return ""
    words = " ".join(parts[-1].replace("_", "-").split("-"))
    named = any(model_token(w, i) for i, w in enumerate(words.split()))
    if named and any(p in ("review", "reviews") for p in parts[:-1]) and " vs " not in f" {words} " and not words.startswith(("best ", "top ")):
        return f"{words} review"  # a model's review page: /review/hoka-skyward-x-2/
    return words


def page_phrases(page: Page) -> list[tuple[str, str]]:
    """(source, phrase) for every Amazon link in the article: its search, its text, its heading."""
    out = []
    for link in page.content_links:
        if link.kind == "search":
            k = search_phrase(link.href)
            if k:
                out.append(("search link", k))
        name = " ".join((link.name or "").split())
        if name and not CTA.search(name) and not GENERIC_ANCHOR.match(name) and 1 <= len(name.split()) <= 10:
            out.append(("link text", name))
        if link.heading:
            out.append(("heading", link.heading))
    return out


def load_queries(domain: str, roots: tuple[Path, ...] = (Path("data/gsc"), Path("data/bing"))) -> dict[str, list[tuple[str, float]]]:
    """Top searches per page from Search Console (queries.csv) and Bing (page_queries.csv), most
    impressions first."""
    found: dict[str, dict[str, float]] = {}
    for root in roots:
        for name in ("queries.csv", "page_queries.csv"):
            path = root / domain / name
            if not path.exists():
                continue
            with path.open(newline="", encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    page, query = row.get("page") or "", (row.get("query") or "").strip()
                    if not page or not query:
                        continue
                    try:
                        impressions = float(row.get("impressions") or 0)
                    except ValueError:
                        impressions = 0.0
                    bucket = found.setdefault(norm_url(page), {})
                    bucket[query.lower()] = bucket.get(query.lower(), 0.0) + impressions
    return {k: sorted(v.items(), key=lambda q: (-q[1], q[0]))[:QUERIES_PER_PAGE] for k, v in found.items()}


def _pick_dict(p: Pick) -> dict:
    return {"keywords": p.keywords, "index": p.index or "All", "must": list(p.must), "avoid": list(p.avoid), "role": p.role}


def _entry_dict(url: str, box: bool, topic: str, why: str, picks: list[Pick], title: str = "") -> dict:
    entry = {"url": url, "box": box, "topic": topic, "why": why, "picks": [_pick_dict(p) for p in picks], "source": "auto"}
    entry["critic"] = critique(entry, title)
    return entry


def plan_page(page: Page, site: Site | None, lexicon: Lexicon, queries: list[tuple[str, float]] = ()) -> dict:
    """The candidate plan entry for one page (plan-auto.json shape, critic included)."""
    url = page.url
    path = urlsplit(url).path
    if site is not None and (not site.wordpress or (site.skip_fix and re.search(site.skip_fix, path))):
        return _entry_dict(url, False, "", "not WordPress: the engine does not edit this section", [])
    why = low_intent(url)
    if why:
        return _entry_dict(url, False, "", f"auto: {why}", [])

    lead: PlanEntry | None = None
    for title in (page.h1, page.title, slug_title(url)):
        if title:
            lead = products.auto_entry(url, title)
            if lead:
                break

    groups: dict[tuple, Candidate] = {}
    order = 0
    signals = page_phrases(page) + [("query", q) for q, _ in queries]
    for source, phrase in signals:
        named = source in ("search link", "query") or (source == "heading" and len(phrase.split()) <= 5)
        made = make_pick(phrase, lexicon, named=named)
        if not made:
            continue
        pick, key, noun = made
        order += 1
        c = groups.setdefault(key, Candidate(pick=pick, key=key, noun=noun, first=order))
        c.weight += WEIGHT[source]
        c.sources.add(source)

    chosen: list[tuple[Pick, tuple, str]] = []
    sources: set[str] = set()
    if lead:
        sources.add("title")
        lead_picks = []
        for p in lead.picks:
            noun = lexicon.find(p.keywords)
            if noun and p.index in ("", "All"):
                p = Pick(keywords=p.keywords, index=noun.index, must=p.must, role=p.role,
                         avoid=tuple(a for a in dict.fromkeys(p.avoid + noun.avoid) if not any(a == m or has_term(m, a) for m in p.must)))
            key = ("model", p.must) if model_must(name_words(p.keywords)) else ("noun", noun.phrase if noun else p.must)
            lead_picks.append((p, key, noun.phrase if noun else ""))
        own_products = any(l.kind == "product" for l in page.content_links)
        lead_noun = lead_picks[0][2] if len(lead_picks) == 1 and lead_picks[0][1][0] == "noun" else ""
        page_models = [c for c in groups.values() if c.key[0] == "model" and lead_noun and c.noun == lead_noun and "search link" in c.sources]
        if lead_noun and page_models and not own_products:
            # "Best Treadmills" that links only Amazon searches for its treadmills: those, then any treadmill.
            for c in sorted(page_models, key=lambda c: (-c.weight, c.first))[:MAX_PICKS - 1]:
                chosen.append((c.pick, c.key, c.noun))
                sources |= c.sources
        chosen += lead_picks
    for c in sorted(groups.values(), key=lambda c: (-c.weight, c.first)):
        if len(chosen) >= MAX_PICKS:
            break
        if c.weight < MIN_WEIGHT:
            continue
        if any(c.key == k for _, k, _ in chosen) or (c.key[0] == "noun" and any(c.noun and c.noun == n for _, _, n in chosen)):
            continue
        chosen.append((c.pick, c.key, c.noun))
        sources |= c.sources
    picks = [p for p, _, _ in chosen[:MAX_PICKS]]
    if not picks:
        return _entry_dict(url, False, "", "auto: the title, links and searches name no product", [])
    topic = (lead.topic if lead else picks[0].keywords.lower())[:60]
    label = {"title": "title", "search link": "page's Amazon searches", "link text": "link text", "heading": "headings",
             "query": "search queries"}
    why = "auto: from " + ", ".join(label[s] for s in ("title", "search link", "link text", "heading", "query") if s in sources)
    return _entry_dict(url, True, topic, why, picks, page.h1 or page.title)


# ---------- the latest audit ----------

def latest_report(reports: Path = Path("reports"), out: Path | None = None) -> Path | None:
    """The report folder to plan from: --out when it holds an audit, else the newest dated one."""
    if out is not None and ((out / "audit.json").exists() or (out / "pages.csv").exists()):
        return out
    dated = sorted(p for p in reports.glob("*") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.name)
                   and ((p / "audit.json").exists() or (p / "pages.csv").exists()))
    return dated[-1] if dated else None


class CsvPages(dict):
    """Pages rebuilt from pages.csv + links.csv. They carry no titles, headings or final URLs, so
    plan_new keeps the plan-auto entry a full audit made for such a page rather than replan it."""
    partial = True


def load_pages(folder: Path) -> dict[str, list[Page]]:
    """Pages by site from audit.json, or from pages.csv + links.csv when the audit itself (not kept
    in the repository) is gone. The CSVs carry no titles: the URL stands in for one. Sitemap URLs
    that redirect are left out, as plan_new leaves them out of an audit."""
    from .report import load_audit
    if (folder / "audit.json").exists():
        return load_audit(folder)[0]
    pages: dict[str, dict[str, Page]] = {}
    with (folder / "pages.csv").open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            try:
                status = int(float(row.get("status") or 0))
            except ValueError:
                status = 0
            issues = (row.get("issues") or "").split()
            if "redirects" in issues:  # the audit's final_url, which the CSV does not keep
                continue
            pages.setdefault(row["site"], {})[row["url"]] = Page(url=row["url"], status=status, noindex="noindex" in issues)
    links = folder / "links.csv"
    if links.exists():
        with links.open(newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                page = pages.get(row["site"], {}).get(row["page"])
                if page is not None:
                    page.links.append(Link(href=row["href"], kind=row["kind"], tag=row.get("tag") or "", asin=row.get("asin") or "",
                                           rel_ok=row.get("rel_ok") == "1", in_chrome=row.get("in_site_chrome") == "1",
                                           text=row.get("name") or ""))
    return CsvPages({d: list(ps.values()) for d, ps in pages.items()})


VERIFY_TTL_DAYS = 28


def _recent_verify(entry: dict, today: date, max_age_days: int = VERIFY_TTL_DAYS) -> bool:
    stamped = entry.get("verified_at")
    if not stamped or max_age_days <= 0:
        return False
    try:
        age = (today - date.fromisoformat(str(stamped)[:10])).days
    except ValueError:
        return False
    return 0 <= age <= max_age_days


def _carry_verify(new_entry: dict, prev_entry: dict | None, today: date, max_age_days: int = VERIFY_TTL_DAYS) -> dict:
    """Keep a recent Creators verify verdict when replanning produced the exact same picks."""
    if not isinstance(prev_entry, dict) or not _recent_verify(prev_entry, today, max_age_days):
        return new_entry
    if prev_entry.get("box") != new_entry.get("box") or prev_entry.get("picks") != new_entry.get("picks"):
        return new_entry
    if not (new_entry.get("critic") or {}).get("passed"):
        return new_entry
    prev_critic = prev_entry.get("critic") or {}
    if prev_critic.get("passed") is False:
        reasons = [r for r in (prev_critic.get("reasons") or []) if str(r).startswith("verify:")]
        if reasons:
            new_entry["critic"] = {"passed": False, "reasons": reasons}
    new_entry["verified_at"] = prev_entry["verified_at"]
    return new_entry


def plan_new(cfg: Config, pages_by_site: dict[str, list[Page]], reviewed: dict, previous: dict | None = None,
             sites: list[str] | None = None, lexicon_path: Path = LEXICON,
             query_roots: tuple[Path, ...] = (Path("data/gsc"), Path("data/bing")),
             keep_previous: bool | None = None, today: date | None = None) -> dict[str, dict]:
    """plan-auto.json content: a candidate entry for every live page of the chosen sites that the
    reviewed plan does not cover. Entries of other sites are kept; pages the reviewed plan now
    covers are dropped. A page this audit could not read (a timeout, a 5xx) keeps its entry, and so
    does every page of a site the audit has no live page for (its crawl failed); an entry goes only
    when the audit saw its page redirect or answer 404/410, or crawled the site without finding it.
    With keep_previous (by default: when the pages came from the CSVs, which lack titles and
    headings) a live page already in `previous` keeps that entry, verify verdict included, and only
    pages new to plan-auto.json are planned."""
    previous = previous or {}
    today = today or date.today()
    if keep_previous is None:
        keep_previous = getattr(pages_by_site, "partial", False)
    out = {k: v for k, v in previous.items() if k not in reviewed}
    known = {s.domain: s for s in cfg.sites}
    for domain, pages in sorted(pages_by_site.items()):
        if sites and domain not in sites:
            continue
        lexicon = load_lexicon(domain, lexicon_path)
        queries = load_queries(domain, query_roots)
        seen: set[str] = set()
        for page in sorted(pages, key=lambda p: p.url):
            key = norm_url(page.url)
            if key in reviewed or key in seen:
                continue
            seen.add(key)
            if (page.final_url and norm_url(page.final_url) != key) or page.status in (404, 410):
                out.pop(key, None)
                continue
            if page.status != 200:  # not read this time: keep what the last good crawl planned
                continue
            if keep_previous and key in previous:
                out[key] = previous[key]
                continue
            out[key] = _carry_verify(plan_page(page, known.get(domain), lexicon, queries.get(key, [])), previous.get(key), today)
        if any(p.status == 200 for p in pages):  # the crawl reached the site: drop pages it no longer lists
            host = domain.lower().removeprefix("www.")
            for k in [k for k in out if k.split("/", 1)[0] == host and k not in seen]:
                del out[k]
    return dict(sorted(out.items()))


def save(plan: dict[str, dict], path: Path = PLAN_AUTO) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    safeio.write_text(path, json.dumps(plan, indent=1, ensure_ascii=False) + "\n")


def verify(plan: dict[str, dict], client, tag_for: callable, log=print, skip_urls=None,
           max_age_days: int = VERIFY_TTL_DAYS, today: date | None = None) -> dict[str, int]:
    """With Creators API access: an entry the critic passed keeps passing only if at least one of
    its product types finds a product that passes every check. An outage changes nothing.
    Pages already in `skip_urls` (live boxes) or verified within `max_age_days` are skipped so
    weekly runs do not burn Creators API quota re-verifying the entire catalog."""
    today = today or date.today()
    skip = {norm_url(u) for u in (skip_urls or ())}
    counts = {"checked": 0, "confirmed": 0, "no_product": 0, "unknown": 0}
    for key, entry in plan.items():
        if not entry.get("box") or not entry["critic"]["passed"]:
            continue
        if norm_url(key) in skip or _recent_verify(entry, today, max_age_days):
            continue
        counts["checked"] += 1
        pe = products.entry_from_dict(key, entry)
        picker = products.Picker(client, plan={key: pe}, auto_plan={}, image_check=lambda u: True, log=log)
        found = None
        for pick in pe.picks:
            found = picker._search(pick, tag_for(key.split("/", 1)[0]), set())
            if found:
                break
        if found:
            counts["confirmed"] += 1
            entry["verified_at"] = today.isoformat()
        elif picker.failed:
            counts["unknown"] += 1
        else:
            counts["no_product"] += 1
            entry["critic"] = {"passed": False, "reasons": entry["critic"]["reasons"] + ["verify: no Amazon search result passes the required words"]}
            entry["verified_at"] = today.isoformat()
    return counts


# ---------- the critic over the reviewed plan ----------

def critic_report(reviewed: dict, today: str | None = None) -> str:
    """Markdown listing every reviewed plan entry the critic flags. The plan is not changed."""
    today = today or date.today().isoformat()
    flagged = []
    for key, entry in sorted(reviewed.items()):
        verdict = critique({**entry, "url": entry.get("url") or f"https://{key}/"})
        if not verdict["passed"]:
            flagged.append((key, entry, verdict["reasons"]))
    boxed = sum(1 for e in reviewed.values() if e.get("box"))
    kinds: dict[str, int] = {}
    for _, _, reasons in flagged:
        for r in {re.sub(r"\s*'[^']*'", "", r).split(":")[0] for r in reasons}:
            kinds[r] = kinds.get(r, 0) + 1
    lines = [
        f"# Critic over the reviewed product plan, {today}",
        "",
        "`ace plan-new --critic-report` ran the planner's critic (`ace/planner.py: critique`) over every",
        "entry of `data/products/plan.json`. The plan was **not** changed: this list is for a human to",
        "review. Many flags are expected to be acceptable on reading (a role that says \"most\", a",
        "calculator page that also discusses a product), so treat each as a question, not a verdict.",
        "",
        f"- Entries in the reviewed plan: {len(reviewed)} ({boxed} with a box)",
        f"- Entries flagged: {len(flagged)}",
        "",
        "| Reason | Entries |",
        "|---|---|",
    ]
    lines += [f"| {k} | {n} |" for k, n in sorted(kinds.items(), key=lambda kv: (-kv[1], kv[0]))]
    lines += ["", "## Flagged entries", "", "| Page | Topic | Reasons |", "|---|---|---|"]
    for key, entry, reasons in flagged:
        cell = lambda s: (s or "").replace("|", "/")
        lines.append(f"| {cell(key)} | {cell(entry.get('topic'))} | {cell('; '.join(reasons))} |")
    return "\n".join(lines) + "\n"
