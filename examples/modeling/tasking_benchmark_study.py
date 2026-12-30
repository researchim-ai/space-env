"""Synthetic C01 controls; no real customer data, tariffs or flight calibration."""

import argparse
import copy
from pathlib import Path

from examples.modeling.usable_coverage_study import inputs
from space_env.industrial.tasking_benchmark import run_tasking_benchmark
from space_env.tasks.geodata_mission import compile_geo_mission


def manifest(profiles=None):
    cases = []
    for profile in profiles or [
        "clear",
        "cloud",
        "poor-gsd",
        "station-outage",
        "competition",
    ]:
        document, source, scene, spec = inputs(
            profile if profile in {"cloud", "poor-gsd"} else "clear"
        )
        spec["max_calls"] = 32
        if profile == "station-outage":
            scene["definition"]["operations"]["outages"] = [
                {"station": "Ground", "start_sec": 0.0, "end_sec": 20.0}
            ]
        if profile == "competition":
            other = copy.deepcopy(document["features"][0])
            other["id"] = "second-customer-order"
            document["features"].append(other)
            spec["deadline_sec"] = 9.0
            # Imported AOI identity includes provenance. Rebind explicitly
            # synthetic masks to both new areas after changing the document.
            prototype = scene["definition"]["lifecycle"]["cloud_masks"][0]
            scene["definition"]["lifecycle"]["cloud_masks"] = []
            geometry_case = compile_geo_mission(document, source, scene, spec)
            from space_env.simulation.snapshot import digest

            areas = geometry_case["configuration"]["scenario"]["definition"][
                "lifecycle"
            ]["areas_of_interest"]
            scene["definition"]["lifecycle"]["cloud_masks"] = [
                {
                    **prototype,
                    "id": f"synthetic-mask-{i}",
                    "aoi_id": a["id"],
                    "aoi_sha256": digest(a),
                }
                for i, a in enumerate(areas)
            ]
        if profile == "budget":
            spec["max_calls"] = 1
        cases.append(
            {"id": profile, "case": compile_geo_mission(document, source, scene, spec)}
        )
    return {
        "id": "synthetic-optical-tasking-c01",
        "cases": cases,
        "policies": [
            {"id": "reactive", "kind": "reactive"},
            {"id": "idle-control", "kind": "wait"},
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = run_tasking_benchmark(manifest(), args.output)
    print(result["summary"], flush=True)
    if not result["integrity_passed"]:
        raise SystemExit(
            "One or more cells failed verification/execution; inspect result.json"
        )


if __name__ == "__main__":
    main()
