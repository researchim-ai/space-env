"""Native state-dependent steering and explicit unsupported estimator boundaries."""

import copy
import math

import numpy as np
import pytest

from examples.modeling.rtn_missions_study import run
from space_env.industrial.campaign import AgentCampaignSession
from space_env.industrial.session import restore
from space_env.reference.thrust import RtnThrust
from space_env.runtime.schema import BurnSpec
from space_env.tasks.rtn_missions import (
    AXES,
    rtn_mission,
    rtn_mission_policy,
)
from space_env.validation.rtn_reference import integrate_rtn


def test_old_gcrs_envelope_preserved_and_frame_ambiguity_rejected():
    old = {"frame": "GCRS", "direction_gcrs": [0.0, 1.0, 0.0], "thrust_n": 2.0}
    assert BurnSpec.model_validate(old).model_dump(mode="json") == old
    for invalid in [
        {"frame": "RTN", "direction_gcrs": [0.0, 1.0, 0.0], "thrust_n": 2.0},
        {"frame": "RTN", "direction_rtn": [1.0, 1.0, 0.0], "thrust_n": 2.0},
        {**old, "direction_rtn": [0.0, 1.0, 0.0]},
    ]:
        with pytest.raises(ValueError):
            BurnSpec.model_validate(invalid)


def test_rtn_direction_follows_state_instead_of_initial_inertial_direction():
    thrust = RtnThrust(2.0, 300.0, 90.0, (0.0, 1.0, 0.0), (0.0, 1.0, 0.0))
    np.testing.assert_allclose(
        thrust.direction_from_state([7000000.0, 0, 0, 0, 7500.0, 0]), [0, 1, 0]
    )
    np.testing.assert_allclose(
        thrust.direction_from_state([0, 7000000.0, 0, -7500.0, 0, 0]), [-1, 0, 0]
    )
    with pytest.raises(ValueError, match="instantaneous"):
        thrust.direction_at(10)


def test_cancellation_between_ephemeris_samples_preserves_flow_and_state():
    record, native = run(rtn_mission({"duration_sec": 137.4}), "cancel")
    assert not record["metrics"]["success"]
    assert native["executed_burn_sec"] == pytest.approx(68.7)
    # Cancellation uses the declared sampled ephemeris; test its off-grid error
    # separately from exact sample-boundary comparisons in the suite.
    assert native["position_error_m"] < 0.02 and native["velocity_error_m_s"] < 1e-4
    assert abs(native["mass_error_kg"]) < 1e-9
    fine_case = rtn_mission({"duration_sec": 137.4})
    fine_case["configuration"]["scenario"]["definition"]["orbits"]["a"][
        "integration"
    ].update(sample_sec=1.0, max_step_sec=1.0)
    _, fine = run(fine_case, "cancel")
    assert fine["position_error_m"] < native["position_error_m"]
    assert fine["velocity_error_m_s"] < native["velocity_error_m_s"]
    assert fine["position_error_m"] < 0.001 and fine["velocity_error_m_s"] < 2e-5


@pytest.mark.parametrize("mission", AXES)
@pytest.mark.parametrize("variant", ["nominal", "wait", "short", "reverse", "cancel"])
def test_actual_rtn_trajectories_and_independent_reference(mission, variant):
    case = rtn_mission({"mission": mission})
    record, native = run(case, variant)
    assert record["metrics"]["success"] is (variant == "nominal")
    assert native["position_error_m"] < 0.02 and native["velocity_error_m_s"] < 2e-5
    assert abs(native["mass_error_kg"]) < 1e-9
    expected = (
        0.0 if variant == "wait" else 60.0 if variant in {"short", "cancel"} else 120.0
    )
    assert native["executed_burn_sec"] == expected


def test_frozen_direction_is_a_different_physical_model_and_no_fuel_rejects():
    case = rtn_mission()
    good, nominal = run(case)
    bad, frozen = run(case, "frozen")
    assert good["metrics"]["success"] and not bad["metrics"]["success"]
    assert (
        math.dist(nominal["orbit"]["state_si"][:3], frozen["orbit"]["state_si"][:3]) > 1
    )
    record, native = run(rtn_mission({"propellant_kg": 0.0}))
    assert not record["metrics"]["success"] and native["executed_burn_sec"] == 0
    assert native["orbit"]["propellant_kg"] == 0


