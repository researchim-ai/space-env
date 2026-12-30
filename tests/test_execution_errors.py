"""Actual finite-burn biases, independent mass/direction checks and no oracle EKF."""

import copy
import json

import numpy as np
import pytest
from pydantic import ValidationError

from space_env.reference.dynamic import PropulsionSettings
from space_env.reference.execution import FiniteBurnError, apply_execution_error
from space_env.reference.thrust import FiniteThrust, RtnThrust


@pytest.mark.parametrize("value", [0.0, -1.0, float("nan"), float("inf"), True, 2.1])
def test_invalid_execution_scales(value):
    with pytest.raises(ValidationError):
        FiniteBurnError(thrust_scale=value)
    with pytest.raises(ValidationError):
        FiniteBurnError(isp_scale=value)


@pytest.mark.parametrize(
    "axis", [(float("nan"), 0.0, 0.0), (4.0, 0.0, 0.0), (0.0, 0.0)]
)
def test_invalid_execution_rotation(axis):
    with pytest.raises(ValidationError):
        FiniteBurnError(rotation_vector_rad=axis)


def test_legacy_propulsion_serialization_and_unmodified_law():
    raw = {
        "dry_mass_kg": 90.0,
        "propellant_kg": 10.0,
        "isp_s": 300.0,
        "max_thrust_n": 2.0,
    }
    settings = PropulsionSettings(**raw)
    assert "finite_burn_error" not in settings.model_dump(mode="json")
    thrust = FiniteThrust(1.0, 300.0, 90.0, (1.0, 0.0, 0.0))
    assert apply_execution_error(thrust, None, None) is thrust


@pytest.mark.parametrize("frame", ["GCRS", "RTN"])
def test_actual_force_mass_and_rotated_jacobian(frame):
    initial = np.array([7e6, 0.0, 0.0, 0.0, 7500.0, 0.0])
    nominal = FiniteThrust(1.0, 300.0, 90.0, (1.0, 0.0, 0.0))
    if frame == "RTN":
        nominal = RtnThrust(1.0, 300.0, 90.0, (1.0, 0.0, 0.0), (1.0, 0.0, 0.0))
    error = FiniteBurnError(
        thrust_scale=0.8, isp_scale=0.5, rotation_vector_rad=(0.0, 0.0, np.pi / 2)
    )
    actual = apply_execution_error(nominal, error, initial)
    direction = (
        actual.direction_from_state(initial)
        if frame == "RTN"
        else actual.direction_at(0.0)
    )
    np.testing.assert_allclose(direction, [0.0, 1.0, 0.0], atol=1e-15)
    assert actual.mass(100.0, 20.0) == pytest.approx(
        100.0 - 0.8 * 20.0 / (150.0 * 9.80665)
    )
    assert actual.fuel_seconds(100.0) == pytest.approx(10.0 * 150.0 * 9.80665 / 0.8)
    manifest = actual.manifest()
    assert manifest["requested_thrust_n"] == 1.0
    assert manifest["thrust_n"] == 0.8
    json.dumps(manifest, allow_nan=False)
    if frame == "RTN":
        finite = np.empty((3, 6))
        for col in range(6):
            step = 1.0 if col < 3 else 0.001
            dx = np.zeros(6)
            dx[col] = step
            finite[:, col] = (
                actual.direction_from_state(initial + dx)
                - actual.direction_from_state(initial - dx)
            ) / (2 * step)
        np.testing.assert_allclose(
            actual.direction_jacobian(initial), finite, atol=1e-12, rtol=1e-6
        )


def exact_blackout(error=None, sensor="blackout"):
    from space_env.navigation.execution_missions import execution_rtn_mission

    case = execution_rtn_mission({"error": error or {}, "sensor_profile": sensor})
    for actor, spec in case["configuration"]["task"]["navigation_sensors"].items():
        initial = case["configuration"]["scenario"]["definition"]["orbits"][actor][
            "initial"
        ]
        spec["initial_estimate_si"] = [*initial["r_m"], *initial["v_m_s"]]
    return case


