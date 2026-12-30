"""Public node telemetry, paid native recovery, causal rollback and power limits."""

import copy

import pytest

from examples.modeling.thermal_recovery_study import inputs
from space_env.industrial.adaptive_coverage import (
    AdaptiveAction,
    AdaptiveCoverageSession,
    AdaptiveSpec,
    adaptive_policy,
)
from space_env.industrial.session import restore
from space_env.tasks.geodata_adaptive import compile_geo_adaptive


def make(profile="heated"):
    return AdaptiveCoverageSession(
        compile_geo_adaptive(*inputs(profile))["configuration"]
    )


def step(s, action=None):
    return s.step(
        action or adaptive_policy(s.observe()),
        expected_revision=s.revision,
        idempotency_key=str(s.revision),
    )


def warm(s):
    for _ in range(20):
        if s.observe()["thermal"]["actors"]["a"]["recovery_conditions_met"]:
            return
        step(s, {"choices": {"@central": ["wait"]}, "advance_sec": 1.0})
    raise AssertionError("declared heater did not warm nodes")


def test_opt_in_and_explicit_operating_limits():
    x = list(inputs())
    x[3].pop("thermal_control")
    assert "thermal_control" not in AdaptiveSpec.model_validate(x[3]).model_dump(
        mode="json"
    )
    assert (
        "thermal"
        not in AdaptiveCoverageSession(
            compile_geo_adaptive(*x)["configuration"]
        ).observe()
    )
    x = list(inputs())
    del x[2]["definition"]["spacecraft_bus"]["a"]["thermal_network"]["nodes"]["camera"][
        "cold_trip_k"
    ]
    with pytest.raises(ValueError, match="explicit cold/hot"):
        compile_geo_adaptive(*x)


def test_observation_is_detached_and_exposes_every_node():
    s = make()
    v = s.observe()["thermal"]["actors"]["a"]
    assert set(v["nodes"]) == {"hull", "camera"}
    assert all(not n["within_trip_limits"] for n in v["nodes"].values())
    assert v["safe"] and not v["recovery_permitted"]
    v["nodes"]["hull"]["temperature_k"] = 999.0
    assert (
        s.observe()["thermal"]["actors"]["a"]["nodes"]["hull"]["temperature_k"] == 244.0
    )


@pytest.mark.parametrize(
    "action",
    [
        {"recover_actor": "a", "advance_sec": 0.5},
        {"recover_actor": "a", "advance_sec": 2.0},
        {"recover_actor": "foreign", "advance_sec": 1.0},
    ],
)
def test_rejected_recovery_is_atomic(action):
    s = make()
    before = s.checkpoint()
    with pytest.raises(ValueError):
        step(s, {"choices": {"@central": ["wait"]}, **action})
    assert s.checkpoint() == before


@pytest.mark.parametrize(
    "extra",
    [
        {"request_gap": "p"},
        {"choices": {"@central": ["capture"]}},
        {"temperature_k": 260.0},
        {"clear_fault": True},
    ],
)
def test_no_generic_injection_or_combined_recovery(extra):
    with pytest.raises(ValueError):
        AdaptiveAction.model_validate(
            {
                "choices": {"@central": ["wait"]},
                "advance_sec": 1.0,
                "recover_actor": "a",
                **extra,
            }
        )


def test_paid_heating_changes_battery_by_native_efficiency():
    hot = make()
    cold = make("unheated")
    for s in (hot, cold):
        for _ in range(5):
            step(s, {"choices": {"@central": ["wait"]}, "advance_sec": 1.0})
    a = hot.observe()["thermal"]["actors"]["a"]
    b = cold.observe()["thermal"]["actors"]["a"]
    assert a["heater_dc_energy_j"] == pytest.approx(200.0, abs=1e-6)
    assert b["heater_dc_energy_j"] == 0
    ea = hot._runtime._backend.mission.energy_wh["a"]
    eb = cold._runtime._backend.mission.energy_wh["a"]
    assert eb - ea == pytest.approx(200 / (3600 * 0.9), abs=1e-8)
    assert sum(n["heater_dc_energy_j"] for n in a["nodes"].values()) == pytest.approx(
        a["heater_dc_energy_j"]
    )


def test_recovery_charges_time_and_keeps_temperatures_continuous():
    s = make()
    warm(s)
    before = s.observe()["thermal"]["actors"]["a"]
    t = s._runtime.time_sec
    assert before["safe"] and before["recovery_permitted"]
    response = step(s)
    after = s.observe()["thermal"]["actors"]["a"]
    assert not after["safe"]
    assert s._runtime.time_sec - t == 1.0
    assert response["elapsed_sec"] == 1.0
    assert all(
        after["nodes"][k]["temperature_k"] >= n["temperature_k"] - 1.0
        for k, n in before["nodes"].items()
    )
    assert after["heater_dc_energy_j"] >= before["heater_dc_energy_j"]
    assert restore(s.checkpoint()).observe() == s.observe()
    before = s.checkpoint()
    with pytest.raises(ValueError):
        step(
            s,
            {
                "choices": {"@central": ["wait"]},
                "advance_sec": 1.0,
                "recover_actor": "a",
            },
        )
    assert before == s.checkpoint()


