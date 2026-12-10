"""Pure, idempotent edits to a post's HTML. No network, no WordPress: text in, text out.

Every function returns (new_html, number_of_changes). Running one twice changes nothing the
second time, so a fix can be re-applied safely.
"""
from __future__ import annotations

import html as htmllib
import re
from bisect import bisect_right
from urllib.parse import quote_plus

from . import affiliates, htmlscan
from .page import AFFILIATE_NOTICE, GENERIC_ANCHOR, classify

# A query separator as WordPress may store it: &, &amp;, or a numeric reference (&#038;, &#38;, &#x26;).
AMP_ENTITY = r"&(?:amp|#0*38|#x0*26);"
TAG_PARAM = re.compile(rf"((?:[?&]|{AMP_ENTITY})tag=)[^&#\s\"']*", re.I)
FRAGMENT = re.compile(r"(?<!&)#|(?<=&)#(?![0-9]+;|x[0-9a-f]+;)", re.I)  # a '#' that is not in a character reference

# Insertions are marked with a class name, not an HTML comment: WordPress wraps stand-alone
# comments in empty paragraphs. The class makes each insertion findable and removable.
BOX_CLASS, DISCLOSURE_CLASS = "ace-quick-picks", "ace-disclosure"


def set_tag(href: str, tag: str) -> str:
    """Set the tracking tag on a raw href attribute value, keeping its & / &amp; / &#038; style."""
    if TAG_PARAM.search(href):
        return TAG_PARAM.sub(lambda m: m.group(1)[:-4] + "tag=" + tag, href, count=1)
    cut = FRAGMENT.search(href)
    base, fragment = (href[:cut.start()], href[cut.start():]) if cut else (href, "")
    entity = re.search(AMP_ENTITY, base, re.I)
    amp = "&" if re.search(rf"&(?!{AMP_ENTITY[1:]})", base, re.I) else (entity.group(0) if entity else "&amp;")
    joiner = "" if re.search(rf"(?:[?&]|{AMP_ENTITY})\Z", base, re.I) else (amp if "?" in base else "?")
    return f"{base}{joiner}tag={tag}{fragment}"


def _amazon_link(tag: htmlscan.StartTag, allow_short: bool = False):
    """Return (href attribute, Link) if the <a ...> tag points at Amazon, else None.
    amzn.to short links only count when allow_short is set: their tag cannot be read or edited.
    Only the real `href` counts (not `data-href`), and only the first one, as in a browser."""
    href = tag.attr("href")
    if href is None or href.value is None:
        return None
    link = classify(htmllib.unescape(href.value))
    if link is None or (link.kind == "short" and not allow_short):
        return None
    return href, link


def _set_value(html: str, attr: htmlscan.Attr, value: str) -> tuple[int, int, str]:
    """An edit that gives `attr` a new value, keeping its quotes. An unquoted (or bare) attribute
    is rewritten with double quotes, since the new value may hold characters it cannot."""
    if attr.quote and attr.quote not in value:
        return attr.vstart, attr.vend, value
    name = html[attr.start:attr.start + len(attr.name)]
    return attr.start, attr.end, f'{name}="{value.replace(chr(34), "&quot;")}"'


def _splice(html: str, edits: list[tuple[int, int, str]]) -> str:
    """Apply non-overlapping (start, end, text) edits. Bytes outside them are kept as they are."""
    for start, end, text in sorted(edits, reverse=True):
        html = html[:start] + text + html[end:]
    return html


def _skip_dynamic(tag: htmlscan.StartTag, stats) -> bool:
    """True (and counted) when the tag sits in a block another plugin owns: leave it alone."""
    if not tag.in_foreign_block:
        return False
    if stats is not None:
        stats["skipped_dynamic_block"] += 1
    return True


def fix_tags(html: str, site_tag: str, allowed: list[str], prefix: str, stats=None) -> tuple[str, int]:
    """Add the site's tracking ID to untagged Amazon links, and replace other IDs from the same
    Associates account. Tags that do not start with `prefix` belong to someone else: left alone."""
    edits = []
    for tag in htmlscan.start_tags(html, "a"):
        found = _amazon_link(tag)
        if not found:
            continue
        href, link = found
        wrong = link.tag and link.tag.startswith(prefix) and link.tag not in allowed
        if (link.tag and not wrong) or _skip_dynamic(tag, stats):
            continue
        edits.append(_set_value(html, href, set_tag(href.value, site_tag)))
    return _splice(html, edits), len(edits)


