"""The security matrix: every route against every kind of caller (step 7.1 PR B).

One literal table says, for each route, what each caller gets: no token, a guest, the
registered owner of the object, another registered user, another guest, and on the demo a
guest, a registered user and the demo account itself (a registered user who owns the demo
row, which the API must still treat as read-only). A completeness test fails when a route is
missing from the table, when the table names a route that no longer exists, or when a route
lacks one of the required callers.

Everything runs through TestClient with fake Storage, PostgreSQL and Claude (tests/fakes.py,
tests/ai/fakes.py). Every refused case also checks that nothing changed: the whole fake
database state, the stored files and the Claude calls. The SQL behind each check is covered
against the development database by the db-marked tests (tests/test_db_demo.py and others).
"""

from __future__ import annotations

import copy
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi import APIRouter, FastAPI
from fastapi import routing as fastapi_routing
from fastapi.testclient import TestClient
from starlette.routing import Route

from app.factory import create_app
from tests.conftest import PRODUCTION_DATABASE_URL, assert_error_shape, make_settings
from tests.test_analyze_api import TOTAL_SALES, analyze
from tests.test_conversations_api import Qa, QaFactory, draft, routed
from tests.test_conversations_api import build_qa as build_qa  # noqa: F401 - fixture
from tests.test_datasets_api import CLEAN_CSV

# ----- the table -----

# Callers. "none" sends no Authorization header.
NONE, OWNER, OTHER, GUEST, OTHER_GUEST, DEMO_ACCOUNT = (
    "none",
    "owner",
    "other",
    "guest",
    "other_guest",
    "demo_account",
)
CALLERS = (NONE, OWNER, OTHER, GUEST, OTHER_GUEST, DEMO_ACCOUNT)
REGISTERED = {OWNER, OTHER, DEMO_ACCOUNT}

# Targets: the owner's (registered) objects, the guest's objects on the demo, and the demo.
A_DATASET, DEMO = "owner.dataset", "demo"
A_CONVERSATION, G_CONVERSATION = "owner.conversation", "guest.conversation"
A_RUN, G_RUN = "owner.run", "guest.run"
A_INSIGHT, G_INSIGHT = "owner.insight", "guest.insight"

GUEST_403 = (403, "guest_not_allowed")
NOT_FOUND = (404, "not_found")
NO_TOKEN = (401, "unauthorized")


@dataclass(frozen=True)
class Case:
    caller: str
    target: str | None
    status: int
    code: str | None = None  # the Appendix C error code of a refusal


def cases(*rows: tuple[Any, ...]) -> tuple[Case, ...]:
    out = []
    for caller, target, expected in rows:
        status, code = expected if isinstance(expected, tuple) else (expected, None)
        out.append(Case(caller, target, status, code))
    return tuple(out)


def _dataset_read(ok: int) -> tuple[Case, ...]:
    """Owner and demo readers succeed; everyone else's dataset is 404, as if missing."""
    return cases(
        (NONE, A_DATASET, NO_TOKEN),
        (NONE, DEMO, NO_TOKEN),
        (OTHER, A_DATASET, NOT_FOUND),
        (GUEST, A_DATASET, NOT_FOUND),
        (OTHER_GUEST, A_DATASET, NOT_FOUND),
        (DEMO_ACCOUNT, A_DATASET, NOT_FOUND),
        (OWNER, A_DATASET, ok),
        (GUEST, DEMO, ok),
        (OTHER_GUEST, DEMO, ok),
        (OTHER, DEMO, ok),
        (DEMO_ACCOUNT, DEMO, ok),
    )


def _dataset_write(ok: int) -> tuple[Case, ...]:
    """Owner-only, never the demo (not even for the demo account), never a guest."""
    return cases(
        (NONE, A_DATASET, NO_TOKEN),
        (NONE, DEMO, NO_TOKEN),
        (GUEST, A_DATASET, GUEST_403),
        (GUEST, DEMO, GUEST_403),
        (OTHER_GUEST, A_DATASET, GUEST_403),
        (OTHER_GUEST, DEMO, GUEST_403),
        (OTHER, A_DATASET, NOT_FOUND),
        (DEMO_ACCOUNT, A_DATASET, NOT_FOUND),
        (OTHER, DEMO, NOT_FOUND),
        (OWNER, DEMO, NOT_FOUND),
        (DEMO_ACCOUNT, DEMO, NOT_FOUND),
        (OWNER, A_DATASET, ok),  # last: it may change the dataset
    )


