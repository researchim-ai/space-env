"""Continuous-interpolant enclosures, hidden extrema, active arcs and budgets."""

from types import SimpleNamespace

import numpy as np
import pytest
from scipy.interpolate import CubicHermiteSpline

from space_env.reference.access import ReferenceEphemeris
from space_env.reference.providers import DynamicStateProvider, _CoastSlice
from space_env.reference.radial_envelope import (
    classify_radial_envelope,
    radial_envelope,
)


class Cubic:
    def __init__(self, coefficients, start=0.0, end=4.0, origin=0.0):
        self.coefficients = coefficients
        self.start = start
        self.end = end
        self.origin = origin

    def position_polynomial_pieces(self, start, end):
        yield {
            "start_sec": start,
            "end_sec": end,
            "origin_sec": self.origin,
            "coefficients_m": self.coefficients,
        }


def dome(sign=1.0):
    return Cubic(
        [[7e6, 0.0, 0.0], [4.0 * sign, 0.0, 0.0], [-sign, 0.0, 0.0], [0.0, 0.0, 0.0]]
    )


@pytest.mark.parametrize("sign", [1.0, -1.0])
def test_hidden_quadratic_extremum_between_endpoints(sign):
    result = radial_envelope(dome(sign), 0.0, 4.0)
    assert result["bounds_available"] and result["resolved"]
    expected_min = 7e6 + min(0.0, 4.0 * sign)
    expected_max = 7e6 + max(0.0, 4.0 * sign)
    assert result["min_radius_lower_m"] <= expected_min <= result["min_radius_upper_m"]
    assert result["max_radius_lower_m"] <= expected_max <= result["max_radius_upper_m"]
    assert result["min_radius_upper_m"] - result["min_radius_lower_m"] < 1e-3
    assert result["max_radius_upper_m"] - result["max_radius_lower_m"] < 1e-3
    assert classify_radial_envelope(result, 6999997.0, 7000003.0) == "violation"
    assert classify_radial_envelope(result, 6999990.0, 7000010.0) == "enclosed_safe"


def test_exact_tangency_is_not_falsely_certified_safe():
    result = radial_envelope(dome(), 0.0, 4.0)
    assert classify_radial_envelope(result, 6999990.0, 7000004.0) == "unresolved"


@pytest.mark.parametrize("seed", range(8))
def test_vector_cubic_bounds_against_independent_polynomial_stationary_roots(seed):
    rng = np.random.default_rng(seed)
    coefficients = np.array(
        [
            [7e6, 2e5, -1e5],
            [20.0, 7400.0, 1400.0],
            [-4.0, 2.0, -0.2],
            [0.2, -0.05, 0.01],
        ]
    )
    coefficients[1:] += rng.normal(size=(3, 3)) * 0.1
    curve = Cubic(coefficients)
    result = radial_envelope(curve, 0.0, 4.0, {"tolerance_m": 1e-4})
    squared = np.zeros(7)
    for axis in range(3):
        squared += np.polynomial.polynomial.polymul(
            coefficients[:, axis], coefficients[:, axis]
        )
    derivative = np.polynomial.polynomial.polyder(squared)
    roots = np.polynomial.polynomial.polyroots(derivative)
    candidates = [
        0.0,
        4.0,
        *[float(z.real) for z in roots if abs(z.imag) < 1e-8 and 0 < z.real < 4],
    ]
    values = [
        np.linalg.norm(np.polynomial.polynomial.polyval(t, coefficients))
        for t in candidates
    ]
    assert result["min_radius_lower_m"] <= min(values) <= result["min_radius_upper_m"]
    assert result["max_radius_lower_m"] <= max(values) <= result["max_radius_upper_m"]


def test_budget_exhaustion_retains_valid_bounds_but_not_optimistic_classification():
    result = radial_envelope(dome(), 0.0, 4.0, {"max_subdivisions": 0})
    assert result["bounds_available"] and not result["resolved"]
    assert result["max_radius_lower_m"] <= 7000004.0 <= result["max_radius_upper_m"]
    assert classify_radial_envelope(result, 6999990.0, 7000004.1) == "unresolved"
    assert classify_radial_envelope(result, 6999900.0, 7000100.0) == "enclosed_safe"


