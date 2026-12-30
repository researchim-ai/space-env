"""Online request creation, public residual bindings, rollback and replay."""

import copy
import json

import pytest
import shapely

from examples.modeling.geographic_adaptive_study import inputs
from space_env.api.mission_workbench import WorkbenchRegistry
from space_env.industrial.adaptive_coverage import (
    AdaptiveCoverageSession,
    adaptive_policy,
)
from space_env.industrial.agent import prepare_training
from space_env.industrial.session import restore
from space_env.industrial.workbench import MissionWorkbench, mission_report
from space_env.runtime import MissionRuntime
from space_env.simulation.snapshot import canonical_json, digest
from space_env.tasks.geodata_adaptive import compile_geo_adaptive, verify_geo_adaptive


@pytest.fixture(scope="module")
def case():
    return compile_geo_adaptive(*inputs())


def test_empty_demand_and_fixed_assets_bank(case):
    _, _, scene, _ = inputs()
    d = case["configuration"]["scenario"]["definition"]
    assert not d["lifecycle"]["requests"] and not d["lifecycle"]["jobs"]
    for k in ("orbits", "spacecraft_bus", "operations", "acquisition_sensors"):
        assert d[k] == scene["definition"][k]
    assert len(case["configuration"]["candidates"]) == 13
    assert verify_geo_adaptive(json.loads(canonical_json(case)))["valid"]


def test_request_creation_does_not_create_product_and_retries_are_exact(case):
    s = AdaptiveCoverageSession(case["configuration"])
    v = s.observe()
    a = adaptive_policy(v)
    first = s.step(a, expected_revision=0, idempotency_key="issue")
    assert s.step(a, expected_revision=0, idempotency_key="issue") == first
    assert len(s._patches) == 1 and not s._runtime.inventory("a")["products"]
    assert len(first["observation"]["adaptive"]["patches"]) == 1
    with pytest.raises(ValueError):
        s.step({**a, "advance_sec": 0.5}, expected_revision=1, idempotency_key="issue")
    with pytest.raises(ValueError):
        s.step(a, expected_revision=0, idempotency_key="stale")


def test_advance_failure_after_native_issue_rolls_back(case, monkeypatch):
    s = AdaptiveCoverageSession(case["configuration"])
    before = s.checkpoint()
    original = MissionRuntime.advance

    def fail(runtime, *args, **kwargs):
        original(runtime, *args, **kwargs)
        raise ValueError("forced after native advance")

    monkeypatch.setattr(MissionRuntime, "advance", fail)
    with pytest.raises(ValueError):
        s.step(
            adaptive_policy(s.observe()), expected_revision=0, idempotency_key="atomic"
        )
    assert s.checkpoint() == before and not s._patches and s._runtime.time_sec == 0


def test_candidate_binding_and_resealed_case_rejected(case):
    cfg = copy.deepcopy(case["configuration"])
    cfg["candidates"][0]["x_m"] += 1000
    with pytest.raises(ValueError, match="bound"):
        AdaptiveCoverageSession(cfg)
    bad = copy.deepcopy(case)
    bad["configuration"]["specification"]["mission"]["min_fraction"] = 0.5
    bad["sha256"] = digest({k: v for k, v in bad.items() if k != "sha256"})
    with pytest.raises(ValueError, match="replay"):
        verify_geo_adaptive(bad)


@pytest.mark.parametrize("change", ["cameras", "gateways", "bank", "nan"])
def test_invalid_bounded_contracts(change):
    doc, source, scene, spec = inputs()
    if change == "cameras":
        spec["mission"]["cameras"] = ["a", "b"]
    elif change == "gateways":
        spec["mission"]["gateways"] = ["b"]
    elif change == "bank":
        spec["max_candidates"] = 1
    else:
        spec["candidate_edge_m"] = float("nan")
    with pytest.raises(ValueError):
        compile_geo_adaptive(doc, source, scene, spec)


def test_release_isolation_and_api_input_dispatch():
    doc, source, scene, spec = inputs()
    spec["mission"]["release_sec"] = 3.0
    c = compile_geo_adaptive(doc, source, scene, spec)
    s = AdaptiveCoverageSession(c["configuration"])
    v = s.observe()
    assert (
        not v["adaptive"]["parents"]
        and not v["adaptive"]["proposals"]
        and not v["adaptive"]["patches"]
    )
    for p in c["mapping"]:
        assert p["aoi_id"] not in canonical_json(v)
    registry = WorkbenchRegistry()
    status, view = registry.handle(
        "POST",
        "/api/mission-workflows/geographic",
        {"creation_key": "adaptive", "inputs": c["inputs"]},
    )
    assert status == 201 and view["geography"]["regions"] == []


