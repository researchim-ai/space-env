"""Synthetic mosaic versus one-point capture on identical caller assets."""

import argparse
from pathlib import Path

from examples.modeling.geodata_mission_study import inputs as geographic_inputs
from space_env.industrial.workbench import mission_report, save_mission, verify_mission
from space_env.simulation.snapshot import atomic_write, canonical_json
from space_env.tasks.geodata_mission import compile_geo_mission, run_geo_mission
from space_env.tasks.geodata_mosaic import compile_geo_mosaic


def inputs():
    doc, source, scene, spec = geographic_inputs()
    shell = doc["features"][0]["geometry"]["coordinates"][0]
    lon = sum(p[0] for p in shell[:4]) / 4
    lat = sum(p[1] for p in shell[:4]) / 4
    h = 0.135
    doc["features"][0]["id"] = "synthetic-mosaic-parent"
    doc["features"][0]["geometry"]["coordinates"] = [
        [
            [lon - h, lat - h],
            [lon + h, lat - h],
            [lon + h, lat + h],
            [lon - h, lat + h],
            [lon - h, lat - h],
        ]
    ]
    spec.update(max_calls=128)
    return (
        doc,
        source,
        scene,
        {"mission": spec, "tile_edge_m": 20000.0, "max_tiles": 16},
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    rows = []
    for profile in ("single", "mosaic"):
        doc, source, scene, spec = inputs()
        case = (
            compile_geo_mosaic(doc, source, scene, spec)
            if profile == "mosaic"
            else compile_geo_mission(doc, source, scene, spec["mission"])
        )
        atomic_write(args.output / (profile + "-case.json"), canonical_json(case))
        record, evaluation = run_geo_mission(case, include_evaluation=True)
        atomic_write(args.output / (profile + "-record.json"), canonical_json(record))
        atomic_write(
            args.output / (profile + "-evaluation.json"), canonical_json(evaluation)
        )
        if (
            record["metrics"]["success"] is not (profile == "mosaic")
            or record["call_budget_exhausted"]
        ):
            raise ValueError("unexpected native mosaic/control outcome")
        save_mission(record, args.output / profile)
        verified = verify_mission(args.output / profile)
        report = mission_report(record)
        rows.append({"profile": profile, "report": report, "verified": verified})
        print(
            profile, report["success"], report["calls"], report["time_sec"], flush=True
        )
    atomic_write(
        args.output / "study.json",
        canonical_json(
            {
                "rows": rows,
                "scope": "Same synthetic parent coordinates and spacecraft hardware/orbits. Four tile captures versus single point; native metadata processing and geometry union, not imagery or flight validation.",
            }
        ),
    )


if __name__ == "__main__":
    main()
