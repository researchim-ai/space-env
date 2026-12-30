"""Bounded temporal monitoring on unchanged synthetic caller dynamics."""

import argparse
from pathlib import Path

from examples.modeling.usable_coverage_study import inputs as quality_inputs
from space_env.industrial.workbench import (
    MissionWorkbench,
    mission_report,
    save_mission,
    verify_mission,
)
from space_env.simulation.snapshot import atomic_write, canonical_json
from space_env.tasks.geodata_adaptive import compile_geo_adaptive


def inputs(profile="monitoring"):
    if profile not in {"monitoring", "stale", "tight-age", "idle-gap"}:
        raise ValueError("unknown revisit profile")
    doc, source, scene, mission = quality_inputs()
    end = 32.0 if profile != "idle-gap" else 300.0
    scene["definition"]["horizon_sec"] = end
    for mask in scene["definition"]["lifecycle"]["cloud_masks"]:
        mask["valid_until_sec"] = end
    mission.update(deadline_sec=end, max_calls=128)
    second_start = 12.0 if profile != "idle-gap" else 280.0
    specification = {
        "mission": mission,
        "candidate_edge_m": 1000.0,
        "max_candidates": 16,
        "max_patches": 1 if profile == "stale" else 4,
        "revisit": {
            "windows": [
                {"id": "initial", "release_sec": 0.0, "deadline_sec": 10.0},
                {
                    "id": "refresh",
                    "release_sec": second_start,
                    "deadline_sec": end,
                    "max_age_sec": 2.0
                    if profile == "tight-age"
                    else end - second_start,
                },
            ],
            "min_capture_gap_sec": 4.0,
            "max_uses_per_candidate": 2,
            "idle_step_sec": 60.0,
        },
    }
    return doc, source, scene, specification


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument(
        "--profiles", nargs="+", default=["monitoring", "stale", "tight-age"]
    )
    a = p.parse_args()
    a.output.mkdir(parents=True, exist_ok=False)
    rows = []
    for profile in a.profiles:
        case = compile_geo_adaptive(*inputs(profile))
        atomic_write(a.output / (profile + "-case.json"), canonical_json(case))
        w = MissionWorkbench.from_geographic_case(case, transport={})
        while not w.episode.done:
            r = w.baseline_step(w.episode.observe()["revision"])
            if "error" in r:
                raise ValueError("native monitoring decision rejected")
        record = w.record()
        atomic_write(a.output / (profile + "-record.json"), canonical_json(record))
        expected = profile == "monitoring"
        if profile != "idle-gap" and (
            record["metrics"]["success"] != expected or record["call_budget_exhausted"]
        ):
            raise ValueError("unexpected monitoring result: " + profile)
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
                "scope": "Synthetic short monitoring windows and explicitly negative freshness controls. Public schedule, native dynamics and immutable products; not multi-orbit flight calibration or learned-policy quality.",
            }
        ),
    )


if __name__ == "__main__":
    main()