REL_WANTED = ("sponsored", "nofollow")
NEW_REL = ' rel="sponsored nofollow noopener"'


def _rel_edits(html: str, tag: htmlscan.StartTag) -> list[tuple[int, int, str]]:
    """The edits that give one Amazon anchor rel="sponsored nofollow", or [] when it has one.

    An existing rel keeps its tokens and gains the missing ones. When an anchor carries several
    rel attributes and the first (the one a browser reads) lacks both, they are merged into the
    first and the others removed, so the anchor never ends up with a duplicate."""
    rels = tag.all("rel")
    first = (rels[0].value or "").split() if rels else []
    if {v.lower() for v in first} & set(REL_WANTED):
        return []
    if not rels:
        if tag.self_closing:  # <a href="..." />: the new attribute goes before the slash
            at = len(html[:tag.close_at].rstrip())
            return [(at, tag.close_at, NEW_REL + html[at:tag.close_at])]
        at = len(html[:tag.end - 1].rstrip())
        return [(at, tag.end - 1, NEW_REL)]
    tokens: list[str] = []
    for attr in rels:
        for token in (attr.value or "").split():
            if token.lower() not in {t.lower() for t in tokens}:
                tokens.append(token)
    if not {t.lower() for t in tokens} & set(REL_WANTED):
        tokens += list(REL_WANTED)
    edits = [_set_value(html, rels[0], " ".join(tokens))]
    for attr in rels[1:]:
        at = len(html[:attr.start].rstrip())
        edits.append((at, attr.end, ""))
    return edits


def fix_rel(html: str, stats=None) -> tuple[str, int]:
    """Give Amazon links rel="sponsored nofollow" when they have neither."""
    edits, changed = [], 0
    for tag in htmlscan.start_tags(html, "a"):
        if not _amazon_link(tag, allow_short=True):
            continue
        tag_edits = _rel_edits(html, tag)
        if not tag_edits or _skip_dynamic(tag, stats):
            continue
        edits += tag_edits
        changed += 1
    return _splice(html, edits), changed


AFFILIATE_REL = affiliates.REL_TOKENS  # sponsored nofollow noopener


def _affiliate_rel_edits(html: str, tag: htmlscan.StartTag) -> list[tuple[int, int, str]]:
    """The edits that merge rel="sponsored nofollow noopener" into one affiliate anchor whose rel
    (the first one, which a browser reads) lacks "sponsored"; [] when it has it. Existing tokens are
    kept, missing ones appended, and duplicate rel attributes folded into the first."""
    rels = tag.all("rel")
    if affiliates.rel_ok(rels[0].value if rels else ""):
        return []
    if not rels:
        if tag.self_closing:
            at = len(html[:tag.close_at].rstrip())
            return [(at, tag.close_at, NEW_REL + html[at:tag.close_at])]
        at = len(html[:tag.end - 1].rstrip())
        return [(at, tag.end - 1, NEW_REL)]
    tokens: list[str] = []
    for attr in rels:
        for token in (attr.value or "").split():
            if token.lower() not in {t.lower() for t in tokens}:
                tokens.append(token)
    tokens += [t for t in AFFILIATE_REL if t not in {x.lower() for x in tokens}]
    edits = [_set_value(html, rels[0], " ".join(tokens))]
    for attr in rels[1:]:
        at = len(html[:attr.start].rstrip())
        edits.append((at, attr.end, ""))
    return edits


def fix_affiliate_rel(html: str, programs: list | None = None, stats=None) -> tuple[str, int]:
    """Give links to the owner's affiliate programs and to affiliate networks (ClickBank hoplinks
    included) rel="sponsored nofollow noopener" when they lack "sponsored". Same safety rules as
    fix_rel: real href only, blocks another plugin owns are left alone."""
    edits, changed = [], 0
    for tag in htmlscan.start_tags(html, "a"):
        href = tag.attr("href")
        if href is None or not href.value or affiliates.classify(htmllib.unescape(href.value), programs) is None:
            continue
        tag_edits = _affiliate_rel_edits(html, tag)
        if not tag_edits or _skip_dynamic(tag, stats):
            continue
        edits += tag_edits
        changed += 1
    return _splice(html, edits), changed


