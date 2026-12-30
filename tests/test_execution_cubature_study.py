"""All attempts retained, paired methods, and hostile report modifications."""

import copy

import pytest

from examples.modeling.execution_cubature_study import audit, run
from space_env.simulation.snapshot import digest


@pytest.fixture(scope="module")
def report():
    return run(4, 128)


def test_exact_paired_replay_and_retained_negative_controls(report):
    assert audit(report)["attempts"] == 48
    assert report["seeds"] == [128, 129, 130, 131]
    for profile in report["profiles"]:
        ekf, ck = profile["methods"]
        assert ekf["completed"] == ck["completed"] == 4
        for a, b in zip(ekf["attempts"], ck["attempts"], strict=True):
            assert a["seed"] == b["seed"]
            assert a["truth_log_gain"] == b["truth_log_gain"]
    blackout = next(p for p in report["profiles"] if p["profile"] == "blackout")
    assert (
        blackout["methods"][1]["statistics"]["joint_nees"]["mean"]
        < blackout["methods"][0]["statistics"]["joint_nees"]["mean"]
    )
    direction = next(p for p in report["profiles"] if p["profile"] == "direction_error")
    assert direction["methods"][1]["statistics"]["joint_nees"]["mean"] > 100.0


@pytest.mark.parametrize(
    "mutation,reason",
    [
        ("method", "method coverage"),
        ("seed", "attempt coverage"),
        ("statistic", "numerical replay"),
        ("source", "source/environment"),
    ],
)
def test_resealed_forgery_rejected(report, mutation, reason):
    forged = copy.deepcopy(report)
    p = forged["profiles"][0]["methods"][0]
    if mutation == "method":
        p["method"] = "cubature"
    elif mutation == "seed":
        p["attempts"][0]["seed"] = 129
    elif mutation == "statistic":
        p["statistics"]["gain_nees"]["mean"] = 0.0
    else:
        forged["sources"] = {}
    forged["sha256"] = digest({k: v for k, v in forged.items() if k != "sha256"})
    with pytest.raises(ValueError, match=reason):
        audit(forged)


@pytest.mark.parametrize(
    "seeds,start", [(True, 128), (3, 128), (257, 128), (4, -1), (4, True)]
)
def test_seed_budgets(seeds, start):
    with pytest.raises(ValueError):
        run(seeds, start)
