"""Strict tool schemas: within the API limits, and a lossless round trip of every argument."""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from app.ai.tool_schemas import (
    ALLOWED_KEYWORDS,
    ToolEncodingError,
    decode_arguments,
    encode_arguments,
    schema_counts,
    unsupported_keywords,
)
from app.ai.tools import CONTROL_TOOLS, tool_definitions, wire_tools
from app.analytics.params import ParameterError
from app.analytics.registry import TOOLS, validate_arguments

# The API's strict-mode limits per request (structured-outputs docs, "Schema complexity").
MAX_STRICT_TOOLS = 20
MAX_OPTIONAL = 24
MAX_UNIONS = 16


def test_every_registry_tool_and_both_control_tools_are_offered_in_a_fixed_order() -> None:
    names = [d["name"] for d in tool_definitions()]
    assert names == [*TOOLS, "ask_clarification", "report_unsupported"]
    assert set(names) - set(TOOLS) == CONTROL_TOOLS
    assert tool_definitions() == tool_definitions()  # identical bytes for the prompt cache


def test_the_schemas_fit_the_strict_mode_limits() -> None:
    counts = schema_counts(tool_definitions())
    assert counts["strict_tools"] == 12 <= MAX_STRICT_TOOLS
    assert counts["optional"] == 0 <= MAX_OPTIONAL
    assert counts["unions"] == 0 <= MAX_UNIONS


def test_the_schemas_use_only_keywords_the_grammar_accepts() -> None:
    assert unsupported_keywords(tool_definitions()) == set()
    assert {"minLength", "maximum", "maxItems", "anyOf", "$ref"}.isdisjoint(ALLOWED_KEYWORDS)


def test_every_object_is_closed_and_fully_required() -> None:
    def walk(schema: Any) -> None:
        if not isinstance(schema, dict):
            return
        if schema.get("type") == "object":
            assert schema["additionalProperties"] is False
            assert schema["required"] == list(schema["properties"])
        for sub in schema.get("properties", {}).values():
            walk(sub)
        walk(schema.get("items"))

    for definition in tool_definitions():
        assert definition["strict"] is True
        walk(definition["input_schema"])


def test_limits_the_grammar_cannot_carry_are_in_the_descriptions() -> None:
    top = next(d for d in tool_definitions() if d["name"] == "top_bottom_n")
    n = top["input_schema"]["properties"]["n"]
    assert n == {"type": "integer", "description": n["description"]}
    assert "at least 1; at most 50" in n["description"]


# ----- decoding what the model sends -----


