"""Correlated priors, common noise and synchronized relative observations."""

import copy

import numpy as np
import pytest

from space_env.navigation.joint import (
    JointCartesianEstimate,
    covariance_matrix,
    unknown_relative_covariance_bound,
)

EPOCH = "2026-11-18T00:00:00Z"


def estimate(rho=0.0, covariance=None):
    marginal = np.diag([4.0] * 3 + [0.04] * 3)
    p = np.block([[marginal, rho * marginal], [rho * marginal, marginal]])
    return JointCartesianEstimate(
        actors=("a", "b"),
        epoch_utc=EPOCH,
        at_sec=0.0,
        state_si=[-7e6, 0.0, 0.0, 0.0, 0.0, -7546.0] * 2,
        covariance_si=p.tolist() if covariance is None else covariance,
    )


@pytest.mark.parametrize("rho", [-1.0, -0.9, 0.0, 0.9, 1.0])
def test_relative_covariance_and_unknown_correlation_bound(rho):
    joint = estimate(rho)
    p = np.asarray(joint.covariance_si)
    relative = joint.relative()
    assert relative["state_si"] == [0.0] * 6
    np.testing.assert_allclose(
        relative["covariance_si"], 2 * (1 - rho) * p[:6, :6], atol=1e-15
    )
    upper = unknown_relative_covariance_bound(p[:6, :6], p[6:, 6:])
    assert np.linalg.eigvalsh(upper - relative["covariance_si"]).min() >= -1e-14


@pytest.mark.parametrize("seed", range(5))
def test_full_matrix_bound_for_arbitrary_valid_cross_covariance(seed):
    rng = np.random.default_rng(seed)
    factor = rng.normal(size=(12, 15))
    p = factor @ factor.T
    joint = estimate(covariance=p.tolist())
    upper = unknown_relative_covariance_bound(p[:6, :6], p[6:, 6:])
    assert np.linalg.eigvalsh(upper - joint.relative()["covariance_si"]).min() > -1e-12


def test_absolute_fix_moves_other_actor_through_cross_covariance():
    joint = estimate(0.75)
    value = np.asarray(joint.state_si[:3]) + [1.0, 2.0, -1.0]
    after, diagnostics = joint.update(
        actor="a",
        value_si=value,
        noise_covariance_si=np.eye(3),
        at_sec=0.0,
        epoch_utc=EPOCH,
    )
    delta = np.asarray(after.state_si) - joint.state_si
    np.testing.assert_allclose(delta[:3], 0.8 * np.array([1.0, 2.0, -1.0]))
    np.testing.assert_allclose(delta[6:9], 0.75 * delta[:3])
    assert diagnostics["nis"] == pytest.approx(6.0 / 5.0)
    assert np.trace(np.asarray(after.covariance_si)[6:9, 6:9]) < 12.0


def test_relative_fix_reduces_relative_error_but_not_common_mode():
    joint = estimate(0.9)
    after, _ = joint.update(
        actor="relative",
        value_si=[2.0, 0.0, 0.0],
        noise_covariance_si=np.eye(3) * 0.1,
        at_sec=0.0,
        epoch_utc=EPOCH,
    )
    np.testing.assert_allclose(
        np.asarray(after.state_si)[:3] + np.asarray(after.state_si)[6:9],
        np.asarray(joint.state_si)[:3] + np.asarray(joint.state_si)[6:9],
    )
    common = np.hstack((np.eye(6), np.eye(6)))
    np.testing.assert_allclose(
        common @ after.covariance_si @ common.T,
        common @ joint.covariance_si @ common.T,
        atol=1e-14,
    )
    assert np.trace(np.asarray(after.relative()["covariance_si"])[:3, :3]) < 0.3


def test_joint_update_matches_independent_information_form_solution():
    joint = estimate(-0.6)
    p = np.asarray(joint.covariance_si)
    h = np.zeros((3, 12))
    h[:, :3], h[:, 6:9] = -np.eye(3), np.eye(3)
    r = np.diag([0.1, 0.2, 0.3])
    z = np.array([3.0, 2.0, 1.0])
    expected_p = np.linalg.inv(np.linalg.inv(p) + h.T @ np.linalg.inv(r) @ h)
    expected_delta = expected_p @ h.T @ np.linalg.solve(r, z)
    after, _ = joint.update(
        actor="relative", value_si=z, noise_covariance_si=r, at_sec=0.0, epoch_utc=EPOCH
    )
    np.testing.assert_allclose(after.covariance_si, expected_p, atol=1e-14)
    np.testing.assert_allclose(
        np.asarray(after.state_si) - joint.state_si, expected_delta, atol=1e-9
    )


