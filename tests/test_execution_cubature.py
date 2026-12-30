"""Cubature moments, independent quadrature, replay, dense forecast and guards."""

import math

import numpy as np
import pytest

from examples.modeling.execution_consistency_study import setup
from space_env.navigation.execution_cubature import cubature_points, moments
from space_env.navigation.execution_estimate import (
    ExecutionControlledJointStream,
    ExecutionJointEstimate,
)


@pytest.mark.parametrize("singular", [False, True])
def test_points_reproduce_correlated_moments_and_affine_transport(singular):
    rng = np.random.default_rng(9)
    root = rng.normal(size=(14, 4 if singular else 14))
    scales = np.geomspace(0.0001, 100.0, 14)
    covariance = root @ root.T * np.outer(scales, scales)
    mean = np.arange(14.0) + 7e6
    points = cubature_points(mean, covariance)
    m, p = moments(points)
    np.testing.assert_allclose(m, mean, atol=2e-9, rtol=0)
    np.testing.assert_allclose(p, covariance, atol=1e-7, rtol=1e-4)
    transform = rng.normal(size=(14, 14))
    m2, p2 = moments((points - mean) @ transform.T)
    np.testing.assert_allclose(m2, np.zeros(14), atol=1e-8)
    np.testing.assert_allclose(
        p2, transform @ covariance @ transform.T, atol=1e-5, rtol=1e-8
    )


def test_zero_covariance_does_not_inject_jitter():
    mean = np.arange(14.0)
    points = cubature_points(mean, np.zeros((14, 14)))
    m, p = moments(points)
    np.testing.assert_array_equal(m, mean)
    np.testing.assert_array_equal(p, np.zeros((14, 14)))


def test_nonlinear_moments_against_independent_gauss_hermite_rk4():
    from space_env.validation.rtn_reference import integrate_rtn

    base, controls = setup()
    prior = base._prior.model_copy(
        update={"covariance_si": tuple(tuple(x) for x in np.zeros((12, 12)))}
    )
    p = np.zeros((14, 14))
    p[12, 12] = 0.12**2
    augmented = ExecutionJointEstimate(
        actors=prior.actors,
        epoch_utc=prior.epoch_utc,
        at_sec=0.0,
        state_si=(*prior.state_si, 0.0, 0.0),
        covariance_si=p.tolist(),
    )
    nodes, weights = np.polynomial.hermite.hermgauss(20)
    samples = []
    for node in nodes:
        eta = math.sqrt(2) * 0.12 * node
        result = integrate_rtn(
            prior.state_si[:6],
            mass_kg=100.0,
            thrust_n=4.0 * math.exp(eta),
            isp_s=300.0 * math.exp(eta),
            duration_sec=4.0,
            horizon_sec=8.0,
            direction_rtn=(0.0, 1.0, 0.0),
            step_sec=0.125,
        )
        samples.append([*result["state_si"], eta])
    samples = np.array(samples)
    weights = weights / math.sqrt(math.pi)
    anchor = samples[0]
    mean = anchor + weights @ (samples - anchor)
    centered = (samples - anchor) - (mean - anchor)
    covariance = (centered.T * weights) @ centered
    predictions = {}
    for method in ("ekf", "cubature"):
        stream = ExecutionControlledJointStream(
            prior,
            base._propulsion,
            base._settings,
            {
                "prediction_method": method,
                "initial_log_std": 0.0,
                "log_gain_psd_per_sec": 0.0,
            },
            augmented,
        )
        command = controls[0].model_copy(update={"end_sec": 4.0})
        view = stream.receive(at_sec=8.0, packets=[], controls=[command])[
            "execution_estimate"
        ]["posterior"]
        indices = [0, 1, 2, 3, 4, 5, 12]
        predictions[method] = (
            np.array(view["state_si"])[indices],
            np.array(view["covariance_si"])[np.ix_(indices, indices)],
        )
    ck_mean, ck_cov = predictions["cubature"]
    assert np.linalg.norm(ck_mean - mean) < 0.1 * np.linalg.norm(
        predictions["ekf"][0] - mean
    )
    assert np.linalg.norm(ck_cov - covariance) / np.linalg.norm(covariance) < 0.2


def test_dense_output_does_not_change_endpoint_or_order():
    stream, controls = setup(prediction_method="cubature")
    prior = stream._initial_state()
    masses = {"a": 100.0, "b": 100.0}
    active = {c.actor: c for c in controls}
    end, mass = stream._integrate(prior, 4.0, masses, active)
    dense, dm, samples = stream._integrate(
        prior, 4.0, masses, active, sample_times=[4.0, 0.0, 1.0, 1.0, 3.0]
    )
    assert end == dense and mass == dm and samples[0] == end and samples[1] == prior
    assert samples[2] == samples[3]
    assert [s.at_sec for s in samples] == [4.0, 0.0, 1.0, 1.0, 3.0]


