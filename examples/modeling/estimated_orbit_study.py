"""Public-estimate closed-loop orbital endpoints versus open-loop/negative controls."""

import argparse
import math
import shutil
from pathlib import Path

import numpy as np

from space_env.industrial.agent import IndustrialEpisode, export_training
from space_env.industrial.campaign import AgentCampaignSession
from space_env.navigation.orbit_control import (
    estimated_orbit_control,
    orbit_control_policy,
)
from space_env.simulation.snapshot import atomic_write, canonical_json


def cases():
    error = {"thrust_scale": 0.6, "rotation_vector_rad": [0.15, 0.0, 0.0]}
    yield "nominal", estimated_orbit_control(), "feedback"
    for seed in (17, 23, 29):
        yield (
            "biased_feedback_" + str(seed),
            estimated_orbit_control({"error": error, "seed": seed}),
            "feedback",
        )
    for profile in ("delayed", "blackout"):
        yield (
            "biased_" + profile,
            estimated_orbit_control({"error": error, "sensor_profile": profile}),
            "feedback",
        )
    for variant in ("open_loop", "wait", "reverse"):
        yield "biased_" + variant, estimated_orbit_control({"error": error}), variant
    yield (
        "overthrust_feedback",
        estimated_orbit_control(
            {"error": {"thrust_scale": 1.4, "rotation_vector_rad": [-0.1, 0.0, 0.0]}}
        ),
        "feedback",
    )


def run(case, *, variant="feedback"):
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
        i = len(episode._events)
        action = orbit_control_policy(view, case["public_problem"], variant=variant)
        episode.call(
            str(i),
            canonical_json(
                {
                    "expected_revision": view["revision"],
                    "idempotency_key": str(i),
                    "action": action,
                }
            ),
        )
    record = episode.record()
    runtime = episode._session._native._session._runtime
    provider = runtime._backend.mission.ephemerides["a"]
    truth = provider.state(runtime.time_sec)
    nav = episode.observe()["native"]["navigation"]["a"]
    residual = truth - np.asarray(case["public_problem"]["target_state_si"])
    tracking = np.asarray(nav["estimate_si"]) - truth
    duration = sum(
        m["end_sec"] - m["time_sec"]
        for m in provider.maneuvers
        if m["kind"] == "finite_burn"
    )
    settings = case["configuration"]["scenario"]["definition"]["orbits"]["a"][
        "propulsion"
    ]
    error = settings["finite_burn_error"]
    expected = (
        settings["dry_mass_kg"]
        + settings["propellant_kg"]
        - 2.0
        * error["thrust_scale"]
        * duration
        / (settings["isp_s"] * error["isp_scale"] * 9.80665)
    )
    history = episode._session._native._session._navigation._filters["a"]["history"]
    endpoint_success = bool(
        np.linalg.norm(residual[:3]) <= case["public_problem"]["position_tolerance_m"]
        and np.linalg.norm(residual[3:])
        <= case["public_problem"]["velocity_tolerance_m_s"]
        and provider.maneuvers
        and runtime.time_sec == case["public_problem"]["at_sec"]
    )
    return record, {
        "variant": variant,
        "truth_state_si": truth.tolist(),
        "estimate_si": nav["estimate_si"],
        "covariance_si": nav["covariance_si"],
        "position_error_m": float(np.linalg.norm(residual[:3])),
        "velocity_error_m_s": float(np.linalg.norm(residual[3:])),
        "tracking_position_error_m": float(np.linalg.norm(tracking[:3])),
        "endpoint_success": endpoint_success,
        "burn_sec": duration,
        "actual_mass_kg": provider.mass(runtime.time_sec),
        "mass_balance_error_kg": provider.mass(runtime.time_sec) - expected,
        "accepted_measurements": sum(
            h.get("filter", {}).get("accepted", False) for h in history
        ),
        "scope": "trainer-only native endpoint and tracking errors; no agent truth/physical residual inputs; fixed synthetic biases, no flight qualification",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(__file__, args.output / "executed-driver.py")
    rows = []
    for name, case, variant in cases():
        record, diagnostics = run(case, variant=variant)
        assert record["metrics"]["success"] is diagnostics["endpoint_success"]
        assert not record["call_budget_exhausted"] and len(record["events"]) == 50
        assert abs(diagnostics["mass_balance_error_kg"]) < 1e-9
        assert math.isfinite(diagnostics["position_error_m"])
        folder = args.output / name
        folder.mkdir()
        for file, value in [
            ("privileged-case.json", case),
            ("episode.json", record),
            ("trainer-diagnostics.json", diagnostics),
        ]:
            atomic_write(folder / file, canonical_json(value))
        export_training(record, folder / "rl.jsonl")
        if record["metrics"]["success"] and variant == "feedback":
            export_training(record, folder / "sft.jsonl", format="sft")
        rows.append(
            {
                "name": name,
                "variant": variant,
                "episode_sha256": record["sha256"],
                "calls": len(record["events"]),
                "metrics": record["metrics"],
                "diagnostics": diagnostics,
            }
        )
        atomic_write(
            args.output / "report.json",
            canonical_json(
                {
                    "rows": rows,
                    "scope": "public-estimate pulse guidance and controls; 3 paired sensor-noise seeds for one synthetic fixed bias; all train, scripted_public, no LLM inference/training or general robustness/flight claim",
                }
            ),
        )
        print(
            name,
            record["metrics"]["success"],
            diagnostics["position_error_m"],
            diagnostics["velocity_error_m_s"],
            flush=True,
        )


if __name__ == "__main__":
    main()
