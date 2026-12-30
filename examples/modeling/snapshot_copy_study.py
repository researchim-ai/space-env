"""Original copy algorithms versus owned-container snapshots on identical inputs."""

import argparse
import copy
import cProfile
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from time import perf_counter
from unittest.mock import patch

from space_env.llm.episode import sources
from space_env.runtime import MissionRuntime
from space_env.runtime.adapters import ReferenceBackend
from space_env.runtime.mission import _synchronized
from space_env.scaling.phased import phased_fleet_workload
from space_env.scaling.worker import measure
from space_env.simulation.snapshot import atomic_write, canonical_json, digest


@_synchronized
def reference_fork(self):
    self._require_truth()
    result = object.__new__(type(self))
    values = copy.deepcopy(
        {
            k: v
            for k, v in self.__dict__.items()
            if k not in {"_lock", "_backend", "_operations", "_cache"}
        }
    )
    result.__dict__.update(values)
    result._operations = self._operations.copy()
    result._cache = self._cache.copy()
    result._lock = RLock()
    result._backend = copy.copy(self._backend)
    result._backend.restore(self._backend.capture())
    return result


def reference_capture(self):
    return copy.deepcopy(self.mission)


@contextmanager
def reference_algorithms():
    with (
        patch.object(MissionRuntime, "fork", reference_fork),
        patch.object(ReferenceBackend, "capture", reference_capture),
    ):
        yield


def workload(mode, actors=2, horizon=7200.0):
    return phased_fleet_workload(
        {
            "id": "snapshot-" + mode,
            "actors": actors,
            "planes": min(actors, 4),
            "products": actors * 3,
            "release_epochs": 3,
            "horizon_sec": horizon,
            "decision_sec": min(60.0, horizon / 12),
            "repeats": 1,
            "mode": mode,
            "min_completion_fraction": 0.25 if mode == "nominal" else 0.0,
        }
    )


def measured(value, original, instrument):
    # Each CLI cell runs in its own interpreter. Profiles are separate from
    # uninstrumented timing cells to avoid pretending cProfile is a speed SLA.
    profile = cProfile.Profile() if instrument else None
    start = perf_counter()
    if profile:
        profile.enable()
    try:
        if original:
            with reference_algorithms():
                result = measure(value)
        else:
            result = measure(value)
    finally:
        if profile:
            profile.disable()
    elapsed = perf_counter() - start
    calls = None
    if profile:
        calls = sum(
            r.callcount for r in profile.getstats() if r.code is copy.deepcopy.__code__
        )
    return {"result": result, "total_sec": elapsed, "deepcopy_calls": calls}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--actors", type=int, default=2)
    parser.add_argument("--horizon-sec", type=float, default=7200.0)
    parser.add_argument(
        "--mode", choices=["nominal", "ground_outage"], default="nominal"
    )
    parser.add_argument("--original", action="store_true")
    parser.add_argument("--instrument", action="store_true")
    args = parser.parse_args()
    if args.output.exists():
        raise ValueError("choose a new output file")
    value = workload(args.mode, args.actors, args.horizon_sec)
    row = measured(value, args.original, args.instrument)
    body = {
        "schema": "space-env.snapshot-copy-cell/1",
        "sources": sources(),
        "workload_sha256": digest(value),
        "original": args.original,
        "instrumented": args.instrument,
        "actors": args.actors,
        "horizon_sec": args.horizon_sec,
        "mode": args.mode,
        **row,
        "scope": "Original fork/fixed capture algorithms versus owned container copies under identical current sources. Full native replay/verified export; synthetic fixed ephemerides. Host times/RSS differ and are not semantic parity fields. Local measurements only.",
    }
    atomic_write(args.output, canonical_json({**body, "sha256": digest(body)}))
    print(
        canonical_json(
            {
                "passed": row["result"]["passed"],
                "original": args.original,
                "actors": args.actors,
                "deepcopy_calls": row["deepcopy_calls"],
                "total_sec": row["total_sec"],
            }
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
