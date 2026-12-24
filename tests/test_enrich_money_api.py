"""Net sales, gross profit and gross margin, unit price and value bands through the preparation
routes (PRD 10.8, 11.6; owner decisions 2026-12-23): the user's choices arrive as ready steps,
gross profit on net sales names the step it needs, and the server refuses what the website must
not send.
Only Supabase Storage and PostgreSQL are faked (tests/fakes.py)."""

from __future__ import annotations

from typing import Any

from tests.conftest import assert_error_shape
from tests.test_analyze_api import analyze
from tests.test_datasets_api import Api
from tests.test_datasets_api import api as api  # noqa: F401 - fixture
from tests.test_datasets_api import build_api as build_api  # noqa: F401 - fixture
from tests.test_prepare_api import current, post, snapshot, suggestions

SALES = b"""transaction_date,product_id,quantity,discount_amount,sales_amount,cost_amount
2026-01-05,P1,2,1.00,20.00,8.00
2026-01-05,P2,1,,10.00,4.00
2026-01-06,P3,3,0.00,30.00,12.00
2026-01-07,P4,1,9.00,10.00,5.00
2026-01-08,P5,4,2.00,40.00,
"""


def _money(api: Api, dataset_id: Any) -> dict[str, dict[str, Any]]:
    api.db.state.business[api.owner] = ("America/Toronto", "en-CA", "CAD", "Canada", "Ontario")
    steps = suggestions(api, dataset_id, "enrich")["steps"]
    return {s["step"]["operation"]: s for s in steps}


def _body(api: Api, dataset_id: Any, *steps: dict[str, Any]) -> dict[str, Any]:
    return {"base_version_id": str(current(api, dataset_id)["id"]), "steps": list(steps)}


def test_the_choices_and_the_lock_arrive_ready_to_send(api: Api) -> None:
    dataset_id = api.uploaded(SALES)
    found = _money(api, dataset_id)
    net, margin = found["add_net_sales"], found["add_gross_margin"]
    assert not net["selected"] and net["step"]["definition"] is None
    assert [c["step"]["definition"] for c in net["choices"]] == ["subtract_discount", "already_net"]
    assert net["choices"][0]["money"]["formula_display"] == (
        "net sales = sales_amount − discount_amount"
    )
    assert margin["requires"] == [{"operation": "add_net_sales", "column": "sales_amount"}]
    assert not margin["selected"] and margin["choices"][0]["step"]["basis"] == "revenue"
    assert found["add_unit_price"]["selected"]
    bands = found["add_value_bands"]["bands"]
    assert [b["band"] for b in bands["bands"]] == ["Low", "Medium", "High"]


def test_apply_net_sales_and_margin_together(api: Api) -> None:
    dataset_id = api.uploaded(SALES)
    found = _money(api, dataset_id)
    body = _body(api, dataset_id, found["add_net_sales"]["choices"][0]["step"],
                 found["add_gross_margin"]["step"])  # fmt: skip
    preview = post(api, dataset_id, "preview", body)
    assert preview.status_code == 200, preview.text
    effects = {e["operation"]: e for e in preview.json()["steps"]}
    assert (
        "1 row has no discount_amount: net_sales is left empty for it."
        in (effects["add_net_sales"]["money"]["notes"])
    )
    applied = post(api, dataset_id, "apply", body)
    assert applied.status_code == 201, applied.text
    columns = {c["column_name"]: c for c in applied.json()["columns"]}
    assert columns["net_sales"]["confirmed_role"] == "net_revenue"
    assert columns["gross_profit"]["confirmed_role"] == "profit"
    assert columns["gross_margin_pct"]["confirmed_role"] == "margin"
    assert columns["gross_margin_pct"]["derivation"]["ratio"]["denominator"] == "net_sales"


