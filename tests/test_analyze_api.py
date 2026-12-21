"""POST /api/datasets/{id}/analyze through TestClient.

Only external services are faked (Supabase Storage and PostgreSQL, tests/fakes.py), reusing the
dataset routes' test client. Covers owner and demo access (guests included), the 404 for other
users' datasets even when the frame is cached, business-profile locale and currency, the
recorded analysis_run, and the Appendix C error shape for every failure.
"""

from __future__ import annotations

import io
import json
import logging
import uuid
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from app.analytics.tools.compare_periods import SAME_PERIODS
from app.db.repositories import analysis_runs as runs_repo
from app.db.repositories import business_profiles as profiles_repo
from app.observability import JsonFormatter
from app.schemas.analysis import MAX_PARAMS_DEPTH, AnalyzeRequest
from tests.conftest import assert_error_shape
from tests.test_datasets_api import Api, strict_json
from tests.test_datasets_api import api as api  # noqa: F401 - fixture
from tests.test_datasets_api import build_api as build_api  # noqa: F401 - fixture

TOTAL_SALES = {
    "tool": "aggregate_metric",
    "params": {"metric": {"column": "sales_amount", "agg": "sum"}},
}


def analyze(
    api: Api,
    dataset_id: uuid.UUID,
    body: dict[str, Any],
    user: uuid.UUID | None = None,
    *,
    guest: bool = False,
) -> Any:
    return api.client.post(
        f"/api/datasets/{dataset_id}/analyze",
        json=body,
        headers=api.auth(user or api.owner, guest=guest),
    )


def downloads(api: Api) -> int:
    return sum(1 for method, _ in api.storage.calls if method == "GET")


def test_owner_gets_a_presented_result_and_a_recorded_run(api: Api) -> None:
    dataset_id = api.uploaded()
    response = analyze(api, dataset_id, TOTAL_SALES)
    assert response.status_code == 200, response.text
    body = strict_json(response.text)
    assert body["status"] == "ok"
    assert body["tool_name"] == "aggregate_metric"
    assert body["dataset_id"] == str(dataset_id)
    value = body["data"]["value"]
    assert isinstance(value, float)  # raw value, locale-free
    # No business profile: the database defaults (en-CA, CAD, America/Toronto).
    assert body["chart_spec"] == {
        "type": "kpi",
        "x": None,
        "y": None,
        "orientation": None,
        "sorted": False,
        "locale": "en-CA",
        "currency": "CAD",
        "unit": "currency",
    }
    display = body["display"]
    assert display["locale"] == "en-CA" and display["currency"] == "CAD"
    assert display["kpi"]["value"].startswith("$")
    assert display["values"]["value"] == display["kpi"]["value"]

    [run] = api.db.state.runs
    assert str(run["id"]) == body["analysis_run_id"]
    assert run["user_id"] == api.owner
    assert run["conversation_id"] is None
    assert str(run["dataset_version_id"]) == body["dataset_version_id"]
    assert run["status"] == "success"
    assert run["tool_name"] == "aggregate_metric"
    assert isinstance(run["tool_ms"], int) and run["tool_ms"] >= 0
    assert run["parameters_json"]["metric"] == {"column": "sales_amount", "agg": "sum"}
    assert run["result_json"]["data"] == {"value": value}
    assert "chart_spec" not in run["result_json"]
    assert "display" not in run["result_json"]
    assert run["chart_spec_json"]["locale"] == "en-CA"


def test_business_profile_sets_locale_currency_and_time_zone(api: Api) -> None:
    dataset_id = api.uploaded()
    api.db.state.business[api.owner] = ("Europe/Paris", "fr-CA", "EUR")
    body = analyze(api, dataset_id, TOTAL_SALES).json()
    assert body["chart_spec"]["locale"] == "fr-CA"
    assert body["chart_spec"]["currency"] == "EUR"
    assert body["display"]["kpi"]["value"].endswith(" €")
    assert not body["warnings"]

    api.db.state.business[api.owner] = ("Mars/Olympus", "en-GB", "GBP")
    body = analyze(api, dataset_id, TOTAL_SALES).json()
    assert body["display"]["kpi"]["value"].startswith("£")
    assert [w["code"] for w in body["warnings"]] == ["unknown_time_zone"]


