"""RTN direction derivatives, full-trajectory STM and estimator-only prediction."""

import numpy as np
import pytest

from space_env.reference import (
    EOPSeries,
    Epoch,
    ForceModel,
    FrameContext,
    ReferenceState,
    propagate,
)
from space_env.reference.access import ReferenceEphemeris
from space_env.reference.covariance import CovarianceArc, NavigationSettings
from space_env.reference.rtn_linearization import rtn_direction_jacobian
from space_env.reference.thrust import RtnThrust


def direction(state, axis):
    r, v = state[:3], state[3:]
    radial = r / np.linalg.norm(r)
    normal = np.cross(r, v)
    normal /= np.linalg.norm(normal)
    return axis[0] * radial + axis[1] * np.cross(normal, radial) + axis[2] * normal


@pytest.mark.parametrize(
    "axis", [(1.0, 0, 0), (0, 1.0, 0), (0, 0, 1.0), (0.6, 0.8, 0), (0, 0.8, 0.6)]
)
def test_analytic_steering_jacobian_against_independent_centered_differences(axis):
    state = np.array([7e6, 2e5, -1e5, -200.0, 7350.0, 1200.0])
    numerical = np.empty((3, 6))
    for column in range(6):
        step = 1.0 if column < 3 else 0.001
        dx = np.zeros(6)
        dx[column] = step
        numerical[:, column] = (
            direction(state + dx, axis) - direction(state - dx, axis)
        ) / (2 * step)
    np.testing.assert_allclose(
        rtn_direction_jacobian(state, axis), numerical, rtol=2e-7, atol=2e-13
    )


def stm_comparison():
    initial = ReferenceState(
        Epoch.utc("2026-07-18T12:00:00Z"), [7e6, 0, 0], [0, 7400.0, 1400.0]
    )
    state = np.r_[initial.r_m, initial.v_m_s]
    axis = (0.0, 0.8, 0.6)
    context = FrameContext(EOPSeries.packaged())
    model = ForceModel(mass_kg=100.0)

    def trajectory(value):
        thrust = RtnThrust(2.0, 300.0, 90.0, tuple(direction(value, axis)), axis)
        result = propagate(
            ReferenceState(initial.epoch, value[:3], value[3:]),
            60.0,
            context,
            model=model,
            thrust=thrust,
            sample_sec=1.0,
            max_step_sec=2.0,
        )
        return result, thrust

    nominal, thrust = trajectory(state)
    settings = NavigationSettings(
        initial_covariance_si=np.diag([100.0, 100.0, 100.0, 0.01, 0.01, 0.01]).tolist()
    )
    arc = CovarianceArc(
        ReferenceEphemeris.from_result(nominal), settings, model=model, thrust=thrust
    )
    numerical = np.empty((6, 6))
    for column in range(6):
        step = 1.0 if column < 3 else 0.001
        dx = np.zeros(6)
        dx[column] = step
        positive, _ = trajectory(state + dx)
        negative, _ = trajectory(state - dx)
        numerical[:, column] = (
            np.asarray(positive["states_si"][-1]) - negative["states_si"][-1]
        ) / (2 * step)
    return arc, numerical


def test_rtn_stm_matches_twelve_perturbed_nonlinear_trajectories():
    arc, numerical = stm_comparison()
    np.testing.assert_allclose(arc.transition(60.0), numerical, rtol=2e-6, atol=1e-5)
    covariance = arc.covariance(60.0)
    np.testing.assert_allclose(covariance, covariance.T, atol=1e-10)
    assert np.linalg.eigvalsh(covariance).min() > 0


def test_omitting_steering_derivative_is_detectably_wrong(monkeypatch):
    monkeypatch.setattr(
        RtnThrust, "direction_jacobian", lambda self, state: np.zeros((3, 6))
    )
    wrong, numerical = stm_comparison()
    assert np.max(np.abs(wrong.transition(60.0) - numerical)) > 1e-4


