"""A follow-up that filters on the blank group's label gets the app's own reply (TD-078).

"Show sales for (no category)" would match no row (the label is not a value in the data, and
filters cannot select missing values yet), so it is never answered as $0 or "no rows": the
app answers with the "unsupported" kind, in the business locale, with no explanation call.
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from tests.ai.test_orchestrator import SUM, USER, routed
from tests.ai.test_orchestrator import world_factory as world_factory  # noqa: F401 - fixture

REPLIES = {
    "en-CA": (
        "Rows without a category can't be selected in a question yet.",
        'Ask for totals by category: the "(no category)" row shows them.',
    ),
    "fr-CA": (
        "Les lignes sans category ne peuvent pas encore être sélectionnées dans une question.",
        "Demandez les totaux par category : la ligne « (non renseigné) » les montre.",
    ),
}
AMOUNT = re.compile(r"\$|%|\d")


@pytest.mark.parametrize(
    ("locale", "label"),
    [("en-CA", "(no category)"), ("fr-CA", "(non renseigné)"), ("en-CA", "(non renseigné)")],
)
def test_a_filter_on_the_blank_label_gets_the_apps_reply(
    world_factory: Any, locale: str, label: str
) -> None:
    arguments = {**SUM, "filters": [{"column": "category", "op": "eq", "values": [label]}]}
    w = world_factory([routed("aggregate_metric", arguments)])
    w.db.state.business[USER] = ("America/Toronto", locale, "CAD")
    outcome, _ = w.ask(f"Show sales for {label}")
    assert outcome.error is None and outcome.response is not None
    body = outcome.response
    reason, alternative = REPLIES[locale]
    assert body["kind"] == "unsupported"
    assert body["unsupported"]["reason"] == reason
    assert body["unsupported"]["suggested_alternative"] == alternative
    assert body["answer"] is None and body["result"] is None
    assert not AMOUNT.search(reason + alternative)
    assert len(w.api.requests) == 1  # routing only: no retry, no explanation call
    [run] = w.runs()
    assert (run["tool_name"], run["status"]) == ("aggregate_metric", "unsupported")