DATETIME_CSV = (
    b"sold_at,amount\n"
    b"2026-03-30 09:00:00,4.00\n"
    b"2026-03-31 00:00:00,1.00\n"
    b"2026-03-31 15:00:00,2.00\n"
    b"2026-04-01 00:00:00,8.00\n"
)


def _amount_where(api: Api, dataset_id: uuid.UUID, value: Any) -> Any:
    body = {
        "tool": "aggregate_metric",
        "params": {
            "metric": {"column": "amount", "agg": "sum"},
            "filters": [{"column": "sold_at", "op": "eq", "value": value}],
        },
    }
    return analyze(api, dataset_id, body)


def test_date_only_filter_on_a_datetime_column_covers_the_whole_day(api: Api) -> None:
    dataset_id = api.uploaded(DATETIME_CSV, "times.csv")
    response = _amount_where(api, dataset_id, "2026-03-31")
    assert response.status_code == 200, response.text
    assert response.json()["data"]["value"] == 3  # 00:00 and 15:00, not only midnight
    refused = _amount_where(api, dataset_id, "0001-01-01T00:00:00+14:00")
    error = assert_error_shape(refused, 422, "invalid_parameters")
    assert "'sold_at' needs dates" in error["message"]


def test_unknown_time_zone_fallback_is_logged_once_without_the_value(api: Api) -> None:
    """Readiness review L8: a handled fallback is a WARNING with the request id."""
    dataset_id = api.uploaded()
    api.db.state.business[api.owner] = ("Mars/Olympus", "en-CA", "CAD")
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())  # formats inside the request, like production
    analyze_logger = logging.getLogger("app.api.analyze")
    analyze_logger.addHandler(handler)
    try:
        response = analyze(api, dataset_id, TOTAL_SALES)
    finally:
        analyze_logger.removeHandler(handler)
    assert response.status_code == 200
    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    warnings = [line for line in lines if line["level"] == "WARNING"]
    [first] = warnings  # one line for the request
    assert first["message"].startswith("unknown business time zone")
    assert first["tool"] == "aggregate_metric"
    assert first["request_id"] == response.headers["X-Request-ID"]
    assert "Mars" not in stream.getvalue() and "Olympus" not in stream.getvalue()

    api.db.state.business[api.owner] = ("Europe/Paris", "en-CA", "CAD")
    stream.truncate(0)
    analyze_logger.addHandler(handler)
    try:
        assert analyze(api, dataset_id, TOTAL_SALES).status_code == 200
    finally:
        analyze_logger.removeHandler(handler)
    assert "WARNING" not in stream.getvalue()  # a known zone logs nothing


@pytest.mark.parametrize("guest", [True, False])
def test_demo_datasets_are_readable_by_everyone_including_guests(api: Api, guest: bool) -> None:
    dataset_id = api.uploaded()
    api.db.mark_demo(dataset_id)
    api.db.state.business[api.owner] = ("America/Toronto", "en-US", "CAD")
    visitor = uuid.uuid4()
    response = analyze(api, dataset_id, TOTAL_SALES, visitor, guest=guest)
    assert response.status_code == 200, response.text
    assert response.json()["display"]["kpi"]["value"].startswith("CA$")  # the demo's profile
    [run] = api.db.state.runs
    assert run["user_id"] == visitor


def test_another_users_dataset_is_not_found_even_when_cached(api: Api) -> None:
    dataset_id = api.uploaded()
    assert analyze(api, dataset_id, TOTAL_SALES).status_code == 200  # frame now cached
    before = downloads(api)
    response = analyze(api, dataset_id, TOTAL_SALES, api.stranger)
    assert_error_shape(response, 404, "not_found")
    assert downloads(api) == before
    assert len(api.db.state.runs) == 1  # the owner's run only


