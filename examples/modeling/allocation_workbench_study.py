"""Eligible-owner joint decisions through native delivery and verified data."""

import argparse
from pathlib import Path

from examples.modeling.mission_workbench_study import verify_policy
from space_env.industrial.workbench import (
    compile_mission,
    mission_report,
    run_mission,
    save_mission,
    verify_mission,
)
from space_env.simulation.snapshot import atomic_write, canonical_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    rows = []
    for profile in (
        "allocation",
        "allocation-fault",
        "allocation-restricted",
        "allocation-blocked",
    ):
        record = run_mission({"profile": profile})
        report = mission_report(record)
        contract = compile_mission({"profile": profile})["public_contract"]
        trace = verify_policy(record, contract, "reactive")
        expected = profile != "allocation-blocked"
        if report["success"] is not expected:
            raise ValueError("unexpected allocation outcome")
        if expected and report["completed_requests"] != 6:
            raise ValueError("missing deliveries")
        if any(
            r["actor"] is not None and r["actor"] not in r["eligible_actors"]
            for r in report["request_assignments"].values()
        ):
            raise ValueError("ineligible native assignment")
        if profile == "allocation-fault" and any(
            r["actor"] == "camera-00" for r in report["request_assignments"].values()
        ):
            raise ValueError("faulty camera acquired a request")
        directory = args.output / profile
        save_mission(record, directory)
        verified = verify_mission(directory)
        rows.append(
            {
                "profile": profile,
                "report": report,
                "policy_trace": trace,
                "verified": verified,
            }
        )
        print(
            profile,
            report["success"],
            report["completed_requests"],
            report["calls"],
            report["time_sec"],
            flush=True,
        )
    atomic_write(
        args.output / "study.json",
        canonical_json(
            {
                "rows": rows,
                "scope": "Four synthetic variants of one close-formation geometry, 3 cameras / 2 gateways, 6 requests in 2 waves; bounded existing joint-command search, no global optimum or flight validation. Catalogue choices determine real native owners; no product teleportation or post-acquisition workspace migration. Train/scripted_public; no LLM inference/training.",
            }
        ),
    )


if __name__ == "__main__":
    main()