def test_prediction_retains_cross_covariance_with_distinct_transitions_and_common_noise():
    joint = estimate(0.7)
    a, b = np.eye(6), np.eye(6)
    a[:3, 3:] = np.eye(3) * 2
    b[:3, 3:] = np.eye(3) * 3
    q = np.kron([[1.0, 0.5], [0.5, 1.0]], np.eye(6) * 0.01)
    phi = np.zeros((12, 12))
    phi[:6, :6], phi[6:, 6:] = a, b
    after = joint.predict(
        at_sec=2.0,
        predicted_state_si=phi @ joint.state_si,
        transitions=[a, b],
        process_covariance_si=q,
    )
    np.testing.assert_allclose(
        after.covariance_si, phi @ joint.covariance_si @ phi.T + q
    )
    np.testing.assert_allclose(
        np.asarray(after.covariance_si)[:6, 6:],
        a @ np.asarray(joint.covariance_si)[:6, 6:] @ b.T + q[:6, 6:],
    )


@pytest.mark.parametrize(
    "clock,epoch",
    [(1.0, EPOCH), (-1.0, EPOCH), (True, EPOCH), (0.0, "2026-11-17T00:00:00Z")],
)
def test_stale_future_and_mismatched_epoch_measurements_rejected(clock, epoch):
    with pytest.raises(ValueError, match="identical epoch"):
        estimate().update(
            actor="a",
            value_si=[0.0] * 3,
            noise_covariance_si=np.eye(3),
            at_sec=clock,
            epoch_utc=epoch,
        )


@pytest.mark.parametrize("clock", [0.0, -1.0, float("nan"), True])
def test_invalid_prediction_clocks(clock):
    with pytest.raises(ValueError):
        estimate().predict(
            at_sec=clock,
            predicted_state_si=[0.0] * 12,
            transitions=[np.eye(6)] * 2,
            process_covariance_si=np.zeros((12, 12)),
        )


@pytest.mark.parametrize(
    "kind", ["negative", "indefinite", "zero_cross", "asymmetric", "mixed_units"]
)
def test_invalid_joint_covariance_rejected(kind):
    p = np.eye(12)
    if kind == "negative":
        p[0, 0] = -1.0
    elif kind == "indefinite":
        p[0, 6] = p[6, 0] = 1.01
    elif kind == "zero_cross":
        p[0, 0], p[0, 6], p[6, 0] = 0.0, 1e-20, 1e-20
    elif kind == "asymmetric":
        p[0, 6] = 0.5
    else:
        p[0, 0], p[11, 11] = 1e20, -1e-9
    with pytest.raises(ValueError):
        estimate(covariance=p.tolist())


def test_singular_innovation_rejected_without_mutation():
    joint = estimate(1.0)
    original = joint.model_dump_json()
    with pytest.raises(ValueError, match="positive definite"):
        joint.update(
            actor="relative",
            value_si=[0.0] * 3,
            noise_covariance_si=np.zeros((3, 3)),
            at_sec=0.0,
            epoch_utc=EPOCH,
        )
    assert joint.model_dump_json() == original


def test_serialization_and_updates_do_not_alias_or_mutate_inputs():
    joint = estimate(0.5)
    original = copy.deepcopy(joint.model_dump(mode="json"))
    restored = JointCartesianEstimate.model_validate_json(joint.model_dump_json())
    after, _ = restored.update(
        actor="b",
        value_si=[-7e6, 2.0, 0.0],
        noise_covariance_si=np.eye(3),
        at_sec=0.0,
        epoch_utc=EPOCH,
    )
    relative = after.relative()
    relative["covariance_si"][0][0] = -1.0
    assert joint.model_dump(mode="json") == original
    assert after.relative()["covariance_si"][0][0] > 0


@pytest.mark.parametrize("actors", [("a", "a"), ("", "b"), ("a", "relative")])
def test_ambiguous_actor_identities_rejected(actors):
    config = estimate().model_dump(mode="json")
    config["actors"] = actors
    with pytest.raises(ValueError):
        JointCartesianEstimate.model_validate(config)


def test_invalid_epoch_rejected():
    config = estimate().model_dump(mode="json")
    config["epoch_utc"] = "clock"
    with pytest.raises(ValueError):
        JointCartesianEstimate.model_validate(config)


def test_unknown_margin_covers_perfect_anticorrelation():
    from space_env.navigation.keepout_missions import estimated_approach

    p = np.eye(6)
    navigation = {
        "a": {
            "estimate_si": [-7e6, 0.0, 0.0, 0.0, 0.0, -7546.0],
            "covariance_si": p.tolist(),
        },
        "b": {
            "estimate_si": [-7e6, 5.0, 100.0, 0.0, 0.0, -7548.0],
            "covariance_si": p.tolist(),
        },
    }
    result = estimated_approach(
        {"native": {"time_sec": 0.0, "navigation": navigation}},
        {
            "at_sec": 100.0,
            "controlled_actor": "a",
            "reference_actor": "b",
            "uncertainty_multiplier": 3.0,
        },
    )
    assert "unknown cross-covariance" in result["covariance_assumption"]
    assert result["heuristic_margin_m"] == pytest.approx(3 * np.sqrt(12) * 51)


def test_scaled_psd_does_not_modify_source():
    source = np.diag([1e20, 1e-20, 0.0])
    original = source.copy()
    covariance_matrix(source, 3)
    np.testing.assert_array_equal(source, original)
