"""A tolerant scanner for start tags in a post body, for edits that must not corrupt HTML.

Regular expressions such as `<a\\b[^>]*>` break on real posts: a `>` inside a quoted attribute
ends the tag early, `data-href` passes for `href`, an unquoted `rel=nofollow` is missed (so a
second rel gets added), and anchors inside comments, scripts or shortcode attributes get edited.

This scanner walks the text the way a browser tokenizer does, as far as these edits need:
- attribute values may be double-quoted, single-quoted or unquoted, and may contain `>`;
- attribute names are matched exactly (`href`, never `data-href`); the first duplicate wins,
  as in a browser;
- comments (including block-editor delimiters), `<!...>` and `<?...>` are skipped;
- the content of <script>, <style>, <textarea>, <noscript> and <template> is not markup;
- `[shortcode attr="..."]` bodies are skipped, so an `<a>` inside an attribute value is not an anchor.

Every tag records the block-editor blocks open around it, so an edit can stay out of blocks that
another plugin renders. Positions are offsets into the original string: callers splice edits in
and leave every other byte as it was.
"""
from __future__ import annotations

import html as htmllib
import re
from dataclasses import dataclass, field

RAW_TEXT = {"script", "style", "textarea", "noscript", "template", "title", "xmp", "iframe", "noembed", "noframes"}
# A block-editor delimiter: <!-- wp:name {...} -->, <!-- /wp:name -->, <!-- wp:ns/name {...} /-->
BLOCK = re.compile(
    r"<!--\s+(/)?wp:((?:[a-z][a-z0-9_-]*/)?[a-z][a-z0-9_-]*)(?:\s+\{.*?\})?\s+(/)?-->\Z", re.S)

_SPECIAL = re.compile(r"<(?:!--|[a-zA-Z/!?])|\[[a-zA-Z_]")
_NAME = re.compile(r"[a-zA-Z][^\s/>]*")
_SEP = re.compile(r"[\s/]*")
_ATTR_NAME = re.compile(r"[^\s/>][^\s/>=]*")
_EQ = re.compile(r"\s*=\s*")
_UNQUOTED = re.compile(r"[^\s>]*")
_END_TAG = re.compile(r"</([a-zA-Z][^\s/>]*)[^>]*>")
_SHORTCODE = re.compile(r"\[([a-zA-Z_][\w-]*)(?=[\s\]/])")
SHORTCODE_MAX = 5000  # longer than this is text in brackets, not a shortcode


@dataclass
class Attr:
    name: str          # lower-cased
    value: str | None  # raw text, entities not decoded; None for a bare attribute (`download`)
    start: int         # the whole attribute, name to end of value
    end: int
    vstart: int = -1   # the value inside its quotes
    vend: int = -1
    quote: str = ""    # '"', "'" or "" (unquoted)


@dataclass
class StartTag:
    name: str          # lower-cased
    start: int         # offset of "<"
    end: int           # offset after ">"
    attrs: list[Attr] = field(default_factory=list)
    self_closing: bool = False
    close_at: int = 0  # offset of the "/>" or ">" that ends the tag
    blocks: tuple[str, ...] = ()  # names of the block-editor blocks open around this tag, outermost first

    def attr(self, name: str) -> Attr | None:
        """The first attribute with this name, the one a browser uses."""
        return next((a for a in self.attrs if a.name == name), None)

    def all(self, name: str) -> list[Attr]:
        return [a for a in self.attrs if a.name == name]

    @property
    def in_foreign_block(self) -> bool:
        """Inside a block another plugin owns (a namespace other than core/). Editing its saved
        HTML makes the block editor reject the block, or the plugin re-render over the edit."""
        return any(not core_block(b) for b in self.blocks)


@dataclass
class EndTag:
    name: str
    start: int
    end: int


@dataclass
class Comment:
    start: int
    end: int
    text: str


def core_block(name: str) -> bool:
    return "/" not in name or name.startswith("core/")


def _start_tag(html: str, at: int) -> StartTag | None:
    """Parse the start tag at `at` (html[at] == "<"). None when it never closes."""
    m = _NAME.match(html, at + 1)
    tag = StartTag(name=m.group(0).lower(), start=at, end=0)
    pos, n = m.end(), len(html)
    while True:
        sep = _SEP.match(html, pos)
        pos = sep.end()
        if pos >= n:
            return None
        if html[pos] == ">":
            tag.self_closing = sep.group(0).endswith("/")
            tag.close_at = pos - 1 if tag.self_closing else pos
            tag.end = pos + 1
            return tag
        name = _ATTR_NAME.match(html, pos)
        attr = Attr(name=name.group(0).lower(), value=None, start=pos, end=name.end())
        pos = name.end()
        eq = _EQ.match(html, pos)
        if eq:
            vpos = eq.end()
            if vpos < n and html[vpos] in "\"'":
                close = html.find(html[vpos], vpos + 1)
                if close < 0:
                    return None  # an unclosed quote: a browser would swallow the rest of the post
                attr.quote, attr.vstart, attr.vend, pos = html[vpos], vpos + 1, close, close + 1
            else:
                value = _UNQUOTED.match(html, vpos)
                attr.vstart, attr.vend, pos = vpos, value.end(), value.end()
            attr.value = html[attr.vstart:attr.vend]
            attr.end = pos
        tag.attrs.append(attr)