AFFILIATE_LINE = ("This article contains affiliate links. If you buy through them, {site} may earn a commission at no "
                  "extra cost to you.")
# A general affiliate statement: it covers every program, not only Amazon, and it is a statement about
# this content or its publisher, not prose about affiliate links ("most bloggers use affiliate links",
# "you may earn a commission on every sale", a heading "How to use affiliate links"):
#   "Affiliate disclosure: ..."  "This post contains affiliate links."  "We may earn a commission ..."
#   "<Site> may earn a commission if you buy ..."  "... affiliate links on this page"
#   "Some product links on this page are affiliate links."  "<Site> may earn a commission at no extra cost"
#   "Affiliate disclosure - links below may earn us a commission."
GENERAL_NOTICE = re.compile(
    r"\b(?:affiliate\s+)?(?:disclosure|disclaimer)(?:\s*[:\u2014\u2013]|\s*-\s)"
    r"|\b(?:this|our)\s+(?:post|article|page|review|guide|content|site|website|comparison|list|roundup|tutorial|blog)\b"
    r"(?:\s+(?:also|may|might|can|could|will|sometimes|often))?\s+(?:contains?|includes?|contain|uses?|has|features?)"
    r"\s+(?:some\s+|a\s+few\s+|several\s+)?affiliate\s+links?"
    r"|\b(?:we|i|us)\b[^.!?]{0,40}?\b(?:earn|earns|receive|receives|get|make)\b[^.!?]{0,30}?\bcommissions?\b"
    r"|(?<!you )\bmay\s+(?:earn|receive)\s+(?:a\s+|an\s+)?(?:small\s+)?(?:affiliate\s+)?commissions?\s+(?:if|when)\s+you\b"
    r"|\baffiliate\s+links?\s+(?:on|in)\s+this\s+(?:post|article|page|review|guide|site)\b"
    r"|\blinks?\s+(?:on|in)\s+this\s+(?:post|article|page|review|guide|site|website)\s+(?:are|is|may\s+be)\s+affiliate\s+links?\b"
    r"|(?<!you )\bmay\s+(?:earn|receive)\s+(?:a\s+|an\s+)?(?:small\s+)?(?:affiliate\s+)?commissions?\s+at\s+no\s+(?:extra|additional)\s+cost"
    r"|\bearn\s+us\s+(?:a\s+|an\s+)?(?:small\s+)?(?:affiliate\s+)?commissions?\b",
    re.I,
)
# Amazon's own wording discloses the Amazon relationship only: never enough for another program.
AMAZON_ONLY = re.compile(r"amazon associate|qualifying purchases", re.I)
OPENING_CHARS = 1500  # the opening part of a post (visible characters; a lead paragraph and a summary box fit) where a statement must sit


def has_general_statement(html: str, before: int | None = None) -> bool:
    """True when a reader meets a general affiliate statement in the opening part of the post
    (its first OPENING_CHARS visible characters), before position `before` (the first affiliate
    link just added) and outside the engine's product box. A sentence with Amazon-only wording
    ("As an Amazon Associate", "qualifying purchases") never counts, nor does the same phrase
    further down the article (prose about disclosures is not a disclosure)."""
    head = html if before is None else html[:before]
    box = GENERATED_BOX.search(html)
    if box and box.start() < len(head):
        head = html[:box.start()] + html[box.end():len(head)] if box.end() <= len(head) else html[:box.start()]
    text = htmlscan.visible_text(head)[:OPENING_CHARS]
    return any(GENERAL_NOTICE.search(s) and not AMAZON_ONLY.search(s) for s in re.split(r"(?<=[.!?])\s+", text))


def add_affiliate_disclosure(html: str, site_name: str, before: int | None = None) -> tuple[str, int]:
    """Put a general affiliate statement at the top of a post that gained links to other affiliate
    programs, unless one already opens it (has_general_statement: before `before`, the first link
    just added). An Amazon-only statement, the engine's Amazon line or its product box does not
    count. Classic posts get the paragraph as is; posts the block editor wrote get it in an HTML block."""
    if has_general_statement(html, before):
        return html, 0
    line = (f'<p class="{DISCLOSURE_CLASS}" style="font-size:14px;color:#555;margin:0 0 16px"><em>'
            f"{AFFILIATE_LINE.format(site=htmllib.escape(site_name))}</em></p>")
    if htmlscan.is_block_post(html):
        line = f"<!-- wp:html -->\n{line}\n<!-- /wp:html -->"
    return f"{line}\n\n{html}", 1


