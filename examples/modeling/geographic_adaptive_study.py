"""Paired live gap requests versus one-patch budget on fixed synthetic assets."""

import argparse
from pathlib import Path

from examples.modeling.geographic_mosaic_study import inputs as mosaic_inputs
from space_env.industrial.workbench import mission_report, save_mission, verify_mission
from space_env.simulation.snapshot import atomic_write, canonical_json
from space_env.tasks.geodata_adaptive import compile_geo_adaptive
from space_env.tasks.geodata_mission import run_geo_mission


def inputs(profile="pipeline"):
    if profile not in {"pipeline", "seed-only", "ack-serial"}:
        raise ValueError("unknown adaptive profile")
    doc, source, scene, mosaic = mosaic_inputs()
    return (
        doc,
        source,
        scene,
        {
            "mission": mosaic["mission"],
            "candidate_edge_m": 10000.0,
            "max_candidates": 32,
            "max_patches": 1 if profile == "seed-only" else 4,
            "residual_basis": "delivered" if profile == "ack-serial" else "acquired",
        },
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    a.output.mkdir(parents=True, exist_ok=False)
    rows = []
    for profile in ("pipeline", "seed-only"):
        case = compile_geo_adaptive(*inputs(profile))
        atomic_write(a.output / (profile + "-case.json"), canonical_json(case))
        record = run_geo_mission(case)
        atomic_write(a.output / (profile + "-record.json"), canonical_json(record))
        if (
            record["metrics"]["success"] is not (profile == "pipeline")
            or record["call_budget_exhausted"]
        ):
            raise ValueError("unexpected native adaptive outcome")
        save_mission(record, a.output / profile)
        verified = verify_mission(a.output / profile)
        report = mission_report(record)
        rows.append({"profile": profile, "report": report, "verified": verified})
        print(
            profile,
            report["success"],
            report["time_sec"],
            len(report["adaptive"]["patches"]),
            flush=True,
        )
    atomic_write(
        a.output / "study.json",
        canonical_json(
            {
                "rows": rows,
                "scope": "Fixed synthetic AOI, hardware/orbits, parent 95% and initial candidate bank. Bounded online request creation; one-patch budget is a negative control, not a global infeasibility proof. No training/inference or flight validation.",
            }
        ),
    )


if __name__ == "__main__":
    main()
