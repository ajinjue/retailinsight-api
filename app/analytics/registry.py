"""The tool registry: the allowlist of analytical tools (PRD 10.2).

A tool name that is not here is never run. run_tool validates the raw arguments against the
tool's parameter model (extra fields refused) before the tool sees them; invalid arguments are
a ParameterError (422 invalid_parameters) naming only the field locations, never the values.
The control tools (ask_clarification, report_unsupported) compute nothing and belong to app/ai.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from pydantic import BaseModel, ValidationError

from app.analytics.contract import ToolContext, ToolResult
from app.analytics.params import ParameterError
from app.analytics.tools import (
    aggregate_metric,
    compare_periods,
    correlation_check,
    dataset_overview,
    duplicate_report,
    group_by_dimension,
    missingness_report,
    outlier_check,
    time_series_summary,
    top_bottom_n,
)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    params: type[BaseModel]
    run: Callable[[Any, ToolContext], ToolResult]

    def input_schema(self) -> dict[str, Any]:
        """The JSON schema of the parameters (objects refuse additional properties)."""
        return self.params.model_json_schema()


def _spec(module: Any, params: type[BaseModel]) -> ToolSpec:
    return ToolSpec(module.NAME, module.DESCRIPTION, params, module.run)


TOOLS: Mapping[str, ToolSpec] = MappingProxyType(
    {
        spec.name: spec
        for spec in (
            _spec(dataset_overview, dataset_overview.DatasetOverviewParams),
            _spec(missingness_report, missingness_report.MissingnessReportParams),
            _spec(duplicate_report, duplicate_report.DuplicateReportParams),
            _spec(aggregate_metric, aggregate_metric.AggregateMetricParams),
            _spec(group_by_dimension, group_by_dimension.GroupByDimensionParams),
            _spec(top_bottom_n, top_bottom_n.TopBottomNParams),
            _spec(time_series_summary, time_series_summary.TimeSeriesSummaryParams),
            _spec(compare_periods, compare_periods.ComparePeriodsParams),
            _spec(correlation_check, correlation_check.CorrelationCheckParams),
            _spec(outlier_check, outlier_check.OutlierCheckParams),
        )
    }
)


def validate_arguments(name: str, arguments: Mapping[str, Any]) -> tuple[ToolSpec, BaseModel]:
    """The allowlisted tool and its validated parameters (ParameterError otherwise)."""
    spec = TOOLS.get(name)
    if spec is None:
        raise ParameterError("Invalid parameters: unknown tool.")
    try:
        params = spec.params.model_validate(dict(arguments))
    except ValidationError as exc:
        raise invalid_parameters(exc, name) from exc
    return spec, params


def invalid_parameters(exc: ValidationError, name: str) -> ParameterError:
    """A ParameterError naming the failing fields (locations only, never values)."""
    fields = sorted(
        {".".join(str(p)[:40] for p in err.get("loc", ())[:3]) or name for err in exc.errors()}
    )[:5]
    return ParameterError(f"Invalid parameters: check {', '.join(fields)}.")


def run_tool(name: str, arguments: Mapping[str, Any], ctx: ToolContext) -> ToolResult:
    """Validate the arguments for an allowlisted tool and run it."""
    spec, params = validate_arguments(name, arguments)
    return spec.run(params, ctx)
