"""Matched public feedback/open-loop comparisons and native-scored training rows."""

import argparse
import json
import shutil
from pathlib import Path

from space_env.industrial.agent import (
    IndustrialEpisode,
    export_training,
    verify_episode,
)
from space_env.industrial.joint_campaign import JointCampaignSession
from space_env.llm.episode import sources
from space_env.navigation.joint_feedback import joint_feedback_mission
from space_env.navigation.joint_guidance import joint_guidance_decision
from space_env.simulation.snapshot import atomic_write, canonical_json, digest

CASES = [
    ("nominal_feedback", {"profile": "nominal"}, "feedback"),
    ("under_feedback", {"profile": "underpowered"}, "feedback"),
    ("under_open_loop", {"profile": "underpowered"}, "open_loop"),
    (
        "under_blackout",
        {"profile": "underpowered", "sensor_profile": "blackout"},
        "feedback",
    ),
    ("over_feedback", {"profile": "overpowered"}, "feedback"),
    (
        "delayed_under_feedback",
        {"profile": "underpowered", "sensor_profile": "delayed"},
        "feedback",
    ),
    ("fuel_feedback", {"profile": "fuel_limited"}, "feedback"),
    ("fuel_open_loop", {"profile": "fuel_limited"}, "open_loop"),
]


def choose(view, problem, variant):
    if variant == "feedback":
        return joint_guidance_decision(view)
    if variant != "open_loop":
        raise ValueError("unknown feedback comparator")
    selected = "T+" if view["time_sec"] < problem["nominal_burn_sec"] else "wait"
    return {
        "action": {
            "choices": {"@central": [selected]},
            "advance_sec": min(
                problem["pulse_sec"], problem["deadline_sec"] - view["time_sec"]
            ),
        },
        "status": "public_nominal_schedule",
        "screening": [],
    }


def run(configuration, variant):
    case = joint_feedback_mission(configuration)
    episode = IndustrialEpisode(
        JointCampaignSession(case["configuration"]),
        max_calls=16,
        policy_origin="scripted_public",
        task_text=case["public_brief"]
        + " Public baseline parameters: "
        + canonical_json(case["public_problem"]),
    )
    plans = []
    while not episode.done:
        view = episode.observe()
        decision = choose(view, case["public_problem"], variant)
        index = len(episode._events)
        plans.append(
            {"revision": view["revision"], "time_sec": view["time_sec"], **decision}
        )
        episode.call(
            str(index),
            canonical_json(
                {
                    "expected_revision": view["revision"],
                    "idempotency_key": str(index),
                    "action": decision["action"],
                }
            ),
        )
    record = episode.record()
    if record["call_budget_exhausted"] or len(record["events"]) != 10:
        raise ValueError("feedback native horizon/call budget mismatch")
    return case, record, plans


