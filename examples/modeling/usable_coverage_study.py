"""Declared synthetic optical masks: geometric delivery versus usable delivery."""

import argparse
from pathlib import Path

from examples.modeling.geodata_mission_study import inputs as geo_inputs
from space_env.industrial.workbench import (
    MissionWorkbench,
    mission_report,
    save_mission,
    verify_mission,
)
from space_env.reference.area_coverage import AreaOfInterest
from space_env.simulation.snapshot import atomic_write, canonical_json, digest
from space_env.tasks.geodata_adaptive import compile_geo_adaptive
from space_env.tasks.geodata_mission import compile_geo_mission
from space_env.tasks.geodata_mosaic import compile_geo_mosaic


def inputs(profile="clear"):
    if profile not in {
        "clear",
        "cloud",
        "unknown",
        "poor-gsd",
        "low-sun",
        "clearing",
        "mosaic-clear",
    }:
        raise ValueError("unknown quality profile")
    doc, source, scene, spec = geo_inputs()
    area = compile_geo_mission(doc, source, scene, spec)["configuration"]["scenario"][
        "definition"
    ]["lifecycle"]["areas_of_interest"][0]
    area = AreaOfInterest.model_validate(area)
    life = scene["definition"]["lifecycle"]
    life["payloads"]["a"]["imaging_model"] = {
        "kind": "optical",
        "model_id": "synthetic-optical-quality/1",
        "source_status": "synthetic",
        "source": "Declared test assumptions, not hardware calibration",
        "instantaneous_fov_rad": 1e-5,
    }
    state = profile if profile in {"cloud", "unknown"} else "clear"

    def mask(id, state, start, end):
        return {
            "id": id,
            "aoi_id": area.id,
            "aoi_sha256": digest(area.model_dump(mode="json")),
            "bounds_m": [-1e6, -1e6, 1e6, 1e6],
            "state": state,
            "valid_from_sec": start,
            "valid_until_sec": end,
            "available_from_sec": start,
            "source_status": "synthetic",
            "source": "Explicit synthetic mask, not weather observations",
        }

    life["cloud_masks"] = (
        [mask("mask", state, 0.0, 20.0)]
        if profile != "clearing"
        else [
            mask("cloud-early", "cloud", 0.0, 3.0),
            mask("clear-later", "clear", 3.0, 20.0),
        ]
    )
    spec["quality"] = {
        "kind": "optical",
        "min_sun_elevation_deg": 89.0 if profile == "low-sun" else 5.0,
        "max_gsd_m": 0.1 if profile == "poor-gsd" else 100.0,
    }
    if profile == "clearing":
        spec = {
            "mission": spec,
            "candidate_edge_m": 1000.0,
            "max_candidates": 16,
            "max_patches": 3,
        }
    elif profile == "mosaic-clear":
        spec = {"mission": spec, "tile_edge_m": 1000.0, "max_tiles": 16}
    return doc, source, scene, spec


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument(
        "--profiles", nargs="+", default=["clear", "cloud", "unknown", "clearing"]
    )
    a = p.parse_args()
    a.output.mkdir(parents=True, exist_ok=False)
    results = []
    for profile in a.profiles:
        compiler = (
            compile_geo_adaptive
            if profile == "clearing"
            else compile_geo_mosaic
            if profile == "mosaic-clear"
            else compile_geo_mission
        )
        case = compiler(*inputs(profile))
        atomic_write(a.output / (profile + "-case.json"), canonical_json(case))
        w = MissionWorkbench.from_geographic_case(case, transport={})
        while not w.episode.done:
            response = w.baseline_step(w.episode.observe()["revision"])
            if "error" in response:
                raise ValueError("native action rejected")
        record = w.record()
        atomic_write(a.output / (profile + "-record.json"), canonical_json(record))
        expected = profile in {"clear", "clearing", "mosaic-clear"}
        if record["metrics"]["success"] != expected or record["call_budget_exhausted"]:
            raise ValueError("unexpected native quality outcome: " + profile)
        report = mission_report(record)
        save_mission(record, a.output / profile)
        verified = verify_mission(a.output / profile)
        results.append({"profile": profile, "report": report, "verified": verified})
        print(profile, report["success"], report["time_sec"], flush=True)
    atomic_write(
        a.output / "study.json",
        canonical_json(
            {
                "results": results,
                "scope": "Synthetic optical assumptions/masks and fixed caller orbit/hardware. Sampled evidence, not radiometry, weather observations or calibrated image quality. No model inference/training.",
            }
        ),
    )


if __name__ == "__main__":
    main()
