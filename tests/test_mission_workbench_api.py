"""Bounded local workflow routes, retry semantics and future-state isolation."""

import json

import pytest

from space_env.api.mission_workbench import WorkbenchRegistry
from space_env.api.server import handle_get, handle_post


def test_create_retry_capacity_close_and_trainer_boundary():
    registry = WorkbenchRegistry(capacity=1)
    payload = {"creation_key": "one", "specification": {"max_calls": 1}}
    status, view = registry.handle("POST", "/api/mission-workflows", payload)
    assert status == 201
    sid = view["session_id"]
    assert registry.handle("POST", "/api/mission-workflows", payload)[1] == view
    assert (
        registry.handle(
            "POST",
            "/api/mission-workflows",
            {"creation_key": "two", "specification": {}},
        )[0]
        == 429
    )
    assert registry.handle("GET", f"/api/mission-workflows/{sid}/episode")[0] == 409
    assert registry.handle("GET", f"/api/mission-workflows/{sid}/unknown")[0] == 404
    status, step = registry.handle(
        "POST", f"/api/mission-workflows/{sid}/baseline-step", {"expected_revision": 0}
    )
    assert status == 200 and step["done"]
    status, record = registry.handle("GET", f"/api/mission-workflows/{sid}/episode")
    assert status == 200 and record["record"]["policy_origin"] == "scripted_public"
    assert registry.handle("POST", f"/api/mission-workflows/{sid}/close", {})[0] == 200
    assert registry.handle("GET", f"/api/mission-workflows/{sid}")[0] == 404
    assert registry.handle("POST", "/api/mission-workflows", payload)[0] == 201


def test_creation_conflict_does_not_replace_session():
    registry = WorkbenchRegistry()
    payload = {"creation_key": "one", "specification": {"max_calls": 1}}
    status, view = registry.handle("POST", "/api/mission-workflows", payload)
    assert status == 201 and "initial" not in view and "configuration" not in view
    assert "late-final" not in json.dumps(view["observation"])
    assert (
        registry.handle(
            "POST",
            "/api/mission-workflows",
            {"creation_key": "one", "specification": {"profile": "blocked"}},
        )[0]
        == 409
    )


def test_http_router_static_and_input_limits():
    status, body, content_type = handle_get("/mission-workflows", {})
    assert (
        status == 200 and b"MISSION WORKBENCH" in body and "text/html" in content_type
    )
    assert handle_get("/api/mission-workflows", {})[0] == 200
    assert handle_get("/viz/mission-workbench.js", {})[0] == 200
    assert handle_post("/api/mission-workflows", b"x" * 131073)[0] == 413
    assert handle_post("/api/mission-workflows", b"[]")[0] == 400
    assert (
        handle_post(
            "/api/mission-workflows",
            b'{"specification":{"profile":"bad"},"creation_key":"x"}',
        )[0]
        == 400
    )
    assert handle_post("/api/mission-workflows", b'{"output":"/tmp/foo"}')[0] == 400


@pytest.mark.parametrize(
    "value",
    [
        {},
        [],
        {"creation_key": True, "specification": {}},
        {"creation_key": "", "specification": {}},
    ],
)
def test_invalid_create_envelope(value):
    assert WorkbenchRegistry().handle("POST", "/api/mission-workflows", value)[0] == 400
