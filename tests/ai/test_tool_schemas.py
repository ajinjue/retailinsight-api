"""Tool schemas: within the API limits, flat, the same at every strictness level, and a round
trip of every argument that keeps its meaning."""

from __future__ import annotations

from typing import Any

import pandas as pd
import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from app.ai.tool_schemas import (
    ALLOWED_KEYWORDS,
    ToolEncodingError,
    decode_arguments,
    encode_arguments,
    grammar_size,
    schema_counts,
    unsupported_keywords,
)
from app.ai.tools import (
    CONTROL_TOOLS,
    LEVELS,
    STRICT_LEVEL,
    STRICT_TOOLS,
    tool_definitions,
    wire_tools,
)
from app.analytics.params import DatasetContext, ParameterError, validate_filters
from app.analytics.registry import TOOLS, validate_arguments
from app.schemas.datasets import DatasetColumn

# The API's strict-mode limits per request (structured-outputs docs, "Schema complexity").
MAX_STRICT_TOOLS = 20
MAX_OPTIONAL = 24
MAX_UNIONS = 16
# grammar_size of the strict tools at STRICT_LEVEL that the API accepted. Provisional: the
# size of level A after flattening (prompt v2), until the owner's live check
# (eval/check_ai_live.py --live --find-level) reports the accepted level and size (TD-043).
ACCEPTED_GRAMMAR_SIZE = 7190

COLUMN_TYPES = ("integer", "decimal", "boolean", "date", "datetime", "category", "string")


def test_every_registry_tool_and_both_control_tools_are_offered_in_a_fixed_order() -> None:
    names = [d["name"] for d in tool_definitions()]
    assert names == [*TOOLS, "ask_clarification", "report_unsupported"]
    assert set(names) - set(TOOLS) == CONTROL_TOOLS
    assert tool_definitions() == tool_definitions()  # identical bytes for the prompt cache


@pytest.mark.parametrize("level", LEVELS)
def test_every_level_fits_the_strict_mode_limits(level: Any) -> None:
    counts = schema_counts(tool_definitions(level))
    assert counts["strict_tools"] == len(STRICT_TOOLS[level]) <= MAX_STRICT_TOOLS
    assert counts["optional"] == 0 <= MAX_OPTIONAL
    assert counts["unions"] == 0 <= MAX_UNIONS


def test_the_levels_are_the_ones_the_owner_chose() -> None:
    with_filters = {name for name, spec in TOOLS.items() if "filters" in spec.params.model_fields}
    assert STRICT_TOOLS["A"] == set(wire_tools()) and len(STRICT_TOOLS["A"]) == 12
    assert STRICT_TOOLS["B"] == with_filters and len(with_filters) == 7
    assert STRICT_TOOLS["C"] == {
        "aggregate_metric",
        "group_by_dimension",
        "top_bottom_n",
        "time_series_summary",
        "compare_periods",
    }
    assert STRICT_TOOLS["D"] == set()
    assert STRICT_LEVEL == "A"


@pytest.mark.parametrize("level", LEVELS)
def test_every_level_sends_the_same_schemas_only_strictness_differs(level: Any) -> None:
    for got, full in zip(tool_definitions(level), tool_definitions("A"), strict=True):
        assert got.get("strict", False) is (got["name"] in STRICT_TOOLS[level])
        assert {k: v for k, v in got.items() if k != "strict"} == {
            k: v for k, v in full.items() if k != "strict"
        }


def test_the_strict_schemas_have_not_grown_beyond_the_accepted_size() -> None:
    size = grammar_size(tool_definitions())
    assert size <= ACCEPTED_GRAMMAR_SIZE, (
        f"grammar_size grew to {size} (accepted: {ACCEPTED_GRAMMAR_SIZE}); the API may refuse "
        "the schemas as too large. Shrink them or re-run the owner's live check (TD-043)."
    )
    assert grammar_size(tool_definitions("D")) == len("[]")


def test_descriptions_do_not_count_toward_the_grammar_size() -> None:
    definition: Any = {
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {"description": {"type": "string", "description": "long " * 50}},
        },
    }
    plain: Any = {
        "strict": True,
        "input_schema": {"type": "object", "properties": {"description": {"type": "string"}}},
    }
    assert grammar_size([definition]) == grammar_size([plain])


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
        walk(definition["input_schema"])