def replace_blocked(
    html: str, blocked: dict[str, str | None], marketplace: str, site_tag: str, stats=None,
) -> tuple[str, int, int]:
    """Point links to blocked products at an Amazon search instead.

    The search phrase is the link's own text when that is descriptive (so the search matches what
    the reader was promised), else the fallback phrase configured for the product. Image links and
    generic "Shop on Amazon" buttons use the fallback. Returns (html, replaced, left_for_manual_review)."""
    edits, manual = [], 0
    for tag, inner_start, inner_end, _ in htmlscan.anchors(html):
        found = _amazon_link(tag)
        if not found or found[1].asin not in blocked or _skip_dynamic(tag, stats):
            continue
        href, link = found
        text = htmlscan.visible_text(html[inner_start:inner_end])
        descriptive = len(text.split()) >= 2 and len(text) <= 80 and not GENERIC_ANCHOR.match(text)
        query = text if descriptive else blocked[link.asin]
        if not query:
            manual += 1
            continue
        url = f"https://{marketplace}/s?k={quote_plus(query)}&amp;tag={link.tag or site_tag}"
        edits.append(_set_value(html, href, url))
    return _splice(html, edits), len(edits), manual


def _open_block(html: str, at: int) -> str | None:
    """Name of the innermost block-editor block that is still open at position `at`, if any.
    Uses htmlscan so JSON attributes containing '>' (e.g. Yoast FAQ blocks) never break nesting."""
    stack: list[str] = []
    for tok in htmlscan.scan(html[:at]):
        if not isinstance(tok, htmlscan.Comment):
            continue
        m = htmlscan.BLOCK.match(tok.text)
        if not m:
            continue
        closing, name, self_closing = m.groups()
        if self_closing:
            continue
        name = name.lower()
        if closing:
            if name in stack:
                del stack[len(stack) - 1 - stack[::-1].index(name):]
            elif stack:
                stack.pop()
        else:
            stack.append(name)
    return stack[-1] if stack else None


# Blocks whose content is stored and rendered as plain HTML: a box inside one is a plain HTML insert.
RAW_HTML_BLOCKS = {"html", "freeform"}
STEP_OUT_MAX_WORDS = 120   # text a box may skip to leave the block its spot falls in (e.g. a contents list)


def _place(html: str, fragment: str, at: int) -> str | None:
    """Insert `fragment` at `at`, respecting the block editor's structure.

    Top level of a block post: wrap in an HTML block. Inside an HTML block, a Classic block
    (`wp:freeform`, whose content WordPress renders as plain HTML, as in a classic post) or in a
    classic post: insert as is. Inside any other block: refuse (None), since that would corrupt it."""
    inside = _open_block(html, at)
    if inside in RAW_HTML_BLOCKS:
        inside = "html"
    if inside not in (None, "html"):
        # Inside another block: step past its closing comment instead, when only a little comes before
        # it (an empty paragraph, a contents list a plugin put in the block) and no H2, so the box stays
        # near the top. Otherwise refuse.
        closing = re.compile(rf"<!--\s*/wp:{re.escape(inside)}\s*-->", re.I).search(html, at)
        if not closing:
            return None
        between = html[at:closing.start()]
        if (re.search(r"<h2\b|<!--\s*wp:", between, re.I)
                or len(htmlscan.visible_text(between).split()) > STEP_OUT_MAX_WORDS):
            return None
        at = closing.end()
        inside = _open_block(html, at)
        if inside not in (None, "html"):
            return None
    if inside is None and htmlscan.is_block_post(html):
        fragment = f"<!-- wp:html -->\n{fragment}\n<!-- /wp:html -->"
    return f"{html[:at].rstrip()}\n\n{fragment}\n\n{html[at:].lstrip()}"


CONTAINER_TAGS = {"div", "section", "article", "aside", "nav", "header", "footer", "form", "main", "table",
                  "ul", "ol", "blockquote", "figure", "details"}
# header, footer, nav, aside and form are no place for a box (e.g. an article's hero header).
CHROME_TAGS = {"header", "footer", "nav", "aside", "form"}
# Elements a box must never land inside unless the first H2 is inside them too: containers, and the
# wrappers a paragraph may sit in where a box is invalid or hidden (a link card: nested anchors; a
# closed <dialog> or <details>: not shown).
WRAPPER_TAGS = CONTAINER_TAGS | {"a", "button", "label", "summary", "dialog", "dl", "dd", "dt", "li", "span",
                                 "hgroup", "fieldset", "address", "center"}
