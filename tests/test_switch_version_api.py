"""PATCH /api/datasets/{id}: make another ready version current (TD-077), through TestClient
with the fake database and Storage. The real row lock is tested in
tests/test_db_switch_version.py."""

from __future__ import annotations

import uuid
from typing import Any

from app.db.repositories import datasets as repo
from tests.conftest import assert_error_shape
from tests.test_datasets_api import Api, ApiFactory, strict_json
from tests.test_datasets_api import api as api  # noqa: F401 - fixture
from tests.test_datasets_api import build_api as build_api  # noqa: F401 - fixture
from tests.test_prepare_api import SMALL, post, snapshot, suggested_body

UPPER_CATEGORY = {"operation": "trim_and_normalise_text", "columns": ["category"], "case": "upper"}
CATEGORY_ROLE = {"columns": [{"column_name": "category", "confirmed_role": "category"}]}


def switch(
    api: Api,
    dataset_id: uuid.UUID,
    version_id: Any,
    expected_id: Any,
    *,
    user: uuid.UUID | None = None,
    guest: bool = False,
) -> Any:
    body = {"current_version_id": str(version_id), "expected_version_id": str(expected_id)}
    return api.client.patch(
        f"/api/datasets/{dataset_id}", json=body, headers=api.auth(user or api.owner, guest=guest)
    )


def profile(api: Api, dataset_id: uuid.UUID) -> dict[str, Any]:
    response = api.client.get(f"/api/datasets/{dataset_id}/profile", headers=api.auth(api.owner))
    assert response.status_code == 200, response.text
    body: dict[str, Any] = strict_json(response.text)
    return body


def two_versions(api: Api) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """A dataset with version 1 (as uploaded) and version 2 (cleaned, current)."""
    dataset_id = api.uploaded(SMALL)
    v1 = api.db.state.datasets[dataset_id]["current_version_id"]
    response = post(api, dataset_id, "apply", suggested_body(api, dataset_id))
    assert response.status_code == 201, response.text
    return dataset_id, v1, uuid.UUID(response.json()["version_id"])


def role_of(body: dict[str, Any], column: str) -> Any:
    return next(c["confirmed_role"] for c in body["columns"] if c["column_name"] == column)


# ----- switching -----


def test_switching_back_returns_the_earlier_versions_profile(api: Api) -> None:
    dataset_id, v1, v2 = two_versions(api)
    before = profile(api, dataset_id)
    assert (before["version_id"], before["version_no"]) == (str(v2), 2)
    response = switch(api, dataset_id, v1, v2)
    assert response.status_code == 200, response.text
    body = strict_json(response.text)
    assert (body["dataset_id"], body["version_id"], body["version_no"]) == (
        str(dataset_id),
        str(v1),
        1,
    )
    assert body["profile"]["row_count"] == api.db.state.versions[v1]["row_count"]
    assert body == profile(api, dataset_id)  # the same form as GET profile
    # And forward again.
    again = switch(api, dataset_id, v2, v1)
    assert again.status_code == 200 and strict_json(again.text) == before


def test_nothing_is_copied_deleted_or_counted(build_api: ApiFactory) -> None:
    api = build_api(daily_uploads=2)
    dataset_id, v1, v2 = two_versions(api)  # both uploads of the day are used
    versions, columns, files = (
        dict(api.db.state.versions),
        list(api.db.state.columns),
        dict(api.storage.objects),
    )
    used = api.db.state.usage[api.owner]
    assert switch(api, dataset_id, v1, v2).status_code == 200  # works at the daily limit
    assert api.db.state.usage[api.owner] == used
    assert api.db.state.versions == versions
    assert api.db.state.columns == columns
    assert api.storage.objects == files


def test_the_version_already_current_changes_nothing(api: Api) -> None:
    dataset_id, v1, v2 = two_versions(api)
    before = snapshot(api)
    api.db.statements.clear()
    for expected in (v2, v1):  # a stale expected version too: a retried request succeeds
        response = switch(api, dataset_id, v2, expected)
        assert response.status_code == 200, response.text
        assert response.json()["version_id"] == str(v2)
    assert snapshot(api) == before
    assert repo._SWITCH_CURRENT_SQL not in api.db.statements


