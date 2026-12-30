"""Measure timing disagreement for the four designed nadir passes per anchor."""

import argparse
from pathlib import Path
from typing import get_args

import numpy as np
from scipy.optimize import brentq

from space_env.core.frames import geodetic_to_ecef
from space_env.reference import (
    EOPSeries,
    Epoch,
    ForceModel,
    FrameContext,
    ReferenceState,
    propagate,
)
from space_env.reference.access import ReferenceEphemeris
from space_env.scaling.catalog_fleet import Anchor, snapshot, state, subpoints
from space_env.simulation.snapshot import atomic_write, canonical_json


def contacts(key):
    sat, epoch, source = snapshot(key)
    start = Epoch.utc(source["epoch_utc"])
    ctx = FrameContext(EOPSeries.packaged(allow_predictions=True))
    initial = ReferenceState(start, *state(sat, epoch, 0))
    arc = ReferenceEphemeris.from_result(
        propagate(initial, 172800, ctx, model=ForceModel(j2=True))
    )
    times = [0, 43200, 86400, 129600]
    rows = []
    for center, point in zip(times, subpoints(key, times), strict=True):
        site = geodetic_to_ecef(**point)
        lat, lon = np.radians([point["lat_deg"], point["lon_deg"]])
        up = np.array(
            [np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)]
        )

        def margin(t, model, site=site, up=up):
            r = arc.state(t)[:3] if model == "j2" else state(sat, epoch, t)[0]
            line = ctx.matrix(start.shifted(t)) @ r - site
            return np.dot(line, up) / np.linalg.norm(line) - np.sin(np.radians(5))

        windows = {}
        for model in ("j2", "sgp4"):
            if margin(center, model) <= 0:
                raise ValueError("designed pass no longer visible")
            left = (
                brentq(margin, center - 900, center, args=(model,)) if center else 0.0
            )
            right = brentq(margin, center, center + 900, args=(model,))
            windows[model] = {"start_sec": left, "end_sec": right}
        rows.append(
            {
                "pass_sec": center,
                "site": point,
                "windows": windows,
                "aos_delta_sec": windows["j2"]["start_sec"]
                - windows["sgp4"]["start_sec"]
                if center
                else None,
                "los_delta_sec": windows["j2"]["end_sec"] - windows["sgp4"]["end_sec"],
            }
        )
    return {"source": source, "passes": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("output already exists")
    report = {
        "scope": "J2 minus SGP4 at 5 degrees elevation. Synthetic sites under four designed passes, first start clipped. No ground truth.",
        "anchors": [contacts(k) for k in get_args(Anchor)],
    }
    atomic_write(args.output, canonical_json(report))
    print(
        max(
            abs(p[k])
            for a in report["anchors"]
            for p in a["passes"]
            for k in ("aos_delta_sec", "los_delta_sec")
            if p[k] is not None
        )
    )