# A paragraph that is an affiliate statement, not the article's intro: the engine's own lines, or a
# site's "Transparency: Some product links on this page are affiliate links ..." opener.
DISCLOSURE_LEAD = re.compile(r"^\W*(?:affiliate\s+)?(?:disclosure|disclaimer|transparency)\b\s*(?:[:\u2014\u2013]|-\s)", re.I)
# A box is never put inside these, even when the H2 is inside them too: nested links or controls,
# or hidden while a <dialog> is closed.
NO_BOX_TAGS = {"a", "button", "label", "summary", "dialog"}
NOTICE_MAX_WORDS = 60  # a longer paragraph that mentions a commission is an intro that also discloses
# Stepping out of the wrapper that holds the first paragraph (rule 2 of _intro_spot) is for a hero or
# callout. The article itself (an <article>/<main>, or a <div>/<section> holding more than this many
# words after the paragraph) is never stepped out of: the box would land at the end of the article.
BODY_TAGS = {"article", "main"}
HERO_MAX_WORDS = 300


def _is_notice(text: str) -> bool:
    if DISCLOSURE_LEAD.match(text):
        return True
    return len(text.split()) <= NOTICE_MAX_WORDS and bool(AFFILIATE_NOTICE.search(text) or GENERAL_NOTICE.search(text))


def _in_shortcode(cuts, at: int) -> bool:
    """True when `at` falls strictly inside a shortcode (an enclosing one includes its content)."""
    i = bisect_right(cuts.ends, at)
    return i < len(cuts.starts) and cuts.starts[i] < at


def _intro_spot(html: str) -> int | None:
    """Where a box goes when it names no place, before the first H2:
    1. after the first paragraph whose open elements are all still open at the H2 (the H2's own
       ancestors), outside chrome and enclosing shortcodes, that is not an affiliate statement (the
       engine's disclosure lines or a site's own "Disclosure:/Transparency: ..." paragraph);
    2. else, when the post has an intro (MIN_INTRO_WORDS, statements left out) and the H2 itself sits
       in a sibling container (a quick-answer callout), right after the wrappers (a hero banner, a
       callout, a link card) that hold the first such paragraph, never inside either, but still
       inside the article body that holds them (BODY_TAGS, HERO_MAX_WORDS);
    3. else just before the H2 when the post has an intro.
    When the first H2 has no intro before it (a short opening section such as key takeaways or a
    quick answer under its own H2), the same rules are tried once more at the next H2.
    None (no box) when none of these is a safe place. Everything comes from htmlscan's tokens, so a
    </p> or <h2> inside a comment, a <style>/<script> or a shortcode attribute is never a candidate."""
    cuts = affiliates._shortcode_spans(html)
    stack: list[tuple[str, int]] = []           # open WRAPPER_TAGS: (name, start offset)
    closed: dict[tuple[str, int], int] = {}      # wrapper -> offset after its end tag
    p_at, p_class = None, False
    notice_words = 0                             # words in affiliate statements so far
    skipped = False                              # one leading H2 with no intro before it was passed over
    ends: list[tuple[int, tuple]] = []           # (offset after </p>, open wrappers there)

    def chrome(elements) -> bool:  # also no place for a box even when the H2 is inside it too
        return any(name in CHROME_TAGS or name in NO_BOX_TAGS for name, _ in elements)

    for tok in htmlscan.scan(html):
        if isinstance(tok, htmlscan.StartTag):
            if tok.name == "p":
                cls = tok.attr("class")
                p_at, p_class = tok.end, bool(cls and cls.value and DISCLOSURE_CLASS in cls.value.split())
            if tok.name == "h2":
                here = tuple(stack)
                words = len(htmlscan.visible_text(html[:tok.start]).split()) - notice_words
                if skipped and words < MIN_INTRO_WORDS:
                    return None  # still no intro after the opening section: no place near the top
                for at, opened in ends:
                    if here[:len(opened)] == opened and not chrome(opened) and not _in_shortcode(cuts, at):
                        return at
                if ends and words >= MIN_INTRO_WORDS:
                    at, opened = ends[0]
                    k = next((i for i, (a, b) in enumerate(zip(opened, here)) if a != b), min(len(opened), len(here)))
                    if k < len(opened) and k < len(here) and not chrome(opened[:k]):
                        for i in range(len(opened) - 1, k - 1, -1):  # step out of the hero, innermost first
                            name, _ = opened[i]
                            if (all(n in BODY_TAGS | {"div", "section"} for n, _ in opened[k:i + 1])
                                    and (name in BODY_TAGS or len(htmlscan.visible_text(
                                        html[at:closed[opened[i]]]).split()) > HERO_MAX_WORDS)):
                                break  # the article body: the box stays in it, after the hero
                            at = closed[opened[i]]
                        if not _in_shortcode(cuts, at):
                            return at
                if words >= MIN_INTRO_WORDS and not chrome(here) and not _in_shortcode(cuts, tok.start):
                    return tok.start
                if words < MIN_INTRO_WORDS and not skipped:
                    skipped = True  # a short opening section (key takeaways, a quick answer): try the next H2,
                    ends = []       # with only the paragraphs that come after this one
                    continue
                return None
            if tok.name in WRAPPER_TAGS and not tok.self_closing:
                stack.append((tok.name, tok.start))
        elif isinstance(tok, htmlscan.EndTag):
            if tok.name == "p":
                if p_at is not None:  # a browser's </p> closes a <span> or <label> left open inside it
                    for element in [e for e in stack if e[1] >= p_at and e[0] in ("span", "label")]:
                        closed[element] = tok.end
                        stack.remove(element)
                text = htmlscan.visible_text(html[p_at:tok.start]) if p_at is not None else ""
                if p_class or _is_notice(text):
                    notice_words += len(text.split())
                elif p_at is not None:
                    ends.append((tok.end, tuple(stack)))
                p_at, p_class = None, False
            elif tok.name in WRAPPER_TAGS:
                names = [name for name, _ in stack]
                if tok.name in names:  # end tags left out (an unclosed <li>, <span>) close with their parent
                    k = len(names) - 1 - names[::-1].index(tok.name)
                    for element in stack[k:]:
                        closed[element] = tok.end
                    del stack[k:]
    return None