def test_blackout_nominal_estimator_cannot_read_execution_truth():
    from examples.modeling.rtn_uncertainty_study import run

    nominal = exact_blackout()
    biased = exact_blackout(
        {"thrust_scale": 0.5, "isp_scale": 0.8, "rotation_vector_rad": [0.1, 0.0, 0.0]}
    )
    assert nominal["public_problem"] == biased["public_problem"]
    assert nominal["public_brief"] == biased["public_brief"]
    first, d0 = run(nominal)
    second, d1 = run(biased)
    assert d0["estimate_si"] == d1["estimate_si"]
    assert d0["covariance_si"] == d1["covariance_si"]
    assert (
        np.linalg.norm(np.asarray(d0["truth_state_si"])[:3] - d1["truth_state_si"][:3])
        > 0.5
    )
    assert d0["position_error_m"] < 0.001
    assert d1["position_error_m"] > 0.5
    assert d1["accepted_measurements"] == 0
    for record in (first, second):
        text = json.dumps(record["messages"])
        assert "execution_error" not in text and "truth_state_si" not in text
    execution = d1["maneuvers"][0]["execution"]
    assert execution["requested_thrust_n"] == 0.5
    assert execution["thrust_n"] == 0.25


def test_biased_cancel_mass_and_checkpoint_replay():
    from space_env.industrial.campaign import AgentCampaignSession
    from space_env.industrial.session import restore
    from space_env.navigation.rtn_missions import estimated_rtn_policy

    case = exact_blackout({"thrust_scale": 0.5, "isp_scale": 0.8}, sensor="cancel")
    session = AgentCampaignSession(case["configuration"])
    for i in range(2):
        session.step(
            estimated_rtn_policy(session.observe(), case["public_problem"]),
            expected_revision=session.revision,
            idempotency_key=str(i),
        )
    other = restore(session.checkpoint())
    while not session._done:
        action = estimated_rtn_policy(session.observe(), case["public_problem"])
        revision = session.revision
        assert session.step(
            action, expected_revision=revision, idempotency_key=str(revision)
        ) == other.step(
            action, expected_revision=revision, idempotency_key=str(revision)
        )
    assert session.metrics()["success"]
    provider = session._native._session._runtime._backend.mission.ephemerides["a"]
    assert provider.mass(22.0) == pytest.approx(100.0 - 0.25 * 10.0 / (240.0 * 9.80665))
    assert provider.mass(22.0) == provider.mass(10.0)


@pytest.mark.parametrize(
    "limit,propellant,error,reason",
    [
        (0.6, 10.0, {"thrust_scale": 1.5}, "thrust limit"),
        (2.0, 0.001, {"isp_scale": 0.1}, "insufficient propellant"),
    ],
)
def test_actual_limits_reject_without_mutating_native_state(
    limit, propellant, error, reason
):
    from space_env.industrial.campaign import AgentCampaignSession
    from space_env.navigation.rtn_missions import estimated_rtn_policy

    case = exact_blackout(error)
    propulsion = case["configuration"]["scenario"]["definition"]["orbits"]["a"][
        "propulsion"
    ]
    propulsion.update(max_thrust_n=limit, propellant_kg=propellant)
    session = AgentCampaignSession(case["configuration"])
    runtime = session._native._session._runtime
    before = copy.deepcopy(runtime._backend.mission.ephemerides["a"].maneuvers)
    result = session.step(
        estimated_rtn_policy(session.observe(), case["public_problem"]),
        expected_revision=0,
        idempotency_key="bad",
    )
    assert not result["feedback"]["accepted"]
    from space_env.runtime.schema import RuntimeCommand

    command = next(
        a["commands"][0]
        for a in case["configuration"]["task"]["actions"]
        if a["id"] == "steer"
    )
    with pytest.raises(ValueError, match=reason):
        runtime._backend.validate_command(RuntimeCommand.model_validate(command))
    assert runtime._backend.mission.ephemerides["a"].maneuvers == before


