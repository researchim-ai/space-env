"""One-command five-spacecraft workflows, replay, public policy audit and data."""

import argparse
import json
from pathlib import Path

from space_env.industrial.workbench import (
    PROFILES,
    compile_mission,
    mission_report,
    run_mission,
    save_mission,
    select_action,
    verify_mission,
)
from space_env.simulation.snapshot import atomic_write, canonical_json


def verify_policy(record, contract, policy):
    view = json.loads(record["messages"][1]["content"])["observation"]
    for event in record["events"]:
        action = json.loads(event["arguments"])["action"]
        if action != select_action(view, contract, policy):
            raise ValueError("public policy trace mismatch")
        if "observation" not in event["response"]:
            raise ValueError("baseline tool call rejected")
        view = event["response"]["observation"]
    return {"decisions": len(record["events"]), "observation_only_policy_match": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    rows = []
    for profile, policy in [
        *((p, "reactive") for p in PROFILES if not p.startswith("allocation")),
        ("nominal", "wait"),
    ]:
        spec = {"profile": profile}
        record = run_mission(spec, policy=policy)
        contract = compile_mission(spec)["public_contract"]
        trace = verify_policy(record, contract, policy)
        directory = args.output / (profile + "-" + policy)
        save_mission(record, directory)
        verified = verify_mission(directory)
        report = mission_report(record)
        expected = policy == "reactive" and profile != "blocked"
        if report["success"] is not expected:
            raise ValueError("unexpected native mission outcome")
        rows.append(
            {
                "profile": profile,
                "policy": policy,
                "specification": spec,
                "report": report,
                "policy_trace": trace,
                "verified": verified,
            }
        )
        print(
            profile,
            policy,
            report["success"],
            report["completed_requests"],
            report["calls"],
            flush=True,
        )
    atomic_write(
        args.output / "study.json",
        canonical_json(
            {
                "rows": rows,
                "scope": "Four constructed variants of one five-spacecraft EO geometry plus wait control; replay and public policy audit. Scripted demonstrations, not LLM inference/training, free actor assignment, global optimization or a comparative industry benchmark.",
            }
        ),
    )


if __name__ == "__main__":
    main()