def test_midburn_checkpoint_cancellation_stops_actual_flow():
    case = rtn_mission()
    session = AgentCampaignSession(case["configuration"])
    session.step(
        rtn_mission_policy(session.observe(), case["public_problem"]),
        expected_revision=0,
        idempotency_key="start",
    )
    other = restore(session.checkpoint())
    action = {"choices": {"@central": ["wait"]}, "advance_sec": 59.0}
    assert session.step(
        action, expected_revision=1, idempotency_key="coast"
    ) == other.step(action, expected_revision=1, idempotency_key="coast")
    for current in (session, other):
        current.step(
            {"choices": {"@central": ["cancel"]}, "advance_sec": 1.0},
            expected_revision=2,
            idempotency_key="stop",
        )
    assert session.checkpoint() == other.checkpoint()


def test_independent_reference_step_halving_and_detached_target_cache():
    case = rtn_mission()
    initial = case["configuration"]["scenario"]["definition"]["orbits"]["a"]["initial"]
    args = {
        "state": [*initial["r_m"], *initial["v_m_s"]],
        "mass_kg": 100.0,
        "thrust_n": 2.0,
        "isp_s": 300.0,
        "duration_sec": 120.0,
        "horizon_sec": 240.0,
        "direction_rtn": (0.0, 1.0, 0.0),
    }
    coarse = integrate_rtn(**args, step_sec=0.25)
    fine = integrate_rtn(**args, step_sec=0.125)
    assert math.dist(coarse["state_si"][:3], fine["state_si"][:3]) < 1e-4
    case["reference"]["state_si"][0] = 0
    assert rtn_mission()["reference"]["state_si"][0] != 0


def test_rtn_sensor_control_is_rejected_before_execution():
    from space_env.navigation.finite_suite import compile_suite
    from space_env.tasks.schema import TaskSpec

    case = copy.deepcopy(compile_suite()[0])
    task = case["task"]
    command = next(
        c
        for a in task["actions"]
        for c in a.get("commands", [])
        if c["kind"] == "finite_burn"
    )
    command["burn"] = {
        "frame": "RTN",
        "direction_rtn": [0.0, 1.0, 0.0],
        "thrust_n": 2.0,
    }
    with pytest.raises(ValueError, match="RTN"):
        TaskSpec.model_validate(task)


def test_rtn_covariance_profile_uses_state_dependent_linearization():
    case = rtn_mission()
    cfg = copy.deepcopy(case["configuration"])
    cfg["scenario"]["definition"]["orbits"]["a"]["navigation"] = {
        "initial_covariance_si": np.eye(6).tolist()
    }
    session = AgentCampaignSession(cfg)
    response = session.step(
        rtn_mission_policy(session.observe(), case["public_problem"]),
        expected_revision=0,
        idempotency_key="reject",
    )
    assert response["feedback"]["accepted"]
    assert session.observe()["native"]["time_sec"] == 1.0
    covariance = session._native._session._runtime.observe("a")["actors"]["a"]["orbit"][
        "covariance_si"
    ]
    assert np.linalg.eigvalsh(covariance).min() >= -1e-8


@pytest.mark.parametrize("state", [[0.0] * 6, [7000000.0, 0, 0, 100.0, 0, 0]])
def test_independent_reference_rejects_degenerate_frame(state):
    with pytest.raises(ValueError):
        integrate_rtn(
            state,
            mass_kg=100.0,
            thrust_n=2.0,
            isp_s=300.0,
            duration_sec=120.0,
            horizon_sec=240.0,
            direction_rtn=(0.0, 1.0, 0.0),
        )


def test_radial_sign_is_distinguished_by_eccentricity_vector_and_gym_features():
    from space_env.reference.elements import elliptic_elements
    from space_env.tasks import MissionTaskEnv
    from space_env.tasks.goals import OrbitElementsGoal, goal_columns
    from space_env.tasks.rtn_missions import rtn_recipe

    case = rtn_mission({"mission": "radial_out"})
    good, forward = run(case)
    bad, reverse = run(case, "reverse")
    first = elliptic_elements(forward["orbit"]["state_si"])
    second = elliptic_elements(reverse["orbit"]["state_si"])
    assert abs(first["perigee_radius_m"] - second["perigee_radius_m"]) < 0.5
    assert (
        math.dist(first["eccentricity_vector_gcrs"], second["eccentricity_vector_gcrs"])
        > 1e-4
    )
    assert good["metrics"]["success"] and not bad["metrics"]["success"]
    recipe = rtn_recipe({"mission": "radial_out"})
    env = MissionTaskEnv(recipe["scenario"], recipe["task"])
    observation, _ = env.reset()
    assert env.observation_space.contains(observation)
    assert (
        observation["goal_feature_mask"][
            0, goal_columns(env._task.goal).index("target_eccentricity_x")
        ]
        == 1
    )
    goal = copy.deepcopy(recipe["task"]["goal"]["conditions"][0])
    goal.pop("eccentricity_vector_tolerance")
    with pytest.raises(ValueError, match="together"):
        OrbitElementsGoal.model_validate(goal)
