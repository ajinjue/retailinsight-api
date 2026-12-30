"""Data preparation routes through TestClient: suggestions, preview and apply (PRD 10.8, 11.6).

Only Supabase Storage and PostgreSQL are faked (tests/fakes.py). Every failed apply is checked
to leave the base version as it was, no new version and no new file.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest

import app.ingestion.pipeline as pipeline
from app.api.prepare import MAX_PREPARE_BODY
from app.db.repositories import datasets as repo
from app.frames.loader import read_parquet_frame
from app.schemas.preparation import (
    MAX_CONSTANT,
    MAX_FROM_VALUE,
    MAX_MERGES,
    MAX_NAME,
    MAX_STEP_COLUMNS,
    MAX_STEPS,
)
from tests.conftest import assert_error_shape
from tests.test_datasets_api import Api, ApiFactory, strict_json
from tests.test_datasets_api import api as api  # noqa: F401 - fixture
from tests.test_datasets_api import build_api as build_api  # noqa: F401 - fixture

ROOT = Path(__file__).resolve().parents[1]
MESSY = (ROOT / "sample-data" / "demo_retail_messy.csv").read_bytes()
JSON_TYPE = {"Content-Type": "application/json"}
ZERO_WIDTH = "\u200b"  # removed by cleaning

# A small messy file: two category variants, a trailing space, currency strings (one in
# another currency, one accounting negative) and one exact duplicate row.
SMALL = (
    "order_id,day,category,amount,qty\n"
    '1,2026-01-01,Electronics,"$1,234.50",2\n'
    "2,2026-01-02,electronics ,10.00,1\n"
    "3,2026-01-03,Elec.,(12.00),1\n"
    "4,2026-01-04,Electronics,€5.00,1\n"
    "5,2026-01-05,Toys,7.25,3\n"
    "5,2026-01-05,Toys,7.25,3\n"
    "6,2026-01-06,Toys,8,1\n"
    "7,2026-01-07,Electronics,9,1\n"
    "8,2026-01-08,Toys,1,1\n"
    "9,2026-01-09,Electronics,2,1\n"
    "10,2026-01-10,Toys,3,1\n"
    "11,2026-01-11,Electronics,4,1\n"
).encode()


def url(dataset_id: uuid.UUID, action: str) -> str:
    return f"/api/datasets/{dataset_id}/prepare/{action}"


def current(api: Api, dataset_id: uuid.UUID) -> dict[str, Any]:
    d = api.db.state.datasets[dataset_id]
    version: dict[str, Any] = api.db.state.versions[d["current_version_id"]]
    return version


def suggestions(api: Api, dataset_id: uuid.UUID, group: str | None = "clean") -> dict[str, Any]:
    """The suggestions of one tab (Clean by default; None: both, as the route sends them)."""
    response = api.client.get(url(dataset_id, "suggestions"), headers=api.auth(api.owner))
    assert response.status_code == 200, response.text
    body: dict[str, Any] = strict_json(response.text)
    if group is not None:
        body["steps"] = [s for s in body["steps"] if s["group"] == group]
    return body


def suggested_body(api: Api, dataset_id: uuid.UUID, *, all_steps: bool = False) -> dict[str, Any]:
    body = suggestions(api, dataset_id)
    steps = [s["step"] for s in body["steps"] if s["selected"] or all_steps]
    return {"base_version_id": body["version_id"], "steps": steps}


def post(api: Api, dataset_id: uuid.UUID, action: str, body: dict[str, Any], **auth: Any) -> Any:
    headers = api.auth(auth.get("user", api.owner), guest=auth.get("guest", False))
    return api.client.post(url(dataset_id, action), json=body, headers=headers)


def snapshot(api: Api) -> tuple[Any, ...]:
    state = api.db.state
    return (
        json.dumps({str(k): v for k, v in state.versions.items()}, default=str, sort_keys=True),
        json.dumps(state.columns, default=str, sort_keys=True),
        {k: v["current_version_id"] for k, v in state.datasets.items()},
        dict(api.storage.objects),
    )


# ----- suggestions -----


def test_suggestions_list_each_merge_and_the_steps_in_run_order(api: Api) -> None:
    dataset_id = api.uploaded(SMALL)
    groups = [s["group"] for s in suggestions(api, dataset_id, None)["steps"]]
    # The Enrich tab's steps follow the cleaning ones (tests/test_enrich_api.py).
    assert groups[:4] == ["clean"] * 4 and set(groups[4:]) == {"enrich"} and len(groups) > 6
    body = suggestions(api, dataset_id)
    assert body["version_no"] == 1
    operations = [s["step"]["operation"] for s in body["steps"]]
    assert operations == [
        "merge_category_variants",
        "convert_to_numeric",
        "remove_exact_duplicates",
        "fill_missing",  # the euro value the conversion empties: an invented fill, unticked
    ]
    merge = body["steps"][0]
    assert {(m["from_value"], m["to_value"], m["rows"]) for m in merge["merges"]} == {
        ("electronics ", "Electronics", 1),
        ("Elec.", "Electronics", 1),
    }
    assert merge["rows"] == 2
    convert = body["steps"][1]
    assert convert["step"]["columns"] == ["amount"]
    assert (convert["failed_values"], convert["other_currency"]) == (1, 1)
    assert body["steps"][2]["rows"] == 1
    assert [s["selected"] for s in body["steps"]] == [True, True, True, False]
    fill = body["steps"][3]
    assert fill["step"] == {
        "operation": "fill_missing",
        "column": "amount",
        "method": "median",
        "key_column": None,
        "value": None,
    }
    assert fill["fill"]["invented_values"] == 1
    assert [o["step"]["method"] for o in fill["fill_options"]] == ["zero", "mode"]


def test_a_repeated_identifier_is_offered_unticked(api: Api) -> None:
    lines = ["ticket_id,store,amount"] + [f"T{i:04d},Ottawa,{i}" for i in range(300)]
    lines.append("T0001,Toronto,99")  # same id, different row
    dataset_id = api.uploaded("\n".join(lines).encode())
    api.client.patch(
        f"/api/datasets/{dataset_id}/columns",
        json={"columns": [{"column_name": "ticket_id", "confirmed_role": "identifier"}]},
        headers=api.auth(api.owner),
    )
    steps = suggestions(api, dataset_id)["steps"]
    by_id = [s for s in steps if s["step"].get("columns") == ["ticket_id"]]
    assert len(by_id) == 1
    assert by_id[0]["selected"] is False
    assert by_id[0]["rows"] == 1


# ----- preview -----


def test_preview_counts_examples_and_changes_nothing(api: Api) -> None:
    dataset_id = api.uploaded(SMALL)
    before = snapshot(api)
    response = post(api, dataset_id, "preview", suggested_body(api, dataset_id))
    assert response.status_code == 200, response.text
    body = strict_json(response.text)
    assert (body["rows_before"], body["rows_after"]) == (12, 11)
    assert body["base_version_no"] == 1
    assert body["failed_values"] == 1
    effects = {e["operation"]: e for e in body["steps"]}
    merge = effects["merge_category_variants"]
    assert (merge["rows_changed"], merge["cells_changed"]) == (2, 2)
    assert merge["example_columns"] == ["category"]
    assert [x["before"] for x in merge["examples"]] == [["electronics "], ["Elec."]]
    assert [x["after"] for x in merge["examples"]] == [["Electronics"], ["Electronics"]]
    convert = effects["convert_to_numeric"]
    assert (convert["failed_values"], convert["other_currency"]) == (1, 1)
    first = convert["examples"][0]  # failures are shown first
    assert (first["row_number"], first["before"], first["after"]) == (4, ["€5.00"], [None])
    converted = {x["row_number"]: x["after"][0] for x in convert["examples"]}
    assert converted[1] == "1234.5"
    assert converted[3] == "-12.0"  # accounting negative
    dup = effects["remove_exact_duplicates"]
    assert dup["rows_removed"] == 1
    assert dup["examples"][0]["row_number"] == 6
    assert dup["examples"][0]["duplicate_of"] == 5
    assert dup["examples"][0]["after"] is None
    assert body["type_changes"] == [{"column": "amount", "before": "string", "after": "decimal"}]
    assert snapshot(api) == before


def test_steps_run_in_the_fixed_order_whatever_order_they_are_sent_in(api: Api) -> None:
    dataset_id = api.uploaded(SMALL)
    body = suggested_body(api, dataset_id)
    reversed_body = {**body, "steps": list(reversed(body["steps"]))}
    first = strict_json(post(api, dataset_id, "preview", body).text)
    second = strict_json(post(api, dataset_id, "preview", reversed_body).text)
    assert first == second


@pytest.mark.parametrize(
    "step",
    [
        {"operation": "convert_to_numeric", "columns": ["nope"]},
        {"operation": "convert_to_numeric", "columns": ["qty"]},  # already numbers
        {"operation": "trim_and_normalise_text", "columns": ["day"]},  # a date column
        {
            "operation": "merge_category_variants",
            "column": "category",
            "mapping": [{"from_value": "Gadgets", "to_value": "Electronics"}],
        },
        {"operation": "remove_exact_duplicates", "columns": ["nope"]},
    ],
)
def test_steps_that_do_not_fit_the_data_are_422(api: Api, step: dict[str, Any]) -> None:
    dataset_id = api.uploaded(SMALL)
    version_id = str(current(api, dataset_id)["id"])
    for action in ("preview", "apply"):
        response = post(api, dataset_id, action, {"base_version_id": version_id, "steps": [step]})
        error = assert_error_shape(response, 422, "invalid_parameters")
        assert "Gadgets" not in error["message"]
    assert api.db.state.usage.get(api.owner, (0, 1))[1] == 1  # only the upload counted


@pytest.mark.parametrize(
    "body",
    [
        {"steps": [{"operation": "remove_exact_duplicates"}]},  # no base version
        {"base_version_id": "x", "steps": [{"operation": "remove_exact_duplicates"}]},
        {"base_version_id": str(uuid.uuid4()), "steps": []},
        {"base_version_id": str(uuid.uuid4()), "steps": [{"operation": "fill_missing"}]},
        {
            "base_version_id": str(uuid.uuid4()),
            "steps": [{"operation": "remove_exact_duplicates"}] * 2,
        },
        {
            "base_version_id": str(uuid.uuid4()),
            "steps": [
                {
                    "operation": "merge_category_variants",
                    "column": "c",
                    "mapping": [{"from_value": "a", "to_value": "a"}],
                }
            ],
        },
        {
            "base_version_id": str(uuid.uuid4()),
            "steps": [
                {
                    "operation": "merge_category_variants",
                    "column": "c",
                    "mapping": [
                        {"from_value": "a", "to_value": "b"},
                        {"from_value": "b", "to_value": "c"},
                    ],
                }
            ],
        },
        {
            "base_version_id": str(uuid.uuid4()),
            "steps": [
                {
                    "operation": "merge_category_variants",
                    "column": "c",
                    "mapping": [{"from_value": "a", "to_value": " \u200b "}],
                }
            ],
        },
        {
            "base_version_id": str(uuid.uuid4()),
            "steps": [{"operation": "trim_and_normalise_text", "columns": ["a", "a"]}],
        },
        {
            "base_version_id": str(uuid.uuid4()),
            "steps": [{"operation": "trim_and_normalise_text", "columns": ["a"], "case": "snake"}],
        },
    ],
)
def test_malformed_requests_are_422(api: Api, body: dict[str, Any]) -> None:
    dataset_id = api.uploaded(SMALL)
    for action in ("preview", "apply"):
        assert_error_shape(post(api, dataset_id, action, body), 422, "invalid_parameters")


def test_more_than_200_merges_in_one_request_are_422(api: Api) -> None:
    mapping = [{"from_value": f"v{i}", "to_value": "x"} for i in range(MAX_MERGES)]
    steps = [
        {"operation": "merge_category_variants", "column": "a", "mapping": mapping},
        {"operation": "merge_category_variants", "column": "b", "mapping": mapping[:1]},
    ]
    body = {"base_version_id": str(uuid.uuid4()), "steps": steps}
    response = post(api, uuid.uuid4(), "preview", body)
    assert_error_shape(response, 422, "invalid_parameters")


# ----- apply -----


def test_apply_creates_version_2_and_leaves_version_1_and_the_original_unchanged(api: Api) -> None:
    dataset_id = api.uploaded(SMALL)
    v1 = dict(current(api, dataset_id))
    v1_columns = json.dumps(
        [c for c in api.db.state.columns if c["dataset_version_id"] == v1["id"]],
        default=str,
        sort_keys=True,
    )
    files = {k: hashlib.sha256(v).hexdigest() for k, v in api.storage.objects.items()}
    body = suggested_body(api, dataset_id)

    response = post(api, dataset_id, "apply", body)
    assert response.status_code == 201, response.text
    applied = strict_json(response.text)
    assert applied["version_no"] == 2
    assert applied["parent_version_id"] == str(v1["id"])
    assert applied["profile"]["row_count"] == 11
    assert all(step["examples"] == [] for step in applied["steps"])

    v2 = current(api, dataset_id)
    assert str(v2["id"]) == applied["version_id"]
    assert (v2["kind"], v2["version_no"], v2["parent_version_id"]) == ("prepared", 2, v1["id"])
    assert v2["original_path"] is None
    assert v2["parquet_path"].endswith(f"/versions/{v2['id']}.parquet")
    assert [s["step"]["operation"] for s in v2["prep_steps_json"]] == [
        "merge_category_variants",
        "convert_to_numeric",
        "remove_exact_duplicates",
    ]
    assert "examples" not in v2["prep_steps_json"][0]["effect"]
    frame = read_parquet_frame(api.storage.objects[v2["parquet_path"]])
    assert len(frame) == 11
    assert sorted(frame["category"].unique()) == ["Electronics", "Toys"]
    assert frame["amount"].isna().sum() == 1  # the euro value
    assert round(float(frame["amount"].sum()), 2) == round(
        1234.5 + 10 - 12 + 7.25 + 8 + 9 + 1 + 2 + 3 + 4, 2
    )

    # Version 1, its columns and both original files are exactly as before.
    assert api.db.state.versions[v1["id"]] == v1
    assert (
        json.dumps(
            [c for c in api.db.state.columns if c["dataset_version_id"] == v1["id"]],
            default=str,
            sort_keys=True,
        )
        == v1_columns
    )
    for key, digest in files.items():
        assert hashlib.sha256(api.storage.objects[key]).hexdigest() == digest
    assert len(api.storage.objects) == len(files) + 1

    headers = api.auth(api.owner)
    profile = api.client.get(f"/api/datasets/{dataset_id}/profile", headers=headers).json()
    preview = api.client.get(f"/api/datasets/{dataset_id}/preview", headers=headers).json()
    assert (profile["version_no"], preview["version_no"]) == (2, 2)
    assert profile["version_id"] == applied["version_id"]
    types = {c["column_name"]: c["inferred_type"] for c in profile["columns"]}
    assert types["amount"] == "decimal"


def test_confirmed_roles_descriptions_and_units_are_carried_forward(api: Api) -> None:
    dataset_id = api.uploaded(SMALL)
    api.client.patch(
        f"/api/datasets/{dataset_id}/columns",
        json={
            "columns": [
                {"column_name": "category", "confirmed_role": "category", "description": "Dept"},
                {"column_name": "qty", "confirmed_role": "quantity", "unit": "units"},
                {"column_name": "amount", "confirmed_role": "attribute"},
            ]
        },
        headers=api.auth(api.owner),
    )
    response = post(api, dataset_id, "apply", suggested_body(api, dataset_id))
    assert response.status_code == 201, response.text
    columns = {c["column_name"]: c for c in response.json()["columns"]}
    assert (columns["category"]["confirmed_role"], columns["category"]["description"]) == (
        "category",
        "Dept",
    )
    assert (columns["qty"]["confirmed_role"], columns["qty"]["unit"]) == ("quantity", "units")
    assert columns["amount"]["confirmed_role"] == "attribute"  # a text role fits any type
    assert columns["amount"]["inferred_type"] == "decimal"
    stored = [
        c
        for c in api.db.state.columns
        if c["dataset_version_id"] == uuid.UUID(response.json()["version_id"])
    ]
    assert {c["column_name"]: c["confirmed_role"] for c in stored}["qty"] == "quantity"


def test_a_second_clean_builds_version_3_on_version_2(api: Api) -> None:
    dataset_id = api.uploaded(SMALL)
    first = post(api, dataset_id, "apply", suggested_body(api, dataset_id))
    assert first.status_code == 201
    v2 = first.json()["version_id"]
    body = {
        "base_version_id": v2,
        "steps": [
            {"operation": "trim_and_normalise_text", "columns": ["category"], "case": "upper"}
        ],
    }
    second = post(api, dataset_id, "apply", body)
    assert second.status_code == 201, second.text
    assert (second.json()["version_no"], second.json()["parent_version_id"]) == (3, v2)


def test_a_stale_base_version_is_409_and_counts_nothing(api: Api) -> None:
    dataset_id = api.uploaded(SMALL)
    body = suggested_body(api, dataset_id)
    assert post(api, dataset_id, "apply", body).status_code == 201
    before = snapshot(api)
    used = api.db.state.usage[api.owner][1]
    for action in ("preview", "apply"):
        response = post(api, dataset_id, action, body)  # still names version 1
        assert_error_shape(response, 409, "dataset_changed")
    assert snapshot(api) == before
    assert api.db.state.usage[api.owner][1] == used


def test_a_clean_applied_meanwhile_makes_the_second_409_and_removes_its_file(api: Api) -> None:
    """Two applies on different instances (one instance runs one per user at a time): the
    second finds another version current under the lock. The real lock is tested in
    tests/test_db_prepare.py."""
    dataset_id = api.uploaded(SMALL)
    body = suggested_body(api, dataset_id)
    other = uuid.uuid4()

    def applied_meanwhile(state: Any) -> None:
        state.datasets[dataset_id]["current_version_id"] = other

    api.db.before[repo._LOCK_CURRENT_SQL] = applied_meanwhile
    used = api.db.state.usage[api.owner][1]
    files = dict(api.storage.objects)
    response = post(api, dataset_id, "apply", body)
    assert_error_shape(response, 409, "dataset_changed")
    assert api.storage.objects == files  # the new file was removed again
    assert api.db.state.usage[api.owner][1] == used  # given back
    assert len(api.db.state.versions) == 1


def test_a_storage_failure_removes_nothing_of_version_1_and_gives_the_upload_back(
    api: Api,
) -> None:
    dataset_id = api.uploaded(SMALL)
    before = snapshot(api)
    used = api.db.state.usage[api.owner][1]
    api.storage.fail_upload_on = api.storage.upload_calls + 1
    response = post(api, dataset_id, "apply", suggested_body(api, dataset_id))
    assert_error_shape(response, 503, "service_unavailable")
    assert snapshot(api) == before
    assert api.db.state.usage[api.owner][1] == used


def test_a_database_failure_removes_the_new_file_and_gives_the_upload_back(api: Api) -> None:
    dataset_id = api.uploaded(SMALL)
    body = suggested_body(api, dataset_id)
    before = snapshot(api)
    used = api.db.state.usage[api.owner][1]
    api.db.fail_with_operational_error(repo._INSERT_PREPARED_VERSION_SQL)
    response = post(api, dataset_id, "apply", body)
    assert_error_shape(response, 503, "service_unavailable")
    assert snapshot(api) == before
    assert api.db.state.usage[api.owner][1] == used


def test_a_dataset_deleted_meanwhile_is_404_and_leaves_no_file(api: Api) -> None:
    dataset_id = api.uploaded(SMALL)
    body = suggested_body(api, dataset_id)

    def deleted_meanwhile(state: Any) -> None:
        state.datasets[dataset_id]["status"] = "processing"

    api.db.before[repo._LOCK_CURRENT_SQL] = deleted_meanwhile
    files = dict(api.storage.objects)
    response = post(api, dataset_id, "apply", body)
    assert_error_shape(response, 404, "not_found")
    assert api.storage.objects == files


def test_apply_counts_one_upload_and_is_refused_at_the_limit(build_api: ApiFactory) -> None:
    api = build_api(daily_uploads=2)
    dataset_id = api.uploaded(SMALL)
    body = suggested_body(api, dataset_id)
    assert post(api, dataset_id, "preview", body).status_code == 200  # previews are free
    assert api.db.state.usage[api.owner][1] == 1
    assert post(api, dataset_id, "apply", body).status_code == 201
    assert api.db.state.usage[api.owner][1] == 2
    versions = len(api.db.state.versions)
    v2 = current(api, dataset_id)["id"]
    again = {"base_version_id": str(v2), "steps": [{"operation": "remove_exact_duplicates"}]}
    error = assert_error_shape(post(api, dataset_id, "apply", again), 429, "daily_limit")
    assert "counts as an upload" in error["message"]
    assert len(api.db.state.versions) == versions


def test_a_busy_server_is_503_and_gives_the_upload_back(build_api: ApiFactory) -> None:
    api = build_api(parse_wait_s=0.01)
    dataset_id = api.uploaded(SMALL)
    body = suggested_body(api, dataset_id)
    used = api.db.state.usage[api.owner][1]
    assert pipeline._parse_slot.acquire(timeout=1)
    try:
        response = post(api, dataset_id, "apply", body)
        error = assert_error_shape(response, 503, "service_unavailable")
        assert response.headers["Retry-After"] == "10"
        assert "being processed" in error["message"]
        preview = post(api, dataset_id, "preview", body)
        assert_error_shape(preview, 503, "service_unavailable")
    finally:
        pipeline._parse_slot.release()
    assert api.db.state.usage[api.owner][1] == used


# ----- who may prepare -----


@pytest.mark.parametrize("action", ["suggestions", "preview", "apply"])
def test_guests_are_403_everywhere(api: Api, action: str) -> None:
    dataset_id = api.uploaded(SMALL)
    api.db.mark_demo(dataset_id)
    guest = api.auth(guest=True)
    if action == "suggestions":
        response = api.client.get(url(dataset_id, action), headers=guest)
    else:
        body = {
            "base_version_id": str(uuid.uuid4()),
            "steps": [{"operation": "remove_exact_duplicates"}],
        }
        response = api.client.post(url(dataset_id, action), json=body, headers=guest)
    assert_error_shape(response, 403, "guest_not_allowed")


@pytest.mark.parametrize("action", ["suggestions", "preview", "apply"])
def test_the_demo_and_other_users_datasets_are_404(api: Api, action: str) -> None:
    mine = api.uploaded(SMALL)
    demo = api.uploaded(SMALL)
    api.db.mark_demo(demo)
    before = snapshot(api)
    cases = [
        (mine, api.stranger),
        (demo, api.stranger),
        (demo, api.owner),
        (uuid.uuid4(), api.owner),
    ]
    for dataset_id, user in cases:
        headers = api.auth(user)
        if action == "suggestions":
            response = api.client.get(url(dataset_id, action), headers=headers)
        else:
            version = api.db.state.datasets.get(dataset_id, {}).get("current_version_id")
            body = {
                "base_version_id": str(version or uuid.uuid4()),
                "steps": [{"operation": "remove_exact_duplicates"}],
            }
            response = api.client.post(url(dataset_id, action), json=body, headers=headers)
        assert_error_shape(response, 404, "not_found")
    assert snapshot(api) == before


# ----- request size -----


def largest_valid_body() -> bytes:
    wide = "\U0001f600"  # outside the BMP: a 12-byte escape in ASCII-only JSON
    names = [f"{i:03d}" + wide * (MAX_NAME - 3) for i in range(MAX_STEP_COLUMNS)]
    mapping = [
        {"from_value": f"{i:03d}" + wide * (MAX_FROM_VALUE - 3), "to_value": wide * MAX_NAME}
        for i in range(MAX_MERGES)
    ]
    steps = [
        {"operation": "merge_category_variants", "column": names[0], "mapping": mapping},
        {"operation": "trim_and_normalise_text", "columns": names, "case": "title"},
        {"operation": "convert_to_numeric", "columns": names},
        {"operation": "remove_exact_duplicates", "columns": names},
        {"operation": "drop_rows_with_missing", "columns": names},
    ]
    # The other steps a request takes: constant fills, the longest fill (column and value).
    steps += [
        {
            "operation": "fill_missing",
            "column": name,
            "method": "constant",
            "value": wide * MAX_CONSTANT + ZERO_WIDTH * MAX_CONSTANT,  # 200 kept once cleaned
        }
        for name in names[: MAX_STEPS - len(steps)]
    ]
    assert len(steps) == MAX_STEPS
    return json.dumps({"base_version_id": str(uuid.uuid4()), "steps": steps}).encode()


def test_the_largest_valid_body_fits_under_the_cap(api: Api) -> None:
    body = largest_valid_body()
    assert len(body) < MAX_PREPARE_BODY
    dataset_id = api.uploaded(SMALL)
    response = api.client.post(
        url(dataset_id, "preview"), content=body, headers={**api.auth(api.owner), **JSON_TYPE}
    )
    assert_error_shape(response, 409, "dataset_changed")  # parsed: only the base is unknown


@pytest.mark.parametrize("action", ["preview", "apply"])
def test_an_oversized_body_is_413_before_parsing(api: Api, action: str) -> None:
    body = b'{"steps": "' + b"x" * MAX_PREPARE_BODY + b'"}'
    response = api.client.post(
        url(uuid.uuid4(), action), content=body, headers={**api.auth(api.owner), **JSON_TYPE}
    )
    assert_error_shape(response, 413, "file_too_large")
    no_token = api.client.post(url(uuid.uuid4(), action), content=body, headers=JSON_TYPE)
    assert_error_shape(no_token, 401, "unauthorized")


# ----- the messy demo file end to end -----


def test_cleaning_the_messy_file_makes_version_2_without_duplicates_or_variants(api: Api) -> None:
    dataset_id = api.uploaded(MESSY, "demo_retail_messy.csv")
    original = {k: hashlib.sha256(v).hexdigest() for k, v in api.storage.objects.items()}
    response = post(api, dataset_id, "apply", suggested_body(api, dataset_id))
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["version_no"] == 2
    assert body["profile"]["row_count"] == 19_883
    assert body["profile"]["duplicate_rows"] == 0
    codes = {(w["code"], w["column"]) for w in body["profile"]["warnings"]}
    assert ("category_variants", "category") not in codes
    assert ("duplicate_rows", None) not in codes
    for key, digest in original.items():
        assert hashlib.sha256(api.storage.objects[key]).hexdigest() == digest


def test_unexpected_errors_after_the_file_is_stored_still_remove_it(api: Api) -> None:
    dataset_id = api.uploaded(SMALL)
    body = suggested_body(api, dataset_id)
    files = dict(api.storage.objects)
    api.db.fail_on[repo._INSERT_PREPARED_COLUMN_SQL] = lambda: psycopg.errors.UniqueViolation("x")
    response = post(api, dataset_id, "apply", body)
    assert response.status_code >= 500
    assert api.storage.objects == files
    assert len(api.db.state.versions) == 1


def _at_the_version_commit(api: Api, flag: str) -> None:
    def switch(_state: Any) -> None:
        setattr(api.db, flag, True)

    api.db.before[repo._SWITCH_CURRENT_SQL] = switch


def test_a_lost_commit_acknowledgement_keeps_the_file_and_the_count(api: Api) -> None:
    """The commit landed: the file must stay, or the current version would lose it."""
    dataset_id = api.uploaded(SMALL)
    body = suggested_body(api, dataset_id)
    _at_the_version_commit(api, "lose_commit_ack")
    used = api.db.state.usage[api.owner][1]
    files = len(api.storage.objects)
    response = post(api, dataset_id, "apply", body)
    error = assert_error_shape(response, 503, "service_unavailable")
    assert "may have been saved" in error["message"]
    v2 = current(api, dataset_id)
    assert v2["version_no"] == 2
    assert v2["parquet_path"] in api.storage.objects
    assert len(api.storage.objects) == files + 1
    assert api.db.state.usage[api.owner][1] == used + 1  # a version was made: counted


def test_a_failed_commit_removes_the_file_and_gives_the_upload_back(api: Api) -> None:
    dataset_id = api.uploaded(SMALL)
    body = suggested_body(api, dataset_id)
    _at_the_version_commit(api, "fail_commit")
    before = snapshot(api)
    used = api.db.state.usage[api.owner][1]
    response = post(api, dataset_id, "apply", body)
    assert_error_shape(response, 503, "service_unavailable")
    assert snapshot(api) == before
    assert api.db.state.usage[api.owner][1] == used


@pytest.mark.parametrize("retry_after", [None, 7])
def test_one_preparation_request_per_user_at_a_time(
    build_api: ApiFactory, retry_after: int | None
) -> None:
    """A user cannot hold the shared parse slot with parallel requests (security review M1).
    Its Retry-After is PARSE_RETRY_AFTER_S (default 10)."""
    import app.api.prepare as prepare

    extra = {} if retry_after is None else {"parse_retry_after_s": retry_after}
    api = build_api(parse_wait_s=5.0, **extra)
    expected = str(retry_after or 10)
    dataset_id = api.uploaded(SMALL)
    body = suggested_body(api, dataset_id)
    assert pipeline._parse_slot.acquire(timeout=1)
    results: list[int] = []
    first = threading.Thread(
        target=lambda: results.append(post(api, dataset_id, "preview", body).status_code)
    )
    try:
        first.start()
        deadline = time.monotonic() + 5
        while api.owner not in prepare._busy_users and time.monotonic() < deadline:
            time.sleep(0.01)
        for action in ("preview", "apply"):
            response = post(api, dataset_id, action, body)
            error = assert_error_shape(response, 503, "service_unavailable")
            assert "previous request" in error["message"]
            assert response.headers["Retry-After"] == expected
        other = api.client.get(url(uuid.uuid4(), "suggestions"), headers=api.auth(api.stranger))
        assert_error_shape(other, 404, "not_found")  # another user is not held up
    finally:
        pipeline._parse_slot.release()
    first.join(timeout=20)
    assert results == [200]
    assert api.owner not in prepare._busy_users
    assert api.db.state.usage[api.owner][1] == 1  # the refused apply counted nothing


@pytest.mark.parametrize("action", ["preview", "apply"])
def test_a_chunked_body_over_the_cap_is_cut_off(api: Api, action: str) -> None:
    def body() -> Iterator[bytes]:
        yield b'{"steps": "'
        for _ in range(3):
            yield b"a" * (MAX_PREPARE_BODY // 2)  # no Content-Length

    response = api.client.post(
        url(uuid.uuid4(), action), content=body(), headers={**api.auth(api.owner), **JSON_TYPE}
    )
    assert_error_shape(response, 413, "file_too_large")


def test_an_unexpected_error_gives_the_upload_back(api: Api) -> None:
    dataset_id = api.uploaded(SMALL)
    body = suggested_body(api, dataset_id)
    used = api.db.state.usage[api.owner][1]
    api.db.fail_on[repo._NEXT_VERSION_NO_SQL] = lambda: RuntimeError("unexpected")
    response = post(api, dataset_id, "apply", body)
    assert_error_shape(response, 500, "internal_error")
    assert api.db.state.usage[api.owner][1] == used
    assert len(api.db.state.versions) == 1


def test_removing_rows_by_identifier_keeps_rows_without_one(api: Api) -> None:
    content = b"ticket_id,amount\nT1,1\nT1,2\n,3\n,4\nT2,5\n"
    dataset_id = api.uploaded(content)
    version = str(current(api, dataset_id)["id"])
    step = {"operation": "remove_exact_duplicates", "columns": ["ticket_id"]}
    response = post(api, dataset_id, "preview", {"base_version_id": version, "steps": [step]})
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["rows_before"], body["rows_after"]) == (5, 4)  # only the repeated T1
    assert [x["row_number"] for x in body["steps"][0]["examples"]] == [2]


def test_the_suggested_steps_can_always_be_sent_back(api: Api) -> None:
    """At most one duplicate step by identifier, and no more steps than a request takes."""
    header = ",".join([f"c{i}" for i in range(19)] + ["order_id", "ticket_id", "amount"])
    lines = [header]
    for j in range(120):
        spelling = "Home" if j % 3 else "home"
        cells = [spelling] * 19 + [f"O{j}", f"T{j}", "$1"]
        lines.append(",".join(cells))
    lines.append(",".join(["Home"] * 19 + ["O1", "T1", "$2"]))  # repeats both ids
    lines.append(lines[1])  # an exact copy
    dataset_id = api.uploaded("\n".join(lines).encode())
    api.client.patch(
        f"/api/datasets/{dataset_id}/columns",
        json={
            "columns": [
                {"column_name": "order_id", "confirmed_role": "identifier"},
                {"column_name": "ticket_id", "confirmed_role": "identifier"},
            ]
        },
        headers=api.auth(api.owner),
    )
    body = suggested_body(api, dataset_id, all_steps=True)
    operations = [s["operation"] for s in body["steps"]]
    assert operations.count("remove_exact_duplicates") == 2  # full rows, and one identifier
    assert len(body["steps"]) <= 20
    selected = suggested_body(api, dataset_id)
    response = post(api, dataset_id, "preview", selected)
    assert response.status_code == 200, response.text


# ----- fill_missing, drop_rows_with_missing, parse_dates -----

# Products with a category on most rows; P1 and P2 each have one row without it, and one row
# has no date.
PRODUCTS = (
    b"order_id,day,product_id,category,amount\n"
    b"1,2026-01-01,P1,Toys,10.00\n"
    b"2,2026-01-02,P1,Toys,20.00\n"
    b"3,2026-01-03,P1,,30.00\n"
    b"4,2026-01-04,P2,Food,40.00\n"
    b"5,2026-01-05,P2,Food,50.00\n"
    b"6,,P2,,60.00\n"
    b"7,2026-01-07,P3,Toys,70.00\n"
    b"8,2026-01-08,P3,Toys,80.00\n"
)
_ROLES = [
    {"column_name": "product_id", "confirmed_role": "identifier"},
    {"column_name": "amount", "confirmed_role": "revenue"},
]


def _products(api: Api) -> uuid.UUID:
    dataset_id = api.uploaded(PRODUCTS)
    response = api.client.patch(
        f"/api/datasets/{dataset_id}/columns",
        json={"columns": _ROLES},
        headers=api.auth(api.owner),
    )
    assert response.status_code == 200, response.text
    return dataset_id


def test_fill_and_drop_are_suggested_with_counts_and_display_strings(api: Api) -> None:
    dataset_id = _products(api)
    steps = suggestions(api, dataset_id)["steps"]
    assert [(s["step"]["operation"], s["selected"]) for s in steps] == [
        ("fill_missing", True),
        ("drop_rows_with_missing", False),
    ]
    fill, drop = steps
    assert fill["step"] == {
        "operation": "fill_missing",
        "column": "category",
        "method": "lookup",
        "key_column": "product_id",
        "value": None,
    }
    assert (fill["fill"]["filled_values"], fill["fill"]["invented_values"]) == (2, 0)
    mode = next(o for o in fill["fill_options"] if o["step"]["method"] == "mode")
    assert (mode["fill"]["invented_values"], mode["fill"]["fill_display"]) == (2, "Toys")
    assert drop["step"] == {"operation": "drop_rows_with_missing", "columns": ["day"]}
    assert drop["rows"] == 1
    assert drop["drop"]["sales_removed_display"] == "$60.00"
    assert drop["drop"]["sales_share_display"] == "16.7%"


def test_preview_measures_the_drop_after_the_fills(api: Api) -> None:
    dataset_id = _products(api)
    version = str(current(api, dataset_id)["id"])
    steps = [
        {"operation": "drop_rows_with_missing", "columns": ["category"]},
        {
            "operation": "fill_missing",
            "column": "category",
            "method": "lookup",
            "key_column": "product_id",
        },
    ]
    response = post(api, dataset_id, "preview", {"base_version_id": version, "steps": steps})
    assert response.status_code == 200, response.text
    body = response.json()
    assert [s["operation"] for s in body["steps"]] == ["fill_missing", "drop_rows_with_missing"]
    assert (body["rows_before"], body["rows_after"]) == (8, 8)  # every blank was filled
    assert body["steps"][1]["drop"]["sales_removed_display"] == "$0.00"


def test_a_cleaned_version_2_gets_a_version_3_and_keeps_both(api: Api) -> None:
    dataset_id = _products(api)
    v1 = dict(current(api, dataset_id))
    first = post(
        api,
        dataset_id,
        "apply",
        {
            "base_version_id": str(v1["id"]),
            "steps": [
                {"operation": "trim_and_normalise_text", "columns": ["category"], "case": "upper"}
            ],
        },
    )
    assert first.status_code == 201, first.text
    v2 = dict(current(api, dataset_id))
    uploads = api.db.state.usage[api.owner][1]
    second = post(api, dataset_id, "apply", suggested_body(api, dataset_id))
    assert second.status_code == 201, second.text
    body = second.json()
    assert (body["version_no"], body["parent_version_id"]) == (3, str(v2["id"]))
    assert api.db.state.usage[api.owner][1] == uploads + 1  # one daily upload
    assert api.db.state.versions[v1["id"]] == v1
    assert api.db.state.versions[v2["id"]] == v2
    v3 = current(api, dataset_id)
    stored = v3["prep_steps_json"][0]["effect"]["fill"]
    assert stored["filled_values"] == 2
    assert "fill_value" not in stored and "fill_display" not in stored  # no data values
    frame = read_parquet_frame(api.storage.objects[v3["parquet_path"]])
    assert frame["category"].tolist() == ["TOYS"] * 3 + ["FOOD"] * 3 + ["TOYS"] * 2
    roles = {
        c["column_name"]: c["confirmed_role"]
        for c in api.db.state.columns
        if c["dataset_version_id"] == v3["id"]
    }
    assert roles["product_id"] == "identifier"


def test_steps_that_change_nothing_are_422_and_count_nothing(api: Api) -> None:
    dataset_id = _products(api)
    version = str(current(api, dataset_id)["id"])
    uploads = api.db.state.usage[api.owner][1]
    before = snapshot(api)
    body = {
        "base_version_id": version,
        "steps": [{"operation": "trim_and_normalise_text", "columns": ["category"]}],
    }
    preview = post(api, dataset_id, "preview", body)
    assert preview.status_code == 200  # the preview shows the zero counts
    error = assert_error_shape(post(api, dataset_id, "apply", body), 422, "invalid_parameters")
    assert error["message"] == (
        "These steps change nothing in this version, so no new version was made."
    )
    assert api.db.state.usage[api.owner][1] == uploads
    assert snapshot(api) == before


def test_a_drop_that_leaves_no_rows_is_422_and_counts_nothing(api: Api) -> None:
    dataset_id = api.uploaded(b"a,b\n1,\n2,\n3,\n")
    version = str(current(api, dataset_id)["id"])
    uploads = api.db.state.usage[api.owner][1]
    before = snapshot(api)
    body = {
        "base_version_id": version,
        "steps": [{"operation": "drop_rows_with_missing", "columns": ["b"]}],
    }
    for action in ("preview", "apply"):
        error = assert_error_shape(post(api, dataset_id, action, body), 422, "invalid_parameters")
        assert "leave no rows" in error["message"]
    assert api.db.state.usage[api.owner][1] == uploads
    assert snapshot(api) == before  # no file, no version


AMBIGUOUS = b"day,amount\n03/04/2026,1\n05/06/2026,2\nsoon,3\n07/08/2026,4\n09/10/2026,5\n"


def test_ambiguous_dates_need_the_users_order(api: Api) -> None:
    dataset_id = api.uploaded(AMBIGUOUS)
    version = str(current(api, dataset_id)["id"])
    parse = next(
        s for s in suggestions(api, dataset_id)["steps"] if s["step"]["operation"] == "parse_dates"
    )
    assert parse["selected"] is False
    assert parse["step"] == {"operation": "parse_dates", "column": "day", "order": None}
    reading = parse["dates"]["readings"][0]
    assert (reading["value"], reading["day_first_display"], reading["month_first_display"]) == (
        "03/04/2026",
        "Apr 3, 2026",
        "Mar 4, 2026",
    )
    unchosen = {"base_version_id": version, "steps": [parse["step"]]}
    for action in ("preview", "apply"):
        error = assert_error_shape(
            post(api, dataset_id, action, unchosen), 422, "invalid_parameters"
        )
        assert "day/month order" in error["message"]
    chosen = {**unchosen, "steps": [{**parse["step"], "order": "day_first"}]}
    preview = post(api, dataset_id, "preview", chosen)
    assert preview.status_code == 200, preview.text
    assert preview.json()["failed_values"] == 1  # "soon" becomes empty
    assert preview.json()["type_changes"] == [
        {"column": "day", "before": "string", "after": "date"}
    ]


@pytest.mark.parametrize(
    "step",
    [
        {"operation": "fill_missing", "column": "day", "method": "mode"},  # a date
        {"operation": "fill_missing", "column": "product_id", "method": "constant", "value": "P9"},
        {"operation": "fill_missing", "column": "amount", "method": "lookup", "key_column": "day"},
        {"operation": "fill_missing", "column": "category", "method": "median"},
        {"operation": "parse_dates", "column": "amount"},
        {
            "operation": "fill_missing",
            "column": "amount",
            "method": "constant",
            "value": "=cmd|secret",
        },
    ],
)
def test_fills_and_parses_that_do_not_fit_are_422(api: Api, step: dict[str, Any]) -> None:
    dataset_id = _products(api)
    version = str(current(api, dataset_id)["id"])
    for action in ("preview", "apply"):
        body = {"base_version_id": version, "steps": [step]}
        error = assert_error_shape(post(api, dataset_id, action, body), 422, "invalid_parameters")
        assert "Toys" not in error["message"]
        assert "secret" not in error["message"]  # a typed constant is never echoed
