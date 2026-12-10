"""min and max of a date column: every metric tool answers or refuses with a 422, never a 500."""

from __future__ import annotations

from typing import Any

import pandas as pd
import pytest

from app.analytics.params import ParameterError
from app.presentation.format import present
from tests.analytics.helpers import call, manual, small

FEB = {"start": "2024-02-01", "end": "2024-02-29"}
JAN = {"start": "2024-01-01", "end": "2024-01-31"}
LAST_DAY = {"column": "day", "agg": "max"}


def test_compare_periods_gives_the_change_in_days_without_a_percentage() -> None:
    result = call("compare_periods", small(), metric=LAST_DAY, period_a=FEB, period_b=JAN)
    data = result.data
    assert (data["period_a"]["value"], data["period_b"]["value"]) == ("2024-02-29", "2024-01-31")
    assert (data["change"], data["pct_change"], data["change_unit"]) == (29, None, "days")
    assert not [w for w in result.warnings if w.code == "zero_base"]


def test_compare_periods_by_dimension_gives_days_per_category() -> None:
    result = call(
        "compare_periods",
        small(),
        metric={"column": "day", "agg": "min"},
        period_a=FEB,
        period_b=JAN,
        dimension="channel",
    )
    rows = {
        r["key"]: (r["value_a"], r["value_b"], r["change"], r["pct_change"])
        for r in result.data["rows"]
    }
    assert rows == {
        "Online": ("2024-02-01", "2024-01-30", 2, None),
        "In-store": (None, "2024-01-31", None, None),
    }


def test_time_series_summary_summarises_dates() -> None:
    result = call(
        "time_series_summary",
        small(),
        metric=LAST_DAY,
        grain="month",
        date_range={"start": "2024-01-01", "end": "2024-03-31"},
    )
    assert [r["value"] for r in result.data["rows"]] == ["2024-01-31", "2024-02-29", "2024-03-01"]
    summary = result.data["summary"]
    assert (summary["min"], summary["max"]) == ("2024-01-31", "2024-03-01")
    assert (summary["min_period"], summary["max_period"]) == ("2024-01-01", "2024-03-01")
    assert summary["mean"].startswith("2024-02-")


def test_outlier_check_refuses_a_date_metric_with_a_clear_message() -> None:
    with pytest.raises(ParameterError) as refused:
        call("outlier_check", small(), metric=LAST_DAY, grain="day")
    assert refused.value.status_code == 422
    assert "'day' is date" in refused.value.message
    assert "numeric metric or a count" in refused.value.message
    counted = call("outlier_check", small(), metric={"column": "day", "agg": "count"}, grain="day")
    assert counted.status == "ok"


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("aggregate_metric", {}),
        ("group_by_dimension", {"dimension": "channel"}),
        ("top_bottom_n", {"dimension": "channel", "n": 2}),
        ("time_series_summary", {"grain": "month"}),
        ("compare_periods", {"period_a": FEB, "period_b": JAN}),
        ("compare_periods", {"period_a": FEB, "period_b": JAN, "dimension": "store"}),
    ],
)
@pytest.mark.parametrize("agg", ["min", "max"])
def test_every_metric_tool_answers_date_min_and_max_and_presents_them(
    tool: str, arguments: dict[str, Any], agg: str
) -> None:
    result = call(tool, small(), metric={"column": "day", "agg": agg}, **arguments)
    assert result.status == "ok"
    for locale in ("en-CA", "fr-CA"):
        present(result, locale, "CAD")  # the display step must not fail either


def test_outlier_check_refusal_names_the_column_safely() -> None:
    name = "day\u2028" + "x" * 150
    frame = pd.DataFrame({name: pd.to_datetime(["2024-01-01", "2024-01-02"]), "n": [1, 2]})
    with pytest.raises(ParameterError) as refused:
        call(
            "outlier_check",
            manual(frame, {name: "date", "n": "integer"}),
            metric={"column": name, "agg": "max"},
            dimension="n",
        )
    message = refused.value.message
    assert "\u2028" not in message
    assert ("'day" + "x" * 97 + "' is date") in message  # quoted(): visible text, 100 characters