def _own_history(registered: str, guest_owned: str, ok: int) -> tuple[Case, ...]:
    """A conversation, run or insight: only its own user, guest or registered."""
    return cases(
        (NONE, registered, NO_TOKEN),
        (OTHER, registered, NOT_FOUND),
        (GUEST, registered, NOT_FOUND),
        (DEMO_ACCOUNT, registered, NOT_FOUND),
        (OTHER_GUEST, guest_owned, NOT_FOUND),
        (OTHER, guest_owned, NOT_FOUND),
        (OWNER, guest_owned, NOT_FOUND),
        (DEMO_ACCOUNT, guest_owned, NOT_FOUND),
        (OWNER, registered, ok),
        (GUEST, guest_owned, ok),
    )


MATRIX: dict[tuple[str, str], tuple[Case, ...]] = {
    ("GET", "/api/me"): cases(
        (NONE, None, NO_TOKEN),
        (OWNER, None, 200),
        (OTHER, None, 200),
        (GUEST, None, 200),
        (OTHER_GUEST, None, 200),
        (DEMO_ACCOUNT, None, 200),
    ),
    ("POST", "/api/datasets"): cases(
        (NONE, None, NO_TOKEN),
        (GUEST, None, GUEST_403),
        (OTHER_GUEST, None, GUEST_403),
        (OWNER, None, 201),
        (OTHER, None, 201),
        (DEMO_ACCOUNT, None, 201),
    ),
    ("GET", "/api/datasets/{dataset_id}/preview"): _dataset_read(200),
    ("GET", "/api/datasets/{dataset_id}/profile"): _dataset_read(200),
    ("POST", "/api/datasets/{dataset_id}/analyze"): _dataset_read(200),
    ("PATCH", "/api/datasets/{dataset_id}/columns"): _dataset_write(200),
    ("PATCH", "/api/datasets/{dataset_id}"): _dataset_write(200),
    ("DELETE", "/api/datasets/{dataset_id}"): _dataset_write(204),
    ("GET", "/api/datasets/{dataset_id}/prepare/suggestions"): _dataset_write(200),
    ("POST", "/api/datasets/{dataset_id}/prepare/preview"): _dataset_write(200),
    ("POST", "/api/datasets/{dataset_id}/prepare/apply"): _dataset_write(201),
    # The body names the dataset. Guests may start conversations on the demo only.
    ("POST", "/api/conversations"): cases(
        (NONE, A_DATASET, NO_TOKEN),
        (OTHER, A_DATASET, NOT_FOUND),
        (GUEST, A_DATASET, NOT_FOUND),
        (OTHER_GUEST, A_DATASET, NOT_FOUND),
        (DEMO_ACCOUNT, A_DATASET, NOT_FOUND),
        (OWNER, A_DATASET, 201),
        (GUEST, DEMO, 201),
        (OTHER_GUEST, DEMO, 201),
        (OTHER, DEMO, 201),
        (DEMO_ACCOUNT, DEMO, 201),
    ),
    ("PATCH", "/api/conversations/{conversation_id}"): _own_history(
        A_CONVERSATION, G_CONVERSATION, 200
    ),
    ("DELETE", "/api/conversations/{conversation_id}"): _own_history(
        A_CONVERSATION, G_CONVERSATION, 204
    ),
    ("POST", "/api/conversations/{conversation_id}/messages"): _own_history(
        A_CONVERSATION, G_CONVERSATION, 200
    ),
    ("POST", "/api/conversations/{conversation_id}/messages/stream"): _own_history(
        A_CONVERSATION, G_CONVERSATION, 200
    ),
    ("GET", "/api/runs/{run_id}/export.csv"): _own_history(A_RUN, G_RUN, 200),
    ("PUT", "/api/runs/{run_id}/feedback"): _own_history(A_RUN, G_RUN, 200),
    ("DELETE", "/api/runs/{run_id}/feedback"): _own_history(A_RUN, G_RUN, 204),
    # The body names the run. Both runs already have an insight, so saving again returns it
    # unchanged (200).
    ("POST", "/api/insights"): _own_history(A_RUN, G_RUN, 200),
    ("PATCH", "/api/insights/{insight_id}"): _own_history(A_INSIGHT, G_INSIGHT, 200),
    ("DELETE", "/api/insights/{insight_id}"): _own_history(A_INSIGHT, G_INSIGHT, 204),
}