@pytest.fixture(scope="module")
def completed(case):
    w = MissionWorkbench.from_geographic_case(case)
    frames = []
    while True:
        v = w.observe()
        frames.append(v)
        if v["done"]:
            break
        r = w.baseline_step(v["observation"]["revision"])
        assert "error" not in r
    return w, frames


def test_online_growth_residual_basis_and_parent_ack(completed):
    w, frames = completed
    assert all(
        e["kind"] != "request" for e in frames[0]["observation"]["native"]["entities"]
    )
    assert frames[0]["observation"]["adaptive"]["patches"] == []
    history = []
    for f in frames:
        a = f["observation"]["adaptive"]
        history.append(len(a["patches"]))
        for p in a["parents"].values():
            if p["delivered"]["fraction"] < p["required_fraction"]:
                assert not p["fulfilled"]
    assert history == sorted(history) and max(history) > 1
    assert w.episode._session.metrics()["success"]
    # A new patch's footprint cell intersects the committed earlier remainder.
    candidates = {c["id"]: c for c in w.episode._session.spec.candidates}
    final = frames[-1]["observation"]["adaptive"]
    for p in final["patches"]:
        before = next(
            f
            for f in frames
            if f["observation"]["native"]["time_sec"] == p["created_sec"]
        )
        evidence = before["observation"]["adaptive"]["parents"][p["parent"]][
            p["basis_kind"]
        ]
        assert digest(evidence) == p["basis_sha256"]
        residual = shapely.from_geojson(json.dumps(evidence["remaining_geometry_m"]))
        cell = shapely.from_geojson(
            json.dumps(candidates[p["candidate_id"]]["geometry_m"])
        )
        assert residual.intersection(cell).area > 0
    record = w.record()
    batch = prepare_training(record)
    assert batch["verified"]["success"] and "sft" in batch["rows"]
    assert mission_report(record)["completed_parents"] == 1
    assert "request_gap" in canonical_json(batch["rows"]["sft"]["messages"])


def test_checkpoint_replay_and_forged_public_progress_rejected(completed):
    w, _ = completed
    assert restore(w.episode._session.checkpoint()).observe() == w.episode.observe()
    r = copy.deepcopy(w.record())
    parent = next(
        iter(r["events"][0]["response"]["observation"]["adaptive"]["parents"].values())
    )
    parent["delivered"]["fraction"] = 1.0
    r["sha256"] = digest({k: v for k, v in r.items() if k != "sha256"})
    with pytest.raises(ValueError, match="replay"):
        prepare_training(r)


def test_single_patch_budget_keeps_parent_incomplete():
    case = compile_geo_adaptive(*inputs("seed-only"))
    w = MissionWorkbench.from_geographic_case(case)
    while not w.episode.done:
        w.baseline_step(w.episode.observe()["revision"])
    r = w.record()
    assert not r["metrics"]["success"] and not r["call_budget_exhausted"]
    assert r["metrics"]["patches_created"] == 1
    assert set(w.training_export()["rows"]) == {"rl"}


def test_ack_serial_mode_blocks_issue_while_capture_awaits_delivery():
    c = compile_geo_adaptive(*inputs("ack-serial"))
    s = AdaptiveCoverageSession(c["configuration"])
    for _ in range(3):
        s.step(
            adaptive_policy(s.observe()),
            expected_revision=s.revision,
            idempotency_key=str(s.revision),
        )
    v = s.observe()
    name = next(iter(v["adaptive"]["parents"]))
    parent = v["adaptive"]["parents"][name]
    assert (
        parent["acquired"]["has_evidence"] and not parent["delivered"]["has_evidence"]
    )
    assert not v["adaptive"]["proposals"][name]["enabled"]
    assert v["adaptive"]["proposals"][name]["basis_kind"] == "delivered"
    before = s.checkpoint()
    with pytest.raises(ValueError):
        s.step(
            {
                "choices": {"@central": ["wait"]},
                "advance_sec": 1.0,
                "request_gap": name,
            },
            expected_revision=s.revision,
            idempotency_key="early",
        )
    assert s.checkpoint() == before
