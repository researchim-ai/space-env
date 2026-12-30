"""RTN navigation observations, native covariance and independent STM checks."""

import argparse
import math
import shutil
from pathlib import Path

import numpy as np

from space_env.industrial.agent import IndustrialEpisode, export_training
from space_env.industrial.campaign import AgentCampaignSession
from space_env.navigation.rtn_missions import (
    estimated_rtn_mission,
    estimated_rtn_policy,
)
from space_env.simulation.snapshot import atomic_write, canonical_json


def run(case):
    ep = IndustrialEpisode(
        AgentCampaignSession(case["configuration"]),
        max_calls=128,
        policy_origin="scripted_public",
        task_text=case["public_brief"]
        + " Public problem: "
        + canonical_json(case["public_problem"]),
    )
    while not ep.done:
        view = ep.observe()
        i = len(ep._events)
        ep.call(
            str(i),
            canonical_json(
                {
                    "expected_revision": view["revision"],
                    "idempotency_key": str(i),
                    "action": estimated_rtn_policy(view, case["public_problem"]),
                }
            ),
        )
    record = ep.record()
    session = ep._session._native._session
    runtime = session._runtime
    orbit = runtime.observe("a")["actors"]["a"]["orbit"]
    public = ep.observe()["native"]["navigation"]["a"]
    error = np.asarray(public["estimate_si"]) - orbit["state_si"]
    cov = np.asarray(public["covariance_si"])
    history = session._navigation._filters["a"]["history"]
    maneuvers = runtime._backend.mission.ephemerides["a"].maneuvers
    cancels = [m["time_sec"] for m in maneuvers if m["kind"] == "burn_cancelled"]
    burns = [m for m in maneuvers if m["kind"] == "finite_burn"]
    duration = sum(
        min([m["end_sec"], *[t for t in cancels if t >= m["time_sec"]]]) - m["time_sec"]
        for m in burns
    )
    initial = case["configuration"]["scenario"]["definition"]["orbits"]["a"][
        "propulsion"
    ]
    expected_mass = (
        initial["dry_mass_kg"]
        + initial["propellant_kg"]
        - 0.5 * duration / (initial["isp_s"] * 9.80665)
    )
    return record, {
        "scope": "trainer-only true endpoint, errors and control accounting; not agent inputs",
        "truth_state_si": orbit["state_si"],
        "estimate_si": public["estimate_si"],
        "covariance_si": public["covariance_si"],
        "position_error_m": math.hypot(*error[:3]),
        "velocity_error_m_s": math.hypot(*error[3:]),
        "position_sigma_trace_m": math.sqrt(np.trace(cov[:3, :3])),
        "nees": float(error @ np.linalg.solve(cov, error)),
        "covariance_min_eigenvalue": float(np.linalg.eigvalsh(cov).min()),
        "accepted_measurements": sum(
            h.get("filter", {}).get("accepted", False) for h in history
        ),
        "executed_burn_sec": duration,
        "mass_error_kg": orbit["mass_kg"] - expected_mass,
        "maneuvers": maneuvers,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(__file__, args.output / "executed-driver.py")
    rows = []
    for profile in ("nominal", "delayed", "blackout", "cancel", "no_contact"):
        case = estimated_rtn_mission({"profile": profile})
        record, native = run(case)
        expected = profile != "no_contact"
        assert record["metrics"]["success"] is expected
        assert (
            not record["call_budget_exhausted"]
            and native["covariance_min_eigenvalue"] >= -1e-8
        )
        assert abs(native["mass_error_kg"]) < 1e-9
        directory = args.output / profile
        directory.mkdir()
        atomic_write(directory / "privileged-case.json", canonical_json(case))
        atomic_write(directory / "episode.json", canonical_json(record))
        atomic_write(directory / "trainer-diagnostics.json", canonical_json(native))
        exported = export_training(record, directory / "rl.jsonl")
        if profile == "nominal":
            export_training(record, directory / "sft.jsonl", format="sft")
        rows.append(
            {
                "profile": profile,
                "calls": len(record["events"]),
                "metrics": record["metrics"],
                "diagnostics": native,
                "episode_sha256": record["sha256"],
                "replay_export": exported,
            }
        )
        atomic_write(
            args.output / "report.json",
            canonical_json(
                {
                    "rows": rows,
                    "scope": "sensor-estimated delivery during known ideal RTN maneuvers; delivery success and tracking error are separate; synthetic, no flight calibration or LLM inference/training",
                }
            ),
        )
        print(
            profile,
            expected,
            native["position_error_m"],
            native["accepted_measurements"],
            flush=True,
        )


if __name__ == "__main__":
    main()