def test_cached_frame_is_reused_for_the_owner(api: Api) -> None:
    dataset_id = api.uploaded()
    analyze(api, dataset_id, TOTAL_SALES)
    before = downloads(api)
    assert analyze(api, dataset_id, TOTAL_SALES).status_code == 200
    assert downloads(api) == before


def test_missing_dataset_is_not_found(api: Api) -> None:
    assert_error_shape(analyze(api, uuid.uuid4(), TOTAL_SALES), 404, "not_found")
    assert api.db.state.runs == []


@pytest.mark.parametrize(
    "body",
    [
        {"tool": "run_python", "params": {}},
        {"tool": "aggregate_metric", "params": {"metric": {"column": "sales_amount"}}},
        {"tool": "aggregate_metric", "params": {**TOTAL_SALES["params"], "sql": "drop table"}},
        {"tool": "aggregate_metric", "params": {}, "extra": 1},
        {"params": {}},
        {
            "tool": "aggregate_metric",
            "params": {"filters": [{"column": "x", "op": "eq", "value": "a" * 20_000}]},
        },
    ],
)
def test_unknown_tools_and_invalid_parameters_are_422_and_never_recorded(
    api: Api, body: dict[str, Any]
) -> None:
    dataset_id = api.uploaded()
    before = downloads(api)
    error = assert_error_shape(analyze(api, dataset_id, body), 422, "invalid_parameters")
    assert "drop table" not in error["message"]
    assert api.db.state.runs == []
    assert downloads(api) == before  # refused before any I/O


def test_tool_refusal_is_422_and_recorded_as_failed(api: Api) -> None:
    dataset_id = api.uploaded()
    body = {
        "tool": "aggregate_metric",
        "params": {"metric": {"column": "no_such_column", "agg": "sum"}},
    }
    error = assert_error_shape(analyze(api, dataset_id, body), 422, "invalid_parameters")
    assert "no_such_column" in error["message"]
    [run] = api.db.state.runs
    assert run["status"] == "failed"
    assert run["result_json"] is None and run["chart_spec_json"] is None
    assert run["parameters_json"]["metric"]["column"] == "no_such_column"
    assert isinstance(run["tool_ms"], int)


def test_failed_run_that_cannot_be_recorded_still_returns_the_tool_error(api: Api) -> None:
    dataset_id = api.uploaded()
    api.db.fail_with_operational_error(runs_repo._INSERT_RUN_SQL)
    body = {"tool": "aggregate_metric", "params": {"metric": {"column": "nope", "agg": "sum"}}}
    assert_error_shape(analyze(api, dataset_id, body), 422, "invalid_parameters")


def test_database_failure_when_recording_is_503(api: Api) -> None:
    dataset_id = api.uploaded()
    api.db.fail_with_operational_error(runs_repo._INSERT_RUN_SQL)
    assert_error_shape(analyze(api, dataset_id, TOTAL_SALES), 503, "service_unavailable")
    assert api.db.state.runs == []


def test_database_failure_when_loading_is_503(api: Api) -> None:
    dataset_id = api.uploaded()
    api.db.fail_with_operational_error(profiles_repo._SETTINGS_SQL)
    assert_error_shape(analyze(api, dataset_id, TOTAL_SALES), 503, "service_unavailable")
    assert api.db.state.runs == []


def test_storage_failure_is_503(api: Api) -> None:
    dataset_id = api.uploaded()
    api.storage.fail_download = True
    assert_error_shape(analyze(api, dataset_id, TOTAL_SALES), 503, "service_unavailable")
    assert api.db.state.runs == []


def test_version_deleted_before_the_run_is_recorded_is_404(api: Api) -> None:
    dataset_id = api.uploaded()

    def vanish(state: Any) -> None:  # another request deletes the version meanwhile
        for version in state.versions.values():
            version["status"] = "deleted"

    api.db.before[runs_repo._INSERT_RUN_SQL] = vanish
    assert_error_shape(analyze(api, dataset_id, TOTAL_SALES), 404, "not_found")
    assert api.db.state.runs == []