# Routes open without a token (they reveal nothing about users or data). /health is checked
# below; /health/db and /health/purge without a token in tests/test_db.py.
PUBLIC = {("GET", "/health"), ("GET", "/health/db"), ("GET", "/health/purge")}
# Documentation routes: only when APP_ENV is development (app/factory.py).
DEV_ONLY = {("GET", "/docs"), ("GET", "/docs/oauth2-redirect"), ("GET", "/openapi.json")}

DATASET_TARGETS = {A_DATASET, DEMO}
GUEST_OWNED = {G_CONVERSATION, G_RUN, G_INSIGHT}


# ----- completeness -----


def _operations(route: Any, path: str) -> set[tuple[str, str]]:
    methods = getattr(route, "methods", None)
    assert methods, f"a route without methods: {route!r}"
    return {(m, path) for m in methods if m != "HEAD"}  # Starlette adds HEAD to every GET


def _walk(nodes: Any, parent: Any = None) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for node in nodes:
        if isinstance(node, fastapi_routing._IncludedRouter):
            found |= _walk(node.effective_candidates(), node)
            found |= _walk(node.effective_low_priority_routes(), node)
        elif isinstance(node, fastapi_routing._APIRouteCandidate):
            # FastAPI 0.168.5 defers building an included APIRoute's context until a request
            # matches it; build it the way the router does, so the path has every prefix.
            assert isinstance(parent, fastapi_routing._IncludedRouter), node
            context = parent._get_api_route_context(node)
            assert context.original_route is node.original_route, node
            found |= _operations(context, context.path)
        elif isinstance(node, fastapi_routing._EffectiveRouteContext):
            found |= _operations(node.original_route, node.path)  # path has every prefix
        elif isinstance(node, Route):  # APIRoute included
            found |= _operations(node, node.path)
        else:
            raise AssertionError(f"route type this check does not understand: {node!r}")
    return found


def app_operations(application: FastAPI) -> set[tuple[str, str]]:
    """Every (method, path) the app answers, hidden routes included.

    FastAPI 0.168 keeps included routers as nested wrappers in app.routes (not a flat list),
    and from 0.168.5 an included APIRoute is a lazy candidate until a request matches it, so
    the tree is walked with FastAPI's own resolution of each route's full path. Those names
    are private: a node of any type the walk does not know fails the test, so an upgrade that
    changes them cannot make the check pass silently, and the /api part is compared with the
    public openapi.json as well."""
    return _walk(application.routes)


def route_problems(
    application: FastAPI, table: dict[tuple[str, str], Any]
) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    """(routes missing from the table, table entries with no route)."""
    known = set(table) | PUBLIC | DEV_ONLY
    found = app_operations(application)
    return found - known, known - found


def development_app() -> FastAPI:
    return create_app(make_settings(app_env="development"))


def test_every_route_is_in_the_matrix_and_every_entry_is_a_route() -> None:
    application = development_app()
    missing, stale = route_problems(application, MATRIX)
    assert missing == set() and stale == set()
    found = app_operations(application)
    # The nested /api routers are really seen: a deep route is found, and the /api part equals
    # what openapi.json publishes.
    assert ("POST", "/api/datasets/{dataset_id}/prepare/apply") in found
    published = {
        (method.upper(), path)
        for path, operations in application.openapi()["paths"].items()
        for method in operations
    }
    assert {op for op in found if op[1].startswith("/api")} == {
        op for op in published if op[1].startswith("/api")
    }


def test_a_new_nested_route_is_reported_missing() -> None:
    application = development_app()
    outer, inner = APIRouter(prefix="/api"), APIRouter(prefix="/datasets")
    inner.add_api_route("/{dataset_id}/temporary", lambda: None, methods=["GET"])
    outer.include_router(inner)
    application.include_router(outer)
    missing, stale = route_problems(application, MATRIX)
    assert missing == {("GET", "/api/datasets/{dataset_id}/temporary")} and stale == set()


def test_a_table_entry_without_a_route_is_reported_stale() -> None:
    table = dict(MATRIX)
    table[("DELETE", "/api/me")] = MATRIX[("GET", "/api/me")]
    missing, stale = route_problems(development_app(), table)
    assert missing == set() and stale == {("DELETE", "/api/me")}


def test_documentation_routes_exist_only_in_development(fake_pool: Any, jwks_endpoint: Any) -> None:
    assert app_operations(development_app()) >= DEV_ONLY
    production = create_app(
        make_settings(app_env="production", database_url=PRODUCTION_DATABASE_URL)
    )
    assert app_operations(production) & DEV_ONLY == set()
    with TestClient(production, raise_server_exceptions=False) as client:
        for _method, path in sorted(DEV_ONLY):
            assert client.get(path).status_code == 404, path


