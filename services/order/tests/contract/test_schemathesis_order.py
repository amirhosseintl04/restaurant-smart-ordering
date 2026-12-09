"""Schemathesis against `contracts/openapi/order.yaml` (skeleton criteria, ADR-16 G5).

The contract, not the app's own OpenAPI, drives the generated requests; every response is
validated against it. Catalog is the conftest's HTTP-level fake (seeded `rest_42`).
`/health/ready` answers its documented 503 here (no broker in unit tests); it is checked in
Docker Compose instead.
"""

from pathlib import Path

import pytest

schemathesis = pytest.importorskip("schemathesis")

from hypothesis import HealthCheck, settings  # noqa: E402
from schemathesis.checks import (  # noqa: E402
    ignored_auth,
    missing_required_header,
    negative_data_rejection,
    positive_data_acceptance,
)

CONTRACT = Path(__file__).resolve().parents[4] / "contracts" / "openapi" / "order.yaml"

schema = schemathesis.openapi.from_path(CONTRACT).exclude(path="/health/ready")

# Schema-valid requests that the contract itself answers with a documented business problem:
# unknown or duplicate products and reused keys (422), unavailable items or a non-editable
# order (409), unknown order ids (404), and opaque cursors the service never issued (422).
BUSINESS_REJECTIONS = {"create_order", "update_order_items", "get_order"}
# `/v1/*` is authenticated by Kong, not by this service (order.yaml `GatewayJwt`, SAD 6.2).
GATEWAY_AUTHENTICATED = {"list_orders"}


@pytest.fixture
def app(client):
    return client.app


@schema.parametrize()
@settings(
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
def test_order_conforms_to_contract(case, app) -> None:
    operation_id = case.operation.definition.raw.get("operationId")
    forged_cursor = bool(case.query and "cursor" in case.query)
    excluded = []
    if forged_cursor or operation_id in BUSINESS_REJECTIONS:
        excluded.append(positive_data_acceptance)
    if operation_id in GATEWAY_AUTHENTICATED:
        # The bearer token never reaches this service as a requirement (Kong checks it).
        # A request without the token is a schema violation Order cannot see: Kong rejects it.
        excluded += [ignored_auth, missing_required_header, negative_data_rejection]
    case.call_and_validate(app=app, excluded_checks=excluded)
