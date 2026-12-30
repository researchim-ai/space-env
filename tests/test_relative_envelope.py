"""Aligned relative cubics, cancellation, epochs and keepout failure semantics."""

import copy
from types import SimpleNamespace

import numpy as np
import pytest
from pydantic import ValidationError
from scipy.interpolate import CubicHermiteSpline

from space_env.reference.access import ReferenceEphemeris
from space_env.reference.relative_envelope import (
    classify_minimum_separation,
    relative_distance_envelope,
)
from space_env.reference.time import Epoch
from space_env.tasks.orbit_constraints import KeepoutPair, SampledOrbitConstraints

EPOCH = Epoch.utc("2026-07-18T12:00:00Z")


def curve(knots, position, velocity):
    arc = ReferenceEphemeris.__new__(ReferenceEphemeris)
    arc._spline = CubicHermiteSpline(
        knots,
        [position(t) for t in knots],
        [velocity(t) for t in knots],
        axis=0,
        extrapolate=False,
    )
    arc._velocity = arc._spline.derivative()
    arc.duration_sec = float(knots[-1])
    arc.epoch = EPOCH
    arc.sha256 = "synthetic-test"
    return arc


def common(t):
    return np.array([7e6 + 20.0 * t - t * t, 7400.0 * t, 1400.0 * t])


def common_v(t):
    return np.array([20.0 - 2.0 * t, 7400.0, 1400.0])


def test_unaligned_knots_cancel_large_common_motion_and_find_hidden_closest_approach():
    a = curve([0.0, 1.0, 4.0], common, common_v)
    b = curve(
        [0.0, 0.7, 2.3, 4.0],
        lambda t: common(t) + [2.0 - t, 0.5, 0.0],
        lambda t: common_v(t) + [-1.0, 0.0, 0.0],
    )
    result = relative_distance_envelope(a, b, 0.0, 4.0)
    assert result["bounds_available"] and result["resolved"]
    assert result["min_distance_lower_m"] <= 0.5 <= result["min_distance_upper_m"]
    assert result["min_distance_upper_m"] - result["min_distance_lower_m"] <= 0.001
    assert result["pieces"] == 4
    assert classify_minimum_separation(result, 1.0) == "violation"
    assert classify_minimum_separation(result, 0.4) == "enclosed_safe"
    assert classify_minimum_separation(result, 0.5) == "unresolved"


@pytest.mark.parametrize("offset", [0.0, 0.001, 1.0, 1000.0])
def test_identical_shape_relative_translation_is_enclosed(offset):
    a = curve([0.0, 1.0, 4.0], common, common_v)
    b = curve([0.0, 2.0, 4.0], lambda t: common(t) + [0.0, offset, 0.0], common_v)
    result = relative_distance_envelope(a, b, 0.0, 4.0)
    assert result["min_distance_lower_m"] <= offset <= result["min_distance_upper_m"]
    assert result["max_distance_lower_m"] <= offset <= result["max_distance_upper_m"]


def test_operand_swap_preserves_distance_classification():
    a = curve([0.0, 4.0], common, common_v)
    b = curve(
        [0.0, 1.0, 4.0],
        lambda t: common(t) + [2.0 - t, 2.0, 0.0],
        lambda t: common_v(t) + [-1.0, 0.0, 0.0],
    )
    for left, right in ((a, b), (b, a)):
        result = relative_distance_envelope(left, right, 0.0, 4.0)
        assert result["min_distance_lower_m"] <= 2.0 <= result["min_distance_upper_m"]
        assert classify_minimum_separation(result, 1.0) == "enclosed_safe"


@pytest.mark.parametrize(
    "problem", ["epoch", "missing_epoch", "missing_surface", "gap", "budget"]
)
def test_bad_clock_coverage_or_piece_budget_cannot_report_safe(problem):
    a = curve([0.0, 1.0, 4.0], common, common_v)
    b = curve([0.0, 2.0, 4.0], common, common_v)
    settings = {}
    if problem == "epoch":
        b.epoch = EPOCH.shifted(0.001)
    elif problem == "missing_epoch":
        b.epoch = None
    elif problem == "missing_surface":
        b = SimpleNamespace(epoch=EPOCH)
    elif problem == "gap":
        original = b.position_polynomial_pieces

        def broken(start, end):
            for row in original(start, end):
                row["start_sec"] += 0.01
                yield row

        b.position_polynomial_pieces = broken
    else:
        settings = {"max_pieces": 1}
    result = relative_distance_envelope(a, b, 0.0, 4.0, settings)
    assert not result["bounds_available"]
    assert classify_minimum_separation(result, 1.0) == "unresolved"


@pytest.mark.parametrize("actors", [("a", "a"), ("", "b"), ("a", " ")])
def test_invalid_keepout_pairs(actors):
    with pytest.raises(ValidationError):
        KeepoutPair(actors=actors, min_distance_m=10.0)