def test_recovery_does_not_clear_operator_isolation():
    s = make()
    warm(s)
    r = s._runtime
    r.inject(
        [
            {
                "id": "operator-isolation",
                "type": "spacecraft_safe_mode",
                "time_sec": r.time_sec,
                "source": "test operator",
                "reason": "isolate",
                "payload": {"actor": "a"},
            }
        ],
        expected_revision=r.revision,
        idempotency_key="isolate",
    )
    row = s.observe()["thermal"]["actors"]["a"]
    assert not row["recovery_permitted"] and "operator" in row["safe_reasons"]
    with pytest.raises(ValueError):
        step(
            s,
            {
                "choices": {"@central": ["wait"]},
                "advance_sec": 1.0,
                "recover_actor": "a",
            },
        )
    assert "operator" in s.observe()["thermal"]["actors"]["a"]["safe_reasons"]


def test_projection_failure_rolls_back_native_recovery_and_energy(monkeypatch):
    s = make()
    warm(s)
    before = s.checkpoint()
    original = s._view

    def fail(runtime, *args, **kwargs):
        if not runtime.observe("a")["actors"]["a"]["spacecraft_bus"]["safe"]:
            raise ValueError("after recovery")
        return original(runtime, *args, **kwargs)

    monkeypatch.setattr(s, "_view", fail)
    with pytest.raises(ValueError, match="after recovery"):
        step(s)
    monkeypatch.setattr(s, "_view", original)
    assert s.checkpoint() == before
    step(s)
    assert not s.observe()["thermal"]["actors"]["a"]["safe"]


@pytest.mark.parametrize("profile", ["reserve", "priority-limited", "no-recovery"])
def test_power_and_permission_controls_do_not_grant_recovery(profile):
    s = make(profile)
    for _ in range(10):
        step(s)
    a = s.observe()["thermal"]["actors"]["a"]
    assert not a["recovery_permitted"]
    assert a["heater_power_w"] <= a["max_load_w"]
    if profile == "reserve":
        assert a["heater_dc_energy_j"] == 0 and any(
            n["heater_requested"] for n in a["nodes"].values()
        )
    if profile == "priority-limited":
        assert (
            a["nodes"]["hull"]["heater_dc_energy_j"] > 0
            and a["nodes"]["camera"]["heater_dc_energy_j"] == 0
        )
    if profile == "no-recovery":
        assert a["recovery_conditions_met"] and a["safe"]


def test_warm_maximum_is_not_enough_for_recovery():
    values = list(inputs())
    values[2]["definition"]["spacecraft_bus"]["a"]["thermal_network"]["nodes"][
        "camera"
    ]["initial_k"] = 255.0
    s = AdaptiveCoverageSession(compile_geo_adaptive(*values)["configuration"])
    row = s.observe()["thermal"]["actors"]["a"]
    assert max(n["temperature_k"] for n in row["nodes"].values()) >= 250.0
    assert min(n["temperature_k"] for n in row["nodes"].values()) < 250.0
    assert not row["recovery_permitted"]


def test_recovery_does_not_clear_a_subsystem_fault():
    s = make()
    warm(s)
    r = s._runtime
    r.inject(
        [
            {
                "id": "radio-fault",
                "type": "spacecraft_fault",
                "time_sec": r.time_sec,
                "source": "test stimulus",
                "reason": "hardware unavailable",
                "payload": {"actor": "a", "subsystem": "radio"},
            }
        ],
        expected_revision=r.revision,
        idempotency_key="fault",
    )
    before = s._runtime.observe()
    assert not s.observe()["thermal"]["actors"]["a"]["recovery_permitted"]
    with pytest.raises(ValueError):
        step(
            s,
            {
                "choices": {"@central": ["wait"]},
                "advance_sec": 1.0,
                "recover_actor": "a",
            },
        )
    assert s._runtime.observe() == before


def test_minimum_context_keeps_thermal_reference():
    import json

    from space_env.industrial.compact import CompactTransport, project_public
    from space_env.simulation.snapshot import digest

    public = make().observe()
    public.update({f"large-{i}": i for i in range(300)})
    projected, refs = project_public(public, CompactTransport(observation_bytes=4096))
    section = projected["sections"]["thermal"]
    assert json.loads(refs[section["reference_id"]]) == public["thermal"]
    assert section["sha256"] == digest(public["thermal"])


def test_future_fleet_fault_is_not_exposed_by_thermal_projection():
    from examples.modeling.fleet_monitoring_study import inputs as fleet_inputs

    values = list(fleet_inputs("fault-switch"))
    network = inputs()[2]["definition"]["spacecraft_bus"]["a"]["thermal_network"]
    for actor in values[3]["mission"]["cameras"]:
        values[2]["definition"]["spacecraft_bus"][actor]["thermal_network"] = (
            copy.deepcopy(network)
        )
    values[3]["thermal_control"] = {}
    case = compile_geo_adaptive(*values)
    clean = copy.deepcopy(case["configuration"])
    clean["specification"]["fleet"]["faults"] = []
    assert (
        AdaptiveCoverageSession(case["configuration"]).observe()
        == AdaptiveCoverageSession(clean).observe()
    )
