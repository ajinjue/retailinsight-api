"""The 12 tools Claude may call: the 10 analytical tools of the registry plus 2 control tools.

The order is fixed (registry order, then the control tools), so the rendered tool list, and
with it the prompt cache, is byte-identical on every request. Field help text below is part
of the prompt: changing it changes the tool schemas, so it needs a new PROMPT_VERSION.
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import cache
from types import MappingProxyType

from anthropic.types.beta import BetaToolParam

from app.ai.control_tools import (
    ASK_CLARIFICATION,
    ASK_DESCRIPTION,
    REPORT_UNSUPPORTED,
    UNSUPPORTED_DESCRIPTION,
    AskClarificationParams,
    ReportUnsupportedParams,
)
from app.ai.tool_schemas import WireTool, build_tool
from app.analytics.registry import TOOLS

CONTROL_TOOLS = frozenset({ASK_CLARIFICATION, REPORT_UNSUPPORTED})

FIELD_HELP: Mapping[str, str] = MappingProxyType(
    {
        "metric": "What to compute: a column of the dataset and an aggregation.",
        "column": "A column name exactly as listed in the dataset context.",
        "agg": "count counts non-empty values; count_distinct counts different values.",
        "filters": "Conditions every row must meet (all of them). Use [] for none.",
        "op": "eq, neq, in, not_in, gt, gte, lt, lte, between or contains.",
        "value": "The value to compare with; a list for in and not_in, [low, high] for between.",
        "date_range": "Which dates to include. Relative presets count back from the anchor "
        "date given in the context. preset none with start and end gives explicit dates.",
        "period_a": "The period of interest (a date range).",
        "period_b": "The base period it is compared with (a date range).",
        "start": "First date included.",
        "end": "Last date included.",
        "preset": "A named period; last_n_days needs n.",
        "n": "For top_bottom_n: how many rows. For last_n_days: how many days.",
        "dimension": "A category, text, true/false, whole-number or date column to group by.",
        "direction": "top for the highest values, bottom for the lowest.",
        "sort": "desc for largest first, asc for smallest first.",
        "normalise": "per_day divides each group's value by its number of distinct days.",
        "share": "true only when the user asks for a share or mix of the total.",
        "grain": "The period length for a time series or for outliers by period.",
        "method": "The statistical method.",
        "x": "First numeric column.",
        "y": "Second numeric column.",
        "columns": "Columns to report on; [] for all columns.",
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


def tool_definitions() -> list[BetaToolParam]:
    """The tool definitions sent with the routing call, in the fixed order."""
    return [tool.definition() for tool in wire_tools().values()]