def test_a_stale_expected_version_is_409_and_changes_nothing(api: Api) -> None:
    dataset_id, v1, v2 = two_versions(api)
    before = snapshot(api)
    response = switch(api, dataset_id, v1, uuid.uuid4())
    body = assert_error_shape(response, 409, "dataset_changed")
    assert "another window" in body["message"]
    assert snapshot(api) == before


def test_a_change_meanwhile_is_409(api: Api) -> None:
    """Another instance applied or switched just before the lock: the user's view is stale."""
    dataset_id, v1, v2 = two_versions(api)
    other = uuid.uuid4()

    def changed_meanwhile(state: Any) -> None:
        state.datasets[dataset_id]["current_version_id"] = other

    api.db.before[repo._LOCK_CURRENT_SQL] = changed_meanwhile
    assert_error_shape(switch(api, dataset_id, v1, v2), 409, "dataset_changed")
    assert api.db.state.datasets[dataset_id]["current_version_id"] != v1


def test_a_database_failure_is_503_and_changes_nothing(api: Api) -> None:
    dataset_id, v1, v2 = two_versions(api)
    before = snapshot(api)
    api.db.fail_with_operational_error(repo._SWITCH_CURRENT_SQL)
    assert_error_shape(switch(api, dataset_id, v1, v2), 503, "service_unavailable")
    assert snapshot(api) == before


# ----- who and which version -----


def test_versions_that_are_not_a_ready_version_of_this_dataset_are_404(api: Api) -> None:
    dataset_id, _v1, v2 = two_versions(api)
    my_other = api.uploaded(SMALL)
    stranger_upload = api.upload(SMALL, user=api.stranger)
    assert stranger_upload.status_code == 201
    pending = uuid.uuid4()
    api.db.state.versions[pending] = {
        **api.db.state.versions[v2],
        "id": pending,
        "version_no": 3,
        "status": "processing",
    }
    before = snapshot(api)
    targets = [
        api.db.state.datasets[my_other]["current_version_id"],  # my other dataset's version
        uuid.UUID(stranger_upload.json()["version_id"]),  # another user's version
        uuid.uuid4(),  # no such version
        pending,  # not ready
    ]
    bodies = [
        assert_error_shape(switch(api, dataset_id, target, v2), 404, "not_found")
        for target in targets
    ]
    assert len({b["message"] for b in bodies}) == 1
    assert snapshot(api) == before


def test_another_users_dataset_and_the_demo_are_404(api: Api) -> None:
    mine, v1, v2 = two_versions(api)
    demo, d1, d2 = two_versions(api)
    api.db.mark_demo(demo)
    before = snapshot(api)
    cases = [
        (mine, v1, v2, api.stranger),
        (demo, d1, d2, api.stranger),
        (demo, d1, d2, api.owner),
        (uuid.uuid4(), v1, v2, api.owner),
    ]
    for dataset_id, target, expected, user in cases:
        assert_error_shape(switch(api, dataset_id, target, expected, user=user), 404, "not_found")
    assert snapshot(api) == before


def test_guests_are_403_even_for_a_missing_dataset(api: Api) -> None:
    dataset_id, v1, v2 = two_versions(api)
    for target in (dataset_id, uuid.uuid4()):
        response = switch(api, target, v1, v2, guest=True)
        assert_error_shape(response, 403, "guest_not_allowed")
    assert api.db.state.datasets[dataset_id]["current_version_id"] == v2


def test_bad_and_oversized_bodies_are_refused(api: Api) -> None:
    dataset_id, v1, v2 = two_versions(api)
    url, headers = f"/api/datasets/{dataset_id}", api.auth(api.owner)
    for body in (
        {"current_version_id": str(v1)},
        {"current_version_id": str(v1), "expected_version_id": str(v2), "name": "x"},
        {"current_version_id": "1", "expected_version_id": str(v2)},
    ):
        assert_error_shape(
            api.client.patch(url, json=body, headers=headers), 422, "invalid_parameters"
        )
    big = {"current_version_id": str(v1), "expected_version_id": str(v2), "pad": "x" * 5000}
    assert_error_shape(api.client.patch(url, json=big, headers=headers), 413, "file_too_large")
    assert api.db.state.datasets[dataset_id]["current_version_id"] == v2


# ----- column memory and preparing after a switch -----


