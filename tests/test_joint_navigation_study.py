"""Retained trials, calibrated linear samples, exact replay and forged reports."""

import copy

import pytest

from examples.modeling.joint_navigation_audit import audit
from examples.modeling.joint_navigation_study import run
from space_env.simulation.snapshot import digest


@pytest.fixture(scope="module")
def report():
    return run(64)


def reseal(report):
    report["sha256"] = digest({k: v for k, v in report.items() if k != "sha256"})
    return report


def test_exact_replay_and_all_trials_retained(report):
    assert audit(report)["attempts"] == 384
    assert len(report["profiles"]) == 6
    for profile in report["profiles"]:
        assert len(profile["attempts"]) == profile["completed"] == 64
        assert all(a["status"] == "completed" for a in profile["attempts"])
        # Broad deterministic regression bounds, not a statistical guarantee.
        for metric, dimension in [
            ("joint_nees", 12),
            ("relative_nees", 6),
            ("last_nis", 3),
        ]:
            assert 0.5 < profile[metric]["mean"] / dimension < 1.5
    for rho in (-0.9, 0.0, 0.9):
        pair = [p for p in report["profiles"] if p["initial_correlation"] == rho]
        plain = next(p for p in pair if not p["relative_aiding"])
        aided = next(p for p in pair if p["relative_aiding"])
        assert (
            aided["final_relative_position_trace_m2"]
            < plain["final_relative_position_trace_m2"] / 10
        )


@pytest.mark.parametrize(
    "mutation,reason",
    [
        ("duplicate_seed", "attempt coverage"),
        ("missing_profile", "profile coverage"),
        ("forged_statistic", "numerical replay"),
        ("altered_trial", "numerical replay"),
    ],
)
def test_forged_resealed_study_rejected(report, mutation, reason):
    changed = copy.deepcopy(report)
    if mutation == "duplicate_seed":
        changed["profiles"][0]["attempts"][0]["seed"] = 1
    elif mutation == "missing_profile":
        changed["profiles"].pop()
    elif mutation == "forged_statistic":
        changed["profiles"][0]["joint_nees"]["mean"] = 12.0
    else:
        changed["profiles"][0]["attempts"][0]["relative_nees"] = 0.0
    with pytest.raises(ValueError, match=reason):
        audit(reseal(changed))


@pytest.mark.parametrize("seeds", [True, 0, 31, 4097])
def test_study_seed_budget(seeds):
    with pytest.raises(ValueError):
        run(seeds)
