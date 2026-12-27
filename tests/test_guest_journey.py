"""The guest journey on the demo and the guest limits (PRD 8.2, 12.2; step 7.1 PR B).

The demo is made the way scripts/seed_demo.py makes it: the demo account uploads the file,
confirms the revenue and discount roles, applies Enrich (date parts, calendar features for
Canada/Ontario, net sales) through the prepare route, and the dataset is flagged. A guest then
lists nothing of their own, previews and profiles the demo, asks (fake Claude), exports, rates,
saves an insight and tidies up, and is refused everything that would change data. The demo's
rows and files are unchanged at the end.

Only external services are faked (tests/fakes.py, tests/ai/fakes.py). The listing of datasets
happens in the browser under RLS and is covered by tests/test_db_demo.py.
"""

from __future__ import annotations

import copy
import uuid
from dataclasses import dataclass
from typing import Any

from tests.conftest import assert_error_shape, make_settings
from tests.test_analyze_api import TOTAL_SALES, analyze
from tests.test_conversations_api import Qa, QaFactory, draft, routed
from tests.test_conversations_api import build_qa as build_qa  # noqa: F401 - fixture
from tests.test_datasets_api import CLEAN_CSV
from tests.test_runs_api import read_csv

SUM = {"metric": "sales_amount", "agg": "sum"}
ENRICH = [
    {"operation": "add_date_parts", "column": "transaction_date"},
    {"operation": "add_calendar_features", "column": "transaction_date"},
    {
        "operation": "add_net_sales",
        "column": "sales_amount",
        "discount_column": "discount_amount",
        "definition": "subtract_discount",
    },
]
GUEST_LIMIT, GLOBAL_LIMIT = 15, 150


@dataclass
class Demo:
    qa: Qa
    account: uuid.UUID
    dataset_id: uuid.UUID
    answer_text: str

    def auth(self, user: uuid.UUID, *, guest: bool = True) -> dict[str, str]:
        return self.qa.api.auth(user, guest=guest)

    def rows(self) -> Any:
        """The demo's dataset row, versions, columns and files (deep copies)."""
        state = self.qa.db.state
        versions = {k: v for k, v in state.versions.items() if v["dataset_id"] == self.dataset_id}
        columns = [c for c in state.columns if c["dataset_version_id"] in versions]
        prefix = f"{self.account}/"
        files = {k: v for k, v in self.qa.api.storage.objects.items() if prefix in k}
        assert files  # the stored originals and Parquet copies
        return copy.deepcopy((state.datasets[self.dataset_id], versions, columns, files))

    def queue_answer(self, count: int = 1) -> None:
        self.qa.claude.responses += [routed(SUM), draft(self.answer_text)] * count

    def ask(
        self, conversation: uuid.UUID, user: uuid.UUID, *, guest: bool = True, **kw: Any
    ) -> Any:
        return self.qa.ask(conversation, user=user, guest=guest, **kw)


def build_demo(build_qa: QaFactory) -> Demo:
    qa = build_qa()
    api, account = qa.api, uuid.uuid4()
    api.db.state.business[account] = ("America/Toronto", "en-CA", "CAD", "Canada", "Ontario")
    uploaded = api.upload(CLEAN_CSV, user=account)
    assert uploaded.status_code == 201, uploaded.text
    dataset_id = uuid.UUID(uploaded.json()["dataset_id"])
    headers = api.auth(account)
    roles = qa.client.patch(
        f"/api/datasets/{dataset_id}/columns",
        json={
            "columns": [
                {"column_name": "sales_amount", "confirmed_role": "revenue"},
                {"column_name": "discount_amount", "confirmed_role": "discount"},
            ]
        },
        headers=headers,
    )
    assert roles.status_code == 200, roles.text
    base = api.db.state.datasets[dataset_id]["current_version_id"]
    applied = qa.client.post(
        f"/api/datasets/{dataset_id}/prepare/apply",
        json={"base_version_id": str(base), "steps": ENRICH},
        headers=headers,
    )
    assert applied.status_code == 201, applied.text
    api.db.mark_demo(dataset_id)
    total = analyze(api, dataset_id, TOTAL_SALES, account).json()["display"]["values"]["value"]
    return Demo(qa, account, dataset_id, f"Total sales were {total}.")


