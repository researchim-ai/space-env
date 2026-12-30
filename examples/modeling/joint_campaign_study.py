"""Endpoint-scored joint missions and verified scripted-public SFT/RL rows.

The teacher follows an explicitly public burn schedule. It is not a learned,
closed-loop or fuel-optimal guidance policy. All attempts are retained.
"""

import argparse
import json
import shutil
from pathlib import Path

from examples.modeling.controlled_joint_study import configuration as controlled
from space_env.industrial.agent import IndustrialEpisode, export_training
from space_env.industrial.joint_campaign import JointCampaignSession
from space_env.llm.episode import sources
from space_env.navigation.keepout_missions import keepout_mission
from space_env.simulation.snapshot import atomic_write, canonical_json, digest
from space_env.validation.rtn_reference import integrate_rtn

PROFILES = [
    "burn",
    "coast_fail",
    "cancel",
    "early_stop_fail",
    "engine_bias_fail",
    "fuel_fail",
    "clear_coast",
    "dropout",
]
SUCCESS = {"burn", "cancel", "clear_coast", "dropout"}


def case(profile):
    if profile not in PROFILES:
        raise ValueError("unknown joint campaign profile")
    cfg = controlled(
        "rtn_cancel"
        if profile == "cancel"
        else ("biased_rtn" if profile == "engine_bias_fail" else "dual_burn")
    )
    cfg.pop("propulsion")
    cfg["task"]["actions"] = [a for a in cfg["task"]["actions"] if a["id"] != "kick"]
    if profile == "dropout":
        for sensor in cfg["task"]["navigation_sensors"].values():
            sensor["dropout_probability"] = 1.0
    desired = 0.0 if profile == "clear_coast" else (2.0 if profile == "cancel" else 4.0)
    initial = cfg["scenario"]["definition"]["orbits"]["a"]["initial"]
    reference = integrate_rtn(
        [*initial["r_m"], *initial["v_m_s"]],
        mass_kg=100.0,
        thrust_n=2.0,
        isp_s=300.0,
        duration_sec=desired,
        horizon_sec=8.0,
        direction_rtn=(0.0, 1.0, 0.0),
    )
    campaign = keepout_mission()["configuration"]["campaign"]
    campaign["id"] = "joint-endpoint"
    goal = campaign["phases"][0]["goal"]
    goal["deadline_sec"] = 8.0
    goal["conditions"][0].update(
        at_sec=8.0,
        position_m=reference["state_si"][:3],
        velocity_m_s=reference["state_si"][3:],
        position_tolerance_m=0.02,
        velocity_tolerance_m_s=0.005,
    )
    campaign["sensor_orbit_evaluation"] = True
    limits = campaign["orbit_constraints"]
    limits.update(
        sample_sec=2.0,
        max_propellant_used_kg=0.001 if profile == "fuel_fail" else 0.02,
        max_commanded_impulse_ns=20.0,
    )
    cfg["campaign"] = campaign
    return cfg, {
        "desired_burn_sec": desired,
        "template_burn_sec": 6.0 if profile == "cancel" else 4.0,
        "deadline_sec": 8.0,
        "brief": "Execute the declared initial RTN+T correction with a 2 N nominal engine; cancel at the declared desired burn time if the template is longer. Meet the public endpoint and all declared limits. Use the central joint observations. Native truth is scored only at the endpoint; the schedule is supplied, not optimized. No flight-safety guarantee.",
    }


def policy(view, problem, *, variant="schedule"):
    if variant not in {"schedule", "coast", "early_stop"}:
        raise ValueError("unknown schedule control")
    now = view["time_sec"]
    selected = "wait"
    if variant != "coast" and now == 0.0 and problem["desired_burn_sec"] > 0:
        selected = "burn_a"
    elif (variant == "early_stop" and now == 2.0) or (
        variant == "schedule"
        and problem["desired_burn_sec"] < problem["template_burn_sec"]
        and now == problem["desired_burn_sec"]
        and now > 0
    ):
        selected = "stop"
    return {
        "choices": {"a": [selected]},
        "advance_sec": min(2.0, problem["deadline_sec"] - now),
    }


