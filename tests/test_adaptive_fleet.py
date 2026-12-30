"""Explicit native owners, causal faults and joint current resource constraints."""

import copy
import json

import pytest

from examples.modeling.fleet_monitoring_study import inputs
from space_env.api.mission_workbench import WorkbenchRegistry
from space_env.industrial.adaptive_coverage import (
    AdaptiveAction,
    AdaptiveCoverageSession,
    AdaptiveSpec,
    adaptive_policy,
)
from space_env.industrial.agent import IndustrialEpisode
from space_env.industrial.compact import CompactTransport, project_public
from space_env.industrial.fleet import FleetSpec, fault_retry
from space_env.industrial.session import restore
from space_env.simulation.snapshot import canonical_json, digest
from space_env.tasks.geodata_adaptive import compile_geo_adaptive


@pytest.mark.parametrize(
    "bad",
    [
        {"max_inflight_per_actor": True},
        {"max_inflight_per_actor": 3},
        {"max_attempts_per_candidate": 0},
        {"max_attempts_per_candidate": 5},
        {"unknown": True},
        {
            "faults": [
                {
                    "id": "x",
                    "at_sec": float("nan"),
                    "actor": "a",
                    "subsystem": "payload",
                }
            ]
        },
        {"faults": [{"id": " ", "at_sec": 0.0, "actor": "a", "subsystem": "payload"}]},
        {
            "faults": [
                {
                    "id": "clear",
                    "at_sec": 0.0,
                    "actor": "a",
                    "subsystem": "payload",
                    "active": False,
                }
            ]
        },
        {
            "faults": [
                {"id": "x", "at_sec": 0.0, "actor": "a", "subsystem": "payload"},
                {"id": "x", "at_sec": 1.0, "actor": "a", "subsystem": "payload"},
            ]
        },
        {
            "faults": [
                {"id": "first", "at_sec": 0.0, "actor": "a", "subsystem": "payload"},
                {"id": "again", "at_sec": 1.0, "actor": "a", "subsystem": "payload"},
            ]
        },
        {
            "faults": [
                {"id": "later", "at_sec": 2.0, "actor": "a", "subsystem": "payload"},
                {"id": "before", "at_sec": 1.0, "actor": "b", "subsystem": "radio"},
            ]
        },
    ],
)
def test_strict_fleet_spec(bad):
    with pytest.raises(ValueError):
        FleetSpec.model_validate(bad)


@pytest.fixture(scope="module")
def case():
    return compile_geo_adaptive(*inputs("parallel"))


@pytest.fixture(scope="module")
def fault_case():
    return compile_geo_adaptive(*inputs("capture-fault"))


def step(s):
    return s.step(
        adaptive_policy(s.observe()),
        expected_revision=s.revision,
        idempotency_key=str(s.revision),
    )


def test_compiler_preserves_all_declared_hardware_and_private_faults():
    doc, source, scene, spec = inputs("fault-switch")
    case = compile_geo_adaptive(doc, source, scene, spec)
    for key in ("orbits", "spacecraft_bus", "acquisition_sensors", "operations"):
        assert (
            case["configuration"]["scenario"]["definition"][key]
            == scene["definition"][key]
        )
    assert "faults" not in case["public_contract"]["fleet"]
    episode = IndustrialEpisode(
        AdaptiveCoverageSession(case["configuration"]),
        transport={},
        task_text=case["public_brief"] + canonical_json(case["public_contract"]),
    )
    public = canonical_json(episode._messages)
    assert "private-later-payload-fault" not in public
    assert "private-later-payload-fault" not in canonical_json(
        episode._session.observe()
    )


def test_future_fault_does_not_change_any_current_public_field(case):
    cfg = copy.deepcopy(case["configuration"])
    cfg["specification"]["revisit"] = {
        "windows": [
            {"id": "first", "release_sec": 0.0, "deadline_sec": 10.0},
            {"id": "next", "release_sec": 12.0, "deadline_sec": 32.0},
        ]
    }
    clean = AdaptiveCoverageSession(cfg).observe()
    cfg["specification"]["fleet"]["faults"] = [
        {"id": "private-future", "at_sec": 3.25, "actor": "a", "subsystem": "payload"}
    ]
    fault = AdaptiveCoverageSession(cfg).observe()
    assert canonical_json(clean) == canonical_json(fault)


def test_mode_is_opt_in_and_limited(case):
    spec = copy.deepcopy(case["specification"])
    spec.pop("fleet")
    with pytest.raises(ValueError, match="one camera"):
        AdaptiveSpec.model_validate(spec)
    spec["mission"]["cameras"] = ["a"]
    assert "fleet" not in AdaptiveSpec.model_validate(spec).model_dump(mode="json")
    spec["fleet"] = {}
    with pytest.raises(ValueError, match="2-4"):
        AdaptiveSpec.model_validate(spec)
    spec = copy.deepcopy(case["specification"])
    spec["fleet"]["faults"] = [
        {"id": "bad", "at_sec": 1.0, "actor": "c", "subsystem": "payload"}
    ]
    with pytest.raises(ValueError, match="declared cameras"):
        AdaptiveSpec.model_validate(spec)