def _in_comment(html: str, at: int) -> bool:
    """True when position `at` falls inside an HTML comment: a box there is hidden, or (since its
    wp:html wrapper's `-->` ends the comment early) shown with a stray `-->` printed after it."""
    for tok in htmlscan.scan(html):
        if tok.start >= at:
            return False
        if isinstance(tok, htmlscan.Comment) and at < tok.end:
            return True
    return False


def add_disclosure(html: str, site_name: str) -> tuple[str, int]:
    """Put the Associates disclosure at the top of a post that has none.

    Any plain-language affiliate statement a reader can see counts (the audit's AFFILIATE_NOTICE),
    so a post never gets a second one; text in comments, scripts or styles does not count. The line
    goes in as an HTML block only when the block editor really wrote the post."""
    if AFFILIATE_NOTICE.search(htmlscan.visible_text(html)):
        return html, 0
    line = (
        f'<p class="{DISCLOSURE_CLASS}" style="font-size:14px;color:#555;margin:0 0 16px"><em>As an Amazon '
        f"Associate, {htmllib.escape(site_name)} earns from qualifying purchases.</em></p>"
    )
    if htmlscan.is_block_post(html):
        line = f"<!-- wp:html -->\n{line}\n<!-- /wp:html -->"
    return f"{line}\n\n{html}", 1


# The box never nests a <div>, so its first </div> closes it: never reach past that to a later one.
_BOX_DIV = r"<div class=\"" + BOX_CLASS + r"\"(?:(?!</?div\b).)*</div>"
# The box with its own HTML block wrapper, or the bare div. The wrapper's two comments go together
# or not at all: a bare box placed last inside another HTML block (e.g. the disclosure's) must never
# take that block's closing comment with it.
GENERATED_BOX = re.compile(
    r"<!-- wp:html -->\s*" + _BOX_DIV + r"\s*<!-- /wp:html -->\s*|" + _BOX_DIV + r"\s*", re.S)


# Boxes this engine wrote: the current product box, and the old text box (ace/fixes.py BOX_DIV).
# Hand-written boxes (boxes/<domain>/..., a different style) are never replaced or removed.
ENGINE_BOX = re.compile(r'^<div class="ace-quick-picks" (?:data-ace-box="|style="border:1px solid #d9d9d9;border-left:4px solid #2f7d32;background:#f7faf7)')