@pytest.mark.parametrize("route", sorted(MATRIX), ids=" ".join)
def test_every_route_lists_the_required_callers(route: tuple[str, str]) -> None:
    rows = MATRIX[route]
    callers = {row.caller for row in rows}
    assert {NONE, OWNER, OTHER, GUEST, OTHER_GUEST} <= callers
    assert all(row.status == 401 for row in rows if row.caller == NONE)
    targets = {row.target for row in rows}
    if targets & DATASET_TARGETS:
        demo_callers = {row.caller for row in rows if row.target == DEMO}
        assert {GUEST, OTHER, DEMO_ACCOUNT} <= demo_callers
        assert {row.caller for row in rows if row.target == A_DATASET} >= {
            OTHER,
            GUEST,
            OTHER_GUEST,
            DEMO_ACCOUNT,
        }
    if targets & GUEST_OWNED:
        assert {row.caller for row in rows if row.target in GUEST_OWNED} >= {
            GUEST,
            OTHER_GUEST,
            OTHER,
            DEMO_ACCOUNT,
        }


# ----- the world each route runs in -----


@dataclass
class World:
    qa: Qa
    users: dict[str, uuid.UUID]
    targets: dict[str, uuid.UUID]
    total_draft: str

    def headers(self, caller: str) -> dict[str, str]:
        if caller == NONE:
            return {}
        return self.qa.api.auth(self.users[caller], guest=caller in {GUEST, OTHER_GUEST})

    def queue_answer(self) -> None:
        self.qa.claude.responses[:] = [
            routed({"metric": "sales_amount", "agg": "sum"}),
            draft(self.total_draft),
        ]


def _answer(qa: Qa, conversation: uuid.UUID, user: uuid.UUID, *, guest: bool) -> uuid.UUID:
    response = qa.ask(conversation, user=user, guest=guest)
    assert response.status_code == 200, response.text
    return uuid.UUID(response.json()["analysis_run_id"])


def build_world(build_qa: QaFactory) -> World:
    qa = build_qa()  # the owner's dataset (CLEAN_CSV), qa.dataset_id
    api = qa.api
    guest, other_guest, demo_account = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    users = {
        OWNER: api.owner,
        OTHER: api.stranger,
        GUEST: guest,
        OTHER_GUEST: other_guest,
        DEMO_ACCOUNT: demo_account,
    }
    uploaded = api.upload(CLEAN_CSV, user=demo_account)
    assert uploaded.status_code == 201, uploaded.text
    demo = uuid.UUID(uploaded.json()["dataset_id"])
    api.db.mark_demo(demo)
    total = analyze(api, qa.dataset_id, TOTAL_SALES).json()["display"]["values"]["value"]
    world = World(qa, users, {A_DATASET: qa.dataset_id, DEMO: demo}, f"Total sales were {total}.")

    a_conversation = qa.conversation(api.owner)
    g_conversation = qa.conversation(guest, guest=True, dataset=demo)
    world.queue_answer()
    a_run = _answer(qa, a_conversation, api.owner, guest=False)
    world.queue_answer()
    g_run = _answer(qa, g_conversation, guest, guest=True)
    insight_ids = {}
    for name, run, user, is_guest in (
        ("owner", a_run, api.owner, False),
        ("guest", g_run, guest, True),
    ):
        saved = qa.client.post(
            "/api/insights",
            json={"analysis_run_id": str(run), "title": "Sales"},
            headers=api.auth(user, guest=is_guest),
        )
        assert saved.status_code == 201, saved.text
        insight_ids[name] = uuid.UUID(saved.json()["id"])
        rated = qa.client.put(
            f"/api/runs/{run}/feedback", json={"rating": 1}, headers=api.auth(user, guest=is_guest)
        )
        assert rated.status_code == 200, rated.text
    world.targets.update(
        {
            A_CONVERSATION: a_conversation,
            G_CONVERSATION: g_conversation,
            A_RUN: a_run,
            G_RUN: g_run,
            A_INSIGHT: insight_ids["owner"],
            G_INSIGHT: insight_ids["guest"],
        }
    )
    qa.claude.responses.clear()
    return world


# ----- requests -----

PATH_PARAMS = ("{dataset_id}", "{conversation_id}", "{run_id}", "{insight_id}")


def _current_version(world: World, dataset_id: uuid.UUID) -> str:
    return str(world.qa.db.state.datasets[dataset_id]["current_version_id"])