def _wire(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return encode_arguments(wire_tools()[tool], arguments)


def test_not_used_values_decode_to_none_and_validate() -> None:
    tool = wire_tools()["aggregate_metric"]
    wire = {
        "metric": {"column": "sales", "agg": "SUM"},  # case is not guaranteed by the API
        "filters": [],
        "date_range": {"start": "", "end": "", "preset": "None", "n": 0},
    }
    decoded = decode_arguments(tool, wire)
    assert decoded == {
        "metric": {"column": "sales", "agg": "sum"},
        "filters": [],
        "date_range": None,
    }
    validate_arguments("aggregate_metric", decoded)


def test_typed_filter_values_keep_their_type() -> None:
    tool = wire_tools()["aggregate_metric"]
    base: dict[str, Any] = {
        "metric": {"column": "sales", "agg": "sum"},
        "date_range": {"start": "", "end": "", "preset": "none", "n": 0},
    }

    def value(kind: str, text: str, *, is_list: bool = False) -> Any:
        wire = {
            **base,
            "filters": [
                {
                    "column": "c",
                    "op": "in" if is_list else "eq",
                    "value": {"is_list": is_list, "items": [{"kind": kind, "text": text}]},
                }
            ],
        }
        return decode_arguments(tool, wire)["filters"][0]["value"]

    assert value("integer", "2") == 2 and isinstance(value("integer", "2"), int)
    assert value("number", "2.0") == 2.0 and isinstance(value("number", "2.0"), float)
    assert value("string", "2") == "2"
    assert value("boolean", "TRUE") is True
    assert value("string", "", is_list=True) == [""]


@pytest.mark.parametrize(
    "bad",
    [
        {"kind": "integer", "text": "2.5"},
        {"kind": "number", "text": "abc"},
        {"kind": "boolean", "text": "yes"},
        {"kind": "date", "text": "2026-01-01"},
        {"kind": "string"},
    ],
)
def test_malformed_values_are_parameter_errors_naming_the_path(bad: dict[str, Any]) -> None:
    wire = {
        "metric": {"column": "sales", "agg": "sum"},
        "filters": [{"column": "c", "op": "eq", "value": {"is_list": False, "items": [bad]}}],
        "date_range": {"start": "", "end": "", "preset": "none", "n": 0},
    }
    with pytest.raises(ParameterError, match=r"filters\.0\.value") as caught:
        decode_arguments(wire_tools()["aggregate_metric"], wire)
    assert "abc" not in str(caught.value)  # values are never echoed


def test_a_single_value_needs_exactly_one_item() -> None:
    wire = {
        "metric": {"column": "sales", "agg": "sum"},
        "filters": [{"column": "c", "op": "eq", "value": {"is_list": False, "items": []}}],
        "date_range": {"start": "", "end": "", "preset": "none", "n": 0},
    }
    with pytest.raises(ParameterError, match="exactly one item"):
        decode_arguments(wire_tools()["aggregate_metric"], wire)


@pytest.mark.parametrize(
    "wire",
    [
        {"metric": {"column": "s", "agg": "sum"}, "filters": []},  # date_range missing
        {"metric": {"column": "s", "agg": "sum"}, "filters": [], "date_range": None, "x": 1},
        {"metric": {"column": "s", "agg": "average"}, "filters": [], "date_range": None},
    ],
)
def test_missing_unknown_or_invalid_fields_are_refused(wire: dict[str, Any]) -> None:
    with pytest.raises(ParameterError):
        decode_arguments(wire_tools()["aggregate_metric"], wire)


# ----- the round trip: no real value is ever mistaken for "not used" -----

_text = st.one_of(
    st.sampled_from(["", "none", "None", "0", "full", "sales", " Toronto ", "2026-01-31"]),
    st.text(max_size=12),
)
_name = st.one_of(st.sampled_from(["sales", "none", "0", "store_location"]), st.text(max_size=8))
_scalar = st.one_of(
    st.booleans(),
    st.integers(min_value=-(2**70), max_value=2**70),
    st.floats(allow_nan=False, allow_infinity=False),
    _text,
)
_filter = st.fixed_dictionaries(
    {
        "column": _name,
        "op": st.sampled_from(["eq", "neq", "in", "not_in", "between", "contains", "gt"]),
        "value": st.one_of(_scalar, st.lists(_scalar, min_size=1, max_size=3)),
    }
)
_dates = st.dates().map(lambda d: d.isoformat())
_date_range = st.one_of(
    st.none(),
    st.fixed_dictionaries({"start": _dates, "end": _dates}),
    st.fixed_dictionaries(
        {"preset": st.sampled_from(["full", "last_month", "year_to_date", "last_7_days"])}
    ),
    st.fixed_dictionaries({"preset": st.just("last_n_days"), "n": st.integers(-1, 4000)}),
)
_metric = st.fixed_dictionaries(
    {"column": _name, "agg": st.sampled_from(["sum", "mean", "count", "max"])}
)
_columns = st.one_of(st.none(), st.lists(_name, max_size=3))
_optional_name = st.one_of(st.none(), _name)
_grain = st.sampled_from([None, "day", "week", "month", "quarter"])

ARGUMENTS: dict[str, st.SearchStrategy[dict[str, Any]]] = {
    "dataset_overview": st.just({}),
    "missingness_report": st.fixed_dictionaries({"columns": _columns}),
    "duplicate_report": st.fixed_dictionaries({"subset": _columns}),
    "aggregate_metric": st.fixed_dictionaries(
        {"metric": _metric, "filters": st.lists(_filter, max_size=2), "date_range": _date_range}
    ),
    "group_by_dimension": st.fixed_dictionaries(
        {
            "metric": _metric,
            "dimension": _name,
            "filters": st.lists(_filter, max_size=2),
            "date_range": _date_range,
            "sort": st.sampled_from(["desc", "asc"]),
            "normalise": st.sampled_from(["none", "per_day"]),
            "share": st.booleans(),
        }
    ),
    "top_bottom_n": st.fixed_dictionaries(
        {
            "metric": _metric,
            "dimension": _name,
            "n": st.integers(0, 60),
            "direction": st.sampled_from(["top", "bottom"]),
            "date_range": _date_range,
        }
    ),
    "time_series_summary": st.fixed_dictionaries(
        {"metric": _metric, "grain": st.sampled_from(["day", "month"]), "date_range": _date_range}
    ),
    "compare_periods": st.fixed_dictionaries(
        {
            "metric": _metric,
            "period_a": _date_range.filter(lambda r: r is not None),
            "period_b": _date_range.filter(lambda r: r is not None),
            "filters": st.lists(_filter, max_size=2),
            "dimension": _optional_name,
        }
    ),
    "correlation_check": st.fixed_dictionaries(
        {
            "x": _name,
            "y": _name,
            "method": st.sampled_from(["pearson", "spearman"]),
            "date_range": _date_range,
        }
    ),
    "outlier_check": st.fixed_dictionaries(
        {"metric": _metric, "grain": _grain, "dimension": _optional_name, "date_range": _date_range}
    ),
    "ask_clarification": st.fixed_dictionaries(
        {"question": _text, "options": st.lists(_text, max_size=5)}
    ),
    "report_unsupported": st.fixed_dictionaries(
        {
            "reason": _text,
            "missing_fields": st.lists(_text, max_size=3),
            "suggested_alternative": _text,
        }
    ),
}


def test_every_tool_has_a_round_trip_strategy() -> None:
    assert set(ARGUMENTS) == set(wire_tools())


@settings(suppress_health_check=[HealthCheck.filter_too_much, HealthCheck.too_slow])
@given(data=st.data(), tool=st.sampled_from(sorted(ARGUMENTS)))
def test_valid_arguments_survive_the_round_trip_or_are_refused_clearly(
    data: st.DataObject, tool: str
) -> None:
    wire_tool = wire_tools()[tool]
    arguments = data.draw(ARGUMENTS[tool])
    try:
        original = wire_tool.params.model_validate(arguments)
    except ValidationError:
        assume(False)
        return
    try:
        wire = encode_arguments(wire_tool, arguments)
    except ToolEncodingError as exc:
        # Only an empty value where empty means "not used" may be refused, and clearly.
        assert "read back as 'not used'" in str(exc)
        assert tool in ("missingness_report", "duplicate_report")
        return
    decoded = decode_arguments(wire_tool, wire)
    assert wire_tool.params.model_validate(decoded) == original


@pytest.mark.parametrize("tool", ["missingness_report"])
def test_an_empty_list_that_means_not_used_is_refused_with_a_clear_error(tool: str) -> None:
    with pytest.raises(ToolEncodingError, match="columns cannot be sent as given"):
        _wire(tool, {"columns": []})
    assert decode_arguments(wire_tools()[tool], _wire(tool, {"columns": None})) == {"columns": None}


def test_real_values_equal_to_empty_markers_survive() -> None:
    """A column named "none" or "0", text "", and the number 0 are real values here."""
    arguments = {
        "metric": {"column": "none", "agg": "sum"},
        "filters": [
            {"column": "0", "op": "eq", "value": ""},
            {"column": "none", "op": "eq", "value": 0},
            {"column": "x", "op": "in", "value": ["none", False, 0.0]},
        ],
        "date_range": {"preset": "full"},
    }
    tool = wire_tools()["aggregate_metric"]
    decoded = decode_arguments(tool, _wire("aggregate_metric", arguments))
    assert tool.params.model_validate(decoded) == tool.params.model_validate(arguments)
    assert decoded["date_range"] == {"start": None, "end": None, "preset": "full", "n": None}
