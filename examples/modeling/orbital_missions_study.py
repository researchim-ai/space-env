"""Seven orbital intents with analytical references, native fuel and replay exports."""

import argparse
import math
import shutil
from pathlib import Path

from space_env.industrial.agent import IndustrialEpisode, export_training
from space_env.industrial.campaign import AgentCampaignSession
from space_env.simulation.snapshot import atomic_write, canonical_json
from space_env.tasks.goals import MissionGoal, evaluate_goal
from space_env.tasks.orbital_missions import orbital_mission, orbital_mission_policy

MISSIONS = (
    "orbit_raise",
    "orbit_lower",
    "circularize",
    "plane_change",
    "apsis_raise",
    "apsis_lower",
    "disposal",
)


def run(case, variant="nominal"):
    episode = IndustrialEpisode(
        AgentCampaignSession(case["configuration"]),
        max_calls=64,
        policy_origin="scripted_public",
        task_text=case["public_brief"]
        + " Public problem: "
        + canonical_json(case["public_problem"]),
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
                    "action": orbital_mission_policy(
                        view, case["public_problem"], variant=variant
                    ),
                }
            ),
        )
    record = episode.record()
    runtime = episode._session._native._session._runtime
    orbit = runtime.observe("a")["actors"]["a"]["orbit"]
    commands = runtime.command_status()
    executed_dv = sum(
        math.hypot(*r["command"]["impulse"]["delta_v_m_s"])
        for r in commands
        if r["status"] == "completed" and r["command"]["kind"] == "impulse"
    )
    fuel = case["public_problem"]["propellant_kg"]
    expected_mass = (90 + fuel) * math.exp(-executed_dv / (300 * 9.80665))
    goal = MissionGoal.model_validate(
        case["configuration"]["campaign"]["phases"][0]["goal"]
    )
    return record, {
        "goal": evaluate_goal(goal, runtime),
        "orbit": orbit,
        "commands": commands,
        "executed_delta_v_m_s": executed_dv,
        "rocket_mass_error_kg": orbit["mass_kg"] - expected_mass,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(__file__, args.output / "executed-driver.py")
    rows = []
    profiles = [
        (mission, variant, {"mission": mission})
        for mission in MISSIONS
        for variant in ("nominal", "wait", "wrong-sign")
    ]
    profiles.append(
        ("no-fuel", "nominal", {"mission": "orbit_raise", "propellant_kg": 0.0})
    )
    for name, variant, parameters in profiles:
        case = orbital_mission(parameters)
        directory = args.output / (name + "-" + variant)
        directory.mkdir()
        record, native = run(case, variant)
        expected = variant == "nominal" and name != "no-fuel"
        assert record["metrics"]["success"] is expected
        assert not record["call_budget_exhausted"]
        assert abs(native["rocket_mass_error_kg"]) < 1e-9
        atomic_write(directory / "privileged-case.json", canonical_json(case))
        atomic_write(directory / "episode.json", canonical_json(record))
        atomic_write(directory / "native-evaluation.json", canonical_json(native))
        exported = export_training(record, directory / "rl.jsonl")
        if expected:
            assert all(
                e["response"].get("feedback", {}).get("accepted")
                for e in record["events"]
            )
            export_training(record, directory / "sft.jsonl", format="sft")
        rows.append(
            {
                "mission": name,
                "variant": variant,
                "success": record["metrics"]["success"],
                "calls": len(record["events"]),
                "metrics": record["metrics"],
                "native_evaluation": native,
                "replay_export": exported,
                "episode_sha256": record["sha256"],
            }
        )
        atomic_write(
            args.output / "report.json",
            canonical_json(
                {
                    "rows": rows,
                    "scope": "analytic central Earth orbit maneuver exercises, ideal impulses, native rocket-equation fuel; not atmospheric entry, finite burns or flight calibration",
                }
            ),
        )
        print(name, variant, expected, len(record["events"]), flush=True)


if __name__ == "__main__":
    main()