@pytest.mark.parametrize(
    "problem", ["unsupported", "gap", "piece_budget", "nan", "overflow"]
)
def test_incomplete_or_invalid_audits_fail_closed(problem):
    curve = dome()
    settings = {}
    if problem == "unsupported":
        curve = object()
    elif problem == "gap":
        curve = SimpleNamespace(
            position_polynomial_pieces=lambda start, end: iter(
                [
                    {
                        "start_sec": 1e-10,
                        "end_sec": end,
                        "origin_sec": 0.0,
                        "coefficients_m": dome().coefficients,
                    }
                ]
            )
        )
    elif problem == "piece_budget":
        curve = SimpleNamespace(
            position_polynomial_pieces=lambda start, end: iter(
                [
                    {
                        "start_sec": 0.0,
                        "end_sec": 2.0,
                        "origin_sec": 0.0,
                        "coefficients_m": dome().coefficients,
                    },
                    {
                        "start_sec": 2.0,
                        "end_sec": 4.0,
                        "origin_sec": 0.0,
                        "coefficients_m": dome().coefficients,
                    },
                ]
            )
        )
        settings = {"max_pieces": 1}
    elif problem == "nan":
        curve = Cubic([[float("nan"), 0.0, 0.0]] * 4)
    else:
        curve = Cubic(
            [[1e308, 0.0, 0.0], [1e308, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]
        )
    with np.errstate(over="raise", invalid="raise"):
        result = radial_envelope(curve, 0.0, 4.0, settings)
    assert not result["bounds_available"]
    assert classify_radial_envelope(result, 6999900.0, 7000100.0) == "unresolved"


def arc(times, positions, velocities):
    # Exercise the real provider audit API with a synthetic stored spline.
    value = ReferenceEphemeris.__new__(ReferenceEphemeris)
    value._spline = CubicHermiteSpline(
        times, positions, velocities, axis=0, extrapolate=False
    )
    value._velocity = value._spline.derivative()
    value.duration_sec = float(times[-1])
    value.sha256 = "synthetic-test"
    value.epoch = SimpleNamespace(shifted=lambda _: None)
    value.context = None
    value.max_interval_sec = max(np.diff(times))
    return value


def test_real_hermite_surface_and_coast_slice_time_coordinates():
    base = arc(
        [0.0, 4.0],
        [[7e6, 0.0, 0.0], [7e6, 0.0, 0.0]],
        [[4.0, 0.0, 0.0], [-4.0, 0.0, 0.0]],
    )
    result = radial_envelope(base, 0.0, 4.0)
    assert result["max_radius_lower_m"] < 7000004.0 < result["max_radius_upper_m"]
    sliced = _CoastSlice(base, 1.0, 2.0)
    subset = radial_envelope(sliced, 0.0, 2.0)
    assert subset["min_radius_lower_m"] <= 7000003.0 <= subset["min_radius_upper_m"]
    assert subset["max_radius_lower_m"] <= 7000004.0 <= subset["max_radius_upper_m"]
    assert subset["max_witness_sec"] == 1.0
    row = next(base.position_polynomial_pieces(0.0, 4.0))
    row["coefficients_m"][:] = 0
    assert np.linalg.norm(base.state(2.0)[:3]) == 7000004.0


def test_cut_future_is_excluded_and_piecewise_boundaries_are_not_bridged():
    prior = arc(
        [0.0, 4.0],
        [[7e6, 0.0, 0.0], [7e6, 0.0, 0.0]],
        [[4.0, 0.0, 0.0], [-4.0, 0.0, 0.0]],
    )
    coast = arc(
        [0.0, 3.0],
        [[7000003.0, 0.0, 0.0], [7000003.0, 0.0, 0.0]],
        [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0]],
    )
    provider = DynamicStateProvider.__new__(DynamicStateProvider)
    provider.duration_sec = 4.0
    provider.segments = [(0.0, prior, 100.0, None), (1.0, coast, 100.0, None)]
    result = radial_envelope(provider, 0.0, 4.0)
    # The original forecast reached +4 m at t=2; its active prefix ends at +3 m.
    assert result["max_radius_upper_m"] < 7000003.001
    assert classify_radial_envelope(result, 6999990.0, 7000003.5) == "enclosed_safe"
    assert len(list(provider.position_polynomial_pieces(0.0, 4.0))) == 2


@pytest.mark.parametrize(
    "start,end", [(True, 4.0), (-1.0, 4.0), (0.0, 0.0), (0.0, float("inf"))]
)
def test_invalid_coverage(start, end):
    with pytest.raises(ValueError):
        radial_envelope(dome(), start, end)


def test_envelope_default_keeps_legacy_configuration_shape():
    from space_env.navigation.constrained_control import constrained_orbit_control

    case = constrained_orbit_control()
    assert (
        "radial_envelope" not in case["configuration"]["campaign"]["orbit_constraints"]
    )
    assert "radial_envelope" not in case["public_problem"]["constraints"]


@pytest.mark.parametrize("budget,success", [(4096, True), (1, False)])
def test_endpoint_enclosure_and_unresolved_budget_penalty(budget, success):
    from space_env.industrial.campaign import AgentCampaignSession
    from space_env.navigation.constrained_control import constrained_orbit_control

    case = constrained_orbit_control({"radial_envelope": {"max_pieces": budget}})
    goal = case["configuration"]["campaign"]["phases"][0]["goal"]
    goal["deadline_sec"] = 2.0
    goal["conditions"][0].update(
        at_sec=2.0,
        require_command=False,
        position_tolerance_m=1e9,
        velocity_tolerance_m_s=1e5,
    )
    session = AgentCampaignSession(case["configuration"])
    assert "radial_envelope" not in session.observe()
    assert session._native.constraint_status() is None
    response = session.step(
        {"choices": {"@central": ["wait"]}, "advance_sec": 2.0},
        expected_revision=0,
        idempotency_key="end",
    )
    assert session.metrics()["success"] is success
    assert response["reward"] == (1.0 if success else -2.0)
    if not success:
        assert session.metrics()["orbit_constraints"]["failures"] == [
            "radial_envelope_unresolved:a"
        ]


@pytest.mark.parametrize(
    "name,success,classification",
    [
        ("missed_sampled", True, "violation"),
        ("caught_envelope", False, "violation"),
        ("wide_envelope", True, "enclosed_safe"),
    ],
)
def test_native_excursion_pair_detects_between_scan_violation(
    name, success, classification
):
    from examples.modeling.radial_envelope_study import cases, run

    case, variant = {n: (c, v) for n, c, v in cases()}[name]
    record, d = run(case, variant=variant)
    assert record["metrics"]["success"] is success
    assert d["shadow_envelope"]["classification"] == classification
    assert d["coarse_samples"] == 3
    assert d["position_error_m"] < 0.001 and d["velocity_error_m_s"] < 1e-6
    assert d["shadow_envelope"]["max_radius_lower_m"] > 7000001.99
    assert d["eligible_sft"] is (name == "wide_envelope")