def _shortcode_end(html: str, at: int) -> int:
    """End offset of the shortcode starting at `at` ("["), or -1 when this is text in brackets.
    Quoted values (after "=") may hold anything, including "]" and "<a ...>"; outside them a "<"
    or "[" means this is not a shortcode."""
    m = _SHORTCODE.match(html, at)
    if not m:
        return -1
    pos, limit = m.end(), min(len(html), at + SHORTCODE_MAX)
    while pos < limit:
        c = html[pos]
        if c == "]":
            return pos + 1
        if c in "<[":
            return -1
        if c in "\"'" and re.search(r"=\s*\Z", html[max(at, pos - 20):pos]):
            close = html.find(c, pos + 1, limit)
            if close < 0:
                return -1
            pos = close
        pos += 1
    return -1


def scan(html: str):
    """Yield StartTag, EndTag and Comment objects in document order, skipping what is not markup."""
    blocks: list[str] = []
    i, n = 0, len(html)
    while i < n:
        m = _SPECIAL.search(html, i)
        if not m:
            return
        at = m.start()
        if html.startswith("[", at):
            end = _shortcode_end(html, at)
            i = end if end > 0 else at + 1
            continue
        if html.startswith("<!--", at):
            close = html.find("-->", at + 4)
            end = n if close < 0 else close + 3
            text = html[at:end]
            block = BLOCK.match(text)
            if block:
                closing, name, self_closing = block.groups()
                if closing:
                    if name in blocks:  # close the matching block and anything left open inside it
                        del blocks[len(blocks) - 1 - blocks[::-1].index(name):]
                elif not self_closing:
                    blocks.append(name)
            yield Comment(at, end, text)
            i = end
            continue
        c = html[at + 1]
        if c in "!?":  # <!DOCTYPE ...>, <![CDATA[...]]>, <?php ?>: bogus comments
            close = html.find(">", at)
            i = n if close < 0 else close + 1
            continue
        if c == "/":
            end_tag = _END_TAG.match(html, at)
            if not end_tag:
                i = at + 1
                continue
            yield EndTag(end_tag.group(1).lower(), at, end_tag.end())
            i = end_tag.end()
            continue
        tag = _start_tag(html, at)
        if tag is None:
            i = at + 1
            continue
        tag.blocks = tuple(blocks)
        yield tag
        i = tag.end
        if tag.name in RAW_TEXT and not tag.self_closing:
            close = re.compile(rf"</{re.escape(tag.name)}[\s/>]", re.I).search(html, i)
            i = close.start() if close else n


def start_tags(html: str, name: str | None = None):
    """Every start tag (or only those called `name`) that a browser would see as markup."""
    for token in scan(html):
        if isinstance(token, StartTag) and (name is None or token.name == name):
            yield token


def anchors(html: str):
    """Yield (open tag, inner start, inner end, close end) for every <a> element. The inner part
    runs to the first </a> after the tag; an anchor with no </a> before the next <a> (or the end)
    has an empty inner part and close end == the tag's end."""
    tokens = list(scan(html))
    for k, tok in enumerate(tokens):
        if not (isinstance(tok, StartTag) and tok.name == "a"):
            continue
        inner_end = close_end = None
        for nxt in tokens[k + 1:]:
            if isinstance(nxt, EndTag) and nxt.name == "a":
                inner_end, close_end = nxt.start, nxt.end
                break
            if isinstance(nxt, StartTag) and nxt.name == "a":
                break
        if inner_end is None:
            inner_end = close_end = tok.end
        yield tok, tok.end, inner_end, close_end


def visible_text(html: str) -> str:
    """The text a reader sees: no tags, comments, scripts, styles or shortcode attributes."""
    parts, i = [], 0
    for tok in scan(html):
        parts.append(html[i:tok.start])
        i = tok.end
        if isinstance(tok, StartTag) and tok.name in RAW_TEXT and not tok.self_closing:
            close = re.compile(rf"</{re.escape(tok.name)}[\s/>]", re.I).search(html, i)
            i = close.start() if close else len(html)
    parts.append(html[i:])
    text = " ".join(parts)
    text = re.sub(r"\[\[?/?[a-zA-Z_][\w-]*(?:\s[^\]]*)?\]\]?", " ", text)  # shortcode tags themselves
    return " ".join(htmllib.unescape(text).split())


def is_block_post(html: str) -> bool:
    """True when WordPress's block editor wrote this post: it starts with a block delimiter, or a
    block delimiter sits outside <code>/<pre> (where it would be an example, not structure)."""
    if re.match(r"\s*<!--\s+wp:[a-z]", html):
        return True
    code = 0
    for tok in scan(html):
        if isinstance(tok, StartTag) and tok.name in ("code", "pre") and not tok.self_closing:
            code += 1
        elif isinstance(tok, EndTag) and tok.name in ("code", "pre"):
            code = max(0, code - 1)
        elif isinstance(tok, Comment) and not code and BLOCK.match(tok.text):
            return True
    return False
