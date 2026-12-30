"""Offline initial states and synthetic in-plane formations from packaged TLEs."""

import hashlib
from typing import Literal, get_args

import numpy as np

from space_env.catalog.build import read_tle
from space_env.core.frames import ecef_to_geodetic, teme_to_gcrs
from space_env.core.time import Time
from space_env.reference import EOPSeries, Epoch, FrameContext

Anchor = Literal["sentinel-2a", "sentinel-2b", "landsat-9"]


def snapshot(key: Anchor):
    from sgp4.api import Satrec
    from sgp4.io import verify_checksum

    if key not in get_args(Anchor):
        raise ValueError("unknown catalog anchor")
    lines = read_tle(key)
    verify_checksum(*lines)
    sat = Satrec.twoline2rv(*lines)
    epoch = Time(sat.jdsatepoch + sat.jdsatepochF)
    return (
        sat,
        epoch,
        {
            "key": key,
            "norad_id": sat.satnum,
            "eop_status": "prediction",
            "epoch_utc": epoch.datetime.isoformat().replace("+00:00", "Z"),
            "tle_sha256": hashlib.sha256("\n".join(lines).encode()).hexdigest(),
            "scope": "SGP4 at TLE epoch, TEME to GCRS, J2 propagation. Synthetic formation and operations.",
        },
    )


def state(sat, epoch, seconds):
    code, r, v = sat.sgp4_tsince(seconds / 60.0)
    if code:
        raise ValueError(f"SGP4 error {code}")
    return teme_to_gcrs(np.asarray(r) * 1000, np.asarray(v) * 1000, epoch + seconds)


def initialize(orbits, phases, key):
    sat, epoch, source = snapshot(key)
    r, v = state(sat, epoch, 0)
    normal = np.cross(r, v)
    normal /= np.linalg.norm(normal)
    for actor, phase in phases.items():
        angle = np.deg2rad(phase)
        initial = orbits[actor]["initial"]
        initial["epoch_utc"] = source["epoch_utc"]
        for field, vector in (("r_m", r), ("v_m_s", v)):
            initial[field] = (
                vector * np.cos(angle) + np.cross(normal, vector) * np.sin(angle)
            ).tolist()


def subpoints(key, seconds):
    """Design synthetic sites from SGP4 ground track, independent of the J2 schedule."""
    sat, epoch, source = snapshot(key)
    start = Epoch.utc(source["epoch_utc"])
    ctx = FrameContext(EOPSeries.packaged(allow_predictions=True))
    points = []
    for t in seconds:
        r, _ = state(sat, epoch, t)
        lat, lon, _ = ecef_to_geodetic(ctx.matrix(start.shifted(t)) @ r)
        points.append({"lat_deg": lat, "lon_deg": lon})
    return points