def test_unexpected_tool_failure_is_500_recorded_as_failed_and_logged(
    api: Api, caplog: pytest.LogCaptureFixture
) -> None:
    """Readiness review L4: a stored file Storage returns with list values (not something the
    upload pipeline writes) makes count_distinct fail inside the tool."""
    dataset_id = api.uploaded()
    [key] = [k for k in api.storage.objects if k.endswith(".parquet")]
    table = pq.read_table(io.BytesIO(api.storage.objects[key]))
    names = pa.array([[str(v)] for v in table.column("product_name").to_pylist()])
    index = table.schema.get_field_index("product_name")
    corrupt = io.BytesIO()
    pq.write_table(table.set_column(index, "product_name", names), corrupt)
    api.storage.objects[key] = corrupt.getvalue()
    body = {
        "tool": "aggregate_metric",
        "params": {"metric": {"column": "product_name", "agg": "count_distinct"}},
    }
    with caplog.at_level(logging.ERROR):
        response = analyze(api, dataset_id, body)
    error = assert_error_shape(response, 500, "internal_error")
    assert "unhashable" not in error["message"]  # no internals in the answer
    [run] = api.db.state.runs
    assert (run["status"], run["result_json"], run["tool_name"]) == (
        "failed",
        None,
        "aggregate_metric",
    )
    assert any(r.levelno == logging.ERROR and r.exc_info for r in caplog.records)


def test_unauthenticated_request_is_401(api: Api) -> None:
    response = api.client.post(f"/api/datasets/{uuid.uuid4()}/analyze", json=TOTAL_SALES)
    assert_error_shape(response, 401, "unauthorized")


@pytest.mark.parametrize(
    "body",
    [
        {
            "tool": "group_by_dimension",
            "params": {
                "dimension": "store_location",
                "metric": {"column": "sales_amount", "agg": "sum"},
            },
        },
        {
            "tool": "time_series_summary",
            "params": {"grain": "month", "metric": {"column": "sales_amount", "agg": "sum"}},
        },
        {"tool": "correlation_check", "params": {"x": "unit_price", "y": "quantity"}},
        {"tool": "dataset_overview", "params": {}},
        {"tool": "duplicate_report", "params": {}},
    ],
)
def test_every_result_shape_is_strict_json_with_display_strings(
    api: Api, body: dict[str, Any]
) -> None:
    dataset_id = api.uploaded()
    response = analyze(api, dataset_id, body)
    assert response.status_code == 200, response.text
    parsed = strict_json(response.text)
    assert parsed["display"]["values"] or parsed["display"]["table"]
    if parsed["chart_spec"]["type"] in ("bar", "line"):
        assert len(parsed["display"]["point_labels"]) == len(parsed["data"]["rows"])


# ----- bounds (security review M1, M2, L2) -----


def test_stored_result_keeps_at_most_50_items_per_list(api: Api) -> None:
    dataset_id = api.uploaded()
    body = {"tool": "correlation_check", "params": {"x": "unit_price", "y": "quantity"}}
    response = analyze(api, dataset_id, body)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert len(data["points"]) > 50  # the response itself is complete
    [run] = api.db.state.runs
    assert run["result_json"]["data"]["points"] == data["points"][:50]
    assert run["result_json"]["stored_lists_truncated"] == ["points"]
    assert run["result_json"]["data"]["coefficient"] == data["coefficient"]


def test_short_results_are_stored_whole(api: Api) -> None:
    dataset_id = api.uploaded()
    analyze(api, dataset_id, TOTAL_SALES)
    [run] = api.db.state.runs
    assert "stored_lists_truncated" not in run["result_json"]


def test_oversized_body_is_413_before_it_is_parsed(api: Api) -> None:
    dataset_id = api.uploaded()
    padding = {"column": "x", "op": "eq", "value": "a" * 70_000}
    body = {"tool": "aggregate_metric", "params": {"filters": [padding]}}
    error = assert_error_shape(analyze(api, dataset_id, body), 413, "file_too_large")
    assert error["message"] == "The request is too large."
    response = api.client.post(f"/api/datasets/{dataset_id}/analyze", json=body)
    assert_error_shape(response, 401, "unauthorized")  # no token: refused before the body
    assert api.db.state.runs == []