def find_box(html: str, any_box: bool = False) -> str:
    """The engine's box div in a post, or "" (any_box: also a hand-written one)."""
    m = GENERATED_BOX.search(html)
    if not m:
        return ""
    div = re.search(r"<div.*?</div>", m.group(0), re.S).group(0)
    return div if any_box or ENGINE_BOX.match(div) else ""


def replace_box(html: str, box: str) -> tuple[str, int]:
    """Swap the post's generated box for `box`, in the same place. (html, 1) when it changed."""
    old = find_box(html)
    if not old or " ".join(old.split()) == " ".join(box.split()):
        return html, 0
    return html.replace(old, box.strip(), 1), 1


def remove_box(html: str, any_box: bool = False) -> tuple[str, str]:
    """Take the engine's box (one with no nested <div>) out of a post. Returns (html, the box div)."""
    m = GENERATED_BOX.search(html)
    if not m or not (any_box or ENGINE_BOX.match(re.search(r"<div.*?</div>", m.group(0), re.S).group(0))):
        return html, ""
    box = re.search(r"<div.*?</div>", m.group(0), re.S).group(0)
    return html[: m.start()].rstrip() + "\n\n" + html[m.end():].lstrip(), box


PLACE_AFTER = re.compile(r"^\s*<!--\s*place-after:\s*(.+?)\s*-->\s*\n", re.I)
MIN_INTRO_WORDS = 30


def insert_box(html: str, box: str) -> tuple[str, int]:
    """Insert a product box near the top of a post.

    A box may start with `<!-- place-after: REGEX -->` to go right after the first match of
    REGEX (hand-written boxes use this). Otherwise it goes after the first intro paragraph that
    is not nested inside a callout, or failing that just before the first H2 when the post has
    an intro. Skipped when no safe place exists or the post already has a box."""
    if BOX_CLASS in html or BOX_CLASS not in box:
        return html, 0
    directive = PLACE_AFTER.match(box)
    if directive:
        spot = re.search(directive.group(1), html, re.I | re.S)
        at = spot.end() if spot else None
        box = box[directive.end():]
    else:
        at = _intro_spot(html)
    if at is None or _in_comment(html, at):
        return html, 0
    placed = _place(html, box.strip(), at)
    return (placed, 1) if placed is not None else (html, 0)


# ---------- backups ----------

# The engine's product box holds Amazon's display names and image URLs, which the repository must
# never store. A backup keeps only a marker with the box's ASINs in its place.
# The box never nests a <div> (products.render), so the first </div> closes it.
PRODUCT_BOX = re.compile(r"<div\b[^>]*?\sdata-ace-box=[^>]*>.*?</div>", re.S | re.I)
BOX_ASINS = re.compile(r'\sdata-asins="([A-Z0-9,]*)"')
MARKER = r'<!-- ace-box asins="([A-Z0-9,]*)" removed-from-backup -->'
BOX_MARKER = re.compile(rf"<!-- wp:html -->\s*{MARKER}\s*<!-- /wp:html -->|{MARKER}")


def backup_copy(html: str) -> str:
    """The post body as it may be written to backups/: every engine product box replaced by
    <!-- ace-box asins="A,B" removed-from-backup -->. Everything else is kept as it was."""
    def marker(m: re.Match) -> str:
        asins = BOX_ASINS.search(m.group(0)[: m.group(0).index(">")])
        return f'<!-- ace-box asins="{asins.group(1) if asins else ""}" removed-from-backup -->'
    return PRODUCT_BOX.sub(marker, html)


def backup_box_asins(backup: str) -> list[list[str]]:
    """The ASINs of each product box a backup's markers stand for."""
    found = [m.group(1) if m.group(1) is not None else m.group(2) for m in BOX_MARKER.finditer(backup)]
    return [[a for a in asins.split(",") if a] for asins in found]


def restore_body(backup: str) -> str:
    """The article from a backup, without the box markers (and the HTML blocks that held only a
    marker). A rollback never re-renders a box: putting one back is the engine's job."""
    out = backup
    while m := BOX_MARKER.search(out):
        before, after = out[: m.start()].rstrip(), out[m.end():].lstrip()
        out = f"{before}\n\n{after}" if before and after else before + after
    return out