def test_nonzero_process_noise_is_explicitly_unsupported():
    base, _ = setup()
    for settings, execution in [
        (base._settings, {"prediction_method": "cubature"}),
        (
            {"acceleration_psd_si": (np.eye(6) * 1e-6).tolist()},
            {"prediction_method": "cubature", "log_gain_psd_per_sec": 0.0},
        ),
    ]:
        with pytest.raises(ValueError, match="zero continuous process PSD"):
            ExecutionControlledJointStream(
                base._prior, base._propulsion, settings, execution
            )


def test_sigma_applicability_failure_rolls_back_full_ledger():
    base, controls = setup()
    stream = ExecutionControlledJointStream(
        base._prior,
        base._propulsion,
        base._settings,
        {
            "prediction_method": "cubature",
            "initial_log_std": 1.0,
            "log_gain_psd_per_sec": 0.0,
        },
    )
    before = stream.checkpoint()
    with pytest.raises(ValueError, match="point gain outside"):
        stream.receive(at_sec=2.0, packets=[], controls=controls)
    assert stream.checkpoint() == before


def test_checkpoint_keeps_method_and_detects_resealed_change():
    from space_env.simulation.snapshot import digest

    stream, controls = setup(prediction_method="cubature")
    stream.receive(at_sec=4.0, packets=[], controls=controls)
    cp = stream.checkpoint()
    other = ExecutionControlledJointStream.from_checkpoint(cp)
    assert other.observe()["execution_estimate"]["prediction_method"] == "cubature"
    assert stream.receive(at_sec=8.0, packets=[]) == other.receive(
        at_sec=8.0, packets=[]
    )
    cp["execution_estimation"]["prediction_method"] = "ekf"
    cp["sha256"] = digest({k: v for k, v in cp.items() if k != "sha256"})
    with pytest.raises(ValueError, match="replay mismatch"):
        ExecutionControlledJointStream.from_checkpoint(cp)


def test_delayed_packet_cancellation_and_duplicate_match_batch_replay():
    from space_env.navigation.joint_stream import JointPositionPacket

    stream, controls = setup(prediction_method="cubature")
    first = stream.receive(at_sec=4.0, packets=[], controls=controls)
    value = np.array(first["joint"]["state_si"][:3]) + [0.001, -0.001, 0.002]
    packet = JointPositionPacket(
        actor="a",
        packet_id="late",
        epoch_utc=first["joint"]["epoch_utc"],
        acquired_sec=4.0,
        received_sec=6.0,
        value_si=value.tolist(),
        noise_covariance_si=(np.eye(3) * 0.005**2).tolist(),
    )
    shortened = controls[0].model_copy(update={"end_sec": 4.0})
    view = stream.receive(at_sec=6.0, packets=[packet], controls=[shortened])
    assert stream.receive(at_sec=6.0, packets=[packet]) == view
    other, _ = setup(prediction_method="cubature")
    assert (
        other.receive(at_sec=6.0, packets=[packet], controls=[shortened, controls[1]])
        == view
    )
    assert first["nominal_mass_kg"]["a"] == view["nominal_mass_kg"]["a"]
    before = stream.checkpoint()
    with pytest.raises(ValueError):
        stream.receive(
            at_sec=8.0,
            packets=[packet.model_copy(update={"value_si": (1.0, 2.0, 3.0)})],
        )
    assert stream.checkpoint() == before


@pytest.mark.parametrize("invalid", [True, 0.1, 6.0, float("nan")])
def test_invalid_prediction_step_rejected(invalid):
    base, _ = setup()
    with pytest.raises(ValueError):
        ExecutionControlledJointStream(
            base._prior,
            base._propulsion,
            base._settings,
            {
                "prediction_method": "cubature",
                "cubature_step_sec": invalid,
                "log_gain_psd_per_sec": 0.0,
            },
        )


def test_atomic_campaign_forecast_and_restore_use_cubature():
    from space_env.industrial.joint_campaign import JointCampaignSession
    from space_env.industrial.session import restore
    from space_env.navigation.joint_feedback import joint_feedback_mission
    from space_env.navigation.joint_guidance import forecast_pulse

    cfg = joint_feedback_mission({"estimate_execution": True})["configuration"]
    cfg["execution_estimation"] = {
        "prediction_method": "cubature",
        "initial_log_std": 0.12,
        "log_gain_psd_per_sec": 0.0,
    }
    cfg["settings"]["acceleration_psd_si"] = np.zeros((6, 6)).tolist()
    session = JointCampaignSession(cfg)
    session.step(
        {"choices": {"@central": ["T+"]}, "advance_sec": 2.0},
        expected_revision=0,
        idempotency_key="first",
    )
    view = session.observe()
    assert (
        view["joint_navigation"]["execution_estimate"]["prediction_method"]
        == "cubature"
    )
    idle = next(c for c in view["control"]["catalogue"] if c["id"] == "wait")
    assert len(forecast_pulse(view, idle)[-1].state_si) == 14
    other = restore(session.checkpoint())
    assert other.observe() == view
    action = {"choices": {"@central": ["wait"]}, "advance_sec": 2.0}
    assert other.step(
        action, expected_revision=1, idempotency_key="second"
    ) == session.step(action, expected_revision=1, idempotency_key="second")
