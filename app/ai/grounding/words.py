"""Number words and quantity words (item 4 of the check)."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator

from app.ai.grounding.allowed import _Allowed
from app.ai.grounding.report import Problem

_EN_WORDS = {
    "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
    "eighty": 80, "ninety": 90, "dozen": 12,
}  # fmt: skip
# "neuf" (nine, but also "new") and "un/une" are left out: too common in ordinary French.
_FR_WORDS = {
    "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "six": 6, "sept": 7, "dix": 10,
    "onze": 11, "douze": 12, "treize": 13, "quatorze": 14, "quinze": 15, "seize": 16,
    "vingt": 20, "trente": 30, "quarante": 40, "cinquante": 50, "soixante": 60,
    "douzaine": 12, "huit": 8, "zéro": 0,
}  # fmt: skip
_NUMBER_WORDS = {**_EN_WORDS, **_FR_WORDS, "zero": 0}
# Only as the second part of a compound ("twenty-one", "vingt-neuf"): alone they are too
# common ("one of", "un magasin", "neuf" meaning new).
_TAIL_ONLY = {"one": 1, "un": 1, "neuf": 9}
_SEPARATOR = "[\\s  ‐-―-]"
_EIGHTY = re.compile(rf"(?<!\w)quatre{_SEPARATOR}vingts?(?!\w)", re.IGNORECASE)
_WORD = re.compile(
    "(?<!\\w)("
    + "|".join(sorted([*_NUMBER_WORDS, *_TAIL_ONLY], key=len, reverse=True))
    + ")(?!\\w)",
    re.IGNORECASE,
)
_JOIN = re.compile(rf"{_SEPARATOR}{{1,8}}(?:et{_SEPARATOR}{{1,8}})?")
_TENS = frozenset({20, 30, 40, 50, 60, 70, 80, 90})


def _value(word: str) -> int:
    folded = word.casefold()
    return _NUMBER_WORDS.get(folded, _TAIL_ONLY.get(folded, 0))


def _compound(head: int, tail: int) -> int | None:
    """head and tail as one number ("twenty-five", "dix-sept", "soixante-et-onze")."""
    if head in _TENS and 1 <= tail <= 9 or head == 10 and 7 <= tail <= 9:
        return head + tail
    if head in (60, 80) and 10 <= tail <= 19:
        return head + tail
    return None


def _number_words(text: str) -> Iterator[tuple[int, str]]:
    """Each number named in words, compounds as one: (value, the words as written)."""
    for value, start, end in _number_word_spans(text):
        yield value, text[start:end]


def _number_word_spans(text: str) -> Iterator[tuple[int, int, int]]:
    """Each number named in words, compounds as one: (value, start, end)."""
    eighties = {m.start(): m.end() for m in _EIGHTY.finditer(text)}
    text = _EIGHTY.sub(lambda m: "eighty" + " " * (len(m.group()) - 6), text)
    found = list(_WORD.finditer(text))

    def end_of(word: re.Match[str]) -> int:
        """The end in the original text ("quatre-vingts" is read as "eighty")."""
        return eighties.get(word.start(), word.end())

    i = 0
    while i < len(found):
        word = found[i]
        value = _value(word[1])
        if i + 1 < len(found):
            following = found[i + 1]
            joined = _JOIN.fullmatch(text[end_of(word) : following.start()])
            total = _compound(value, _value(following[1])) if joined else None
            if total is not None:
                yield total, word.start(), end_of(following)
                i += 2
                continue
        if word[1].casefold() not in _TAIL_ONLY:
            yield value, word.start(), end_of(word)
        i += 1


# Words that state a quantity or ratio the tools did not compute.
_UNGROUNDED_WORDS = re.compile(
    r"(?<!\w)(hundreds?|thousands?|millions?|billions?|trillions?|twice|thrice|doubled|"
    r"doubling|tripled|tripling|quadrupled|halved|cent|cents|milles?|milliards?|"
    r"doublée?s?|triplée?s?|deux fois|trois fois)(?!\w)",
    re.IGNORECASE,
)
_BOTH = re.compile(r"(?<!\w)(?:les|tous|toutes|des)\s+$", re.IGNORECASE)

_LOGGABLE_WORDS = frozenset([*_NUMBER_WORDS, *_TAIL_ONLY, "et", "vingts"])


def loggable_words(problems: Iterable[Problem], limit: int = 5) -> list[str]:
    """Rejected number and quantity words that come from the fixed lists above (safe to
    log: never a label, a value or other draft text), lower case, at most limit."""
    words: list[str] = []
    for problem in problems:
        tokens = re.split(rf"{_SEPARATOR}+", problem.text.casefold())
        if problem.kind == "number_word" and all(t in _LOGGABLE_WORDS for t in tokens):
            word = "-".join(tokens)
        elif problem.kind == "quantity_word" and _UNGROUNDED_WORDS.fullmatch(problem.text):
            word = " ".join(tokens)
        else:
            continue
        if word not in words:
            words.append(word)
    return words[:limit]


def _words(text: str, allowed: _Allowed, problems: list[Problem]) -> None:
    for found in _UNGROUNDED_WORDS.finditer(text):
        problems.append(Problem("quantity_word", found.group()))
    # Number words describe the result's structure only (never an amount or percentage:
    # "forty percent" must not pass because some label or count is 40).
    for value, words in _number_words(text):
        if words.casefold() == "deux" and _BOTH.search(text[: text.find(words)]):
            continue  # "les deux", "tous les deux": both
        if value not in allowed.structural:
            problems.append(Problem("number_word", words))