def test_metric_and_date_ranges_are_flat_and_filters_have_text_values() -> None:
    schemas: dict[str, Any] = {d["name"]: d["input_schema"] for d in tool_definitions()}
    aggregate = schemas["aggregate_metric"]["properties"]
    assert list(aggregate) == ["metric", "agg", "filters", "start", "end", "preset", "days"]
    assert aggregate["metric"]["type"] == "string"
    item = aggregate["filters"]["items"]
    assert list(item["properties"]) == ["column", "op", "values"]
    assert item["properties"]["values"]["items"] == {"type": "string"}
    compare = list(schemas["compare_periods"]["properties"])
    assert compare[2:10] == [
        *("a_start", "a_end", "a_preset", "a_days"),
        *("b_start", "b_end", "b_preset", "b_days"),
    ]
    # Only filter items are nested objects.
    for schema in schemas.values():
        for name, prop in schema["properties"].items():
            assert prop["type"] != "object", name


def test_limits_the_grammar_cannot_carry_are_in_the_descriptions() -> None:
    top: Any = next(d for d in tool_definitions() if d["name"] == "top_bottom_n")
    properties = top["input_schema"]["properties"]
    assert properties["n"] == {"type": "integer", "description": properties["n"]["description"]}
    assert "1 to 50." in properties["n"]["description"]
    assert "YYYY-MM-DD." in properties["start"]["description"]


# ----- decoding what the model sends -----

BASE: dict[str, Any] = {
    "metric": "sales",
    "agg": "sum",
    "start": "",
    "end": "",
    "preset": "none",
    "days": 0,
}
TYPES = {"sales": "decimal", "units": "integer", "promo": "boolean", "store": "category"}


def _decode(filters: list[dict[str, Any]], types: dict[str, str] = TYPES) -> Any:
    return decode_arguments(wire_tools()["aggregate_metric"], {**BASE, "filters": filters}, types)


