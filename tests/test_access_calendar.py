"""Closed-form circular reference plus causal native forecast integration."""

import copy
import math

import numpy as np
import pytest

from space_env.core.constants import MU_EARTH, R_EARTH_EQUATOR
from space_env.core.ground import GroundStation
from space_env.industrial.access_calendar import (
    CalendarSettings,
    build_calendar,
    current_calendar,
    next_calendar_boundary,
)
from space_env.reference.access import ReferenceEphemeris
from space_env.reference.acquisition import AcquisitionSensor, AcquisitionTarget
from space_env.reference.time import Epoch
from space_env.simulation.snapshot import digest


class Circular(ReferenceEphemeris):
    """Analytical circular orbit, explicitly synthetic uniformly rotating Earth."""

    duration_sec = 86400.0
    sha256 = "declared-analytic-circle"
    epoch = Epoch.utc("2026-07-18T12:00:00Z")
    r = 7000000.0
    n = math.sqrt(MU_EARTH / r**3)
    omega = 7.292115e-5

    def __init__(self):
        self.context = self

    def state(self, t):
        a = self.n * t
        return np.array(
            [
                self.r * math.cos(a),
                self.r * math.sin(a),
                0.0,
                -self.r * self.n * math.sin(a),
                self.r * self.n * math.cos(a),
                0.0,
            ]
        )

    def matrix(self, epoch):
        a = self.omega * epoch.seconds_since(self.epoch)
        return np.array(
            [
                [math.cos(a), math.sin(a), 0.0],
                [-math.sin(a), math.cos(a), 0.0],
                [0.0, 0.0, 1.0],
            ]
        )

    def look(self, station, t, **kwargs):
        # Direct independent station geometry, without reference look/frame path.
        theta = (self.n - self.omega) * t - math.radians(station.lon_deg)
        return {
            "elevation_deg": math.degrees(
                math.atan2(
                    self.r * math.cos(theta) - R_EARTH_EQUATOR,
                    self.r * abs(math.sin(theta)),
                )
            )
        }


def forecast(**kwargs):
    return build_calendar(
        {"a": Circular()},
        [AcquisitionTarget(id="target", lat_deg=0.0, lon_deg=0.0)],
        {"a": AcquisitionSensor(max_off_nadir_deg=80.0, min_elevation_deg=5.0)},
        [GroundStation(name="ground", lat_deg=0.0, lon_deg=0.0)],
        start_sec=0.0,
        end_sec=86400.0,
        **kwargs,
    )


def test_day_long_calendar_against_closed_form_crossings():
    result = forecast()
    assert result["sha256"] == digest(
        {k: v for k, v in result.items() if k != "sha256"}
    )
    e = math.radians(5.0)
    theta = math.acos(R_EARTH_EQUATOR / Circular.r * math.cos(e)) - e
    period = 2 * math.pi / (Circular.n - Circular.omega)
    half = theta / (Circular.n - Circular.omega)
    expected = []
    for k in range(20):
        a, b = max(0.0, k * period - half), min(86400.0, k * period + half)
        if a < b:
            expected.append((a, b))
    for row in result["rows"]:
        assert len(row["windows"]) == len(expected)
        for w, (a, b) in zip(row["windows"], expected):
            assert w["start_sec"] == pytest.approx(a, abs=0.004)
            assert w["end_sec"] == pytest.approx(b, abs=0.004)
    assert result["evaluations"] <= 200000


@pytest.mark.parametrize(
    "change",
    [
        {"max_pairs": 1},
        {"max_total_evaluations": 2, "search": {"max_evaluations": 2}},
        {"search": {"scan_sec": float("nan")}},
        {"max_pairs": True},
    ],
)
def test_rejects_budget_and_nonfinite_inputs(change):
    with pytest.raises(ValueError):
        forecast(settings=change)


def test_view_ownership_release_and_remaining_windows():
    f = forecast()
    before = copy.deepcopy(f)
    view = current_calendar(f, 7000.0, set(), {"ground"})
    assert all(r["kind"] == "ground" for r in view["rows"])
    assert all(w["end_sec"] > 7000.0 for r in view["rows"] for w in r["windows"])
    assert next_calendar_boundary(view, 7000.0) > 7000.0
    view["rows"][0]["windows"].clear()
    assert f == before
    assert (
        next_calendar_boundary(
            current_calendar(f, 86400.0, {"target"}, {"ground"}), 86400.0
        )
        is None
    )


def test_trajectory_coverage_and_identity_validation():
    with pytest.raises(ValueError, match="trajectory coverage"):
        build_calendar(
            {"a": Circular()},
            [],
            {"a": AcquisitionSensor()},
            [GroundStation(lat_deg=0.0, lon_deg=0.0)],
            start_sec=0.0,
            end_sec=86401.0,
        )
    with pytest.raises(ValueError):
        CalendarSettings(max_total_evaluations=3)


def test_native_forecast_is_opt_in_causal_and_replayed():
    from examples.modeling.fleet_monitoring_study import inputs
    from space_env.industrial.adaptive_coverage import (
        AdaptiveCoverageSession,
        AdaptiveSpec,
    )
    from space_env.industrial.session import restore
    from space_env.tasks.geodata_adaptive import compile_geo_adaptive

    x = list(inputs("fault-switch"))
    assert "access_calendar" not in AdaptiveSpec.model_validate(x[3]).model_dump(
        mode="json"
    )
    x[3]["access_calendar"] = {}
    case = compile_geo_adaptive(*x)
    s = AdaptiveCoverageSession(case["configuration"])
    before = s.observe()
    assert s._runtime.time_sec == 0.0
    clean = copy.deepcopy(case["configuration"])
    clean["specification"]["fleet"]["faults"] = []
    assert AdaptiveCoverageSession(clean).observe() == before
    assert "private-later-payload-fault" not in str(before)
    assert restore(s.checkpoint()).observe() == before
    before["access_calendar"]["rows"].clear()
    assert s.observe()["access_calendar"]["rows"]
