"""Native replay of sampled waits with cooperative capture and a mid-capture fault."""

import argparse
from pathlib import Path

from examples.modeling.fleet_monitoring_study import inputs
from space_env.industrial.workbench import (
    MissionWorkbench,
    save_mission,
    verify_mission,
)
from space_env.simulation.snapshot import atomic_write, canonical_json
from space_env.tasks.geodata_adaptive import compile_geo_adaptive


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--profiles",
        nargs="+",
        choices=("cooperative", "capture-fault"),
        default=("cooperative", "capture-fault"),
    )
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    rows = []
    for profile in args.profiles:
        values = list(inputs(profile))
        values[3]["event_wait"] = {}
        case = compile_geo_adaptive(*values)
        workbench = MissionWorkbench.from_geographic_case(case, transport={})
        while not workbench.episode.done:
            response = workbench.baseline_step(workbench.episode.observe()["revision"])
            if "error" in response:
                raise ValueError("native fleet action rejected")
        record = workbench.record()
        if record["call_budget_exhausted"] or not record["metrics"]["success"]:
            raise ValueError("fleet objective failed; no successful dataset attested")
        atomic_write(args.output / (profile + "-case.json"), canonical_json(case))
        save_mission(record, args.output / profile)
        verified = verify_mission(args.output / profile)
        if not verified["valid"]:
            raise ValueError("fleet disk replay failed")
        row = {
            "profile": profile,
            "verified": verified,
            "calls": len(record["events"]),
            "time_sec": record["metrics"]["time_sec"],
        }
        rows.append(row)
        print(canonical_json(row), flush=True)
    atomic_write(args.output / "summary.json", canonical_json(rows))


if __name__ == "__main__":
    main()
