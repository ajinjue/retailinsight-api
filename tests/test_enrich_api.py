"""Enrich through the preparation routes (PRD 10.8, 11.6): the same suggestions, preview and
apply rules as Clean; the business country and region from the profile; derived columns
stored with is_derived and their derivation; stale holiday columns refused for new analyses
only. Only Supabase Storage and PostgreSQL are faked (tests/fakes.py)."""

from __future__ import annotations

import json
import uuid
from datetime import date, timedelta
from typing import Any

from app.preparation.enrich.calendar import package_version
from tests.ai.fakes import json_response, message, text, thinking
from tests.conftest import assert_error_shape
from tests.test_analyze_api import analyze
from tests.test_conversations_api import Qa, QaFactory, draft, routed
from tests.test_conversations_api import build_qa as build_qa  # noqa: F401 - fixture
from tests.test_datasets_api import Api, strict_json
from tests.test_datasets_api import api as api  # noqa: F401 - fixture
from tests.test_datasets_api import build_api as build_api  # noqa: F401 - fixture
from tests.test_prepare_api import current, post, snapshot, suggestions
from tests.test_runs_api import export

DATE_PARTS = ["year", "quarter", "month", "week", "day_of_week", "is_weekend"]
CALENDAR = ["is_public_holiday", "holiday_name", "is_holiday_week", "season"]


def _sales() -> bytes:
    """Two weeks around Canada Day 2025, three sales a day, and one sale without a date."""
    lines = ["order_id,transaction_date,store,sales_amount"]
    day = date(2025, 6, 23)
    n = 0
    for _ in range(14):
        for store, amount in (("A", 10), ("B", 20), ("C", 30)):
            n += 1
            lines.append(f"{n},{day.isoformat()},{store},{amount + n % 7}.00")
        day += timedelta(days=1)
    lines.append(f"{n + 1},,A,99.00")
    return "\n".join(lines).encode()


def _profile(api: Api, country: str | None, region: str | None, locale: str = "en-CA") -> None:
    api.db.state.business[api.owner] = ("America/Toronto", locale, "CAD", country, region)


DATE_OPERATIONS = frozenset({"add_date_parts", "add_calendar_features"})


def _date_steps(api: Api, dataset_id: uuid.UUID) -> dict[str, Any]:
    """The Enrich tab's date steps (money and band steps: test_enrich_money_api.py)."""
    body = suggestions(api, dataset_id, "enrich")
    body["steps"] = [s for s in body["steps"] if s["step"]["operation"] in DATE_OPERATIONS]
    return body


def _enrich_body(api: Api, dataset_id: uuid.UUID) -> dict[str, Any]:
    body = _date_steps(api, dataset_id)
    steps = [s["step"] for s in body["steps"] if s["selected"]]
    return {"base_version_id": body["version_id"], "steps": steps}


def _enriched(api: Api, locale: str = "en-CA") -> uuid.UUID:
    _profile(api, "Canada", "Ontario", locale)
    dataset_id = api.uploaded(_sales())
    response = post(api, dataset_id, "apply", _enrich_body(api, dataset_id))
    assert response.status_code == 201, response.text
    return dataset_id