@pytest.mark.parametrize("angle", [0.0, 1e-14, 0.15, np.pi])
def test_rotation_preserves_norm_including_small_angles(angle):
    error = FiniteBurnError(rotation_vector_rad=(0.0, 0.0, angle))
    value = error.rotate((1.0, 0.0, 0.0))
    np.testing.assert_allclose(value, [np.cos(angle), np.sin(angle), 0.0], atol=2e-15)
    assert np.linalg.norm(value) == pytest.approx(1.0, abs=2e-15)


@pytest.mark.parametrize("frame", ["GCRS", "RTN"])
def test_native_biased_burn_uses_actual_command_frame(frame):
    from space_env.industrial.campaign import AgentCampaignSession
    from space_env.navigation.rtn_missions import estimated_rtn_policy

    case = exact_blackout({"rotation_vector_rad": [0.0, 0.0, np.pi / 2]})
    command = next(
        a for a in case["configuration"]["task"]["actions"] if a["id"] == "steer"
    )["commands"][0]
    if frame == "GCRS":
        command["burn"] = {
            "frame": "GCRS",
            "direction_gcrs": [1.0, 0.0, 0.0],
            "thrust_n": 0.5,
        }
        case["configuration"]["task"]["navigation_sensors"]["a"]["control_profile"] = (
            "inertial_finite_burn"
        )
        case["configuration"]["task"]["model_requirements"] = []
    session = AgentCampaignSession(case["configuration"])
    result = session.step(
        estimated_rtn_policy(session.observe(), case["public_problem"]),
        expected_revision=0,
        idempotency_key="burn",
    )
    assert result["feedback"]["accepted"]
    thrust = session._native._session._runtime._backend.mission.ephemerides[
        "a"
    ].segments[0][3]
    if frame == "GCRS":
        np.testing.assert_allclose(
            thrust.direction_at(0.0), [0.0, 1.0, 0.0], atol=1e-15
        )
    else:
        np.testing.assert_allclose(thrust.direction_rtn, [-1.0, 0.0, 0.0], atol=1e-15)


def test_biased_native_rtn_trajectory_against_separate_rk4():
    from space_env.reference import (
        EOPSeries,
        Epoch,
        ForceModel,
        FrameContext,
        ReferenceState,
        propagate,
    )
    from space_env.validation.rtn_reference import integrate_rtn

    state = np.array([7e6, 0.0, 0.0, 0.0, 7400.0, 1400.0])
    initial = ReferenceState(Epoch.utc("2026-07-18T12:00:00Z"), state[:3], state[3:])
    # Rotating transverse about R by 0.15 has this independently known RTN axis.
    axis = [0.0, np.cos(0.15), np.sin(0.15)]
    law = apply_execution_error(
        RtnThrust(2.0, 300.0, 90.0, (0.0, 1.0, 0.0), (0.0, 1.0, 0.0)),
        FiniteBurnError(
            thrust_scale=0.5, isp_scale=0.8, rotation_vector_rad=(0.15, 0.0, 0.0)
        ),
        state,
    )
    native = propagate(
        initial,
        60.0,
        FrameContext(EOPSeries.packaged()),
        model=ForceModel(mass_kg=100.0),
        thrust=law,
        sample_sec=1.0,
        max_step_sec=2.0,
    )
    reference = integrate_rtn(
        state,
        mass_kg=100.0,
        thrust_n=1.0,
        isp_s=240.0,
        duration_sec=60.0,
        horizon_sec=60.0,
        direction_rtn=axis,
    )
    np.testing.assert_allclose(
        native["states_si"][-1], reference["state_si"], atol=1e-4, rtol=0
    )
