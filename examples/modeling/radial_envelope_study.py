"""Native paired radial-loop grid/enclosure cases and public feedback controls."""

import argparse
import shutil
from pathlib import Path

import numpy as np

from space_env.industrial.agent import (
    IndustrialEpisode,
    export_training,
    verify_episode,
)
from space_env.industrial.campaign import AgentCampaignSession
from space_env.navigation.constrained_control import (
    constrained_orbit_control,
    constrained_orbit_policy,
)
from space_env.navigation.radial_missions import (
    radial_excursion_mission,
    radial_schedule_policy,
)
from space_env.reference.radial_envelope import (
    classify_radial_envelope,
    radial_envelope,
)
from space_env.simulation.snapshot import atomic_write, canonical_json


def cases():
    for profile in ("nominal", "delayed"):
        yield (
            "feedback_" + profile,
            constrained_orbit_control(
                {
                    "mission": {
                        "sensor_profile": profile,
                        "error": {
                            "thrust_scale": 0.6,
                            "rotation_vector_rad": [0.15, 0.0, 0.0],
                        },
                    },
                    "radial_envelope": {},
                }
            ),
            "feedback",
        )
    for name, mode, width in [
        ("missed_sampled", "sampled", 1.5),
        ("caught_envelope", "envelope", 1.5),
        ("wide_envelope", "envelope", 3.0),
    ]:
        yield (
            name,
            radial_excursion_mission(
                {"radial_check": mode, "corridor_half_width_m": width}
            ),
            "radial_schedule",
        )


def run(case, *, variant):
    if variant not in {"feedback", "radial_schedule"}:
        raise ValueError("unknown radial-envelope study policy")
    policy = (
        constrained_orbit_policy if variant == "feedback" else radial_schedule_policy
    )
    ep = IndustrialEpisode(
        AgentCampaignSession(case["configuration"]),
        max_calls=64,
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
                    "action": policy(view, case["public_problem"]),
                }
            ),
        )
    record = ep.record()
    runtime = ep._session._native._session._runtime
    provider = runtime._backend.mission.ephemerides["a"]
    truth = provider.state(runtime.time_sec)
    delta = truth - np.asarray(case["public_problem"]["target_state_si"])
    limits = case["public_problem"]["constraints"]
    shadow = radial_envelope(provider, 0.0, runtime.time_sec)
    shadow["classification"] = classify_radial_envelope(
        shadow, limits["min_radius_m"], limits["max_radius_m"]
    )
    fine_times = np.linspace(0.0, runtime.time_sec, 4001)
    fine_radii = np.array(
        [np.linalg.norm(provider.state(float(t))[:3]) for t in fine_times]
    )
    samples = record["metrics"]["orbit_constraints"]
    envelope_agrees = (
        shadow["min_radius_lower_m"] <= float(fine_radii.min()) + 1e-7
        and shadow["max_radius_upper_m"] >= float(fine_radii.max()) - 1e-7
    )
    assert shadow["bounds_available"] and envelope_agrees
    eligibility = (
        record["metrics"]["success"] and shadow["classification"] == "enclosed_safe"
    )
    return record, {
        "variant": variant,
        "truth_state_si": truth.tolist(),
        "position_error_m": float(np.linalg.norm(delta[:3])),
        "velocity_error_m_s": float(np.linalg.norm(delta[3:])),
        "shadow_envelope": shadow,
        "fine_grid_min_radius_m": float(fine_radii.min()),
        "fine_grid_max_radius_m": float(fine_radii.max()),
        "fine_grid_points": len(fine_times),
        "coarse_samples": samples["samples"],
        "eligible_sft": eligibility,
        "eligible_rl": not (
            record["metrics"]["success"] and shadow["classification"] != "enclosed_safe"
        ),
        "scope": "trainer-only comparison: same enclosure algorithm used as shadow, fine grid is numerical crosscheck, not independent physical validation or continuous ODE truth",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(__file__, args.output / "executed-driver.py")
    rows = []
    for name, case, variant in cases():
        record, d = run(case, variant=variant)
        assert len(record["events"]) == 50 and not record["call_budget_exhausted"]
        folder = args.output / name
        folder.mkdir()
        for file, value in [
            ("privileged-case.json", case),
            ("episode.json", record),
            ("trainer-diagnostics.json", d),
        ]:
            atomic_write(folder / file, canonical_json(value))
        if d["eligible_rl"]:
            export_training(record, folder / "rl.jsonl")
        else:
            # Preserve the original native result. Never relabel/reseal it or
            # teach its known false-positive success as a valid RL reward.
            atomic_write(
                folder / "control-replay.json", canonical_json(verify_episode(record))
            )
        if d["eligible_sft"]:
            export_training(record, folder / "sft.jsonl", format="sft")
        rows.append(
            {
                "name": name,
                "variant": variant,
                "episode_sha256": record["sha256"],
                "metrics": record["metrics"],
                "diagnostics": d,
            }
        )
        atomic_write(
            args.output / "report.json",
            canonical_json(
                {
                    "rows": rows,
                    "scope": "synthetic stored-interpolant enclosure validation; all train/scripted_public; no LLM inference/training or flight safety claim",
                }
            ),
        )
        print(
            name,
            record["metrics"]["success"],
            d["shadow_envelope"]["classification"],
            d["position_error_m"],
            flush=True,
        )


if __name__ == "__main__":
    main()