def test_actor_selector_only_on_dispatch():
    with pytest.raises(ValueError, match="request_actor"):
        AdaptiveAction.model_validate(
            {
                "request_actor": "a",
                "choices": {"@central": ["wait"]},
                "advance_sec": 1.0,
            }
        )


def test_missing_sensor_rejected_for_direct_configuration(case):
    cfg = copy.deepcopy(case["configuration"])
    cfg["scenario"]["definition"]["acquisition_sensors"].pop("b")
    with pytest.raises(ValueError, match="sensors"):
        AdaptiveCoverageSession(cfg)


def test_actor_dispatch_is_required_and_native_eligibility_is_pinned(case):
    s = AdaptiveCoverageSession(case["configuration"])
    action = adaptive_policy(s.observe())
    before = s.checkpoint()
    with pytest.raises(ValueError, match="explicit"):
        s.step(
            {k: v for k, v in action.items() if k != "request_actor"},
            expected_revision=0,
            idempotency_key="missing",
        )
    assert s.checkpoint() == before
    step(s)
    p = s._patches[0]
    row = s._runtime.observe(p["actor"])["actors"][p["actor"]]["lifecycle"]["requests"][
        0
    ]
    assert row["eligible_actors"] == [p["actor"]] and row["actor"] is None
    action = adaptive_policy(s.observe())
    assert action["request_actor"] != p["actor"]
    before = s.checkpoint()
    with pytest.raises(ValueError, match="available"):
        s.step(
            {**action, "request_actor": p["actor"]},
            expected_revision=s.revision,
            idempotency_key="busy",
        )
    assert s.checkpoint() == before


def test_two_cameras_share_wall_clock_and_keep_native_owners(case):
    s = AdaptiveCoverageSession(case["configuration"])
    step(s)
    step(s)
    assert {p["actor"] for p in s._patches} == {"a", "b"}
    assert len({p["parent"] for p in s._patches}) == 2
    action = adaptive_policy(s.observe())
    assert len(action["choices"]["@central"]) == 2
    start = s._runtime.time_sec
    step(s)
    assert s._runtime.time_sec - start == 1.0
    commands = [
        r for r in s._runtime.command_status() if r["command"]["kind"] == "imaging"
    ]
    assert {r["command"]["actor_id"] for r in commands} == {"a", "b"}
    assert len({r["start_sec"] for r in commands}) == 1
    assignments = s.observe()["fleet"]["assignments"]
    assert all(r["native_actor"] == r["reserved_actor"] for r in assignments.values())
    assert restore(s.checkpoint()).observe() == s.observe()


def test_shared_ground_terminal_overbooking_rolls_back_both_intents(case):
    s = AdaptiveCoverageSession(case["configuration"])
    for _ in range(15):
        rows = [
            r
            for r in s.observe()["native"]["catalogue"]
            if r["enabled"]
            and r.get("commands")
            and r["commands"][0]["kind"] == "downlink"
        ]
        if len(rows) == 2:
            break
        step(s)
    assert len(rows) == 2 and s._runtime.station_observation("Ground")["terminals"] == 1
    before = s.checkpoint()
    with pytest.raises(ValueError, match="ground terminal"):
        s.step(
            {"choices": {"@central": [r["id"] for r in rows]}, "advance_sec": 1.0},
            expected_revision=s.revision,
            idempotency_key="overbook",
        )
    assert s.checkpoint() == before


@pytest.mark.parametrize("mode", ["duplicate", "wait-mix", "same-actor"])
def test_illegal_joint_batch_has_no_partial_effects(case, mode):
    s = AdaptiveCoverageSession(case["configuration"])
    step(s)
    step(s)
    rows = s.observe()["native"]["catalogue"]
    imaging = next(
        r for r in rows if r.get("commands") and r["commands"][0]["kind"] == "imaging"
    )
    choices = (
        [imaging["id"], imaging["id"]]
        if mode == "duplicate"
        else ["wait", imaging["id"]]
        if mode == "wait-mix"
        else [
            imaging["id"],
            next(
                r["id"]
                for r in rows
                if r.get("commands")
                and r["commands"][0]["kind"] == "slew"
                and r["commands"][0]["actor_id"] == imaging["commands"][0]["actor_id"]
            ),
        ]
    )
    before = s.checkpoint()
    with pytest.raises(ValueError):
        s.step(
            {"choices": {"@central": choices}, "advance_sec": 1.0},
            expected_revision=s.revision,
            idempotency_key="invalid",
        )
    assert s.checkpoint() == before


