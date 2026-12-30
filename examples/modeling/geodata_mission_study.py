"""Synthetic inputs exercise fixed-location geographic missions, no OSM download."""

import argparse
import copy
import json
from importlib.resources import files
from pathlib import Path

from space_env.industrial.workbench import mission_report, save_mission, verify_mission
from space_env.simulation.snapshot import atomic_write, canonical_json, digest
from space_env.tasks.geodata_mission import compile_geo_mission, run_geo_mission


def inputs(profile="reachable"):
    if profile not in {"reachable", "far-side", "too-large"}:
        raise ValueError("unknown synthetic test profile")
    fixture = json.loads(
        files("space_env").joinpath("configs/operator_relay.json").read_text()
    )
    scene = copy.deepcopy(fixture["scenario"])
    definition = scene["definition"]
    area = definition["lifecycle"]["areas_of_interest"][0]
    lon, lat = area["anchor_lon_deg"], area["anchor_lat_deg"]
    if profile == "far-side":
        lon = (lon + 360.0) % 360.0 - 180.0
        lat = -lat
    half = 0.3 if profile == "too-large" else 0.005
    shell = [
        [lon - half, lat - half],
        [lon + half, lat - half],
        [lon + half, lat + half],
        [lon - half, lat + half],
        [lon - half, lat - half],
    ]
    # Explicit demo asset extraction; the compiler itself never erases demands.
    for key in ("requests", "jobs", "areas_of_interest", "cloud_masks"):
        definition["lifecycle"][key] = []
    definition["acquisition_targets"] = []
    # Shared, explicitly coarse quality grid for this coverage-only study.
    # No quality requirement is imposed; do not change footprints or orbits.
    definition["lifecycle"]["quality_sampling"] = {"cell_size_m": 5000.0}
    document = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "id": "synthetic-" + profile,
                "properties": {
                    "landuse": "industrial",
                    "name": "Explicitly synthetic " + profile,
                },
                "geometry": {"type": "Polygon", "coordinates": [shell]},
            }
        ],
    }
    source = {
        "provider": "synthetic",
        "source_url": "urn:space-env:geographic-mission-fixture",
        "snapshot_utc": "2026-11-20T00:00:00Z",
        "license_id": "Apache-2.0",
        "license_url": "https://www.apache.org/licenses/LICENSE-2.0",
        "attribution": "space-env synthetic polygons; not actual OSM data",
    }
    spec = {
        "cameras": ["a"],
        "destination": "Ground",
        "deadline_sec": 20.0,
        "tag_filter": {"landuse": ["industrial"]},
    }
    return document, source, scene, spec


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    rows = []
    for profile in ("reachable", "far-side", "too-large"):
        doc, source, scene, spec = inputs(profile)
        case = compile_geo_mission(doc, source, scene, spec)
        directory = args.output / profile
        record, evaluation = run_geo_mission(case, include_evaluation=True)
        # Keep unexpected outcomes too, then fail qualification explicitly.
        atomic_write(args.output / (profile + "-case.json"), canonical_json(case))
        atomic_write(args.output / (profile + "-record.json"), canonical_json(record))
        atomic_write(
            args.output / (profile + "-evaluation.json"), canonical_json(evaluation)
        )
        if record["metrics"]["success"] is not (profile == "reachable"):
            raise ValueError("unexpected native geographic outcome")
        if record["call_budget_exhausted"]:
            raise ValueError("geographic outcome is only a teacher budget exhaustion")
        if profile == "too-large" and not any(
            r.get("reason") == "coverage_requirement"
            for r in evaluation["requests"].values()
        ):
            raise ValueError(
                "large AOI must fail native coverage, not execution budgets"
            )
        save_mission(record, directory)
        verified = verify_mission(directory)
        for format in ("rl", "sft"):
            path = directory / (format + ".jsonl")
            if path.exists():
                assert (
                    json.loads(path.read_text())["data_sources"] == case["data_sources"]
                )
        assert (
            case["configuration"]["scenario"]["definition"]["orbits"]
            == scene["definition"]["orbits"]
        )
        report = mission_report(record)
        rows.append(
            {
                "profile": profile,
                "report": report,
                "verified": verified,
                "input_scene_sha256": digest(scene),
                "case_sha256": case["sha256"],
            }
        )
        print(
            profile, report["success"], report["calls"], report["time_sec"], flush=True
        )
    atomic_write(
        args.output / "study.json",
        canonical_json(
            {
                "rows": rows,
                "scope": "Three synthetic geometry conditions on the same caller hardware/orbits; no actual OSM export, no LLM inference/training, no flight validation. Targets derived from input geometry, not moved for execution success.",
            }
        ),
    )


if __name__ == "__main__":
    main()
