"""Augmented gain observability, variational transport and causal replay."""

import math

import numpy as np
import pytest

from space_env.navigation.execution_estimate import (
    ExecutionControlledJointStream,
)
from space_env.navigation.joint import JointCartesianEstimate
from space_env.navigation.joint_controls import ControlledJointStream
from space_env.navigation.joint_stream import JointPositionPacket
from space_env.simulation.snapshot import digest

EPOCH = "2026-07-18T12:00:00.000000000Z"


def setup(*, rv_variance=0.01, gain_std=0.35, means=(0.0, 0.0), psd=0.0):
    prior = JointCartesianEstimate(
        actors=("a", "b"),
        epoch_utc=EPOCH,
        at_sec=0.0,
        state_si=[
            -7e6,
            0.0,
            0.0,
            0.0,
            0.0,
            -7546.0,
            -7e6,
            5.0,
            100.0,
            0.0,
            0.0,
            -7548.0,
        ],
        covariance_si=(np.eye(12) * rv_variance).tolist(),
    )
    propulsion = {
        a: {
            "initial_mass_kg": 100.0,
            "dry_mass_kg": 90.0,
            "isp_s": 300.0,
            "max_thrust_n": 4.0,
        }
        for a in ("a", "b")
    }
    settings = {"horizon_sec": 20.0}
    execution = {
        "initial_log_gain": list(means),
        "initial_log_std": gain_std,
        "log_gain_psd_per_sec": psd,
    }
    return prior, propulsion, settings, execution


def burn():
    return {
        "actor": "a",
        "command_id": "burn",
        "kind": "finite_burn",
        "start_sec": 0.0,
        "end_sec": 4.0,
        "frame": "RTN",
        "direction": [0.0, 1.0, 0.0],
        "thrust_n": 2.0,
    }


def test_zero_gain_uncertainty_matches_legacy_nominal_prediction():
    prior, prop, settings, execution = setup(gain_std=0.0)
    old = ControlledJointStream(prior, prop, settings)
    new = ExecutionControlledJointStream(prior, prop, settings, execution)
    a = old.receive(at_sec=8.0, packets=[], controls=[burn()])
    b = new.receive(at_sec=8.0, packets=[], controls=[burn()])
    np.testing.assert_allclose(
        a["joint"]["state_si"], b["joint"]["state_si"], atol=1e-7, rtol=1e-12
    )
    np.testing.assert_allclose(
        a["joint"]["covariance_si"], b["joint"]["covariance_si"], atol=1e-8, rtol=1e-8
    )
    assert b["execution_estimate"]["gain_at_log_mean"] == {"a": 1.0, "b": 1.0}


def test_gain_jacobian_and_rv_gain_covariance_match_perturbed_trajectories():
    # Larger log-gain perturbation resolves millimetric derivatives against
    # ~7e6 m common coordinates; smaller steps amplify solver/float roundoff.
    eps = 1e-3
    derivatives = []
    for delta in (-eps, eps):
        s = ExecutionControlledJointStream(
            *setup(rv_variance=0.0, gain_std=0.0, means=(delta, 0.0))
        )
        view = s.receive(at_sec=8.0, packets=[], controls=[burn()])
        derivatives.append(
            np.array(view["execution_estimate"]["posterior"]["state_si"])
        )
    derivative = (derivatives[1] - derivatives[0]) / (2 * eps)
    s = ExecutionControlledJointStream(*setup(rv_variance=0.0, gain_std=0.0001))
    p = np.array(
        s.receive(at_sec=8.0, packets=[], controls=[burn()])["execution_estimate"][
            "posterior"
        ]["covariance_si"]
    )
    # B gain has its own independent prior; check the A response only.
    np.testing.assert_allclose(p[:12, 12] / 1e-8, derivative[:12], atol=2e-5, rtol=2e-5)
    np.testing.assert_allclose(
        p[:12, :12] / 1e-8,
        np.outer(derivative[:12], derivative[:12]),
        atol=2e-5,
        rtol=2e-5,
    )