def test_enrich_suggestions_preview_and_apply(api: Api) -> None:
    _profile(api, "Canada", "Ontario")
    dataset_id = api.uploaded(_sales())
    body = _date_steps(api, dataset_id)
    assert [(s["step"]["operation"], s["selected"], s["blocked"]) for s in body["steps"]] == [
        ("add_date_parts", True, None),
        ("add_calendar_features", True, None),
    ]
    calendar = body["steps"][1]["calendar"]
    assert (calendar["country"], calendar["region"], calendar["holiday_count"]) == ("CA", "ON", 1)
    assert calendar["holidays"] == [
        {
            "date": "2025-07-01",
            "name": "Canada Day",
            "date_display": "Jul 1, 2025",
            "name_display": "Canada Day",
        }
    ]
    assert calendar["holidays_version"] == package_version()
    added = [a["name"] for a in body["steps"][0]["added_columns"]]
    assert added == DATE_PARTS
    assert body["steps"][0]["rows"] == 42  # every dated row, never the undated one

    request = _enrich_body(api, dataset_id)
    preview = post(api, dataset_id, "preview", request)
    assert preview.status_code == 200, preview.text
    shown = strict_json(preview.text)
    assert (shown["rows_before"], shown["rows_after"]) == (43, 43)  # row counts never change
    assert [s["operation"] for s in shown["steps"]] == ["add_date_parts", "add_calendar_features"]
    example = shown["steps"][0]["examples"][0]
    assert shown["steps"][0]["example_columns"][:2] == ["transaction_date", "year"]
    assert example["before"][1] is None and example["after"][1] == "2025"

    used = api.db.state.usage[api.owner][1]
    response = post(api, dataset_id, "apply", request)
    assert response.status_code == 201, response.text
    applied = strict_json(response.text)
    assert applied["version_no"] == 2
    assert api.db.state.usage[api.owner][1] == used + 1  # one upload, as Clean
    v2 = current(api, dataset_id)
    stored = {
        c["column_name"]: c for c in api.db.state.columns if c["dataset_version_id"] == v2["id"]
    }
    for name in DATE_PARTS + CALENDAR:
        assert stored[name]["is_derived"] is True
        assert stored[name]["confirmed_role"] == "attribute"
        assert stored[name]["derivation_json"]["source"] == "transaction_date"
    assert stored["store"]["is_derived"] is False and stored["store"]["derivation_json"] is None
    assert stored["is_public_holiday"]["derivation_json"]["region"] == "ON"
    columns = {c["column_name"]: c for c in applied["columns"]}
    assert columns["month"]["is_derived"] and columns["month"]["derivation"]["output"] == "month"
    # The profile of the new version: fixed types, no warnings for derived columns.
    types = {c["name"]: c["inferred_type"] for c in applied["profile"]["columns"]}
    assert (types["year"], types["is_weekend"], types["holiday_name"]) == (
        "category",
        "boolean",
        "category",
    )
    assert not [
        w
        for w in applied["profile"]["warnings"]
        if w["column"] in columns and columns[w["column"]]["is_derived"]
    ]
    # Nothing left to suggest; applying the same steps again changes nothing.
    assert _date_steps(api, dataset_id)["steps"] == []
    again = {"base_version_id": applied["version_id"], "steps": request["steps"]}
    before = snapshot(api)
    used = api.db.state.usage[api.owner][1]
    assert_error_shape(post(api, dataset_id, "apply", again), 422, "invalid_parameters")
    assert snapshot(api) == before and api.db.state.usage[api.owner][1] == used


def test_a_missing_country_blocks_holidays_and_says_what_to_fix(api: Api) -> None:
    _profile(api, None, None, "fr-CA")
    dataset_id = api.uploaded(_sales())
    steps = _date_steps(api, dataset_id)["steps"]
    assert steps[0]["blocked"] is None and steps[0]["selected"]
    assert steps[1]["blocked"] == {
        "reason": "country_missing",
        "message": "Ajoutez le pays de votre entreprise dans le profil d'entreprise (par "
        "exemple Canada) pour ajouter les jours fériés.",
    }
    assert not steps[1]["selected"]
    body = {"base_version_id": str(current(api, dataset_id)["id"]), "steps": [steps[1]["step"]]}
    before = snapshot(api)
    response = post(api, dataset_id, "preview", body)
    assert_error_shape(response, 422, "invalid_parameters")
    assert response.json()["error"]["message"] == steps[1]["blocked"]["message"]
    assert_error_shape(post(api, dataset_id, "apply", body), 422, "invalid_parameters")
    assert snapshot(api) == before


