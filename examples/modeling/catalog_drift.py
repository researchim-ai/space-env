"""Model disagreement over 48 h. Neither propagator is treated as orbital truth."""

import argparse
from pathlib import Path
from typing import get_args

import numpy as np

from space_env.reference import (
    EOPSeries,
    Epoch,
    ForceModel,
    FrameContext,
    ReferenceState,
    propagate,
)
from space_env.scaling.catalog_fleet import Anchor, snapshot, state
from space_env.simulation.snapshot import atomic_write, canonical_json


def drift(key, duration_sec=172800):
    sat, epoch, source = snapshot(key)
    start = ReferenceState(Epoch.utc(source["epoch_utc"]), *state(sat, epoch, 0))
    arc = propagate(
        start,
        duration_sec,
        FrameContext(EOPSeries.packaged(allow_predictions=True)),
        model=ForceModel(j2=True),
        sample_sec=600,
    )
    times = arc["times_sec"]
    delta = np.asarray(arc["states_si"]) - np.array(
        [np.concatenate(state(sat, epoch, t)) for t in times]
    )
    position = np.linalg.norm(delta[:, :3], axis=1)
    velocity = np.linalg.norm(delta[:, 3:], axis=1)
    return {
        "source": source,
        "duration_sec": duration_sec,
        "samples": len(times),
        "max_position_difference_m": float(position.max()),
        "max_velocity_difference_m_s": float(velocity.max()),
        "checkpoints": [
            {"time_sec": float(t), "distance_m": float(position[i])}
            for i, t in enumerate(times)
            if t % 43200 == 0 or i == len(times) - 1
        ],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("output already exists")
    report = {
        "scope": "J2 vs SGP4 from the same historical TLE. No flight telemetry.",
        "arcs": [drift(key) for key in get_args(Anchor)],
    }
    atomic_write(args.output, canonical_json(report))
    print(canonical_json(report))