@pytest.mark.parametrize("factor", [0.7, 1.3])
def test_conditional_gain_mean_against_independent_rk4(factor):
    from space_env.validation.rtn_reference import integrate_rtn

    prior, prop, settings, execution = setup(
        gain_std=0.0, means=(math.log(factor), 0.0)
    )
    view = ExecutionControlledJointStream(prior, prop, settings, execution).receive(
        at_sec=8.0, packets=[], controls=[burn()]
    )
    # Matching nominal mass flow requires scaling BOTH F and Isp in this
    # independent reference; this is not an identified physical Isp claim.
    reference = integrate_rtn(
        prior.state_si[:6],
        mass_kg=100.0,
        thrust_n=2.0 * factor,
        isp_s=300.0 * factor,
        duration_sec=4.0,
        horizon_sec=8.0,
        direction_rtn=(0.0, 1.0, 0.0),
        step_sec=0.125,
    )
    np.testing.assert_allclose(
        view["joint"]["state_si"][:6], reference["state_si"], atol=2e-7, rtol=1e-12
    )


def test_blackout_never_learns_hidden_gain_and_unexcited_actor_keeps_prior():
    s = ExecutionControlledJointStream(*setup(psd=1e-6))
    view = s.receive(at_sec=8.0, packets=[], controls=[burn()])
    assert view["execution_estimate"]["gain_at_log_mean"] == {"a": 1.0, "b": 1.0}
    assert view["execution_estimate"]["log_gain_std"]["b"] ** 2 == pytest.approx(
        0.35**2 + 8e-6
    )


def test_absolute_measurement_updates_gain_through_rv_correlation():
    s = ExecutionControlledJointStream(*setup())
    view = s.receive(at_sec=4.0, packets=[], controls=[burn()])
    value = np.array(view["joint"]["state_si"][:3])
    value[2] += 0.02
    packet = JointPositionPacket(
        actor="a",
        packet_id="fix",
        epoch_utc=EPOCH,
        acquired_sec=4.0,
        received_sec=6.0,
        value_si=value.tolist(),
        noise_covariance_si=(np.eye(3) * 1e-5).tolist(),
    )
    updated = s.receive(at_sec=6.0, packets=[packet])
    assert updated["execution_estimate"]["gain_at_log_mean"]["a"] != 1.0
    assert updated["execution_estimate"]["log_gain_std"]["a"] < 0.35
    batch = ExecutionControlledJointStream(*setup())
    assert batch.receive(at_sec=6.0, packets=[packet], controls=[burn()]) == updated
    restored = ExecutionControlledJointStream.from_checkpoint(s.checkpoint())
    assert restored.receive(at_sec=8.0, packets=[]) == s.receive(at_sec=8.0, packets=[])


def test_impulse_keeps_augmented_dimensions_and_does_not_calibrate_gain():
    s = ExecutionControlledJointStream(*setup())
    view = s.receive(
        at_sec=2.0,
        packets=[],
        controls=[
            {
                "actor": "a",
                "command_id": "kick",
                "kind": "impulse",
                "start_sec": 0.0,
                "delta_v_m_s": [0.0, 0.0, 0.1],
            }
        ],
    )
    assert (
        len(view["joint"]["state_si"]) == 12
        and len(view["execution_estimate"]["posterior"]["state_si"]) == 14
    )
    assert view["execution_estimate"]["gain_at_log_mean"]["a"] == 1.0


@pytest.mark.parametrize("mutation", ["gain", "covariance", "marginal", "checkpoint"])
def test_invalid_augmented_input_or_resealed_checkpoint_rejected(mutation):
    s = ExecutionControlledJointStream(*setup())
    cp = s.checkpoint()
    if mutation == "gain":
        cp["augmented_prior"]["state_si"][12] = 10.0
    elif mutation == "covariance":
        cp["augmented_prior"]["covariance_si"][12][12] = -1.0
    elif mutation == "marginal":
        cp["augmented_prior"]["state_si"][0] += 1.0
    else:
        cp["observation_sha256"] = "0" * 64
    cp["sha256"] = digest({k: v for k, v in cp.items() if k != "sha256"})
    with pytest.raises(ValueError):
        ExecutionControlledJointStream.from_checkpoint(cp)


def test_failed_packet_batch_does_not_commit_augmented_state_or_command():
    s = ExecutionControlledJointStream(*setup())
    before = s.checkpoint()
    with pytest.raises(ValueError):
        s.receive(at_sec=2.0, packets=[{"bad": "packet"}], controls=[burn()])
    assert s.checkpoint() == before