def test_too_many_columns_are_refused_before_anything_is_stored(api: Api) -> None:
    _profile(api, "Canada", "Ontario")
    header = ",".join(["transaction_date"] + [f"c{i}" for i in range(94)])
    rows = [",".join([f"2026-01-0{d}"] + ["1"] * 94) for d in range(1, 4)]
    dataset_id = api.uploaded("\n".join([header, *rows]).encode())
    steps = _date_steps(api, dataset_id)["steps"]
    # Each step is measured on its own: date parts (6 columns) would pass the cap, calendar
    # features (4) alone would not; both together are refused below.
    assert [s["blocked"] and s["blocked"]["reason"] for s in steps] == ["too_many_columns", None]
    body = {
        "base_version_id": str(current(api, dataset_id)["id"]),
        "steps": [s["step"] for s in steps],
    }
    before, used = snapshot(api), api.db.state.usage[api.owner][1]
    for action in ("preview", "apply"):
        response = post(api, dataset_id, action, body)
        assert_error_shape(response, 422, "invalid_parameters")
        assert response.json()["error"]["message"] == (
            "Adding these columns would give 105 columns; the limit is 100. Nothing was changed."
        )
    assert snapshot(api) == before and api.db.state.usage[api.owner][1] == used


def test_guests_and_the_demo_cannot_enrich(api: Api) -> None:
    dataset_id = _enriched(api)
    body = _enrich_body(api, dataset_id) | {
        "steps": [{"operation": "add_date_parts", "column": "transaction_date"}]
    }
    guest = api.client.post(
        f"/api/datasets/{dataset_id}/prepare/preview", json=body, headers=api.auth(guest=True)
    )
    assert_error_shape(guest, 403, "guest_not_allowed")
    api.db.mark_demo(dataset_id)
    assert_error_shape(post(api, dataset_id, "preview", body), 404, "not_found")


def test_clean_after_enrich_keeps_the_derived_columns_current(api: Api) -> None:
    dataset_id = _enriched(api)
    v2 = current(api, dataset_id)
    body = {
        "base_version_id": str(v2["id"]),
        "steps": [{"operation": "drop_rows_with_missing", "columns": ["transaction_date"]}],
    }
    preview = strict_json(post(api, dataset_id, "preview", body).text)
    assert preview["rows_after"] == 42
    assert preview["derived"]["columns"] == sorted(DATE_PARTS + CALENDAR)
    assert preview["derived"]["rows_changed"] == 0
    response = post(api, dataset_id, "apply", body)
    assert response.status_code == 201, response.text
    v3 = current(api, dataset_id)
    stored = [c for c in api.db.state.columns if c["dataset_version_id"] == v3["id"]]
    assert {c["column_name"] for c in stored if c["is_derived"]} == set(DATE_PARTS + CALENDAR)
    # A cleaning step on a derived column is refused.
    refused = {
        "base_version_id": str(v3["id"]),
        "steps": [{"operation": "trim_and_normalise_text", "columns": ["month"]}],
    }
    response = post(api, dataset_id, "preview", refused)
    assert_error_shape(response, 422, "invalid_parameters")
    assert response.json()["error"]["message"] == (
        "month is added by Enrich: change it by running Enrich again."
    )


def test_analyze_refuses_stale_holiday_columns_but_not_date_parts(api: Api) -> None:
    dataset_id = _enriched(api)
    by_holiday = {
        "tool": "group_by_dimension",
        "params": {
            "metric": {"agg": "sum", "column": "sales_amount"},
            "dimension": "is_public_holiday",
        },
    }
    response = analyze(api, dataset_id, by_holiday)
    assert response.status_code == 200, response.text
    shown = response.json()
    assert shown["grouping"]["normalise"] == "per_day"
    assert [r[0] for r in shown["display"]["table"]["rows"]] == ["Public holidays", "Other days"]
    assert shown["display"]["derived_notes"] == [
        f"is_public_holiday: true when transaction_date is a public holiday in Canada, Ontario "
        f"(holidays package {package_version()})."
    ]
    # Typed differently, the same place: not stale.
    _profile(api, " canada ", "ON")
    assert analyze(api, dataset_id, by_holiday).status_code == 200
    _profile(api, "Canada", "Quebec")
    response = analyze(api, dataset_id, by_holiday)
    assert_error_shape(response, 422, "invalid_parameters")
    assert response.json()["error"]["message"] == (
        "The holiday columns were built for Canada, Ontario; your business profile now says "
        "Canada, Quebec. Refresh calendar features in Prepare data, then Enrich, and ask again."
    )
    by_weekday = {
        "tool": "group_by_dimension",
        "params": {"metric": {"agg": "sum", "column": "sales_amount"}, "dimension": "day_of_week"},
    }
    assert analyze(api, dataset_id, by_weekday).status_code == 200  # date parts never stale
    _profile(api, None, None)
    response = analyze(api, dataset_id, by_holiday)
    assert "is now missing or not recognised" in response.json()["error"]["message"]
    # Refreshing in Enrich makes them current again.
    _profile(api, "Canada", "Quebec")
    refresh = _enrich_body(api, dataset_id)
    assert [s["operation"] for s in refresh["steps"]] == ["add_calendar_features"]
    assert post(api, dataset_id, "apply", refresh).status_code == 201
    assert analyze(api, dataset_id, by_holiday).status_code == 200