def me(demo: Demo, user: uuid.UUID, *, guest: bool = True) -> dict[str, Any]:
    response = demo.qa.client.get("/api/me", headers=demo.auth(user, guest=guest))
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


# ----- the journey -----


def test_a_guest_uses_the_demo_and_cannot_change_it(build_qa: QaFactory) -> None:
    demo = build_demo(build_qa)
    qa, guest = demo.qa, uuid.uuid4()
    headers = demo.auth(guest)
    before = demo.rows()

    identity = me(demo, guest)
    assert identity["is_anonymous"] is True
    assert identity["usage"] == {
        "questions_used": 0,
        "questions_limit": GUEST_LIMIT,
        "uploads_used": 0,
        "uploads_limit": 0,
    }

    preview = qa.client.get(f"/api/datasets/{demo.dataset_id}/preview", headers=headers)
    assert preview.status_code == 200, preview.text
    assert preview.json()["version_no"] == 2 and preview.json()["row_count"] == 1000
    profile = qa.client.get(f"/api/datasets/{demo.dataset_id}/profile", headers=headers)
    assert profile.status_code == 200, profile.text
    names = [c["column_name"] for c in profile.json()["columns"]]
    assert profile.json()["version_no"] == 2
    assert {"day_of_week", "is_public_holiday", "net_sales"} <= set(names)
    assert "gross_margin" not in names

    conversation = qa.conversation(guest, guest=True, dataset=demo.dataset_id)
    demo.queue_answer()
    answer = demo.ask(conversation, guest)
    assert answer.status_code == 200, answer.text
    assert answer.json()["kind"] == "answer"
    run_id = answer.json()["analysis_run_id"]
    assert me(demo, guest)["usage"]["questions_used"] == 1

    exported = qa.client.get(f"/api/runs/{run_id}/export.csv", headers=headers)
    assert exported.status_code == 200, exported.text
    assert read_csv(exported.content)
    rated = qa.client.put(f"/api/runs/{run_id}/feedback", json={"rating": 1}, headers=headers)
    assert rated.status_code == 200, rated.text

    saved = qa.client.post(
        "/api/insights", json={"analysis_run_id": run_id, "title": "Demo total"}, headers=headers
    )
    assert saved.status_code == 201, saved.text
    insight = saved.json()
    assert insight["dataset_id"] == str(demo.dataset_id)
    pinned = qa.client.patch(
        f"/api/insights/{insight['id']}", json={"pinned": True}, headers=headers
    )
    assert pinned.status_code == 200 and pinned.json()["pinned"] is True
    assert qa.client.delete(f"/api/insights/{insight['id']}", headers=headers).status_code == 204

    renamed = qa.client.patch(
        f"/api/conversations/{conversation}", json={"title": "My demo chat"}, headers=headers
    )
    assert renamed.status_code == 200, renamed.text
    assert (
        qa.client.delete(f"/api/conversations/{conversation}", headers=headers).status_code == 204
    )

    # Everything that would change data is refused, before anything is counted or stored.
    usage, files = me(demo, guest)["usage"], dict(qa.api.storage.objects)
    base = str(qa.db.state.datasets[demo.dataset_id]["current_version_id"])
    prepare = {"base_version_id": base, "steps": [ENRICH[0]]}
    refused = [
        qa.client.post(
            "/api/datasets",
            files={"file": ("mine.csv", CLEAN_CSV, "text/csv")},
            headers=headers,
        ),
        qa.client.get(f"/api/datasets/{demo.dataset_id}/prepare/suggestions", headers=headers),
        qa.client.post(
            f"/api/datasets/{demo.dataset_id}/prepare/preview", json=prepare, headers=headers
        ),
        qa.client.post(
            f"/api/datasets/{demo.dataset_id}/prepare/apply", json=prepare, headers=headers
        ),
        qa.client.patch(
            f"/api/datasets/{demo.dataset_id}/columns",
            json={"columns": [{"column_name": "sales_amount", "description": "Mine now."}]},
            headers=headers,
        ),
        qa.client.delete(f"/api/datasets/{demo.dataset_id}", headers=headers),
    ]
    for response in refused:
        assert_error_shape(response, 403, "guest_not_allowed")
    assert me(demo, guest)["usage"] == usage
    assert qa.api.storage.objects == files
    assert demo.rows() == before


