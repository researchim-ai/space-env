"""Declared synthetic camera pair, externally fixed plans and cold continuation."""

import argparse
import copy
import math
from pathlib import Path

from examples.modeling.usable_coverage_study import inputs
from space_env.industrial.tasking_benchmark import run_tasking_benchmark
from space_env.simulation.snapshot import digest
from space_env.tasks.geodata_mission import compile_geo_mission


def camera_case(dual=True, outage=False):
    doc, source, scene, spec = inputs("clear")
    d = scene["definition"]
    # Caller-declared close-formation synthetic geometry, same scene for both
    # eligibility controls; not a runtime relocation or a safe-formation claim.
    d["orbits"]["b"] = copy.deepcopy(d["orbits"]["a"])
    for key in ["r_m", "v_m_s"]:
        x, y, z = d["orbits"]["a"]["initial"][key]
        d["orbits"]["b"]["initial"][key] = [
            math.cos(5e-5) * x - math.sin(5e-5) * y,
            math.sin(5e-5) * x + math.cos(5e-5) * y,
            z,
        ]
    for field in ["spacecraft_bus", "acquisition_sensors"]:
        d[field]["b"] = copy.deepcopy(d[field]["a"])
    d["lifecycle"]["payloads"]["b"] = copy.deepcopy(d["lifecycle"]["payloads"]["a"])
    d["operations"]["vehicles"]["b"] = copy.deepcopy(d["operations"]["vehicles"]["a"])
    other = copy.deepcopy(doc["features"][0])
    other["id"] = "second-customer-order"
    doc["features"].append(other)
    spec.update(cameras=["a", "b"] if dual else ["a"], deadline_sec=9.0, max_calls=32)
    prototype = d["lifecycle"]["cloud_masks"][0]
    d["lifecycle"]["cloud_masks"] = []
    geometry = compile_geo_mission(doc, source, scene, spec)
    areas = geometry["configuration"]["scenario"]["definition"]["lifecycle"][
        "areas_of_interest"
    ]
    d["lifecycle"]["cloud_masks"] = [
        {**prototype, "id": f"clear-{i}", "aoi_id": a["id"], "aoi_sha256": digest(a)}
        for i, a in enumerate(areas)
    ]
    if outage:
        d["operations"]["outages"] = [
            {"station": "Ground", "start_sec": 0.0, "end_sec": 20.0}
        ]
    return compile_geo_mission(doc, source, scene, spec)


def schedule(case):
    cameras = case["specification"]["cameras"]
    chosen = [
        (r["request_id"], cameras[i % len(cameras)])
        for i, r in enumerate(case["mapping"])
    ]
    actions = case["configuration"]["task"]["actions"]
    rows = []
    # Declared timing, without executing a teacher or querying future feasibility.
    for time, kind in [(0.0, "imaging"), (2.0, "transform"), (4.0, "downlink")]:
        ids = []
        for rid, actor in chosen:
            ids.append(
                next(
                    a["id"]
                    for a in actions
                    if a.get("request_ref") == rid
                    and a["commands"]
                    and a["commands"][0]["actor_id"] == actor
                    and a["commands"][0]["kind"] == kind
                )
            )
        # A single-camera fixed plan uses serial slots for each order.
        if len(cameras) == 1:
            for i, aid in enumerate(ids):
                rows.append(
                    {
                        "at_sec": time + 6 * i,
                        "action": {"choices": {"@central": [aid]}, "advance_sec": 1.0},
                    }
                )
        else:
            rows.append(
                {
                    "at_sec": time,
                    "action": {"choices": {"@central": ids}, "advance_sec": 1.0},
                }
            )
    return sorted(rows, key=lambda r: r["at_sec"])


def manifest():
    single, dual, blocked = camera_case(False), camera_case(), camera_case(outage=True)
    cases = [
        {"id": name, "case": case, "schedule": schedule(case)}
        for name, case in [("single", single), ("dual", dual), ("dual-outage", blocked)]
    ]
    cases.append(
        {**copy.deepcopy(cases[1]), "id": "dual-resumed", "resume_after_calls": 3}
    )
    return {
        "id": "tasking-c01-b1",
        "cases": cases,
        "policies": [
            {"id": "reactive", "kind": "reactive"},
            {"id": "fixed-plan", "kind": "scheduled"},
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = run_tasking_benchmark(manifest(), args.output)
    print(result["summary"], flush=True)
    if not result["integrity_passed"]:
        raise SystemExit("Execution/verification error: inspect result.json")


if __name__ == "__main__":
    main()
