"""Plain text for every AI-written field (app/presentation/CLAUDE.md, FR-36).

Runs on the answer (headline, details, caveats), the clarification question and options, and
the unsupported reason and alternative, before grounding, saving or returning them. The result
is plain text: HTML tags and comments, Markdown links, images, emphasis and code marks, and
URLs are removed; control, format (zero-width, bidi), surrogate and private-use characters
are stripped; whitespace is collapsed; the length is capped at a word boundary.

What must not change: numbers as format.py writes them, including the no-break space (U+00A0)
and narrow no-break space (U+202F) that French-Canadian formats use, signs, %, currency
symbols, and ordinary punctuation. A lone "<" or ">" in a comparison ("sales < $500") stays.

Removed markup is replaced by a space, so it cannot join two numbers. Removed invisible
characters (zero-width, bidi, variation selectors) are not: "1<zero-width>2" reads as "12" on
screen already. Grounding runs on the sanitised text, so it checks exactly what the user sees.

Input longer than INPUT_FACTOR x max_chars is cut before any pattern runs, so pathological
input (tens of thousands of "[" or "<!--") costs linear time; the output is capped anyway.
"""

from __future__ import annotations

import html
import re
import unicodedata

# Unicode categories that never reach the user: control, format, surrogate, private use,
# unassigned, line and paragraph separators.
_HIDDEN = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
# Kept although they are not ordinary spaces: the number separators format.py writes.
_KEPT_SPACES = frozenset({"\u00a0", "\u202f"})

# Named or numeric entities that end with ";" (so "R&D" and "AT&T" stay as they are).
_ENTITY = re.compile(r"&(?:#\d{1,7}|#[xX][0-9a-fA-F]{1,6}|[A-Za-z][A-Za-z0-9]{1,31});")
INPUT_FACTOR = 4
_HTML_COMMENT = re.compile(r"<!--(?:(?!-->).){0,4000}(?:-->|$)", re.DOTALL)
# A tag: "<" followed by a letter, "/", "!" or "?" and anything up to ">" (or the end, for
# an unclosed tag). "<5" and "a < b" are not tags.
_HTML_TAG = re.compile(r"<[A-Za-z/!?][^<>]*(?:>|$)")
# Bounded spans: a "[" without its "]" is given up on quickly instead of scanning to the end.
_MD_IMAGE = re.compile(r"!\[[^\[\]]{0,500}\]\([^()]{0,2000}\)")
_MD_LINK = re.compile(r"\[([^\[\]]{0,500})\]\([^()]{0,2000}\)")
_MD_REF_LINK = re.compile(r"\[([^\[\]]{0,500})\]\[[^\[\]]{0,200}\]")
# Variation selectors and their supplement: invisible, a known way to hide text.
_SELECTORS = ((0xFE00, 0xFE0F), (0xE0100, 0xE01EF))
_MD_REF_DEF = re.compile(r"^[ \t]*\[[^\]]+\]:[ \t]*\S+.*$", re.MULTILINE)
_URL = re.compile(
    r"(?:\b(?:https?|ftp|file|javascript|data|vbscript|mailto|tel):|\bwww\.|(?<![\w.])//[\w-])"
    r"[^\s<>\"]*",
    re.IGNORECASE,
)
# Emphasis, code and heading marks. Single "*" and "_" stay (column names such as
# sales_amount, and "5 * 3" in prose are left alone).
_MD_MARKS = re.compile(r"\*\*|__|~~|`+")
_MD_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+", re.MULTILINE)
# A bullet mark is removed only before a non-digit, so "- 5" never loses its sign.
_MD_QUOTE_OR_BULLET = re.compile(r"^[ \t]*(?:>+[ \t]*|[-*+][ \t]+(?=\D))", re.MULTILINE)
_SPACES = re.compile(r"[^\S\u00a0\u202f]+")  # whitespace except the kept number separators
_MAX_ROUNDS = 5  # nested payloads such as "<scr<script>ipt>" unwrap one level per round
# Line and paragraph breaks of any kind become spaces, so words (and digits) never join.
_BREAKS = frozenset("\n\r\t\x0b\x0c\x85\u2028\u2029")


def is_hidden(ch: str) -> bool:
    """Control, format, private-use, unassigned or separator characters, and variation
    selectors (the number separators U+00A0 and U+202F are kept)."""
    if ch in _KEPT_SPACES:
        return False
    if unicodedata.category(ch) in _HIDDEN:
        return True
    return any(low <= ord(ch) <= high for low, high in _SELECTORS)


def _visible(text: str) -> str:
    out = []
    for ch in text:
        if ch in _BREAKS:
            out.append(" ")
        elif not is_hidden(ch):
            out.append(ch)
    return "".join(out)


def _strip_lines(text: str) -> str:
    """Markdown that is only markup at the start of a line (run while newlines remain)."""
    text = _MD_REF_DEF.sub(" ", text)
    text = _MD_HEADING.sub("", text)
    return _MD_QUOTE_OR_BULLET.sub("", text)


def _strip_markup(text: str) -> str:
    text = _HTML_COMMENT.sub(" ", text)
    text = _HTML_TAG.sub(" ", text)
    text = _MD_IMAGE.sub(" ", text)
    text = _MD_LINK.sub(r" \1 ", text)
    text = _MD_REF_LINK.sub(r" \1 ", text)
    text = _URL.sub(" ", text)
    return _MD_MARKS.sub(" ", text)


def _cap(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    space = cut.rfind(" ")
    if space > max_chars // 2:
        cut = cut[:space]
    return cut.rstrip(" ,;:-") + "…"


def sanitize_text(text: str, *, max_chars: int = 600) -> str:
    """The text as safe, single-line plain text of at most max_chars characters."""
    text = text[: max_chars * INPUT_FACTOR]
    previous = None
    rounds = 0
    while previous != text and rounds < _MAX_ROUNDS:
        previous = text
        rounds += 1
        # Entities are decoded first so "&lt;script&gt;" is removed like "<script>". Decoded
        # characters are checked again (a decoded control character is stripped too).
        text = _ENTITY.sub(lambda m: html.unescape(m.group()), text)
        text = _strip_lines(text)
        text = _visible(text)
        text = _strip_markup(text)
    # A tag still left after the last round (deeper nesting than _MAX_ROUNDS) loses its "<".
    text = text.replace("<", " ") if _HTML_TAG.search(text) else text
    text = _SPACES.sub(" ", text).strip()
    return _cap(text, max_chars)


def sanitize_list(items: list[str], *, max_items: int, max_chars: int = 300) -> list[str]:
    """Each item sanitised; empty items dropped; at most max_items kept."""
    cleaned = [sanitize_text(item, max_chars=max_chars) for item in items]
    return [item for item in cleaned if item][:max_items]