def test_duplicate_unordered_pairs_are_rejected():
    from space_env.navigation.keepout_missions import keepout_mission

    constraints = keepout_mission()["configuration"]["campaign"]["orbit_constraints"]
    constraints["keepout_pairs"].append({"actors": ["b", "a"], "min_distance_m": 10.0})
    with pytest.raises(ValidationError, match="duplicate unordered"):
        SampledOrbitConstraints.model_validate(constraints)


def test_legacy_constraints_omit_keepout_field():
    from space_env.navigation.constrained_control import constrained_orbit_control

    limits = constrained_orbit_control()["configuration"]["campaign"][
        "orbit_constraints"
    ]
    assert (
        "keepout_pairs"
        not in SampledOrbitConstraints.model_validate(limits).model_dump()
    )


@pytest.mark.parametrize("problem", ["unknown_actor", "epoch"])
def test_campaign_rejects_invalid_keepout_setup(problem):
    from space_env.industrial.campaign import AgentCampaignSession
    from space_env.navigation.keepout_missions import keepout_mission

    cfg = keepout_mission()["configuration"]
    if problem == "unknown_actor":
        cfg["campaign"]["orbit_constraints"]["keepout_pairs"][0]["actors"] = [
            "a",
            "unknown",
        ]
    else:
        cfg["scenario"]["definition"]["orbits"]["b"]["initial"]["epoch_utc"] = (
            "2026-07-18T12:00:01Z"
        )
    with pytest.raises(ValueError):
        AgentCampaignSession(cfg)


def test_no_keepout_truth_calculation_before_terminal_epoch(monkeypatch):
    import space_env.tasks.orbit_constraints as module
    from space_env.industrial.campaign import AgentCampaignSession
    from space_env.navigation.keepout_missions import keepout_mission, keepout_policy

    def forbidden(*args, **kwargs):
        raise AssertionError("early relative truth")

    monkeypatch.setattr(module, "relative_distance_envelope", forbidden)
    case = keepout_mission()
    s = AgentCampaignSession(case["configuration"])
    assert "orbit_constraints" not in s.metrics()
    s.step(
        keepout_policy(s.observe(), case["public_problem"]),
        expected_revision=0,
        idempotency_key="one",
    )
    assert "orbit_constraints" not in s.metrics()


def test_public_avoidance_uses_two_estimates_without_mutating_inputs():
    from space_env.industrial.campaign import AgentCampaignSession
    from space_env.navigation.keepout_missions import (
        estimated_approach,
        keepout_mission,
        keepout_policy,
    )

    case = keepout_mission()
    s = AgentCampaignSession(case["configuration"])
    view = s.observe()
    before = copy.deepcopy(view)
    result = estimated_approach(view, case["public_problem"])
    assert 0.0 <= result["predicted_tca_in_sec"] <= 100.0
    assert keepout_policy(view, case["public_problem"])["choices"]["@central"] in (
        ["N+"],
        ["N-"],
    )
    assert view == before
    assert "keepout_pairs" not in view and "goal" not in view["native"]


@pytest.mark.parametrize("budget,success", [(4096, True), (1, False)])
def test_unresolved_pair_budget_is_not_a_success(budget, success):
    from space_env.industrial.campaign import AgentCampaignSession
    from space_env.navigation.keepout_missions import keepout_mission

    case = keepout_mission()
    cfg = case["configuration"]
    goal = cfg["campaign"]["phases"][0]["goal"]
    goal["deadline_sec"] = 2.0
    goal["conditions"][0].update(
        at_sec=2.0, position_tolerance_m=1e9, velocity_tolerance_m_s=1e5
    )
    cfg["campaign"]["orbit_constraints"]["keepout_pairs"][0]["envelope"] = {
        "max_pieces": budget
    }
    s = AgentCampaignSession(cfg)
    result = s.step(
        {"choices": {"@central": ["wait"]}, "advance_sec": 2.0},
        expected_revision=0,
        idempotency_key="end",
    )
    assert s.metrics()["success"] is success
    assert result["reward"] == (1.0 if success else -2.0)
    if not success:
        assert (
            "relative_keepout_unresolved:a:b"
            in s.metrics()["orbit_constraints"]["failures"]
        )


def test_approach_rejects_invalid_marginal_covariance():
    from space_env.industrial.campaign import AgentCampaignSession
    from space_env.navigation.keepout_missions import (
        estimated_approach,
        keepout_mission,
    )

    case = keepout_mission()
    s = AgentCampaignSession(case["configuration"])
    view = s.observe()
    view["native"]["navigation"]["b"]["covariance_si"][0][0] = -100.0
    with pytest.raises(ValueError, match="positive semidefinite"):
        estimated_approach(view, case["public_problem"])