def _qa_enriched(build_qa: QaFactory, responses: list[Any]) -> Qa:
    qa = build_qa(responses)
    qa.db.state.business[qa.api.owner] = ("America/Toronto", "en-CA", "CAD", "Canada", "Ontario")
    qa.dataset_id = qa.api.uploaded(_sales())
    body = _enrich_body(qa.api, qa.dataset_id)
    assert post(qa.api, qa.dataset_id, "apply", body).status_code == 201
    return qa


BY_HOLIDAY = {"metric": "sales_amount", "agg": "sum", "dimension": "is_public_holiday"}


def test_a_stale_holiday_column_is_refused_for_new_questions_and_exports_still_work(
    build_qa: QaFactory,
) -> None:
    qa = _qa_enriched(
        build_qa,
        [
            routed(BY_HOLIDAY, "group_by_dimension"),
            draft("Public holidays sold less per day than other days."),
            routed(BY_HOLIDAY, "group_by_dimension"),
        ],
    )
    conversation = qa.conversation()
    first = qa.ask(conversation)
    assert first.status_code == 200, first.text
    answer = first.json()
    assert answer["kind"] == "answer"
    caveats = answer["answer"]["caveats"]
    assert caveats[0] == "1 row has no date and is not included."
    assert caveats[1] == (
        "Only 1 of 14 days with sales was a public holiday (Canada, Ontario): one day, and the "
        "difference does not show its cause."
    )
    assert answer["answer"]["details"][0].startswith("Each value is an average per day")

    qa.db.state.business[qa.api.owner] = ("America/Toronto", "en-CA", "CAD", "Canada", "Quebec")
    questions = qa.db.state.usage[qa.api.owner][0]
    second = qa.ask(conversation, "Do holidays sell more?")
    assert second.status_code == 200, second.text
    refused = second.json()
    assert refused["kind"] == "unsupported"
    assert refused["unsupported"]["reason"] == (
        "The holiday columns were built for Canada, Ontario; your business profile now says "
        "Canada, Quebec."
    )
    assert refused["unsupported"]["suggested_alternative"] == (
        "Refresh calendar features in Prepare data, then Enrich, and ask again."
    )
    # Counted: the routing call was made (the refund rule gives back service failures only).
    assert qa.db.state.usage[qa.api.owner][0] == questions + 1
    # The earlier answer's export re-runs on its own version, unchecked.
    response = export(qa, answer["analysis_run_id"])
    assert response.status_code == 200, response.text
    assert "Public holidays" in response.content.decode("utf-8-sig")


def test_a_region_that_is_not_recognised_asks_to_fix_the_region(api: Api) -> None:
    dataset_id = _enriched(api)
    _profile(api, "Canada", "Ontaria")
    response = analyze(
        api,
        dataset_id,
        {
            "tool": "group_by_dimension",
            "params": {
                "metric": {"agg": "sum", "column": "sales_amount"},
                "dimension": "is_public_holiday",
            },
        },
    )
    assert_error_shape(response, 422, "invalid_parameters")
    assert response.json()["error"]["message"] == (
        "The holiday columns were built for Canada, Ontario, but the province or state in your "
        "business profile is not recognised for Canada. Fix the province or state in Business "
        "profile (or leave it empty for national holidays), then refresh calendar features in "
        "Prepare data, then Enrich."
    )