def audit(root, cases=None):
    cases = CASES if cases is None else cases
    root = Path(root)
    report = json.loads((root / "report.json").read_text())
    if (
        report["sources"] != sources()
        or report["sha256"]
        != digest({k: v for k, v in report.items() if k != "sha256"})
        or [r["name"] for r in report["rows"]] != [c[0] for c in cases]
    ):
        raise ValueError("feedback study source/coverage/seal mismatch")
    # Replay policy from only decoded public tool observations; episode verifier
    # independently restores the native execution. Do not rerun the private recipe
    # to choose actions or silently select only successful attempts.
    summary = []
    for name, configuration, variant in cases:
        folder = root / name
        case = joint_feedback_mission(configuration)
        record = json.loads((folder / "episode.json").read_text())
        plans = json.loads((folder / "planning-trace.json").read_text())
        if json.loads((folder / "recipe.json").read_text()) != {
            "case": case,
            "variant": variant,
        }:
            raise ValueError("feedback recipe mismatch")
        verify_episode(record)
        view = json.loads(record["messages"][1]["content"])["observation"]
        if len(plans) != len(record["events"]):
            raise ValueError("feedback plan coverage mismatch")
        for event, plan in zip(record["events"], plans):
            decision = choose(view, case["public_problem"], variant)
            expected = {
                "revision": view["revision"],
                "time_sec": view["time_sec"],
                **decision,
            }
            if (
                plan != expected
                or json.loads(event["arguments"])["action"] != decision["action"]
            ):
                raise ValueError("feedback public-policy replay mismatch")
            view = event["response"]["observation"]
        text = "\n".join(m.get("content", "") for m in record["messages"])
        for field in (
            "finite_burn_error",
            "thrust_scale",
            "true_bias",
            "min_distance_lower_m",
            "propellant_used_kg",
        ):
            if '"' + field + '"' in text:
                raise ValueError("feedback private diagnostic leaked")
        rewards = [e["response"]["reward"] for e in record["events"]]
        for fmt in ("rl", "sft"):
            file = folder / (fmt + ".jsonl")
            eligible = fmt == "rl" or record["metrics"]["success"]
            if file.exists() != eligible:
                raise ValueError("feedback training eligibility mismatch")
            if eligible:
                row = json.loads(file.read_text())
                expected = {
                    "schema": "space-env.industrial-training/1",
                    "format": fmt,
                    "kind": "joint_campaign",
                    "source_record_sha256": record["sha256"],
                    "messages": record["messages"],
                    "policy_origin": "scripted_public",
                    "rewards": rewards,
                    "return": sum(rewards),
                    "terminal": record["metrics"]["terminal"],
                    "call_budget_exhausted": False,
                    "success": record["metrics"]["success"],
                }
                if row != expected:
                    raise ValueError("feedback training row mismatch")
        summary.append(
            {
                "name": name,
                "variant": variant,
                "success": record["metrics"]["success"],
                "actions": [p["action"]["choices"]["@central"][0] for p in plans],
                "mission_return": record["metrics"]["mission_return"],
                "episode_sha256": record["sha256"],
            }
        )
    if report["rows"] != summary:
        raise ValueError("feedback summary mismatch")
    return {
        "profiles": len(summary),
        "rl_rows": len(summary),
        "sft_rows": sum(r["success"] for r in summary),
        "policy_replay_from_public_views": True,
        "native_tool_replay": True,
        "scope": "paired short synthetic feedback controls; no learned guidance, held-out statistics, optimality or flight qualification",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--audit", action="store_true")
    args = parser.parse_args()
    if args.audit:
        result = audit(args.output)
        atomic_write(args.output / "audit.json", canonical_json(result))
        print(canonical_json(result))
        return
    generate(args.output)


def generate(output, cases=None, driver_path=None):
    cases = CASES if cases is None else cases
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(
        __file__ if driver_path is None else driver_path, output / "executed-driver.py"
    )
    manifest = sources()
    rows = []
    for name, cfg, variant in cases:
        case, record, plans = run(cfg, variant)
        folder = output / name
        folder.mkdir()
        for file, value in [
            ("recipe.json", {"case": case, "variant": variant}),
            ("episode.json", record),
            ("planning-trace.json", plans),
        ]:
            atomic_write(folder / file, canonical_json(value))
        export_training(record, folder / "rl.jsonl")
        if record["metrics"]["success"]:
            export_training(record, folder / "sft.jsonl", format="sft")
        actions = [p["action"]["choices"]["@central"][0] for p in plans]
        rows.append(
            {
                "name": name,
                "variant": variant,
                "success": record["metrics"]["success"],
                "actions": actions,
                "mission_return": record["metrics"]["mission_return"],
                "episode_sha256": record["sha256"],
            }
        )
        print(name, record["metrics"]["success"], actions)
        atomic_write(output / "progress.json", canonical_json(rows))
    if sources() != manifest:
        raise ValueError("sources changed during feedback study")
    body = {
        "schema": "space-env.joint-feedback-study/1",
        "sources": manifest,
        "rows": rows,
        "scope": "all train/scripted_public; nonlinear nominal one-pulse lookahead, no LLM inference/training, continuous safety proof or external benchmark",
    }
    atomic_write(
        output / "report.json", canonical_json({**body, "sha256": digest(body)})
    )


if __name__ == "__main__":
    main()
