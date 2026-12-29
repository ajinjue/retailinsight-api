"""Per-user request limits and daily row caps on /api (TD-019, security review step 7.4 B-M3).

The buckets' clock is frozen (no refill) unless a test moves it; the database is FakeDatasetDb.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from app.ratelimit import Bucket, RateLimits, TokenBuckets
from tests.conftest import FakeClock, assert_error_shape
from tests.test_analyze_api import TOTAL_SALES, analyze
from tests.test_conversations_api import Qa, QaFactory
from tests.test_conversations_api import build_qa as build_qa  # noqa: F401 - fixture


def frozen(qa: Qa) -> FakeClock:
    clock = FakeClock()
    app: Any = qa.client.app
    app.state.rate_limits = RateLimits(app.state.settings, clock=clock)
    return clock


# ----- the bucket -----


def test_a_bucket_allows_its_burst_then_refills_at_its_rate() -> None:
    clock = FakeClock()
    buckets = TokenBuckets(clock)
    bucket = Bucket(burst=3, per_minute=30)  # one token every 2 s
    assert [buckets.take(("general", "u"), bucket) for _ in range(3)] == [None] * 3
    assert buckets.take(("general", "u"), bucket) == 2
    assert buckets.take(("general", "other"), bucket) is None  # each user has their own
    clock.advance(2)
    assert buckets.take(("general", "u"), bucket) is None
    assert buckets.take(("general", "u"), bucket) == 2
    clock.advance(3600)
    assert [buckets.take(("general", "u"), bucket) for _ in range(4)] == [None] * 3 + [2]


# ----- the general limit -----


def page_loads(qa: Qa, headers: dict[str, str], dataset: uuid.UUID) -> list[int]:
    """The website's busiest page three times in a row, plus a window re-focus: the dataset
    page (profile, suggestions, preview, profile again from the Columns tab) and /api/me."""
    codes: list[int] = []
    for _ in range(3):
        for path in (
            "/api/me",
            f"/api/datasets/{dataset}/profile",
            f"/api/datasets/{dataset}/prepare/suggestions",
            f"/api/datasets/{dataset}/preview",
            f"/api/datasets/{dataset}/profile",
        ):
            codes.append(qa.client.get(path, headers=headers).status_code)
    for path in ("/api/me", f"/api/datasets/{dataset}/profile", f"/api/datasets/{dataset}/preview"):
        codes.append(qa.client.get(path, headers=headers).status_code)
    return codes


@pytest.mark.parametrize("guest", [False, True])
def test_three_page_loads_in_a_row_are_never_limited(build_qa: QaFactory, guest: bool) -> None:
    qa = build_qa()
    frozen(qa)
    headers = qa.api.auth(qa.api.owner, guest=guest)
    codes = page_loads(qa, headers, qa.dataset_id)
    assert len(codes) == 18 and 429 not in codes


@pytest.mark.parametrize(("guest", "burst"), [(False, 40), (True, 30)])
def test_a_flood_is_429_rate_limited(build_qa: QaFactory, guest: bool, burst: int) -> None:
    qa = build_qa()
    clock = frozen(qa)
    headers = qa.api.auth(qa.api.owner, guest=guest)
    codes = [qa.client.get("/api/me", headers=headers).status_code for _ in range(burst)]
    assert set(codes) == {200}
    refused = qa.client.get("/api/me", headers=headers)
    body = assert_error_shape(refused, 429, "rate_limited")
    retry = 2 if guest else 1  # 30 and 60 a minute
    assert body["retry_after"] == retry and refused.headers["Retry-After"] == str(retry)
    assert refused.headers["cache-control"] == "no-store"
    # Another user is not affected; the same user is served again once a token is back.
    assert qa.client.get("/api/me", headers=qa.api.auth(qa.api.stranger)).status_code == 200
    clock.advance(retry)
    assert qa.client.get("/api/me", headers=headers).status_code == 200


def test_the_log_line_names_no_user(build_qa: QaFactory, caplog: pytest.LogCaptureFixture) -> None:
    qa = build_qa(rate_limit_burst=1)
    frozen(qa)
    headers = qa.api.auth(qa.api.owner)
    qa.client.get("/api/me", headers=headers)
    qa.client.get("/api/me", headers=headers)
    [record] = [r for r in caplog.records if r.getMessage() == "request rate limited"]
    assert record.levelname == "WARNING"
    assert str(qa.api.owner) not in caplog.text


# ----- the stricter limit on routes that create rows -----


@pytest.mark.parametrize(("guest", "burst"), [(False, 10), (True, 5)])
def test_creating_rows_has_a_stricter_limit(build_qa: QaFactory, guest: bool, burst: int) -> None:
    qa = build_qa()
    frozen(qa)
    headers = qa.api.auth(qa.api.owner, guest=guest)
    body = {"dataset_id": str(qa.dataset_id)}
    codes = [
        qa.client.post("/api/conversations", json=body, headers=headers).status_code
        for _ in range(burst)
    ]
    assert 429 not in codes  # created (owner) or 404 (a guest on a dataset not the demo)
    refused = qa.client.post("/api/conversations", json=body, headers=headers)
    assert_error_shape(refused, 429, "rate_limited")
    # Reading is still allowed: only the write bucket is empty.
    assert qa.client.get("/api/me", headers=headers).status_code == 200


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("put", "/api/runs/{id}/feedback"),
        ("post", "/api/insights"),
        ("post", "/api/datasets/{id}/analyze"),
    ],
)
def test_every_route_that_creates_rows_takes_a_write_token(
    build_qa: QaFactory, method: str, path: str
) -> None:
    qa = build_qa(write_limit_burst=1)
    frozen(qa)
    headers = qa.api.auth(qa.api.owner)
    url = path.format(id=uuid.uuid4())
    body: dict[str, Any] = {"rating": "up", "analysis_run_id": str(uuid.uuid4()), **TOTAL_SALES}
    first = getattr(qa.client, method)(url, json=body, headers=headers)
    assert first.status_code != 429
    second = getattr(qa.client, method)(url, json=body, headers=headers)
    assert_error_shape(second, 429, "rate_limited")


# ----- daily caps on created rows, counted from the database -----


def test_new_conversations_stop_at_the_daily_cap(build_qa: QaFactory) -> None:
    qa = build_qa(daily_conversations_registered=3)
    headers = qa.api.auth(qa.api.owner)
    body = {"dataset_id": str(qa.dataset_id)}
    for _ in range(3):
        assert qa.client.post("/api/conversations", json=body, headers=headers).status_code == 201
    refused = qa.client.post("/api/conversations", json=body, headers=headers)
    error = assert_error_shape(refused, 429, "rate_limited")
    assert "new conversations" in error["message"] and "midnight UTC" in error["message"]
    assert 0 < error["retry_after"] <= 86400
    assert len(qa.db.state.conversations) == 3


def test_a_guest_has_a_lower_daily_conversation_cap(build_qa: QaFactory) -> None:
    qa = build_qa(daily_conversations_guest=0)
    refused = qa.client.post(
        "/api/conversations",
        json={"dataset_id": str(qa.dataset_id)},
        headers=qa.api.auth(guest=True),
    )
    assert_error_shape(refused, 429, "rate_limited")


def test_analyses_stop_at_the_daily_cap_before_any_work(build_qa: QaFactory) -> None:
    qa = build_qa(daily_runs_registered=2)
    for _ in range(2):
        assert analyze(qa.api, qa.dataset_id, TOTAL_SALES).status_code == 200
    statements = len(qa.db.statements)
    refused = analyze(qa.api, qa.dataset_id, TOTAL_SALES)
    error = assert_error_shape(refused, 429, "rate_limited")
    assert "new analyses" in error["message"]
    assert len(qa.db.state.runs) == 2
    # Refused on the count, before the dataset was loaded or the tool ran.
    assert not any("dataset_versions" in s for s in qa.db.statements[statements:])


def test_pruning_never_resets_a_bucket_that_is_not_full(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review of the step 7.4 fixes, L1: each bucket is pruned by its own refill time."""
    import app.ratelimit as ratelimit

    monkeypatch.setattr(ratelimit, "PRUNE_ABOVE", 1)
    clock = FakeClock()
    buckets = TokenBuckets(clock)
    writes = Bucket(burst=10, per_minute=10)  # full after 60 s
    general = Bucket(burst=40, per_minute=60)  # full after 40 s
    for _ in range(10):
        assert buckets.take(("write", "u"), writes) is None
    clock.advance(41)  # the write bucket holds about 6.8 tokens, not 10
    assert buckets.take(("general", "other"), general) is None  # over PRUNE_ABOVE: prunes
    results = [buckets.take(("write", "u"), writes) for _ in range(7)]
    assert results[:6] == [None] * 6 and results[6] is not None


def test_an_upload_takes_one_token_not_two(build_qa: QaFactory) -> None:
    """The upload middleware takes the request's token before the body; the route's limit
    then takes none."""
    qa = build_qa(rate_limit_burst=2, rate_limit_per_minute=1)  # the fixture uploads once
    assert qa.api.upload().status_code == 201
    assert_error_shape(qa.api.upload(), 429, "rate_limited")