def test_a_derived_column_keeps_its_role_but_takes_a_description(api: Api) -> None:
    dataset_id = _enriched(api)
    url = f"/api/datasets/{dataset_id}/columns"
    response = api.client.patch(
        url,
        json={"columns": [{"column_name": "day_of_week", "confirmed_role": "location"}]},
        headers=api.auth(api.owner),
    )
    assert_error_shape(response, 422, "invalid_parameters")
    assert "keeps the role Enrich gave it" in response.json()["error"]["message"]
    response = api.client.patch(
        url,
        json={"columns": [{"column_name": "day_of_week", "description": "Weekday of the sale"}]},
        headers=api.auth(api.owner),
    )
    assert response.status_code == 200, response.text


def test_guests_and_the_demo_get_no_enrich_suggestions_or_apply(api: Api) -> None:
    dataset_id = _enriched(api)
    body = {
        "base_version_id": str(current(api, dataset_id)["id"]),
        "steps": [{"operation": "add_date_parts", "column": "transaction_date"}],
    }
    guest = api.auth(guest=True)
    assert_error_shape(
        api.client.get(f"/api/datasets/{dataset_id}/prepare/suggestions", headers=guest),
        403,
        "guest_not_allowed",
    )
    assert_error_shape(
        api.client.post(f"/api/datasets/{dataset_id}/prepare/apply", json=body, headers=guest),
        403,
        "guest_not_allowed",
    )
    api.db.mark_demo(dataset_id)
    assert_error_shape(post(api, dataset_id, "apply", body), 404, "not_found")
    response = api.client.get(
        f"/api/datasets/{dataset_id}/prepare/suggestions", headers=api.auth(api.owner)
    )
    assert_error_shape(response, 404, "not_found")


def test_too_many_cells_are_refused_before_anything_is_stored(build_api: Any) -> None:
    api = build_api(max_cells=300)
    _profile(api, "Canada", "Ontario")
    dataset_id = api.uploaded(_sales())  # 43 rows x 4 columns
    body = {
        "base_version_id": str(current(api, dataset_id)["id"]),
        "steps": [{"operation": "add_date_parts", "column": "transaction_date"}],
    }
    before, used = snapshot(api), api.db.state.usage[api.owner][1]
    response = post(api, dataset_id, "apply", body)
    assert_error_shape(response, 422, "invalid_parameters")
    assert response.json()["error"]["message"] == (
        "Adding these columns would give 430 cells (rows × columns); the limit is 300. "
        "Nothing was changed."
    )
    assert snapshot(api) == before and api.db.state.usage[api.owner][1] == used


BY_WEEKDAY = {"metric": "sales_amount", "agg": "sum", "dimension": "day_of_week"}


def _draft(headline: str, *details: str) -> Any:
    body = {"headline": headline, "details": list(details), "caveats": []}
    return json_response(message([thinking(), text(json.dumps(body))]))


def test_a_wrong_rank_is_regenerated_then_accepted(build_qa: QaFactory) -> None:
    """The live E03 slip ("Monday last" when Tuesday is last) is sent back once with the
    ranking reason; the corrected draft is shown."""
    qa = _qa_enriched(
        build_qa,
        [
            routed(BY_WEEKDAY, "group_by_dimension"),
            _draft("Monday ranks last per day.", "Every value is per day."),
            _draft("Tuesday sells best per day.", "Every value is per day."),
        ],
    )
    response = qa.ask(qa.conversation(), "Which day of the week sells best?")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["answer"]["headline"] == "Tuesday sells best per day."
    assert body["answer"]["explanation_source"] == "ai"
    retry = qa.claude.requests[-1]["messages"][0]["content"]
    assert "rejected_draft" in retry and "ranking" in retry
    assert "Monday: last" in retry


def test_a_wrong_rank_twice_falls_back_to_the_template(build_qa: QaFactory) -> None:
    qa = _qa_enriched(
        build_qa,
        [
            routed(BY_WEEKDAY, "group_by_dimension"),
            _draft("Monday ranks last per day.", "Every value is per day."),
            _draft("Sunday sells best per day.", "Every value is per day."),
        ],
    )
    body = qa.ask(qa.conversation(), "Which day of the week sells best?").json()
    assert body["answer"]["explanation_source"] == "template"
    assert body["answer"]["headline"].startswith("Total sales_amount per day by day_of_week:")
