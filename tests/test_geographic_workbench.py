"""Geographic live control: input replay, release isolation and terminal training."""

import copy
import json

import pytest

from examples.modeling.geodata_mission_study import inputs
from space_env.api import mission_workbench as api
from space_env.api.server import handle_post
from space_env.industrial.workbench import MissionWorkbench
from space_env.simulation.snapshot import canonical_json, digest
from space_env.tasks.geodata_mission import compile_geo_mission

BASE = "/api/mission-workflows"


@pytest.fixture(scope="module")
def case():
    return compile_geo_mission(*inputs())


def test_geography_is_owned_projected_and_not_coverage(case):
    w = MissionWorkbench.from_geographic_case(case)
    view = w.observe()
    region = view["geography"]["regions"][0]
    assert region["geometry_m"]["type"] == "Polygon"
    assert region["area_m2"] > 1e5
    assert region["target"]["lon_deg"] == case["mapping"][0]["target"]["lon_deg"]
    assert region["coverage"]["acquired"]["has_evidence"] is False
    assert region["coverage"]["delivered"]["has_evidence"] is False
    assert "configuration" not in view
    assert view["geography"]["data_sources"] == case["data_sources"]
    region["geometry_m"]["coordinates"][0][0][0] = 999999
    assert w.observe()["geography"]["regions"][0] != region


def test_future_regions_and_ids_appear_only_on_release():
    doc, source, scene, spec = inputs()
    spec["release_sec"] = 3.0
    c = compile_geo_mission(doc, source, scene, spec)
    w = MissionWorkbench.from_geographic_case(c)
    rid = c["mapping"][0]["request_id"]
    assert w.observe()["geography"]["regions"] == []
    assert rid not in canonical_json(w.observe())
    assert doc["features"][0]["id"] not in canonical_json(w.observe())
    for i in range(3):
        w.step(
            str(i),
            {
                "expected_revision": i,
                "idempotency_key": str(i),
                "action": {"choices": {"@central": ["wait"]}, "advance_sec": 1.0},
            },
        )
    assert w.observe()["geography"]["regions"][0]["request_id"] == rid


def test_create_inputs_case_retries_conflicts_and_capacity(case):
    registry = api.WorkbenchRegistry(capacity=1)
    payload = {"creation_key": "case", "case": case}
    status, view = registry.handle("POST", BASE + "/geographic", payload)
    assert status == 201
    assert registry.handle("POST", BASE + "/geographic", payload) == (200, view)
    assert (
        registry.handle("POST", BASE, {"creation_key": "case", "specification": {}})[0]
        == 409
    )
    assert (
        registry.handle(
            "POST", BASE + "/geographic", {**payload, "creation_key": "other"}
        )[0]
        == 429
    )
    sid = view["session_id"]
    assert registry.handle("GET", BASE + f"/{sid}/training")[0] == 409
    assert registry.handle("POST", BASE + f"/{sid}/close", {})[0] == 200
    assert (
        registry.handle(
            "POST",
            BASE + "/geographic",
            {"creation_key": "inputs", "inputs": case["inputs"]},
        )[0]
        == 201
    )


def test_forged_case_does_not_reserve_creation_key(case):
    bad = copy.deepcopy(case)
    bad["mapping"][0]["target"]["lon_deg"] += 1.0
    bad["sha256"] = digest({k: v for k, v in bad.items() if k != "sha256"})
    registry = api.WorkbenchRegistry()
    with pytest.raises(ValueError, match="compile replay"):
        registry.handle(
            "POST", BASE + "/geographic", {"creation_key": "one", "case": bad}
        )
    assert not registry._sessions and not registry._creations
    assert (
        registry.handle(
            "POST", BASE + "/geographic", {"creation_key": "one", "case": case}
        )[0]
        == 201
    )


@pytest.mark.parametrize(
    "value",
    [
        None,
        [],
        {"inputs": None, "creation_key": "x"},
        {"inputs": {}, "creation_key": "x"},
        {"case": None, "creation_key": "x"},
    ],
)
def test_http_bad_geographic_envelopes(value, monkeypatch):
    monkeypatch.setattr(api, "REGISTRY", api.WorkbenchRegistry())
    assert handle_post(BASE + "/geographic", json.dumps(value).encode())[0] == 400


def test_http_geographic_byte_limit_and_invalid_nested_scene(case, monkeypatch):
    monkeypatch.setattr(api, "REGISTRY", api.WorkbenchRegistry())
    assert handle_post(BASE + "/geographic", b" " * (2 * 1024 * 1024 + 1))[0] == 413
    body = (
        canonical_json({"case": case, "creation_key": "large-envelope"}).encode()
        + b" " * 131072
    )
    assert handle_post(BASE + "/geographic", body)[0] == 201
    assert handle_post(BASE, body)[0] == 413
    bad = copy.deepcopy(case["inputs"])
    bad["scene"]["definition"] = None
    assert (
        handle_post(
            BASE + "/geographic",
            canonical_json({"inputs": bad, "creation_key": "bad"}).encode(),
        )[0]
        == 400
    )


@pytest.mark.parametrize("success", [True, False])
def test_native_completion_exports_verified_rows_and_preserves_notices(success, case):
    c = copy.deepcopy(case)
    if not success:
        doc, source, scene, spec = inputs("far-side")
        spec["max_calls"] = 1
        c = compile_geo_mission(doc, source, scene, spec)
    registry = api.WorkbenchRegistry()
    _, view = registry.handle(
        "POST", BASE + "/geographic", {"creation_key": "one", "case": c}
    )
    route = BASE + "/" + view["session_id"]
    while not view["done"]:
        _, view = registry.handle(
            "POST",
            route + "/baseline-step",
            {"expected_revision": view["observation"]["revision"]},
        )
    _, exported = registry.handle("GET", route + "/training")
    assert exported["verified"]["valid"] and exported["verified"]["success"] is success
    assert set(exported["rows"]) == ({"rl", "sft"} if success else {"rl"})
    for row in exported["rows"].values():
        assert row["data_sources"] == c["data_sources"]
    exported["rows"]["rl"]["data_sources"] = {}
    again = registry.handle("GET", route + "/training")[1]
    assert again["rows"]["rl"]["data_sources"] == c["data_sources"]


def test_legacy_session_has_no_geography():
    assert "geography" not in MissionWorkbench({"max_calls": 1}).observe()
