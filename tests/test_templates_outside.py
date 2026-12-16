"""The app's reply for a period wholly outside the data (TD-057), in every supported locale."""

from __future__ import annotations

from datetime import date

import pytest

from app.presentation.templates import outside_data_text

DEC_2027 = (date(2027, 12, 1), date(2027, 12, 31))
DEC_2024 = (date(2024, 12, 1), date(2024, 12, 31))
FIRST, LAST = date(2025, 6, 1), date(2026, 11, 30)


@pytest.mark.parametrize(
    ("locale", "reason", "alternative"),
    [
        (
            "en-CA",
            "There is no data for Dec 1–31, 2027. The data covers Jun 1, 2025 to Nov 30, 2026.",
            "Try a period within those dates.",
        ),
        (
            "fr-CA",
            "Il n'y a aucune donnée pour la période 1–31 déc. 2027. Les données couvrent du "
            "1 juin 2025 au 30 nov. 2026.",
            "Essayez une période comprise dans ces dates.",
        ),
        (
            "en-GB",
            "There is no data for 1\u2009–\u200931 Dec 2027. The data covers 1 Jun 2025 to "
            "30 Nov 2026.",
            "Try a period within those dates.",
        ),
    ],
)
def test_one_period_and_the_covered_dates(locale: str, reason: str, alternative: str) -> None:
    assert outside_data_text([DEC_2027], FIRST, LAST, locale) == (reason, alternative)


def test_both_periods_of_a_comparison_are_named() -> None:
    en, _ = outside_data_text([DEC_2027, DEC_2024], FIRST, LAST, "en-CA")
    assert en.startswith("There is no data for Dec 1–31, 2027 and Dec 1–31, 2024. ")
    fr, _ = outside_data_text([DEC_2027, DEC_2024], FIRST, LAST, "fr-CA")
    assert fr.startswith(
        "Il n'y a aucune donnée pour la période 1–31 déc. 2027 ni pour la période 1–31 déc. 2024. "
    )


def test_the_suggestion_never_repeats_the_dates() -> None:
    for locale in ("en-CA", "fr-CA", "en-US", "en-GB"):
        _, alternative = outside_data_text([DEC_2027], FIRST, LAST, locale)
        assert not any(ch.isdigit() for ch in alternative)
