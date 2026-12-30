"""State-following RTN thrust, independent integration and replayed training data."""

import argparse
import math
import shutil
from pathlib import Path

import numpy as np

from space_env.industrial.agent import IndustrialEpisode, export_training
from space_env.industrial.campaign import AgentCampaignSession
from space_env.simulation.snapshot import atomic_write, canonical_json
from space_env.tasks.rtn_missions import AXES, rtn_mission, rtn_mission_policy
from space_env.validation.rtn_reference import integrate_rtn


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
                    "action": rtn_mission_policy(
                        view, case["public_problem"], variant=variant
                    ),
                }
            ),
        )
    record = episode.record()
    runtime = episode._session._native._session._runtime
    provider = runtime._backend.mission.ephemerides["a"]
    orbit = runtime.observe("a")["actors"]["a"]["orbit"]
    maneuvers = provider.maneuvers
    burns = [m for m in maneuvers if m["kind"] == "finite_burn"]
    cancels = [m["time_sec"] for m in maneuvers if m["kind"] == "burn_cancelled"]
    executed = sum(
        min([m["end_sec"], *[t for t in cancels if t >= m["time_sec"]]]) - m["time_sec"]
        for m in burns
    )
    spec = case["public_problem"]
    initial = case["configuration"]["scenario"]["definition"]["orbits"]["a"]["initial"]
    state = [*initial["r_m"], *initial["v_m_s"]]
    axis = AXES[spec["mission"]]
    if variant == "reverse":
        axis = tuple(-v for v in axis)
    oracle = integrate_rtn(
        state,
        mass_kg=90 + spec["propellant_kg"],
        thrust_n=spec["thrust_n"],
        isp_s=300.0,
        duration_sec=executed,
        horizon_sec=spec["duration_sec"] + spec["coast_sec"],
        direction_rtn=axis,
        frozen=variant == "frozen",
    )
    error = np.asarray(orbit["state_si"]) - oracle["state_si"]
    return record, {
        "orbit": orbit,
        "maneuvers": maneuvers,
        "executed_burn_sec": executed,
        "reference": oracle,
        "position_error_m": math.hypot(*error[:3]),
        "velocity_error_m_s": math.hypot(*error[3:]),
        "mass_error_kg": orbit["mass_kg"] - oracle["mass_kg"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(__file__, args.output / "executed-driver.py")
    profiles = [
        (m, v, {"mission": m})
        for m in AXES
        for v in ("nominal", "wait", "reverse", "short", "cancel")
    ]
    profiles.extend(
        [
            ("frozen-direction", "frozen", {}),
            ("no-fuel", "nominal", {"propellant_kg": 0.0}),
        ]
    )
    rows = []
    for name, variant, parameters in profiles:
        case = rtn_mission(parameters)
        directory = args.output / (name + "-" + variant)
        directory.mkdir()
        record, native = run(case, variant)
        success = variant == "nominal" and name != "no-fuel"
        assert record["metrics"]["success"] is success
        assert (
            native["position_error_m"] < 0.02
            and native["velocity_error_m_s"] < 2e-5
            and abs(native["mass_error_kg"]) < 1e-9
        )
        assert not record["call_budget_exhausted"]
        atomic_write(directory / "privileged-case.json", canonical_json(case))
        atomic_write(directory / "episode.json", canonical_json(record))
        atomic_write(directory / "native-evaluation.json", canonical_json(native))
        exported = export_training(record, directory / "rl.jsonl")
        if success:
            export_training(record, directory / "sft.jsonl", format="sft")
        rows.append(
            {
                "mission": name,
                "variant": variant,
                "success": success,
                "calls": len(record["events"]),
                "metrics": record["metrics"],
                "native_evaluation": native,
                "episode_sha256": record["sha256"],
                "replay_export": exported,
            }
        )
        atomic_write(
            args.output / "report.json",
            canonical_json(
                {
                    "rows": rows,
                    "scope": "synthetic central Earth finite RTN steering, ideal pointing, constant thrust/flow; no covariance/EKF or ADCS qualification",
                }
            ),
        )
        print(name, variant, success, native["position_error_m"], flush=True)


if __name__ == "__main__":
    main()