def test_roles_stay_with_their_version(api: Api) -> None:
    """Roles confirmed only on version 2 are not copied to version 1; edits after the switch go
    to version 1, and version 2 keeps its own."""
    dataset_id, v1, v2 = two_versions(api)
    columns_url = f"/api/datasets/{dataset_id}/columns"
    assert (
        api.client.patch(columns_url, json=CATEGORY_ROLE, headers=api.auth(api.owner)).status_code
        == 200
    )
    on_v1 = strict_json(switch(api, dataset_id, v1, v2).text)
    assert role_of(on_v1, "category") is None
    unit = {"columns": [{"column_name": "amount", "unit": "CAD"}]}
    assert api.client.patch(columns_url, json=unit, headers=api.auth(api.owner)).status_code == 200
    back = strict_json(switch(api, dataset_id, v2, v1).text)
    assert role_of(back, "category") == "category"
    assert next(c["unit"] for c in back["columns"] if c["column_name"] == "amount") is None


def test_cleaning_after_switching_back_gives_the_next_number_and_the_real_parent(api: Api) -> None:
    dataset_id, v1, v2 = two_versions(api)
    assert (
        api.client.patch(
            f"/api/datasets/{dataset_id}/columns", json=CATEGORY_ROLE, headers=api.auth(api.owner)
        ).status_code
        == 200
    )  # on version 2 only
    old_preview = {"base_version_id": str(v2), "steps": [UPPER_CATEGORY]}  # chosen on version 2
    assert switch(api, dataset_id, v1, v2).status_code == 200
    for action in ("preview", "apply"):
        assert_error_shape(post(api, dataset_id, action, old_preview), 409, "dataset_changed")
    body = suggested_body(api, dataset_id)
    assert body["base_version_id"] == str(v1)
    preview = post(api, dataset_id, "preview", body)
    assert preview.status_code == 200, preview.text
    assert (preview.json()["base_version_no"], preview.json()["next_version_no"]) == (1, 3)
    applied = post(api, dataset_id, "apply", body)
    assert applied.status_code == 201, applied.text
    out = applied.json()
    assert (out["version_no"], out["parent_version_id"]) == (3, str(v1))
    assert role_of(out, "category") is None  # carried from version 1, its real parent
    assert api.db.state.versions[uuid.UUID(out["version_id"])]["parent_version_id"] == v1
    assert profile(api, dataset_id)["version_no"] == 3


def test_the_preview_shows_the_next_number_without_a_switch(api: Api) -> None:
    dataset_id = api.uploaded(SMALL)
    preview = post(api, dataset_id, "preview", suggested_body(api, dataset_id))
    assert preview.status_code == 200, preview.text
    assert (preview.json()["base_version_no"], preview.json()["next_version_no"]) == (1, 2)


def test_a_database_failure_reading_the_next_number_is_503_and_writes_nothing(api: Api) -> None:
    dataset_id = api.uploaded(SMALL)
    body = suggested_body(api, dataset_id)
    before = snapshot(api)
    api.db.fail_with_operational_error(repo._NEXT_OWN_VERSION_NO_SQL)
    assert_error_shape(post(api, dataset_id, "preview", body), 503, "service_unavailable")
    assert snapshot(api) == before


def test_a_dataset_deleted_while_the_preview_ran_is_404(api: Api) -> None:
    dataset_id = api.uploaded(SMALL)
    body = suggested_body(api, dataset_id)

    def deleted_meanwhile(state: Any) -> None:
        state.datasets[dataset_id]["user_id"] = uuid.uuid4()

    api.db.before[repo._NEXT_OWN_VERSION_NO_SQL] = deleted_meanwhile
    assert_error_shape(post(api, dataset_id, "preview", body), 404, "not_found")


def test_the_switch_body_cap_applies_only_on_this_route(api: Api) -> None:
    dataset_id, v1, v2 = two_versions(api)
    big = {"current_version_id": str(v1), "expected_version_id": str(v2), "pad": "x" * 5000}
    # Without a token the request is refused before any of its body is read
    # (app/upload_limit.py), like every capped route.
    response = api.client.patch(f"/api/datasets/{dataset_id}", json=big)
    assert_error_shape(response, 401, "unauthorized")
    # The columns route keeps its own, larger cap: a 5 KB description edit is read (and refused
    # by its own 500-character rule, not by this cap).
    long_edit = {"columns": [{"column_name": "category", "description": "y" * 5000}]}
    columns = api.client.patch(
        f"/api/datasets/{dataset_id}/columns", json=long_edit, headers=api.auth(api.owner)
    )
    assert_error_shape(columns, 422, "invalid_parameters")