def _nested_body(levels: int) -> str:
    return '{"tool": "aggregate_metric", "params": {"a": ' + "[" * levels + "]" * levels + "}}"


def _post_raw(api: Api, dataset_id: uuid.UUID, content: str) -> Any:
    return api.client.post(
        f"/api/datasets/{dataset_id}/analyze",
        content=content,
        headers={**api.auth(), "Content-Type": "application/json"},
    )


def test_deeply_nested_parameters_get_the_same_422_on_every_os(api: Api) -> None:
    dataset_id = api.uploaded()
    # 100 levels parse on every platform; the depth check refuses them before json.dumps.
    error = assert_error_shape(
        _post_raw(api, dataset_id, _nested_body(100)), 422, "invalid_parameters"
    )
    assert "params" in error["message"]
    nested: dict[str, Any] = {}
    inner = nested
    for _ in range(5_000):
        inner["a"] = {}
        inner = inner["a"]
    with pytest.raises(ValueError, match="nested too deeply"):
        AnalyzeRequest(tool="aggregate_metric", params=nested)
    assert api.db.state.runs == []


def test_nesting_limit_is_exact_and_real_parameters_pass() -> None:
    deepest_allowed: dict[str, Any] = {}
    inner = deepest_allowed
    for _ in range(MAX_PARAMS_DEPTH - 1):  # the top-level dict is depth 1
        inner["a"] = {}
        inner = inner["a"]
    AnalyzeRequest(tool="aggregate_metric", params=deepest_allowed)
    inner["a"] = {}
    with pytest.raises(ValueError, match="nested too deeply"):
        AnalyzeRequest(tool="aggregate_metric", params=deepest_allowed)
    filters = [{"column": "store", "op": "in", "value": ["A", "B"]}]
    AnalyzeRequest(tool="aggregate_metric", params={"filters": filters})
    with pytest.raises(ValueError, match="too large"):
        AnalyzeRequest(tool="aggregate_metric", params={"a": "x" * 16_001})


def test_body_too_deep_to_parse_is_refused_not_a_crash(api: Api) -> None:
    dataset_id = api.uploaded()
    # Whether the JSON parser or the depth check refuses it depends on the platform's
    # recursion limit; either way it is a client error in the Appendix C shape.
    response = _post_raw(api, dataset_id, _nested_body(20_000))
    assert response.status_code in (400, 422)
    assert_error_shape(response, response.status_code, "invalid_parameters")
    assert api.db.state.runs == []


def test_failed_record_warning_carries_no_request_values(
    api: Api, caplog: pytest.LogCaptureFixture
) -> None:
    dataset_id = api.uploaded()
    api.db.fail_with_operational_error(runs_repo._INSERT_RUN_SQL)
    body = {
        "tool": "aggregate_metric",
        "params": {"metric": {"column": "secret_col", "agg": "sum"}},
    }
    with caplog.at_level(logging.WARNING, logger="app.api.analyze"):
        assert analyze(api, dataset_id, body).status_code == 422
    [record] = [r for r in caplog.records if r.name == "app.api.analyze"]
    assert record.getMessage() == "could not record a failed analysis run"
    assert "secret_col" not in record.getMessage()


def test_a_date_metric_is_shown_as_a_date_through_the_api(api: Api) -> None:
    """TD-039: the endpoint passes the column types, so a max date is a medium date."""
    dataset_id = api.uploaded()
    body = {
        "tool": "aggregate_metric",
        "params": {"metric": {"column": "transaction_date", "agg": "max"}},
    }
    response = analyze(api, dataset_id, body)
    assert response.status_code == 200, response.text
    shown = strict_json(response.text)["display"]["values"]["value"]
    assert shown.count(",") == 1 and not shown[:4].isdigit()  # "Nov 30, 2026", not ISO text


def test_a_period_compared_with_itself_is_422_with_the_fixed_message(api: Api) -> None:
    dataset_id = api.uploaded()
    same = {"preset": "full"}
    body = {
        "tool": "compare_periods",
        "params": {"metric": TOTAL_SALES["params"]["metric"], "period_a": same, "period_b": same},
    }
    error = assert_error_shape(analyze(api, dataset_id, body), 422, "invalid_parameters")
    assert error["message"] == SAME_PERIODS  # a constant: no values, columns or dates
    [run] = api.db.state.runs
    assert run["status"] == "failed" and run["result_json"] is None