def _wire(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return encode_arguments(wire_tools()[tool], arguments)


def test_not_used_values_decode_to_none_and_validate() -> None:
    wire = {**BASE, "agg": "SUM", "preset": "None", "filters": []}  # case is not guaranteed
    decoded = decode_arguments(wire_tools()["aggregate_metric"], wire, TYPES)
    assert decoded == {
        "metric": {"column": "sales", "agg": "sum"},
        "filters": [],
        "date_range": None,
    }
    validate_arguments("aggregate_metric", decoded)


def test_a_flat_date_range_decodes_to_the_canonical_object() -> None:
    wire = {**BASE, "preset": "last_n_days", "days": 14, "filters": []}
    decoded = decode_arguments(wire_tools()["aggregate_metric"], wire, TYPES)
    assert decoded["date_range"] == {"start": None, "end": None, "preset": "last_n_days", "n": 14}
    wire = {
        "metric": "sales",
        "agg": "sum",
        **{"a_start": "2026-01-01", "a_end": "2026-01-31", "a_preset": "none", "a_days": 0},
        **{"b_start": "", "b_end": "", "b_preset": "last_month", "b_days": 0},
        "filters": [],
        "dimension": "",
    }
    decoded = decode_arguments(wire_tools()["compare_periods"], wire, TYPES)
    assert decoded["period_a"] == {
        "start": "2026-01-01",
        "end": "2026-01-31",
        "preset": None,
        "n": None,
    }
    assert decoded["period_b"]["preset"] == "last_month"
    assert decoded["dimension"] is None
    validate_arguments("compare_periods", decoded)


def test_filter_values_take_their_kind_from_the_column_type() -> None:
    def value(column: str, op: str, values: list[str]) -> Any:
        return _decode([{"column": column, "op": op, "values": values}])["filters"][0]["value"]

    assert value("units", "eq", ["12"]) == 12 and isinstance(value("units", "eq", ["12"]), int)
    assert value("units", "eq", [" 12 "]) == 12
    assert value("sales", "gt", ["12.5"]) == 12.5
    assert isinstance(value("sales", "gt", ["2.0"]), float)
    assert value("promo", "eq", ["TRUE"]) is True
    assert value("store", "eq", ["12"]) == "12"  # text columns keep the text
    assert value("store", "in", ["Toronto", ""]) == ["Toronto", ""]
    assert value("units", "between", ["1", "5"]) == [1, 5]
    assert value("missing_column", "eq", ["12"]) == "12"  # the registry refuses the column


@pytest.mark.parametrize(
    ("column", "values", "where"),
    [
        ("units", ["abc"], r"filters\.0\.values\.0 must be a finite number"),
        ("sales", ["nan"], r"filters\.0\.values\.0 must be a finite number"),
        ("sales", ["1e999"], r"filters\.0\.values\.0 must be a finite number"),
        ("promo", ["yes"], r"filters\.0\.values\.0 must be true or false"),
    ],
)
def test_text_that_does_not_fit_the_column_type_is_a_clear_error(
    column: str, values: list[str], where: str
) -> None:
    with pytest.raises(ParameterError, match=where) as caught:
        _decode([{"column": column, "op": "eq", "values": values}])
    for value in values:
        assert value not in str(caught.value)  # values are never echoed


@pytest.mark.parametrize("values", [[], ["a", "b"]])
def test_a_single_value_operator_needs_exactly_one_value(values: list[str]) -> None:
    with pytest.raises(ParameterError, match=r"filters\.0\.values needs exactly one value"):
        _decode([{"column": "store", "op": "eq", "values": values}])


@pytest.mark.parametrize(
    "item",
    [
        {"column": "store", "op": "eq", "values": [12]},  # not text
        {"column": "store", "op": "eq", "values": "x"},  # not a list
        {"column": "store", "op": "eq", "value": ["x"]},  # the old name
        {"column": "store", "op": "like", "values": ["x"]},
        {"column": "store", "op": "eq", "values": [{"kind": "string", "text": "x"}]},
    ],
)
def test_malformed_filters_are_refused_naming_the_path(item: dict[str, Any]) -> None:
    with pytest.raises(ParameterError, match=r"filters\.0"):
        _decode([item])


def test_a_list_operator_with_no_values_is_refused_by_validation_not_dropped() -> None:
    decoded = _decode([{"column": "store", "op": "in", "values": []}])
    assert decoded["filters"] == [{"column": "store", "op": "in", "value": []}]
    with pytest.raises(ParameterError, match=r"filters\.0"):
        validate_arguments("aggregate_metric", decoded)


@pytest.mark.parametrize(
    "wire",
    [
        {"metric": "s", "agg": "sum", "filters": []},  # date range fields missing
        {**BASE, "filters": [], "x": 1},
        {**BASE, "agg": "average", "filters": []},
        {**BASE, "days": "7", "filters": []},
    ],
)
def test_missing_unknown_or_invalid_fields_are_refused(wire: dict[str, Any]) -> None:
    with pytest.raises(ParameterError):
        decode_arguments(wire_tools()["aggregate_metric"], wire, TYPES)


def test_a_tool_that_is_not_strict_is_checked_the_same_way() -> None:
    """Strictness only changes the API's guarantee; decoding does not depend on the level."""
    assert "dataset_overview" not in STRICT_TOOLS["B"]
    tool = wire_tools()["dataset_overview"]
    assert decode_arguments(tool, {}, TYPES) == {}
    with pytest.raises(ParameterError, match="missing or unknown fields"):
        decode_arguments(tool, {"columns": []}, TYPES)


# ----- the round trip: same meaning after validation, never "not used" by mistake -----

_text = st.one_of(
    st.sampled_from(["", "none", "None", "0", "full", "sales", " Toronto ", "2026-01-31"]),
    st.text(max_size=12),
)
_name = st.one_of(st.sampled_from(["sales", "none", "0", "store_location"]), st.text(max_size=8))
_scalar = st.one_of(
    st.booleans(),
    st.integers(min_value=-(2**70), max_value=2**70),
    st.floats(allow_nan=False, allow_infinity=False),
    st.sampled_from(["12", " 12 ", "1_000", "2.5", "TRUE", "false", "2026-01-31"]),
    st.dates().map(lambda d: d.isoformat()),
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
            "filters": st.lists(_filter, max_size=2),
            "date_range": _date_range,
        }
    ),
    "time_series_summary": st.fixed_dictionaries(
        {
            "metric": _metric,
            "grain": st.sampled_from(["day", "month"]),
            "filters": st.lists(_filter, max_size=2),
            "date_range": _date_range,
        }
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
            "filters": st.lists(_filter, max_size=2),
            "date_range": _date_range,
        }
    ),
    "outlier_check": st.fixed_dictionaries(
        {
            "metric": _metric,
            "grain": _grain,
            "dimension": _optional_name,
            "filters": st.lists(_filter, max_size=2),
            "date_range": _date_range,
        }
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


def _context(types: dict[str, str]) -> DatasetContext:
    columns = [
        DatasetColumn(
            position=i,
            column_name=name,
            source_name=name,
            inferred_type=kind,
            suggested_role="revenue",
            role_confidence=0.9,
            needs_confirmation=False,
            confirmed_role=None,
            description=None,
            unit=None,
        )
        for i, (name, kind) in enumerate(types.items())
    ]
    return DatasetContext(columns=columns, frame=pd.DataFrame())


def _meaning(params: Any, types: dict[str, str]) -> Any:
    """What the filters mean for the dataset: the resolved filters, or a refusal."""
    filters = getattr(params, "filters", [])
    try:
        return validate_filters(filters, _context(types), time_zone="America/Toronto")
    except ParameterError:
        return "refused"


def test_every_tool_has_a_round_trip_strategy() -> None:
    assert set(ARGUMENTS) == set(wire_tools())


@settings(suppress_health_check=[HealthCheck.filter_too_much, HealthCheck.too_slow])
@given(
    data=st.data(),
    tool=st.sampled_from(sorted(ARGUMENTS)),
    kinds=st.lists(st.sampled_from(COLUMN_TYPES), min_size=4, max_size=4),
)
def test_valid_arguments_keep_their_meaning_through_the_round_trip(
    data: st.DataObject, tool: str, kinds: list[str]
) -> None:
    wire_tool = wire_tools()[tool]
    arguments = data.draw(ARGUMENTS[tool])
    try:
        original = wire_tool.params.model_validate(arguments)
    except ValidationError:
        assume(False)
        return
    names = [f["column"] for f in arguments.get("filters", [])] + ["sales", "none", "0"]
    types = dict(zip(names, kinds, strict=False))
    try:
        wire = encode_arguments(wire_tool, arguments)
    except ToolEncodingError as exc:
        # Only an empty value where empty means "not used" may be refused, and clearly.
        assert "read back as 'not used'" in str(exc)
        assert tool in ("missingness_report", "duplicate_report")
        return
    expected = _meaning(original, types)
    try:
        decoded = wire_tool.params.model_validate(decode_arguments(wire_tool, wire, types))
    except ParameterError:
        # A value the column type cannot read is refused clearly, never dropped, and only
        # when the canonical value would have been refused by validation too.
        assert expected == "refused"
        return
    assert decoded.model_dump(exclude={"filters"}) == original.model_dump(exclude={"filters"})
    if expected != "refused":
        assert _meaning(decoded, types) == expected


def test_twelve_and_text_twelve_mean_the_same_on_a_numeric_column() -> None:
    types = {"units": "integer"}
    numeric = {"metric": {"column": "units", "agg": "sum"}}
    by_number = {**numeric, "filters": [{"column": "units", "op": "eq", "value": 12}]}
    by_text = {**numeric, "filters": [{"column": "units", "op": "eq", "value": "12"}]}
    tool = wire_tools()["aggregate_metric"]
    assert _wire("aggregate_metric", by_number) == _wire("aggregate_metric", by_text)
    decoded: Any = tool.params.model_validate(
        decode_arguments(tool, _wire("aggregate_metric", by_text), types)
    )
    assert decoded.filters[0].value == 12
    assert _meaning(decoded, types) == _meaning(tool.params.model_validate(by_number), types)


@pytest.mark.parametrize("tool", ["missingness_report"])
def test_an_empty_list_that_means_not_used_is_refused_with_a_clear_error(tool: str) -> None:
    with pytest.raises(ToolEncodingError, match="columns cannot be sent as given"):
        _wire(tool, {"columns": []})
    wire = _wire(tool, {"columns": None})
    assert decode_arguments(wire_tools()[tool], wire, TYPES) == {"columns": None}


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
    types = {"0": "string", "none": "integer", "x": "string"}
    tool = wire_tools()["aggregate_metric"]
    decoded = decode_arguments(tool, _wire("aggregate_metric", arguments), types)
    assert decoded["metric"] == {"column": "none", "agg": "sum"}
    assert decoded["filters"] == [
        {"column": "0", "op": "eq", "value": ""},
        {"column": "none", "op": "eq", "value": 0},
        {"column": "x", "op": "in", "value": ["none", "false", "0.0"]},
    ]
    assert decoded["date_range"] == {"start": None, "end": None, "preset": "full", "n": None}
    canonical = tool.params.model_validate(arguments)
    assert _meaning(tool.params.model_validate(decoded), types) == _meaning(canonical, types)