@pytest.mark.parametrize(
    "name,success",
    [
        ("risk_coast", False),
        ("risk_avoid", True),
        ("clear_coast", True),
        ("clear_avoid", True),
        ("delayed_avoid", True),
    ],
)
def test_native_close_approach_and_public_avoidance(name, success):
    from examples.modeling.keepout_study import cases, run

    case, variant = {n: (c, v) for n, c, v in cases()}[name]
    record, d = run(case, variant=variant)
    assert record["metrics"]["success"] is success
    assert d["position_error_m"] <= 30.0 and d["velocity_error_m_s"] <= 0.3
    assert abs(d["mass_balance_error_kg"]) < 1e-9
    pair = record["metrics"]["orbit_constraints"]["keepout_pairs"][0]
    assert pair["sampled_points"] == 3
    if name == "risk_coast":
        assert pair["sampled_min_distance_m"] > 10.0
        assert pair["envelope"]["min_distance_upper_m"] < 5.1
        assert record["events"][-1]["response"]["reward"] == -2.0
    else:
        assert pair["envelope"]["min_distance_lower_m"] >= 10.0


@pytest.mark.parametrize("seed", range(4))
def test_cubic_relative_extrema_against_separate_stationary_root_calculation(seed):
    rng = np.random.default_rng(seed)
    delta = (
        np.array(
            [[20.0, 5.0, 1.0], [-4.0, 1.0, 0.2], [0.2, -0.3, 0.1], [0.05, 0.02, -0.01]]
        )
        + rng.normal(size=(4, 3)) * 0.01
    )

    def displacement(t):
        return np.polynomial.polynomial.polyval(t, delta)

    derivative = np.polynomial.polynomial.polyder(delta)
    a = curve([0.0, 4.0], common, common_v)
    b = curve(
        [0.0, 4.0],
        lambda t: common(t) + displacement(t),
        lambda t: common_v(t) + np.polynomial.polynomial.polyval(t, derivative),
    )
    result = relative_distance_envelope(a, b, 0.0, 4.0, {"tolerance_m": 1e-4})
    # Independent reference from the actual stored cubics, not input formulas
    # whose sampled GCRS values have already been rounded by Hermite creation.
    actual = b._spline.c[::-1, 0, :] - a._spline.c[::-1, 0, :]
    squared = sum(
        (
            np.polynomial.polynomial.polymul(actual[:, j], actual[:, j])
            for j in range(3)
        ),
        start=np.zeros(7),
    )
    roots = np.polynomial.polynomial.polyroots(
        np.polynomial.polynomial.polyder(squared)
    )
    times = [
        0.0,
        4.0,
        *[float(z.real) for z in roots if abs(z.imag) < 1e-8 and 0 < z.real < 4.0],
    ]
    radii = [np.linalg.norm(np.polynomial.polynomial.polyval(t, actual)) for t in times]
    assert (
        result["min_distance_lower_m"] <= min(radii) <= result["min_distance_upper_m"]
    )
    assert (
        result["max_distance_lower_m"] <= max(radii) <= result["max_distance_upper_m"]
    )


def test_multiple_pair_failures_are_independent_and_count_once():
    from space_env.tasks.orbit_constraints import evaluate_orbit_constraints

    a = curve([0.0, 2.0], common, common_v)
    b = curve([0.0, 2.0], lambda t: common(t) + [20.0, 0.0, 0.0], common_v)
    c = curve([0.0, 2.0], lambda t: common(t) + [5.0, 0.0, 0.0], common_v)
    a.model = SimpleNamespace(mass_kg=100.0)
    a.mass = lambda _: 100.0
    runtime = SimpleNamespace(
        time_sec=2.0,
        command_status=list,
        _backend=SimpleNamespace(
            mission=SimpleNamespace(ephemerides={"a": a, "b": b, "c": c})
        ),
    )
    spec = SampledOrbitConstraints(
        actor="a",
        min_radius_m=6999900.0,
        max_radius_m=7000100.0,
        max_propellant_used_kg=1.0,
        max_commanded_impulse_ns=100.0,
        keepout_pairs=[
            {"actors": ["a", "b"], "min_distance_m": 10.0},
            {"actors": ["a", "c"], "min_distance_m": 10.0},
        ],
    )
    result = evaluate_orbit_constraints(runtime, spec)
    assert result["failures"] == ["relative_keepout:a:c"]
    assert result["penalty"] == 1.0
    assert [p["classification"] for p in result["keepout_pairs"]] == [
        "enclosed_safe",
        "violation",
    ]


def test_outward_clock_roundoff_tail_does_not_discard_complete_overlap():
    a = curve([0.0, 4.0], common, common_v)
    b = curve([0.0, 4.0], lambda t: common(t) + [20.0, 0.0, 0.0], common_v)
    original = b.position_polynomial_pieces

    def outward(start, end):
        for row in original(start, end):
            row["end_sec"] = float(np.nextafter(row["end_sec"], np.inf))
            row["time_roundoff_sec"] = 1e-12
            yield row

    b.position_polynomial_pieces = outward
    result = relative_distance_envelope(a, b, 0.0, 4.0)
    assert result["bounds_available"]
    assert classify_minimum_separation(result, 10.0) == "enclosed_safe"