def test_log_gain_update_matches_information_form_with_cross_covariance():
    s = ExecutionControlledJointStream(*setup())
    s.receive(at_sec=4.0, packets=[], controls=[burn()])
    current = s._posterior
    p = np.asarray(current.covariance_si)
    h = np.zeros((3, 14))
    h[:, :3] = np.eye(3)
    r = np.eye(3) * 0.001
    z = np.asarray(current.state_si[:3]) + [0.01, -0.01, 0.01]
    expected = np.linalg.inv(np.linalg.inv(p) + h.T @ np.linalg.solve(r, h))
    updated, _ = current.update(
        actor="a", value_si=z, noise_covariance_si=r, at_sec=4.0, epoch_utc=EPOCH
    )
    np.testing.assert_allclose(updated.covariance_si, expected, atol=1e-10, rtol=1e-8)


def test_observations_are_owned_copies():
    s = ExecutionControlledJointStream(*setup())
    before = s.checkpoint()
    view = s.observe()
    view["execution_estimate"]["posterior"]["covariance_si"][12][12] = 999.0
    assert s.checkpoint() == before


def test_atomic_augmented_checkpoint_forecast_and_marginal_consistency():
    import copy

    from space_env.industrial.joint_campaign import JointCampaignSession
    from space_env.industrial.session import restore
    from space_env.navigation.joint_feedback import joint_feedback_mission
    from space_env.navigation.joint_guidance import forecast_pulse

    cfg = joint_feedback_mission(
        {
            "profile": "underpowered",
            "sensor_profile": "delayed",
            "estimate_execution": True,
        }
    )["configuration"]
    s = JointCampaignSession(cfg)
    for _ in range(2):
        s.step(
            {"choices": {"@central": ["T+"]}, "advance_sec": 2.0},
            expected_revision=s.revision,
            idempotency_key=str(s.revision),
        )
    cp = s.checkpoint()
    other = restore(cp)
    assert other.observe() == s.observe()
    view = s.observe()
    assert (
        0.25
        < view["joint_navigation"]["execution_estimate"]["gain_at_log_mean"]["a"]
        < 1.0
    )
    idle = next(a for a in view["control"]["catalogue"] if a["id"] == "wait")
    predicted = forecast_pulse(view, idle)
    assert len(predicted[-1].state_si) == 14
    altered = copy.deepcopy(view)
    altered["joint_navigation"]["joint"]["state_si"][0] += 1.0
    with pytest.raises(ValueError, match="marginal mismatch"):
        forecast_pulse(altered, idle)
    request = {"choices": {"@central": ["T+"]}, "advance_sec": 2.0}
    assert s.step(request, expected_revision=2, idempotency_key="2") == other.step(
        request, expected_revision=2, idempotency_key="2"
    )


def test_augmented_atomic_failure_rolls_back_filter_and_native(monkeypatch):
    from space_env.navigation.joint_campaign import AtomicJointCampaignSession
    from space_env.navigation.joint_feedback import joint_feedback_mission

    s = AtomicJointCampaignSession(
        **joint_feedback_mission({"estimate_execution": True})["configuration"]
    )
    before = s.checkpoint()
    with monkeypatch.context() as patch:

        def fail(*args, **kwargs):
            raise ValueError("injected augmented update")

        patch.setattr(s, "_ingest", fail)
        with pytest.raises(ValueError, match="injected"):
            s.step(
                {"@central": ["T+"]},
                expected_revision=0,
                idempotency_key="first",
                advance_sec=2.0,
            )
    assert s.checkpoint() == before


def test_augmented_gaussian_is_not_clipped_to_hide_bad_measurement():
    s = ExecutionControlledJointStream(*setup())
    s.receive(at_sec=4.0, packets=[], controls=[burn()])
    before = s.checkpoint()
    z = np.array(s.observe()["joint"]["state_si"][:3])
    z[2] += 1000.0
    packet = JointPositionPacket(
        actor="a",
        packet_id="bad-fix",
        epoch_utc=EPOCH,
        acquired_sec=4.0,
        received_sec=4.0,
        value_si=z.tolist(),
        noise_covariance_si=(np.eye(3) * 1e-9).tolist(),
    )
    with pytest.raises(ValueError, match="no clipping"):
        s.receive(at_sec=4.0, packets=[packet])
    assert s.checkpoint() == before
