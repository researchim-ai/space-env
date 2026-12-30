"""Eight synthetic actors, three epochs, late continuation and outage control."""

import argparse
from pathlib import Path

from space_env.scaling.benchmark import run_scale
from space_env.scaling.phased import phased_fleet_workload
from space_env.simulation.snapshot import atomic_write, canonical_json


def manifest():
    workloads = []
    for mode in ["nominal", "ground_outage"]:
        workload = phased_fleet_workload(
            {
                "id": "wide-" + mode,
                "actors": 8,
                "planes": 4,
                "products": 24,
                "release_epochs": 3,
                "horizon_sec": 7200.0,
                "decision_sec": 60.0,
                "repeats": 1,
                "mode": mode,
                "min_completion_fraction": 0.25 if mode == "nominal" else 0.0,
            }
        )
        workload["comparison_group"] = workload["id"]
        workloads.extend(
            [
                workload,
                {
                    **workload,
                    "id": workload["id"] + "-resumed",
                    "resume_after_decisions": 41,
                    "resume_in_new_process": True,
                },
            ]
        )
    return {"id": "wide-phased-fleet", "workers": 2, "workloads": workloads}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    frozen = manifest()
    atomic_write(args.output / "study-manifest.json", canonical_json(frozen))
    result = run_scale(frozen, args.output / "scale")
    print(canonical_json({"ok": result["ok"], "sha256": result["sha256"]}))


if __name__ == "__main__":
    main()
