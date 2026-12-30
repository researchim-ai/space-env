"""Paired synthetic controls for sampled waiting; no inference or training."""

import argparse
import json
from pathlib import Path

from examples.modeling.thermal_recovery_study import inputs
from space_env.industrial.event_wait import wait_report
from space_env.industrial.workbench import MissionWorkbench, save_mission
from space_env.simulation.snapshot import atomic_write, canonical_json, digest
from space_env.tasks.geodata_adaptive import compile_geo_adaptive

PROFILES = (
    "heated",
    "unheated",
    "reserve",
    "priority-limited",
    "no-recovery",
    "overheated",
)


def run(profile, event):
    values = list(inputs(profile))
    if event:
        values[3]["event_wait"] = {}
    case = compile_geo_adaptive(*values)
    workbench = MissionWorkbench.from_geographic_case(case, transport={})
    while not workbench.episode.done:
        response = workbench.baseline_step(workbench.episode.observe()["revision"])
        if "error" in response:
            raise ValueError(response["error"])
    record = workbench.record()
    if record["call_budget_exhausted"]:
        raise ValueError("call budget exhausted")
    return case, record


def schedule(record):
    result = []
    now = 0.0
    for event in record["events"]:
        action = json.loads(event["arguments"])["action"]
        if (
            action.get("request_gap")
            or action.get("recover_actor")
            or action["choices"] != {"@central": ["wait"]}
        ):
            result.append(
                {
                    "at_sec": now,
                    "action": action,
                }
            )
        now += event["response"]["elapsed_sec"]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--profiles", nargs="+", choices=PROFILES, default=PROFILES)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    rows = []
    for profile in args.profiles:
        records, measures = [], {}
        for name, event in (("fixed", False), ("event", True)):
            case, record = run(profile, event)
            atomic_write(
                args.output / f"{profile}-{name}-case.json", canonical_json(case)
            )
            manifest = save_mission(record, args.output / f"{profile}-{name}")
            records.append(record)
            measures[name] = {
                "calls": len(record["events"]),
                "message_utf8_bytes": len(canonical_json(record["messages"]).encode()),
                "record_sha256": record["sha256"],
                "native_replay": manifest["verified"],
                "waits": wait_report(record["events"]),
            }
        fixed, event = records
        parity = fixed["metrics"] == event["metrics"] and schedule(fixed) == schedule(
            event
        )
        if not parity or len(event["events"]) > len(fixed["events"]):
            raise ValueError("paired native metrics/control schedule diverged")
        row = {
            "profile": profile,
            "physical_metrics_and_control_schedule_equal": parity,
            "success": event["metrics"]["success"],
            "time_sec": event["metrics"]["time_sec"],
            **measures,
        }
        rows.append(row)
        print(
            profile,
            row["success"],
            row["time_sec"],
            measures["fixed"]["calls"],
            measures["event"]["calls"],
            flush=True,
        )
    body = {
        "schema": "space-env.event-wait-study/1",
        "rows": rows,
        "scope": "Six short synthetic node/operating controls with a scripted policy. Counts are transport decisions, not inference speed, learned-policy scores or continuous event completeness.",
    }
    atomic_write(
        args.output / "summary.json", canonical_json({**body, "sha256": digest(body)})
    )


if __name__ == "__main__":
    main()
