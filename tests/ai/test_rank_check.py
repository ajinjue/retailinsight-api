"""The ranking check (app/ai/rank_check.py) and the ranking given to the explanation call
(app/presentation/ranking.py): a group called best, second or last must hold that rank."""

from __future__ import annotations

from typing import Any

import pytest

from app.ai.context import explanation_payload
from app.ai.rank_check import RANKING, ranking_problems
from app.presentation.answer import StructuredAnswer
from app.presentation.format import present
from app.presentation.ranking import ranking_payload
from app.schemas.analysis import PresentedResult
from tests.ai.test_calendar_check import presented
from tests.analytics.helpers import call, from_csv

E03 = (
    "Friday ranks second at $6,303.12 per day, Sunday third at $6,150.25 per day, and Monday "
    "last at $4,337.52 per day; Tuesday is $4,333.60 per day."
)


def answer(headline: str, *details: str) -> StructuredAnswer:
    return StructuredAnswer(
        headline=headline, details=list(details) or ["-"], caveats=[], explanation_source="ai"
    )


def problems(text: str, result: PresentedResult) -> list[str]:
    return [p.text for p in ranking_problems(answer(text), result)]


def test_the_live_e03_sentence_is_caught() -> None:
    weekdays = presented("day_of_week", "en-CA")
    found = ranking_problems(answer("Saturday sells best per day.", E03), weekdays)
    assert [(p.kind, p.text) for p in found] == [(RANKING, "Monday: last")]


@pytest.mark.parametrize(
    "text",
    [
        "Saturday sells best per day; Tuesday is the lowest.",
        "Saturday is the best day, ranking first of seven days.",
        "Friday is the second-highest day per day.",
        "Monday is not the lowest day.",
        "Le dernier jour du mois, samedi a vendu plus.",  # time, not a rank
        "Last month, Saturday sold the most per day.",  # a period, not a rank
        "In the first half, Monday was slow.",
        "Mississauga and Toronto Downtown generated the largest share.",  # no group here
        "Tuesday, the last of the seven, averaged $4,333.60 per day.",
        "After Saturday, the next highest is Friday.",
        "Samedi est le meilleur jour par jour; mardi est le dernier.",
        "Vendredi arrive deuxième par jour.",
    ],
)
def test_correct_and_unlinked_claims_pass(text: str) -> None:
    locale = "fr-CA" if text[0] in "SV" and "jour" in text else "en-CA"
    assert problems(text, presented("day_of_week", locale)) == []


@pytest.mark.parametrize(
    ("text", "locale", "flagged"),
    [
        ("Sunday is the second-highest day.", "en-CA", "Sunday: second-highest"),
        ("Monday sells the least well: Monday is the lowest day.", "en-CA", "Monday: lowest"),
        ("Friday sells best per day.", "en-CA", "Friday: best"),
        ("Saturday is the worst day per day.", "en-CA", "Saturday: worst"),
        ("Dimanche arrive deuxième par jour.", "fr-CA", "dimanche: deuxième"),
        ("Lundi est dernier par jour.", "fr-CA", "lundi: dernier"),
        ("Le vendredi est le meilleur jour.", "fr-CA", "vendredi: meilleur"),
    ],
)
def test_wrong_ranks_are_caught_in_english_and_french(text: str, locale: str, flagged: str) -> None:
    assert problems(text, presented("day_of_week", locale)) == [flagged]


def _ties() -> PresentedResult:
    ctx = from_csv("store,sales\nA,10\nB,30\nC,30\nD,5\n")
    result = call(
        "group_by_dimension", ctx, metric={"agg": "sum", "column": "sales"}, dimension="store"
    )
    return present(result, "en-CA", "CAD")


def test_ties_share_a_rank() -> None:
    tied = _ties()
    assert problems("B is the highest store.", tied) == []
    assert problems("C is the highest store.", tied) == []
    assert problems("C ranks second.", tied) == []  # B and C share ranks 1 and 2
    assert problems("A ranks second.", tied) == ["A: second"]
    assert problems("A ranks third.", tied) == []
    assert problems("D is the lowest store.", tied) == []
    payload = ranking_payload(tied)
    assert payload is not None
    assert payload["highest"] == ["B", "C"] and payload["lowest"] == ["D"]
    assert payload["ranks"] == [
        {"group": "B", "rank": 1},
        {"group": "C", "rank": 1},
        {"group": "A", "rank": 3},
        {"group": "D", "rank": 4},
    ]


