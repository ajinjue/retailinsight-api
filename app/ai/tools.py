"""The 12 tools Claude may call: the 10 analytical tools of the registry plus 2 control tools.

The order is fixed (registry order, then the control tools), so the rendered tool list, and
with it the prompt cache, is byte-identical on every request. Field help text below is part
of the prompt (keyed by wire field name, app/ai/tool_schemas.py): changing it changes the
tool schemas, so it needs a new PROMPT_VERSION.

Strictness is a setting per tool (TD-043): STRICT_LEVEL picks one of STRICT_TOOLS. A tool that
is not strict gets the same schema, and its call is decoded and validated exactly like a
strict one (app/ai/tool_schemas.decode_arguments, then the parameter model and the registry);
only the API's guarantee that the call matches the schema is lost. Changing the level changes
the tool definitions, so it needs a new PROMPT_VERSION too.
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import cache
from types import MappingProxyType
from typing import Literal, get_args

from anthropic.types.beta import BetaToolParam
from pydantic import BaseModel, ValidationError

from app.ai.control_tools import (
    ASK_CLARIFICATION,
    ASK_DESCRIPTION,
    REPORT_UNSUPPORTED,
    UNSUPPORTED_DESCRIPTION,
    AskClarificationParams,
    ReportUnsupportedParams,
)
from app.ai.tool_schemas import WireTool, build_tool, decode_arguments
from app.analytics.params import ParameterError
from app.analytics.registry import TOOLS, invalid_parameters, validate_arguments

CONTROL_TOOLS = frozenset({ASK_CLARIFICATION, REPORT_UNSUPPORTED})

StrictLevel = Literal["A", "B", "C", "D"]
LEVELS: tuple[StrictLevel, ...] = get_args(StrictLevel)
_CORE = frozenset(
    {
        "aggregate_metric",
        "group_by_dimension",
        "top_bottom_n",
        "time_series_summary",
        "compare_periods",
    }
)
_WITH_FILTERS = _CORE | {"correlation_check", "outlier_check"}
STRICT_TOOLS: Mapping[StrictLevel, frozenset[str]] = MappingProxyType(
    {
        "A": frozenset({*TOOLS, *CONTROL_TOOLS}),  # all 12
        "B": _WITH_FILTERS,  # the 7 tools with filters
        "C": _CORE,  # the 5 most used analytical tools
        "D": frozenset(),
    }
)
# The level the app sends. The owner's live check (eval/check_ai_live.py --live --find-level,
# 2026-12-11) found A, B and C refused as "compiled grammar too large" and D accepted
# (TD-043, build log): no tool is strict, so a call may leave out unused fields, and the
# decoder and the parameter models do all the checking.
STRICT_LEVEL: StrictLevel = "D"

_PERIOD = (
    "The real calendar, counted back from today in the dataset context (last_month and "
    "last_quarter: the previous full month or quarter); none with {s} and {e} for dates."
)
FIELD_HELP: Mapping[str, str] = MappingProxyType(
    {
        "metric": "The column to compute, exactly as listed.",
        "agg": "count counts non-empty values; count_distinct counts different values.",
        "column": "A column name exactly as listed.",
        "filters": "Conditions every row must meet (all of them).",
        "op": "How to compare the column with values.",
        "values": "Values as text (12.5, 2026-03-31, true): one for eq, neq, gt, gte, lt, lte "
        "and contains; several for in and not_in; low and high for between.",
        "preset": _PERIOD.format(s="start", e="end"),
        "start": "First date included.",
        "end": "Last date included.",
        "days": "Days for last_n_days.",
        "a_preset": "period_a, the period of interest. " + _PERIOD.format(s="a_start", e="a_end"),
        "a_start": "period_a: first date included.",
        "a_end": "period_a: last date included.",
        "a_days": "period_a: days for last_n_days.",
        "b_preset": "period_b, the base period. " + _PERIOD.format(s="b_start", e="b_end"),
        "b_start": "period_b: first date included.",
        "b_end": "period_b: last date included.",
        "b_days": "period_b: days for last_n_days.",
        "n": "How many rows.",
        "dimension": "A category, text, true/false, whole-number or date column to group by.",
        "direction": "top for the highest values, bottom for the lowest.",
        "sort": "desc for largest first, asc for smallest first.",
        "normalise": "per_day divides each group's value by its number of distinct days.",
        "share": "true only when the user asks for a share or mix of the total.",
        "grain": "The period length for a time series or for outliers by period.",
        "method": "The statistical method.",
        "x": "First numeric column.",
        "y": "Second numeric column.",
        "columns": "Columns to report on (all columns when unused).",
        "subset": "Columns that define a duplicate; [] for whole rows.",
        "question": "One short question in the user's language.",
        "options": "Up to 4 short answers the user can pick; [] for none.",
        "reason": "Why the request cannot be answered with this dataset, in one sentence.",
        "missing_fields": "The data the dataset would need (for example cost, profit).",
        "suggested_alternative": "A supported analysis or preparation step to try instead; "
        "an empty string if there is none.",
    }
)


@cache
def wire_tools() -> Mapping[str, WireTool]:
    """Every tool by name, in the fixed order."""
    tools = [
        build_tool(spec.name, spec.description, spec.params, FIELD_HELP) for spec in TOOLS.values()
    ]
    tools.append(build_tool(ASK_CLARIFICATION, ASK_DESCRIPTION, AskClarificationParams, FIELD_HELP))
    tools.append(
        build_tool(REPORT_UNSUPPORTED, UNSUPPORTED_DESCRIPTION, ReportUnsupportedParams, FIELD_HELP)
    )
    return MappingProxyType({tool.name: tool for tool in tools})


def tool_definitions(level: StrictLevel | None = None) -> list[BetaToolParam]:
    """The tool definitions sent with the routing call, in the fixed order, strict as the
    level says (STRICT_LEVEL when not given)."""
    strict = STRICT_TOOLS[level or STRICT_LEVEL]
    return [tool.definition(strict=tool.name in strict) for tool in wire_tools().values()]


def parse_tool_call(
    name: str, wire: object, column_types: Mapping[str, str]
) -> tuple[str, BaseModel]:
    """The only way a tool call from Claude becomes parameters: decode the wire form, then
    validate it, analytical tools through the registry and control tools through their own
    models (lengths, counts). No tool is strict (STRICT_LEVEL), so nothing else checks the
    call. ParameterError (paths only, never values) for anything malformed."""
    tool = wire_tools().get(name)
    if tool is None:
        raise ParameterError("Invalid parameters: unknown tool.")
    if not isinstance(wire, Mapping):
        raise ParameterError("Invalid parameters: arguments must be an object.")
    arguments = decode_arguments(tool, wire, column_types)
    if name in TOOLS:
        return name, validate_arguments(name, arguments)[1]
    try:
        return name, tool.params.model_validate(arguments)
    except ValidationError as exc:
        raise invalid_parameters(exc, name) from exc
