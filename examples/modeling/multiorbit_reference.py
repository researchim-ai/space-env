"""Closed circular solution cross-check; shared ERFA frame context is explicit."""

import argparse
import math
from itertools import pairwise
from pathlib import Path

import numpy as np
from scipy.optimize import brentq

from space_env.core.constants import MU_EARTH
from space_env.industrial.adaptive_coverage import AdaptiveCoverageSession
from space_env.simulation.snapshot import atomic_write, canonical_json


def compare(case):
    s = AdaptiveCoverageSession(case["configuration"])
    p = s._runtime._backend.mission.ephemerides["a"]
    r0 = p.state(0.0)[:3]
    v0 = p.state(0.0)[3:]
    r = float(np.linalg.norm(r0))
    n = math.sqrt(MU_EARTH / r**3)
    assert (
        abs(float(np.dot(r0, v0))) < 1e-3
        and abs(np.linalg.norm(v0) - math.sqrt(MU_EARTH / r)) < 1e-6
    )
    assert not case["configuration"]["scenario"]["definition"]["orbits"]["a"][
        "forces"
    ].get("j2", False)
    position = lambda t: r0 * math.cos(n * t) + v0 / n * math.sin(n * t)
    times = np.linspace(0.0, p.duration_sec, 2001)
    error = max(
        float(np.linalg.norm(p.state(float(t))[:3] - position(float(t)))) for t in times
    )
    native = s._runtime._backend
    pairs = []
    for row in s._access_calendar["rows"]:
        if row["kind"] == "ground":
            entity = native.mission.stations[row["entity_id"]]
            elev = entity.min_elevation_deg
            off = None
        else:
            entity = native.acquisition_targets[row["entity_id"]]
            sensor = native.config.acquisition_sensors["a"]
            assert sensor.min_sun_elevation_deg == -90.0 and sensor.max_range_m is None
            elev = sensor.min_elevation_deg
            off = sensor.max_off_nadir_deg
        lat, lon = math.radians(entity.lat_deg), math.radians(entity.lon_deg)
        # Independent WGS84 point construction; no native geodetic helper.
        a = 6378137.0
        e2 = 6.6943799901413165e-3
        N = a / math.sqrt(1 - e2 * math.sin(lat) ** 2)
        ground = np.array(
            [
                (N + entity.alt_m) * math.cos(lat) * math.cos(lon),
                (N + entity.alt_m) * math.cos(lat) * math.sin(lon),
                (N * (1 - e2) + entity.alt_m) * math.sin(lat),
            ]
        )
        up = np.array(
            [
                math.cos(lat) * math.cos(lon),
                math.cos(lat) * math.sin(lon),
                math.sin(lat),
            ]
        )

        def margin(t, ground=ground, up=up, elev=elev, off=off):
            rotation = p.context.matrix(p.epoch.shifted(t))
            sat = position(t)
            delta = rotation @ sat - ground
            distance = np.linalg.norm(delta)
            el = (
                math.degrees(math.asin(float(np.clip(up @ delta / distance, -1, 1))))
                - elev
            )
            if off is None:
                return el
            line = sat - rotation.T @ ground
            angle = math.degrees(
                math.acos(float(np.clip(line @ sat / (distance * r), -1, 1)))
            )
            return min(el, off - angle)

        grid = np.linspace(0.0, p.duration_sec, math.ceil(p.duration_sec / 10.0) + 1)
        windows = []
        begin = 0.0 if margin(0.0) > 0 else None
        for left, right in pairwise(grid):
            if (margin(left) > 0) == (margin(right) > 0):
                continue
            crossing = brentq(margin, left, right, xtol=1e-8)
            if margin(right) > 0:
                begin = crossing
            else:
                windows.append((begin, crossing))
                begin = None
        if begin is not None:
            windows.append((begin, p.duration_sec))
        assert len(windows) == len(row["windows"]), (
            row["entity_id"],
            windows,
            row["windows"],
        )
        timing = max(
            (
                abs(w[k] - ref[i])
                for w, ref in zip(row["windows"], windows)
                for i, k in enumerate(("start_sec", "end_sec"))
            ),
            default=0.0,
        )
        pairs.append(
            {
                "kind": row["kind"],
                "entity_id": row["entity_id"],
                "windows": len(windows),
                "max_boundary_error_sec": timing,
            }
        )
    valid = error < 1.0 and all(x["max_boundary_error_sec"] < 0.01 for x in pairs)
    return {
        "valid": valid,
        "max_position_error_m": error,
        "pairs": pairs,
        "position_tolerance_m": 1.0,
        "window_tolerance_sec": 0.01,
        "scope": "Independent closed-form central circular dynamics, WGS84 construction and root calculation. Shared epoch/ERFA Earth-frame context and constants; no independent frame, J2/drag/SRP, bus, RF, image-quality or flight calibration. Regular test windows only, no completeness claim.",
    }


def main():
    import json

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--case", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    result = compare(json.loads(a.case.read_text()))
    atomic_write(a.output, canonical_json(result))
    print(canonical_json(result))
    if not result["valid"]:
        raise ValueError("reference comparison failed")


if __name__ == "__main__":
    main()