def test_a_top_list_cannot_say_which_group_is_lowest_overall() -> None:
    ctx = from_csv("store,sales\nA,10\nB,30\nC,20\nD,5\n")
    top = present(
        call("top_bottom_n", ctx, metric={"agg": "sum", "column": "sales"}, dimension="store", n=2),
        "en-CA",
        "CAD",
    )
    assert problems("B ranks first and C second.", top) == []
    assert problems("C ranks first.", top) == ["C: first"]
    assert problems("C is the lowest.", top) == []  # not every group is listed: not checked
    payload = ranking_payload(top)
    assert payload is not None and "lowest" not in payload and payload["note"]
    bottom = present(
        call(
            "top_bottom_n",
            ctx,
            metric={"agg": "sum", "column": "sales"},
            dimension="store",
            n=2,
            direction="bottom",
        ),
        "en-CA",
        "CAD",
    )
    assert problems("D is the lowest store.", bottom) == []
    assert problems("D ranks first and A second.", bottom) == []  # the lowest first
    assert problems("A ranks first.", bottom) == ["A: first"]
    assert problems("A is the lowest store.", bottom) == ["A: lowest"]


def test_labels_holding_rank_words_never_trip_the_check() -> None:
    ctx = from_csv("product,sales\nFirst Aid Kit,5\nBest Buy Card,30\nLast Chance Mug,20\n")
    result = present(
        call(
            "group_by_dimension", ctx, metric={"agg": "sum", "column": "sales"}, dimension="product"
        ),
        "en-CA",
        "CAD",
    )
    assert problems("First Aid Kit sold $5.00.", result) == []
    assert problems("Last Chance Mug sold $20.00.", result) == []
    assert problems("Best Buy Card is the highest.", result) == []
    assert problems("First Aid Kit is the highest.", result) == ["First Aid Kit: highest"]


def test_other_tools_are_not_checked() -> None:
    ctx = from_csv("day,sales\n2026-01-01,10\n2026-01-02,20\n")
    series = present(
        call("time_series_summary", ctx, metric={"agg": "sum", "column": "sales"}, grain="day"),
        "en-CA",
        "CAD",
    )
    assert problems("Jan 1, 2026 is the highest day.", series) == []
    assert ranking_payload(series) is None


def test_the_explanation_is_given_the_ranking() -> None:
    payload: dict[str, Any] = explanation_payload(presented("day_of_week", "fr-CA"))
    ranking = payload["ranking"]
    assert ranking["highest"] == ["samedi"] and ranking["lowest"] == ["mardi"]
    assert ranking["ranks"][0] == {"group": "samedi", "rank": "1"}
    assert ranking["rank_1_is"] == "the highest value"


@pytest.mark.parametrize(
    ("direction", "right", "wrong"),
    [
        ("top", "B has the highest sales: $30.00.", "B has the lowest sales: $30.00."),
        ("bottom", "D has the lowest sales: $5.00.", "D has the highest sales: $5.00."),
    ],
)
def test_a_one_group_answer_passes_with_its_own_rank_word(
    direction: str, right: str, wrong: str
) -> None:
    """n 1 ("Which store has the highest sales?"): the one group shown is the highest of a top
    list or the lowest of a bottom list; the claim about the other end cannot be checked."""
    ctx = from_csv("store,sales\nA,10\nB,30\nC,20\nD,5\n")
    one = present(
        call(
            "top_bottom_n",
            ctx,
            metric={"agg": "sum", "column": "sales"},
            dimension="store",
            n=1,
            direction=direction,
        ),
        "en-CA",
        "CAD",
    )
    assert problems(right, one) == []
    # Not every group is listed, so the other end is not checked (existing rule, see above);
    # the explanation prompt asks for the result's own word instead.
    assert problems(wrong, one) == []