def run(profile):
    cfg, problem = case(profile)
    variant = (
        "coast"
        if profile == "coast_fail"
        else ("early_stop" if profile == "early_stop_fail" else "schedule")
    )
    episode = IndustrialEpisode(
        JointCampaignSession(cfg),
        max_calls=8,
        policy_origin="scripted_public",
        task_text=problem["brief"] + " Public schedule: " + canonical_json(problem),
    )
    while not episode.done:
        view = episode.observe()
        index = len(episode._events)
        episode.call(
            str(index),
            canonical_json(
                {
                    "expected_revision": view["revision"],
                    "idempotency_key": str(index),
                    "action": policy(view, problem, variant=variant),
                }
            ),
        )
    record = episode.record()
    if (
        record["metrics"]["success"] != (profile in SUCCESS)
        or record["call_budget_exhausted"]
    ):
        raise ValueError("joint campaign native outcome mismatch")
    return cfg, problem, variant, record


def audit_training_row(record, row, fmt):
    rewards = [e["response"]["reward"] for e in record["events"]]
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
        "success": record["metrics"]["success"],
        "call_budget_exhausted": record["call_budget_exhausted"],
    }
    if row != expected:
        raise ValueError("joint campaign training row mismatch")


def audit(root):
    root = Path(root)
    report = json.loads((root / "report.json").read_text())
    if (
        report["sources"] != sources()
        or report["profiles"] != PROFILES
        or report["sha256"]
        != digest({k: v for k, v in report.items() if k != "sha256"})
    ):
        raise ValueError("joint campaign study source/coverage/seal mismatch")
    from space_env.industrial.agent import verify_episode

    for profile in PROFILES:
        cfg, problem, variant, expected = run(profile)
        record = json.loads((root / profile / "episode.json").read_text())
        if record != expected or json.loads(
            (root / profile / "recipe.json").read_text()
        ) != {"configuration": cfg, "public_problem": problem, "variant": variant}:
            raise ValueError("joint campaign recipe/episode replay mismatch")
        verify_episode(record)
        for fmt in ("rl", "sft"):
            path = root / profile / (fmt + ".jsonl")
            eligible = fmt == "rl" or profile in SUCCESS
            if path.exists() != eligible:
                raise ValueError("joint campaign training eligibility mismatch")
            if eligible:
                row = json.loads(path.read_text())
                audit_training_row(record, row, fmt)
    expected_summary = [{"profile": p, "success": p in SUCCESS} for p in PROFILES]
    if report["summary"] != expected_summary:
        raise ValueError("joint campaign summary mismatch")
    return {
        "exact_replay": True,
        "episodes": 8,
        "rl_rows": 8,
        "sft_rows": 4,
        "scope": "public schedule following and native endpoint/constraint scoring, no learned guidance, independent flight validation or held-out benchmark",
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
    args.output.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(__file__, args.output / "executed-driver.py")
    manifest = sources()
    for profile in PROFILES:
        cfg, problem, variant, record = run(profile)
        folder = args.output / profile
        folder.mkdir()
        atomic_write(
            folder / "recipe.json",
            canonical_json(
                {"configuration": cfg, "public_problem": problem, "variant": variant}
            ),
        )
        atomic_write(folder / "episode.json", canonical_json(record))
        export_training(record, folder / "rl.jsonl")
        if record["metrics"]["success"]:
            export_training(record, folder / "sft.jsonl", format="sft")
        print(
            profile,
            record["metrics"]["success"],
            record["events"][-1]["response"]["reward"],
        )
    if sources() != manifest:
        raise ValueError("sources changed during joint campaign study")
    body = {
        "schema": "space-env.joint-campaign-study/1",
        "sources": manifest,
        "profiles": PROFILES,
        "summary": [{"profile": p, "success": p in SUCCESS} for p in PROFILES],
        "scope": "all train/scripted_public supplied schedules; no LLM inference or training; no optimality, flight calibration or benchmark superiority",
    }
    atomic_write(
        args.output / "report.json", canonical_json({**body, "sha256": digest(body)})
    )


if __name__ == "__main__":
    main()