def test_what_the_website_must_not_send_is_refused_and_nothing_is_stored(api: Api) -> None:
    dataset_id = api.uploaded(SALES)
    found = _money(api, dataset_id)
    before = snapshot(api)
    no_definition = _body(api, dataset_id, found["add_net_sales"]["step"])
    response = post(api, dataset_id, "apply", no_definition)
    assert_error_shape(response, 422, "invalid_parameters")
    assert "Choose how net sales is computed" in response.json()["error"]["message"]
    margin_alone = _body(api, dataset_id, found["add_gross_margin"]["step"])
    response = post(api, dataset_id, "apply", margin_alone)
    assert_error_shape(response, 422, "invalid_parameters")
    assert response.json()["error"]["message"].startswith("Tick net sales")
    assert snapshot(api) == before


def test_a_role_change_makes_the_margin_stale_for_new_analyses(api: Api) -> None:
    dataset_id = api.uploaded(SALES)
    found = _money(api, dataset_id)
    body = _body(api, dataset_id, found["add_net_sales"]["choices"][0]["step"],
                 found["add_gross_margin"]["step"])  # fmt: skip
    assert post(api, dataset_id, "apply", body).status_code == 201
    by_product = {
        "tool": "aggregate_metric",
        "params": {"metric": {"agg": "ratio", "column": "gross_margin_pct"}},
    }
    response = analyze(api, dataset_id, by_product)
    assert response.status_code == 200, response.text
    assert response.json()["unit"] == "percent"
    assert response.json()["display"]["values"]["value"].endswith("%")

    change = {"columns": [{"column_name": "cost_amount", "confirmed_role": "other"}]}
    patched = api.client.patch(
        f"/api/datasets/{dataset_id}/columns", json=change, headers=api.auth(api.owner)
    )
    assert patched.status_code == 200, patched.text
    response = analyze(api, dataset_id, by_product)
    assert_error_shape(response, 422, "invalid_parameters")
    assert response.json()["error"]["message"] == (
        "gross_margin_pct was read from cost_amount as the cost column, and the column roles have "
        "changed since. Run Enrich again in Prepare data to rebuild it from the current roles, "
        "then ask again."
    )
    # Net sales did not read cost_amount: still fine.
    net = {"tool": "aggregate_metric", "params": {"metric": {"agg": "sum", "column": "net_sales"}}}
    assert analyze(api, dataset_id, net).status_code == 200
    operations = [s["step"]["operation"] for s in suggestions(api, dataset_id, "enrich")["steps"]]
    assert "add_gross_margin" in operations and "add_net_sales" not in operations


def test_guests_cannot_enrich_with_money_steps(api: Api) -> None:
    dataset_id = api.uploaded(SALES)
    found = _money(api, dataset_id)
    guest = api.auth(guest=True)
    body = _body(api, dataset_id, found["add_net_sales"]["choices"][0]["step"])
    for action in ("preview", "apply"):
        response = api.client.post(
            f"/api/datasets/{dataset_id}/prepare/{action}", json=body, headers=guest
        )
        assert_error_shape(response, 403, "guest_not_allowed")


def test_band_limits_stay_out_of_the_stored_steps(api: Api) -> None:
    dataset_id = api.uploaded(SALES)
    found = _money(api, dataset_id)
    body = _body(api, dataset_id, found["add_value_bands"]["step"])
    assert post(api, dataset_id, "apply", body).status_code == 201
    effect = current(api, dataset_id)["prep_steps_json"][0]["effect"]
    assert set(effect["bands"]) == {"method", "empty_rows"}  # no values of the column


def test_the_role_of_a_derived_money_column_cannot_be_changed(api: Api) -> None:
    dataset_id = api.uploaded(SALES)
    found = _money(api, dataset_id)
    body = _body(api, dataset_id, found["add_net_sales"]["choices"][0]["step"])
    assert post(api, dataset_id, "apply", body).status_code == 201
    change = {"columns": [{"column_name": "net_sales", "confirmed_role": "revenue"}]}
    response = api.client.patch(
        f"/api/datasets/{dataset_id}/columns", json=change, headers=api.auth(api.owner)
    )
    assert_error_shape(response, 422, "invalid_parameters")
    assert "keeps the role Enrich gave it" in response.json()["error"]["message"]