def _prepare_body(world: World, target: uuid.UUID) -> dict[str, Any]:
    return {
        "json": {
            "base_version_id": _current_version(world, target),
            # A step that changes the clean file (a no-op step is refused with 422).
            "steps": [{"operation": "add_date_parts", "column": "transaction_date"}],
        }
    }


def _switch_body(world: World, target: uuid.UUID) -> dict[str, Any]:
    # The datasets here have one version: making it current is allowed and changes nothing,
    # so the matrix checks who may switch; switching itself is in test_switch_version_api.py.
    current = _current_version(world, target) if target in world.qa.db.state.datasets else None
    version = current or str(uuid.uuid4())
    return {"json": {"current_version_id": version, "expected_version_id": version}}


BODIES: dict[tuple[str, str], Callable[[World, uuid.UUID], dict[str, Any]]] = {
    ("POST", "/api/datasets"): lambda w, t: {
        "files": {"file": ("sales.csv", CLEAN_CSV, "text/csv")}
    },
    ("POST", "/api/datasets/{dataset_id}/analyze"): lambda w, t: {"json": TOTAL_SALES},
    ("PATCH", "/api/datasets/{dataset_id}/columns"): lambda w, t: {
        "json": {"columns": [{"column_name": "sales_amount", "description": "Changed."}]}
    },
    ("PATCH", "/api/datasets/{dataset_id}"): _switch_body,
    ("POST", "/api/datasets/{dataset_id}/prepare/preview"): _prepare_body,
    ("POST", "/api/datasets/{dataset_id}/prepare/apply"): _prepare_body,
    ("POST", "/api/conversations"): lambda w, t: {"json": {"dataset_id": str(t)}},
    ("PATCH", "/api/conversations/{conversation_id}"): lambda w, t: {"json": {"title": "Renamed"}},
    ("POST", "/api/conversations/{conversation_id}/messages"): lambda w, t: {
        "json": {"content": "What were total sales?", "client_message_id": str(uuid.uuid4())}
    },
    ("POST", "/api/conversations/{conversation_id}/messages/stream"): lambda w, t: {
        "json": {"content": "What were total sales?", "client_message_id": str(uuid.uuid4())}
    },
    ("PUT", "/api/runs/{run_id}/feedback"): lambda w, t: {"json": {"rating": -1}},
    ("POST", "/api/insights"): lambda w, t: {"json": {"analysis_run_id": str(t), "title": "Again"}},
    ("PATCH", "/api/insights/{insight_id}"): lambda w, t: {"json": {"pinned": True}},
}
ASKS = {
    ("POST", "/api/conversations/{conversation_id}/messages"),
    ("POST", "/api/conversations/{conversation_id}/messages/stream"),
}


def send(world: World, route: tuple[str, str], case: Case) -> Any:
    method, path = route
    target = world.targets[case.target] if case.target else uuid.uuid4()
    for param in PATH_PARAMS:
        path = path.replace(param, str(target))
    body = BODIES.get(route, lambda w, t: {})(world, target)
    if route in ASKS and case.status == 200:
        world.queue_answer()
    response = world.qa.client.request(method, path, headers=world.headers(case.caller), **body)
    world.qa.wait_idle()  # asserts the question runner holds nothing, refusals included
    return response


@dataclass
class Saved:
    state: Any
    objects: dict[str, bytes]
    claude_calls: int


def save_state(world: World) -> Saved:
    return Saved(
        copy.deepcopy(world.qa.db.state),
        dict(world.qa.api.storage.objects),
        len(world.qa.claude.requests),
    )


def restore(world: World, saved: Saved) -> None:
    world.qa.db.state = copy.deepcopy(saved.state)
    world.qa.api.storage.objects = dict(saved.objects)
    world.qa.claude.responses.clear()


@pytest.mark.parametrize("route", sorted(MATRIX), ids=" ".join)
def test_the_matrix(build_qa: QaFactory, route: tuple[str, str]) -> None:
    world = build_world(build_qa)
    for case in MATRIX[route]:
        before = save_state(world)
        response = send(world, route, case)
        label = f"{case.caller} on {case.target}"
        if case.code is None:
            assert response.status_code == case.status, (label, response.text)
        else:
            assert_error_shape(response, case.status, case.code)
            # A refusal changes nothing: rows, files and Claude calls.
            assert world.qa.db.state == before.state, label
            assert world.qa.api.storage.objects == before.objects, label
            assert len(world.qa.claude.requests) == before.claude_calls, label
        restore(world, before)


def test_public_routes_need_no_token(build_qa: QaFactory) -> None:
    world = build_world(build_qa)
    assert world.qa.client.get("/health").status_code == 200
