"""Suspected occurrences of four open tech-debt items, for the owner's review (step 5.3).

They only report: nothing here changes the grounding check or the prompts. Each finding is
a short reason and the sentence it was found in, so the owner can judge it.
- TD-040: wording that contradicts the sign of a change ("rose" for a fall), a year used as
  a quantity ("2026 units"), fraction words ("half", "a third", "a quarter of").
- TD-046: a routing reply with two or more tool calls (only the first is run).
- TD-049: another currency's ISO code or symbol in the text of a CAD business.
- TD-051: a small plain number followed by a unit, currency or time word that no display
  string contains ("the remaining 3 dollars", "the next 2 years").
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

_RISE = (
    r"(?:rose|rise|risen|increase[sd]?|grew|grown|up|higher|gain(?:ed)?|"
    r"hausse|augment\w*|progress\w*)"
)
_FALL = (
    r"(?:fell|fall|fallen|decrease[sd]?|declin\w*|drop(?:ped)?|down|lower|"
    r"baisse|diminu\w*|recul\w*)"
)
_YEAR_QUANTITY = re.compile(
    r"\b(19\d{2}|20\d{2})\s+(?:units?|items?|transactions?|orders?|rows?|sales|products?|"
    r"unités?|articles?|commandes?|ventes?|lignes?)\b",
    re.IGNORECASE,
)
_FRACTIONS = re.compile(
    r"\b(?:half|a third|one third|two thirds|a quarter of|one quarter of|"
    r"la moitié|un tiers|deux tiers|un quart)\b",
    re.IGNORECASE,
)
_OTHER_CURRENCIES = re.compile(
    r"(?<![A-Za-z])(?:USD|EUR|GBP|JPY|AUD|CHF|CNY|INR|MXN|NZD|SEK|NOK|DKK|HKD|SGD|BRL)(?![A-Za-z])"
    r"|US\$|U\.S\. dollars?|US dollars?|American dollars?|[€£¥₹₩₽]",
)
_UNIT_WORDS = (
    r"dollars?|bucks?|grand|bps|basis points?|pp|percentage points?|cents?|"
    r"years?|weeks?|quarters?|months?|days?|"
    r"semaines?|années?|ans|mois|jours?|trimestres?|points?"
)
_SMALL_UNIT = re.compile(rf"(?<![\w.,])(\d{{1,2}})\s+({_UNIT_WORDS})\b", re.IGNORECASE)
_SENTENCES = re.compile(r"(?<=[.!?])\s+")


def _sentences(texts: Sequence[str]) -> list[str]:
    return [s for t in texts for s in _SENTENCES.split(t) if s.strip()]


def td040(texts: Sequence[str], presented: dict[str, Any]) -> list[str]:
    findings: list[str] = []
    change = (
        (presented.get("data") or {}).get("change")
        if isinstance(presented.get("data"), dict)
        else None
    )
    for sentence in _sentences(texts):
        if isinstance(change, int | float) and change != 0:
            wrong = _FALL if change > 0 else _RISE
            if re.search(rf"\b{wrong}\b", sentence, re.IGNORECASE):
                findings.append(f"direction: {sentence}")
        if _YEAR_QUANTITY.search(sentence):
            findings.append(f"year as quantity: {sentence}")
        if _FRACTIONS.search(sentence):
            findings.append(f"fraction word: {sentence}")
    return findings


def td046(routing_replies: Sequence[Sequence[str]]) -> list[str]:
    return [" + ".join(calls) for calls in routing_replies if len(calls) >= 2]


def td049(texts: Sequence[str], currency: str = "CAD") -> list[str]:
    findings = []
    for sentence in _sentences(texts):
        for match in _OTHER_CURRENCIES.finditer(sentence):
            if match.group(0).upper() != currency:
                findings.append(f"{match.group(0)}: {sentence}")
    return findings


def td051(texts: Sequence[str], shown: Sequence[str], question: str = "") -> list[str]:
    allowed = " ".join([*shown, question]).casefold()
    findings = []
    for sentence in _sentences(texts):
        for match in _SMALL_UNIT.finditer(sentence):
            phrase = f"{match.group(1)} {match.group(2)}".casefold()
            if phrase not in allowed:
                findings.append(f"{match.group(0)}: {sentence}")
    return findings