@pytest.mark.parametrize(
    "profile", ["nominal", "delayed", "blackout", "cancel", "no_contact"]
)
def test_sensor_estimated_rtn_delivery_and_distinct_tracking_metrics(profile):
    from examples.modeling.rtn_uncertainty_study import run
    from space_env.navigation.rtn_missions import estimated_rtn_mission

    record, diagnostics = run(estimated_rtn_mission({"profile": profile}))
    assert record["metrics"]["success"] is (profile != "no_contact")
    assert abs(diagnostics["mass_error_kg"]) < 1e-9
    assert diagnostics["executed_burn_sec"] == (10.0 if profile == "cancel" else 20.0)
    assert diagnostics["covariance_min_eigenvalue"] >= -1e-8
    if profile == "blackout":
        assert diagnostics["accepted_measurements"] == 0
    else:
        assert diagnostics["accepted_measurements"] > 0
    for event in record["events"]:
        public = event["response"]["observation"]["native"]
        estimate = public["navigation"]["a"]
        actor = next(
            e["values"]
            for e in public["entities"]
            if e["kind"] == "actor" and e["id"] == "a"
        )
        assert [
            actor[k]
            for k in ("r_x_m", "r_y_m", "r_z_m", "v_x_m_s", "v_y_m_s", "v_z_m_s")
        ] == estimate["estimate_si"]
        assert "goal" not in public and "truth_state_si" not in estimate


def test_blackout_uses_estimate_dynamics_not_truth_substitution():
    import copy

    from examples.modeling.rtn_uncertainty_study import run
    from space_env.navigation.rtn_missions import estimated_rtn_mission

    exact = estimated_rtn_mission({"profile": "blackout"})
    for actor, sensor in exact["configuration"]["task"]["navigation_sensors"].items():
        initial = exact["configuration"]["scenario"]["definition"]["orbits"][actor][
            "initial"
        ]
        sensor["initial_estimate_si"] = [*initial["r_m"], *initial["v_m_s"]]
    biased = copy.deepcopy(exact)
    biased["configuration"]["task"]["navigation_sensors"]["a"]["initial_estimate_si"][
        0
    ] += 100.0
    _, first = run(exact)
    _, second = run(biased)
    assert first["truth_state_si"] == second["truth_state_si"]
    assert first["position_error_m"] < 0.001
    assert second["position_error_m"] > 90.0


def test_checkpoint_mid_rtn_prediction_replays_filter_history():
    from space_env.industrial.campaign import AgentCampaignSession
    from space_env.industrial.session import restore
    from space_env.navigation.rtn_missions import (
        estimated_rtn_mission,
        estimated_rtn_policy,
    )

    case = estimated_rtn_mission({"profile": "delayed"})
    session = AgentCampaignSession(case["configuration"])
    for _ in range(2):
        session.step(
            estimated_rtn_policy(session.observe(), case["public_problem"]),
            expected_revision=session.revision,
            idempotency_key=str(session.revision),
        )
    other = restore(session.checkpoint())
    for _ in range(3):
        action = estimated_rtn_policy(session.observe(), case["public_problem"])
        key = str(session.revision)
        assert session.step(
            action, expected_revision=session.revision, idempotency_key=key
        ) == other.step(action, expected_revision=other.revision, idempotency_key=key)
    assert session.checkpoint() == other.checkpoint()


def test_native_covariance_checkpoint_midburn_then_cancel():
    from space_env.industrial.campaign import AgentCampaignSession
    from space_env.industrial.session import restore
    from space_env.tasks.rtn_missions import rtn_mission, rtn_mission_policy

    case = rtn_mission()
    case["configuration"]["scenario"]["definition"]["orbits"]["a"]["navigation"] = {
        "initial_covariance_si": np.eye(6).tolist()
    }
    first = AgentCampaignSession(case["configuration"])
    first.step(
        rtn_mission_policy(first.observe(), case["public_problem"]),
        expected_revision=0,
        idempotency_key="start",
    )
    second = restore(first.checkpoint())
    for action in [
        {"choices": {"@central": ["wait"]}, "advance_sec": 9.0},
        {"choices": {"@central": ["cancel"]}, "advance_sec": 1.0},
    ]:
        key = str(first.revision)
        assert first.step(
            action, expected_revision=first.revision, idempotency_key=key
        ) == second.step(action, expected_revision=second.revision, idempotency_key=key)
    a = first._native._session._runtime.observe("a")["actors"]["a"]["orbit"][
        "covariance_si"
    ]
    b = second._native._session._runtime.observe("a")["actors"]["a"]["orbit"][
        "covariance_si"
    ]
    np.testing.assert_array_equal(a, b)
