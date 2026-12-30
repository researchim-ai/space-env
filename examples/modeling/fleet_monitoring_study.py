"""Explicit synthetic close-formation assets; compiler never creates spacecraft."""

import argparse
import copy
import math
from pathlib import Path

from examples.modeling.revisit_study import inputs as revisit_inputs
from space_env.industrial.workbench import (
    MissionWorkbench,
    mission_report,
    save_mission,
    verify_mission,
)
from space_env.integrations.geodata import import_geojson
from space_env.reference.area_coverage import AreaOfInterest
from space_env.simulation.snapshot import atomic_write, canonical_json, digest
from space_env.tasks.geodata_adaptive import compile_geo_adaptive


def inputs(profile="monitoring"):
    if profile not in {
        "monitoring",
        "fault-switch",
        "capture-fault",
        "all-faulted",
        "parallel",
        "short-exposure",
        "cooperative",
    }:
        raise ValueError("unknown fleet control")
    doc, source, scene, spec = revisit_inputs()
    if profile == "cooperative":
        from examples.modeling.geographic_adaptive_study import inputs as area_inputs

        doc, source, scene, spec = area_inputs()
        scene["definition"]["horizon_sec"] = 32.0
        spec["mission"].update(deadline_sec=32.0, max_calls=128)
        spec["max_patches"] = 6
    d = scene["definition"]
    # Declared synthetic fixture, a distinct rotated orbit, not a hidden runtime reset.
    d["orbits"]["b"] = copy.deepcopy(d["orbits"]["a"])
    angle = 5e-5
    for key in ("r_m", "v_m_s"):
        x, y, z = d["orbits"]["a"]["initial"][key]
        d["orbits"]["b"]["initial"][key] = [
            math.cos(angle) * x - math.sin(angle) * y,
            math.sin(angle) * x + math.cos(angle) * y,
            z,
        ]
    d["spacecraft_bus"]["b"] = copy.deepcopy(d["spacecraft_bus"]["a"])
    d["lifecycle"]["payloads"]["b"] = copy.deepcopy(d["lifecycle"]["payloads"]["a"])
    d["acquisition_sensors"]["b"] = copy.deepcopy(d["acquisition_sensors"]["a"])
    d["operations"]["vehicles"]["b"] = copy.deepcopy(d["operations"]["vehicles"]["a"])
    spec["mission"]["cameras"] = ["a", "b"]
    spec["mission"]["acquisition_sec"] = 2.0 if profile == "short-exposure" else 4.0
    spec["fleet"] = {}
    if profile == "fault-switch":
        spec["fleet"]["faults"] = [
            {
                "id": "private-later-payload-fault",
                "at_sec": 10.0,
                "actor": "a",
                "subsystem": "payload",
            }
        ]
    if profile in {"capture-fault", "all-faulted"}:
        spec["fleet"]["faults"] = [
            {
                "id": "private-mid-capture-fault",
                "at_sec": 2.0,
                "actor": "a",
                "subsystem": "payload",
            }
        ]
        if profile == "all-faulted":
            spec["fleet"]["faults"] = [
                {"id": "a-fault", "at_sec": 0.0, "actor": "a", "subsystem": "payload"},
                {"id": "b-fault", "at_sec": 0.0, "actor": "b", "subsystem": "payload"},
            ]
    if profile in {"parallel", "capture-fault"}:
        spec.pop("revisit")
        if profile == "parallel":
            other = copy.deepcopy(doc["features"][0])
            other["id"] = "second-independent-region"
            for ring in other["geometry"]["coordinates"]:
                for point in ring:
                    point[0] += 0.02
            doc["features"].append(other)
            template = copy.deepcopy(d["lifecycle"]["cloud_masks"][0])
            d["lifecycle"]["cloud_masks"] = []
            for area_row in import_geojson(doc, source)["areas"]:
                area = AreaOfInterest.model_validate(area_row["aoi"])
                mask = copy.deepcopy(template)
                mask.update(
                    id="clear-" + area.id,
                    aoi_id=area.id,
                    aoi_sha256=digest(area.model_dump(mode="json")),
                )
                d["lifecycle"]["cloud_masks"].append(mask)
            spec["mission"]["acquisition_sec"] = 4.0
        spec["max_patches"] = 6
    return doc, source, scene, spec


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument(
        "--profiles",
        nargs="+",
        default=[
            "monitoring",
            "fault-switch",
            "capture-fault",
            "all-faulted",
            "parallel",
        ],
    )
    a = p.parse_args()
    a.output.mkdir(parents=True, exist_ok=False)
    rows = []
    for profile in a.profiles:
        case = compile_geo_adaptive(*inputs(profile))
        atomic_write(a.output / (profile + "-case.json"), canonical_json(case))
        w = MissionWorkbench.from_geographic_case(case, transport={})
        while not w.episode.done:
            result = w.baseline_step(w.episode.observe()["revision"])
            if "error" in result:
                raise ValueError("fleet action rejected: " + profile)
        record = w.record()
        atomic_write(a.output / (profile + "-record.json"), canonical_json(record))
        if (
            record["metrics"]["success"]
            != (profile not in {"all-faulted", "short-exposure"})
            or record["call_budget_exhausted"]
        ):
            raise ValueError("unexpected fleet outcome: " + profile)
        save_mission(record, a.output / profile)
        verified = verify_mission(a.output / profile)
        rows.append(
            {"profile": profile, "verified": verified, "report": mission_report(record)}
        )
        print(
            profile,
            record["metrics"]["success"],
            record["metrics"]["time_sec"],
            len(record["events"]),
            flush=True,
        )
    atomic_write(
        a.output / "study.json",
        canonical_json(
            {
                "rows": rows,
                "scope": "Declared synthetic close formation, current-public central dispatcher and shared native ground resources. No inference/training, delayed distributed telemetry, raw migration or flight validation.",
            }
        ),
    )


if __name__ == "__main__":
    main()
