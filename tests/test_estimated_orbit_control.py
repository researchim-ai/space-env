"""Trainer-only orbital endpoints, public-estimate control and negative baselines."""

import copy
import json

import pytest
from pydantic import ValidationError

from space_env.industrial.campaign import AgentCampaignSession
from space_env.navigation.orbit_control import (
    coast_endpoint,
    estimated_orbit_control,
    orbit_control_policy,
)
from space_env.tasks.campaign import CampaignSpec
from space_env.tasks.schema import TaskSpec


@pytest.mark.parametrize(
    "mutation",
    [
        "not_opted_in",
        "no_sensors",
        "two_phases",
        "early_epoch",
        "resource_limit",
        "relative_goal",
    ],
)
def test_reject_unsafe_sensor_orbit_contract(mutation):
    case = estimated_orbit_control()
    cfg = case["configuration"]
    campaign = cfg["campaign"]
    goal = campaign["phases"][0]["goal"]
    if mutation == "not_opted_in":
        campaign.pop("sensor_orbit_evaluation")
    elif mutation == "no_sensors":
        cfg["task"].pop("navigation_sensors")
    elif mutation == "two_phases":
        phase = copy.deepcopy(campaign["phases"][0])
        phase["id"] = "later"
        phase["goal"]["deadline_sec"] = 101.0
        campaign["phases"].append(phase)
    elif mutation == "early_epoch":
        goal["conditions"][0]["at_sec"] = 90.0
    elif mutation == "resource_limit":
        goal["limits"] = {"a": {"min_propellant_kg": 1.0}}
    else:
        goal["conditions"][0].update(kind="relative_orbit", reference_actor="b")
    with pytest.raises(ValueError):
        AgentCampaignSession(cfg)


def test_plain_sensor_task_still_forbids_physical_goal_projection():
    case = estimated_orbit_control()
    task = case["configuration"]["task"]
    task["goal"] = case["configuration"]["campaign"]["phases"][0]["goal"]
    with pytest.raises(ValidationError, match="goal-error projection"):
        TaskSpec.model_validate(task)


def test_legacy_campaign_serialization_omits_new_opt_in():
    cfg = estimated_orbit_control()["configuration"]["campaign"]
    cfg.pop("sensor_orbit_evaluation")
    assert (
        "sensor_orbit_evaluation" not in CampaignSpec.model_validate(cfg).model_dump()
    )


def test_no_physical_evaluation_or_early_success_before_declared_epoch(monkeypatch):
    import space_env.tasks.campaign as campaign_module

    case = estimated_orbit_control()
    goal = case["configuration"]["campaign"]["phases"][0]["goal"]
    goal["deadline_sec"] = 2.0
    goal["conditions"][0].update(
        at_sec=2.0,
        time_tolerance_sec=1.0,
        require_command=False,
        position_tolerance_m=1e9,
        velocity_tolerance_m_s=1e5,
    )
    calls = []
    evaluate = campaign_module.evaluate_goal

    def checked(goal, runtime, **kwargs):
        calls.append(runtime.time_sec)
        assert runtime.time_sec == 2.0
        return evaluate(goal, runtime, **kwargs)

    monkeypatch.setattr(campaign_module, "evaluate_goal", checked)
    session = AgentCampaignSession(case["configuration"])
    first = session.step(
        {"choices": {"@central": ["wait"]}, "advance_sec": 1.0},
        expected_revision=0,
        idempotency_key="one",
    )
    assert calls == [] and not session.metrics()["terminal"]
    assert "goal" not in first["observation"]["native"]
    session.step(
        {"choices": {"@central": ["wait"]}, "advance_sec": 2.0},
        expected_revision=1,
        idempotency_key="two",
    )
    assert calls == [2.0] and session.metrics()["success"]


@pytest.mark.parametrize(
    "value,duration",
    [
        ([1.0] * 5, 1.0),
        ([float("nan")] * 6, 1.0),
        ([0.0] * 6, 1.0),
        ([7e6, 0.0, 0.0, 0.0, 7500.0, 0.0], -1.0),
    ],
)
def test_invalid_public_coast_inputs(value, duration):
    with pytest.raises(ValueError):
        coast_endpoint(value, duration)


def test_policy_uses_only_supplied_public_state():
    case = estimated_orbit_control()
    session = AgentCampaignSession(case["configuration"])
    view = session.observe()
    copied = json.loads(json.dumps(view))
    assert orbit_control_policy(view, case["public_problem"]) == orbit_control_policy(
        copied, case["public_problem"]
    )
    assert "goal" not in copied["native"]
    actor = next(
        e["values"]
        for e in copied["native"]["entities"]
        if e["id"] == "a" and e["kind"] == "actor"
    )
    assert [
        actor[k] for k in ("r_x_m", "r_y_m", "r_z_m", "v_x_m_s", "v_y_m_s", "v_z_m_s")
    ] == copied["native"]["navigation"]["a"]["estimate_si"]


@pytest.mark.parametrize(
    "profile,variant,success",
    [
        ("nominal", "feedback", True),
        ("delayed", "feedback", True),
        ("blackout", "feedback", False),
        ("nominal", "open_loop", False),
        ("nominal", "wait", False),
    ],
)
def test_feedback_and_controls_against_truth_endpoint(profile, variant, success):
    from examples.modeling.estimated_orbit_study import run

    case = estimated_orbit_control(
        {
            "sensor_profile": profile,
            "error": {"thrust_scale": 0.6, "rotation_vector_rad": [0.15, 0.0, 0.0]},
        }
    )
    record, diagnostics = run(case, variant=variant)
    assert record["metrics"]["success"] is success
    assert diagnostics["endpoint_success"] is success
    assert diagnostics["mass_balance_error_kg"] == pytest.approx(0.0, abs=1e-9)
    assert len(record["events"]) == 50
    assert "truth_state_si" not in json.dumps(record["messages"])
    assert "execution_error" not in json.dumps(record["messages"])
    if success:
        assert diagnostics["position_error_m"] <= 2.0
        assert diagnostics["velocity_error_m_s"] <= 0.06
    else:
        assert (
            diagnostics["position_error_m"] > 2.0
            or diagnostics["velocity_error_m_s"] > 0.06
        )


def test_checkpoint_and_policy_continuation_match():
    from space_env.industrial.session import restore

    case = estimated_orbit_control({"error": {"thrust_scale": 0.6}})
    session = AgentCampaignSession(case["configuration"])
    for i in range(4):
        session.step(
            orbit_control_policy(session.observe(), case["public_problem"]),
            expected_revision=i,
            idempotency_key=str(i),
        )
    other = restore(session.checkpoint())
    for i in range(4, 7):
        action = orbit_control_policy(session.observe(), case["public_problem"])
        assert session.step(
            action, expected_revision=i, idempotency_key=str(i)
        ) == other.step(action, expected_revision=i, idempotency_key=str(i))