# ----- the guest limits -----


def test_the_defaults_are_15_guest_questions_and_150_in_all() -> None:
    settings = make_settings()
    assert settings.daily_questions_guest == GUEST_LIMIT
    assert settings.global_daily_questions == GLOBAL_LIMIT
    assert settings.daily_questions_registered == 30


def test_a_guest_gets_15_questions_a_day(build_qa: QaFactory) -> None:
    demo = build_demo(build_qa)
    qa, guest = demo.qa, uuid.uuid4()
    conversation = qa.conversation(guest, guest=True, dataset=demo.dataset_id)
    demo.queue_answer(GUEST_LIMIT)
    for n in range(GUEST_LIMIT):
        response = demo.ask(conversation, guest)
        assert response.status_code == 200, (n, response.text)
    assert me(demo, guest)["usage"]["questions_used"] == GUEST_LIMIT
    messages, calls = copy.deepcopy(qa.db.state.messages), len(qa.claude.requests)

    sixteenth = demo.ask(conversation, guest)
    assert_error_shape(sixteenth, 429, "daily_limit")
    assert qa.db.state.messages == messages and len(qa.claude.requests) == calls
    assert me(demo, guest)["usage"]["questions_used"] == GUEST_LIMIT

    # One guest's limit is theirs alone: another guest and a registered user still ask.
    other = uuid.uuid4()
    demo.queue_answer(2)
    theirs = qa.conversation(other, guest=True, dataset=demo.dataset_id)
    assert demo.ask(theirs, other).status_code == 200
    registered = qa.conversation(qa.api.stranger, dataset=demo.dataset_id)
    assert demo.ask(registered, qa.api.stranger, guest=False).status_code == 200


def test_a_repeated_question_after_the_limit_returns_its_saved_answer(
    build_qa: QaFactory,
) -> None:
    demo = build_demo(build_qa)
    qa, guest = demo.qa, uuid.uuid4()
    conversation = qa.conversation(guest, guest=True, dataset=demo.dataset_id)
    first_id = uuid.uuid4()
    demo.queue_answer()
    first = demo.ask(conversation, guest, cmid=first_id)
    assert first.status_code == 200, first.text
    qa.db.state.usage[guest] = (GUEST_LIMIT, 0)  # the rest of the day's questions used
    calls = len(qa.claude.requests)

    again = demo.ask(conversation, guest, cmid=first_id)  # the website's retry
    assert again.status_code == 200, again.text
    assert again.json() == first.json()
    assert len(qa.claude.requests) == calls
    assert me(demo, guest)["usage"]["questions_used"] == GUEST_LIMIT
    assert_error_shape(demo.ask(conversation, guest), 429, "daily_limit")


def test_the_global_limit_counts_guests_and_registered_users_together(
    build_qa: QaFactory,
) -> None:
    demo = build_demo(build_qa)
    qa = demo.qa
    guest, other_guest = uuid.uuid4(), uuid.uuid4()
    registered = qa.api.stranger
    conversations = {
        user: qa.conversation(user, guest=is_guest, dataset=demo.dataset_id)
        for user, is_guest in ((guest, True), (other_guest, True), (registered, False))
    }
    # Questions already asked today by others (a registered user and a guest).
    qa.db.state.usage[uuid.uuid4()] = (GLOBAL_LIMIT - 1 - 10, 0)
    qa.db.state.usage[uuid.uuid4()] = (10, 0)

    demo.queue_answer()
    last = demo.ask(conversations[guest], guest)  # the 150th question of the day
    assert last.status_code == 200, last.text
    calls = len(qa.claude.requests)
    for user, is_guest in ((other_guest, True), (registered, False), (guest, True)):
        response = demo.ask(conversations[user], user, guest=is_guest)
        body = assert_error_shape(response, 429, "global_limit")
        assert "busy today" in body["message"]
    assert len(qa.claude.requests) == calls
    assert sum(q for q, _ in qa.db.state.usage.values()) == GLOBAL_LIMIT
