"""Nonlinear consistency, independent reference and adversarial report audits."""

import copy

import numpy as np
import pytest

from examples.modeling.execution_consistency_study import (
    PROFILES,
    audit,
    metric_summary,
    quadratic,
    run,
    trial,
)
from space_env.simulation.snapshot import digest


@pytest.fixture(scope="module")
def report():
    return run(4)


def test_seed_retention_exact_replay_and_negative_controls(report):
    assert audit(report)["attempts"] == 24
    profiles = {p["profile"]: p for p in report["profiles"]}
    assert list(profiles) == list(PROFILES)
    for p in profiles.values():
        assert p["completed"] == len(p["attempts"]) == 4
        assert p["attempts"][0]["replay_max_state_difference_si"] <= 1e-7
    # Deterministic negative controls, not a small-sample calibration claim.
    base = profiles["matched"]["statistics"]
    assert (
        profiles["biased_gain_prior"]["statistics"]["gain_nees"]["mean"]
        > 5 * base["gain_nees"]["mean"]
    )
    assert (
        profiles["underreported_noise"]["statistics"]["last_nis"]["mean"]
        > 5 * base["last_nis"]["mean"]
    )
    assert (
        profiles["direction_error"]["statistics"]["joint_nees"]["mean"]
        > 5 * base["joint_nees"]["mean"]
    )
    assert profiles["blackout"]["statistics"]["last_nis"]["mean"] is None
    for a in profiles["blackout"]["attempts"]:
        assert a["gain_at_log_mean"] == [1.0, 1.0]
    for a in profiles["passive_b"]["attempts"]:
        assert a["gain_at_log_mean"][1] == 1.0
        assert a["terminal_covariance_si"][13][13] == pytest.approx(0.12**2)


@pytest.mark.parametrize("profile", PROFILES)
def test_reference_step_halving(profile):
    coarse, fine = trial(0, profile, step_sec=0.25), trial(0, profile, step_sec=0.125)
    assert coarse["status"] == fine["status"] == "completed"
    np.testing.assert_allclose(
        coarse["terminal_error_si"], fine["terminal_error_si"], atol=1e-7, rtol=1e-5
    )
    assert coarse["joint_nees"] == pytest.approx(fine["joint_nees"], abs=1e-3, rel=1e-4)


def test_statistics_do_not_hide_failure_or_count_blackout_nis():
    attempts = [{"status": "completed", "gain_nees": 1.0}, {"status": "failed"}]
    summary = metric_summary(attempts, "gain_nees", 2)
    assert summary["evaluated"] == summary["covered"] == 1
    assert summary["attempted"] == 2
    assert summary["pointwise_coverage"] == 1.0
    assert summary["covered_per_attempt"] == 0.5
    assert (
        metric_summary([{"status": "completed", "last_nis": None}], "last_nis", 3)[
            "mean"
        ]
        is None
    )


def test_scaled_quadratic_matches_direct_solve():
    p = np.diag([1e-12, 1.0, 1e12])
    error = np.array([2e-6, 3.0, 4e6])
    assert quadratic(error, p) == pytest.approx(error @ np.linalg.solve(p, error))
    with pytest.raises(ValueError):
        quadratic(error, np.zeros((3, 3)))


@pytest.mark.parametrize(
    "change,reason",
    [
        ("duplicate", "attempt coverage"),
        ("missing", "profile coverage"),
        ("source", "source/environment"),
        ("numbers", "numerical replay"),
    ],
)
def test_resealed_forgery_rejected(report, change, reason):
    forged = copy.deepcopy(report)
    if change == "duplicate":
        forged["profiles"][0]["attempts"][0]["seed"] = 1
    elif change == "missing":
        forged["profiles"].pop()
    elif change == "source":
        forged["sources"] = {}
    else:
        forged["profiles"][0]["statistics"]["gain_nees"]["mean"] = 0.0
    forged["sha256"] = digest({k: v for k, v in forged.items() if k != "sha256"})
    with pytest.raises(ValueError, match=reason):
        audit(forged)


@pytest.mark.parametrize("count", [True, 0, 3, 513, 4.0])
def test_bounded_seed_count(count):
    with pytest.raises(ValueError):
        run(count)


def test_failed_update_kept_as_attempt(monkeypatch):
    from space_env.navigation.execution_estimate import ExecutionJointEstimate

    def fail(*args, **kwargs):
        raise ValueError("injected update failure")

    monkeypatch.setattr(ExecutionJointEstimate, "update", fail)
    result = trial(17, "matched")
    assert result == {
        "seed": 17,
        "status": "failed",
        "error": "injected update failure",
    }