def test_fault_is_causal_and_replacement_uses_a_new_chain(fault_case):
    s = AdaptiveCoverageSession(fault_case["configuration"])
    assert not s.observe()["environment_events"]
    step(s)
    step(s)
    view = s.observe()
    assert view["native"]["time_sec"] == 2.0
    assert view["fleet"]["actors"]["a"]["reason"] == "fault"
    assert (
        len(view["environment_events"]) == 1
        and view["environment_events"][0]["accepted"]
    )
    action = adaptive_policy(view)
    assert action["request_actor"] == "b"
    old = copy.deepcopy(s._patches[0])
    step(s)
    new = s._patches[1]
    assert old["candidate_id"] == new["candidate_id"] and old["raw_id"] != new["raw_id"]
    assert s._patches[0] == old and new["actor"] == "b"
    assert restore(s.checkpoint()).observe() == s.observe()


def test_fault_at_fractional_time_is_applied_once_and_recovery_is_causal(case):
    cfg = copy.deepcopy(case["configuration"])
    cfg["specification"]["fleet"]["faults"] = [
        {"id": "fault", "at_sec": 0.3, "actor": "a", "subsystem": "payload"},
        {
            "id": "recover",
            "at_sec": 0.6,
            "actor": "a",
            "subsystem": "payload",
            "active": False,
        },
    ]
    s = AdaptiveCoverageSession(cfg)
    wait = {"choices": {"@central": ["wait"]}, "advance_sec": 1.0}
    s.step(wait, expected_revision=0, idempotency_key="fault")
    assert s._runtime.time_sec == 0.3 and s.observe()["fleet"]["actors"]["a"][
        "faults"
    ] == ["payload"]
    assert len(s.observe()["environment_events"]) == 1
    s.step(wait, expected_revision=1, idempotency_key="recover")
    assert (
        s._runtime.time_sec == 0.6 and not s.observe()["fleet"]["actors"]["a"]["faults"]
    )
    assert (
        len(s.observe()["environment_events"]) == 2 and s._fleet_driver["cursor"] == 2
    )


def test_fault_projection_failure_rolls_back_stimulus_cursor_and_native_state(
    fault_case, monkeypatch
):
    s = AdaptiveCoverageSession(fault_case["configuration"])
    step(s)
    before = s.checkpoint()
    original = s._view

    def reject(runtime, patches, revision, visits=None, fleet_driver=None):
        if fleet_driver and fleet_driver["cursor"]:
            raise ValueError("fault projection rejected")
        return original(runtime, patches, revision, visits, fleet_driver)

    monkeypatch.setattr(s, "_view", reject)
    with pytest.raises(ValueError, match="fault projection"):
        step(s)
    assert s.checkpoint() == before and s._fleet_driver["cursor"] == 0


def test_joint_projection_failure_rolls_back_all_actor_commands(case, monkeypatch):
    s = AdaptiveCoverageSession(case["configuration"])
    step(s)
    step(s)
    before = s.checkpoint()
    original = s._view

    def reject(runtime, patches, revision, visits=None, fleet_driver=None):
        if runtime is not s._runtime:
            raise ValueError("joint projection rejected")
        return original(runtime, patches, revision, visits, fleet_driver)

    monkeypatch.setattr(s, "_view", reject)
    with pytest.raises(ValueError, match="joint projection"):
        step(s)
    assert s.checkpoint() == before


def test_fault_retry_limit_and_healthy_owner_cannot_be_bypassed():
    entries = [{"candidate_id": "c", "request_id": "r", "actor": "a"}]
    statuses = {"a": {"safe": False, "faults": []}}
    requests = {"r": {"status": "active"}}
    assert not fault_retry("c", entries, statuses, requests, 2)
    statuses["a"]["faults"] = ["payload"]
    assert fault_retry("c", entries, statuses, requests, 2)
    assert not fault_retry("c", entries, statuses, requests, 1)


def test_minimum_context_preserves_public_fleet_reference(case):
    view = AdaptiveCoverageSession(case["configuration"]).observe()
    view.update({f"large-public-{i}": i for i in range(300)})
    projected, refs = project_public(view, CompactTransport(observation_bytes=4096))
    d = projected["sections"]["fleet"]
    assert json.loads(refs[d["reference_id"]]) == view["fleet"] and d[
        "sha256"
    ] == digest(view["fleet"])


def test_api_import_preserves_explicit_owner_and_hides_future_faults():
    doc, source, scene, spec = inputs("fault-switch")
    registry = WorkbenchRegistry()
    base = "/api/mission-workflows"
    status, view = registry.handle(
        "POST",
        base + "/geographic",
        {
            "creation_key": "fleet",
            "inputs": {
                "geojson": doc,
                "source": source,
                "scene": scene,
                "specification": spec,
            },
            "transport": {},
        },
    )
    assert status == 201 and set(view["observation"]["fleet"]["actors"]) == {"a", "b"}
    assert "private-later-payload-fault" not in canonical_json(view)
    route = base + "/" + view["session_id"]
    step_view = registry.handle(
        "POST", route + "/baseline-step", {"expected_revision": 0}
    )[1]
    assert step_view["observation"]["adaptive"]["patches"][0]["actor"] == "a"
    assert registry.handle("GET", route + "/training")[0] == 409