# ----- a period wholly outside the data (TD-057); the upload covers 2025-06-01 to 2025-07-01 -----


def _sales_in(period: dict[str, str]) -> dict[str, Any]:
    return {"tool": "aggregate_metric", "params": {**TOTAL_SALES["params"], "date_range": period}}


@pytest.mark.parametrize(
    ("locale", "message"),
    [
        (
            "en-CA",
            "There is no data for Dec 1–31, 2027. The data covers Jun 1, 2025 to Jul 1, 2025.",
        ),
        (
            "fr-CA",
            "Il n'y a aucune donnée pour la période 1–31 déc. 2027. Les données couvrent du "
            "1 juin 2025 au 1 juill. 2025.",
        ),
    ],
)
def test_a_period_after_the_data_is_422_naming_the_covered_dates(
    api: Api, locale: str, message: str
) -> None:
    dataset_id = api.uploaded()
    api.db.state.business[api.owner] = ("America/Toronto", locale, "CAD")
    response = analyze(api, dataset_id, _sales_in({"start": "2027-12-01", "end": "2027-12-31"}))
    error = assert_error_shape(response, 422, "invalid_parameters")
    assert error["message"] == message
    [run] = api.db.state.runs
    assert run["status"] == "failed" and run["result_json"] is None


def test_a_period_before_the_data_is_422(api: Api) -> None:
    dataset_id = api.uploaded()
    response = analyze(api, dataset_id, _sales_in({"start": "2025-01-01", "end": "2025-05-31"}))
    error = assert_error_shape(response, 422, "invalid_parameters")
    assert error["message"] == (
        "There is no data for Jan 1–May 31, 2025. The data covers Jun 1, 2025 to Jul 1, 2025."
    )


def test_month_vs_same_month_last_year_with_less_than_a_year_of_data_is_422(api: Api) -> None:
    dataset_id = api.uploaded()
    body = {
        "tool": "compare_periods",
        "params": {
            "metric": TOTAL_SALES["params"]["metric"],
            "period_a": {"start": "2025-06-01", "end": "2025-06-30"},
            "period_b": {"start": "2024-06-01", "end": "2024-06-30"},
        },
    }
    error = assert_error_shape(analyze(api, dataset_id, body), 422, "invalid_parameters")
    assert error["message"] == (
        "There is no data for Jun 1–30, 2024. The data covers Jun 1, 2025 to Jul 1, 2025."
    )


def test_a_period_partly_outside_or_in_the_data_is_still_answered(api: Api) -> None:
    dataset_id = api.uploaded()
    partly = analyze(api, dataset_id, _sales_in({"start": "2025-06-15", "end": "2025-08-31"}))
    assert partly.status_code == 200, partly.text
    assert [w["code"] for w in partly.json()["warnings"]] == ["partial_period"]
    nothing = {
        **TOTAL_SALES["params"],
        "filters": [{"column": "store_location", "op": "eq", "value": "Nowhere"}],
    }
    empty = analyze(api, dataset_id, {"tool": "aggregate_metric", "params": nothing})
    assert empty.status_code == 200 and empty.json()["data"]["value"] == 0


@pytest.mark.parametrize("label", ["(no category)", "(non renseigné)"])
def test_a_filter_on_the_blank_label_is_422_never_a_zero(api: Api, label: str) -> None:
    """TD-078: the label of the blank group is not a value; filtering on it would give $0."""
    dataset_id = api.uploaded()
    body = {
        "tool": "aggregate_metric",
        "params": {
            "metric": {"column": "sales_amount", "agg": "sum"},
            "filters": [{"column": "category", "op": "eq", "value": label}],
        },
    }
    error = assert_error_shape(analyze(api, dataset_id, body), 422, "invalid_parameters")
    assert "cannot be selected with a filter" in error["message"]
