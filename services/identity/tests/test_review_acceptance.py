"""Review acceptance tests for I1-06 (SAD 8.2, 11.1, 13.2; skeleton criteria in docs/backlog.md)."""

import io
import json
import logging
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy.pool import NullPool

from identity_service.api.app import build_app
from platform_lib.db import create_engine
from platform_lib.logs import configure_logging
from platform_lib.settings import ServiceSettings

PATH = "/internal/customers/by-channel"
ALI = {"channel": "bale", "external_user_id": "98123456"}


def test_tenant_header_outside_the_id_pattern_is_rejected(client: TestClient) -> None:
    response = client.get(PATH, params=ALI, headers={"X-Tenant-Id": "rest 42;--"})
    assert response.status_code == 422
    assert response.json()["type"] == "https://api.example.com/problems/validation-error"


def test_database_failure_is_problem_json_and_logged_with_correlation_id(
    tmp_path: Path, broker
) -> None:
    # An empty database (no tables) makes the lookup fail inside the request.
    url = f"sqlite+aiosqlite:///{(tmp_path / 'empty.db').as_posix()}"
    settings = ServiceSettings(service_name="identity-service", database_url=url)
    app = build_app(
        settings,
        engine=create_engine(settings, poolclass=NullPool),
        broker=broker,
        configure_logs=False,
    )
    stream = io.StringIO()
    root = logging.getLogger()
    saved = (root.handlers[:], root.level)
    configure_logging("identity-service", stream=stream)
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            response = client.get(
                PATH,
                params=ALI,
                headers={"X-Tenant-Id": "rest_42", "X-Correlation-Id": "c-review-1"},
            )
    finally:
        root.handlers[:], level = saved
        root.setLevel(level)
    assert response.status_code == 500
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["correlation_id"] == "c-review-1"
    lines = [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]
    errors = [line for line in lines if line.get("event") == "unhandled_exception"]
    assert errors, lines
    assert errors[0]["correlation_id"] == "c-review-1"
    assert errors[0]["tenant_id"] == "rest_42"
    assert errors[0]["service"] == "identity-service"
