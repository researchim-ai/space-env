"""Two-spacecraft keepout episodes with public-estimate avoidance and coast controls."""

import argparse
import shutil
from pathlib import Path

import numpy as np

from space_env.industrial.agent import IndustrialEpisode, export_training
from space_env.industrial.campaign import AgentCampaignSession
from space_env.navigation.keepout_missions import keepout_mission, keepout_policy
from space_env.simulation.snapshot import atomic_write, canonical_json


def cases():
    for name, miss, profile, variant in [
        ("risk_coast", 5.0, "nominal", "coast"),
        ("risk_avoid", 5.0, "nominal", "avoid"),
        ("clear_coast", 20.0, "nominal", "coast"),
        ("clear_avoid", 20.0, "nominal", "avoid"),
        ("delayed_avoid", 5.0, "delayed", "avoid"),
    ]:
        yield (
            name,
            keepout_mission({"miss_distance_m": miss, "sensor_profile": profile}),
            variant,
        )


def run(case, *, variant):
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
                    "action": keepout_policy(
                        view, case["public_problem"], variant=variant
                    ),
                }
            ),
        )
    record = ep.record()
    runtime = ep._session._native._session._runtime
    providers = runtime._backend.mission.ephemerides
    truth = providers["a"].state(runtime.time_sec)
    delta = truth - np.asarray(case["public_problem"]["target_state_si"])
    clocks = np.linspace(0.0, runtime.time_sec, 4001)
    distances = np.array(
        [
            np.linalg.norm(
                providers["a"].state(float(t))[:3] - providers["b"].state(float(t))[:3]
            )
            for t in clocks
        ]
    )
    result = record["metrics"]["orbit_constraints"]["keepout_pairs"][0]
    bounds = result["envelope"]
    assert bounds["min_distance_lower_m"] <= float(distances.min()) + 1e-7
    assert bounds["max_distance_upper_m"] >= float(distances.max()) - 1e-7
    burns = [m for m in providers["a"].maneuvers if m["kind"] == "finite_burn"]
    actual_fuel = 100.0 - providers["a"].mass(runtime.time_sec)
    spec = case["configuration"]["scenario"]["definition"]["orbits"]["a"]["propulsion"]
    expected_fuel = sum(
        m["thrust_n"]
        * (m["end_sec"] - m["time_sec"])
        / (spec["isp_s"] * spec["finite_burn_error"]["isp_scale"] * 9.80665)
        for m in burns
    )
    return record, {
        "variant": variant,
        "truth_state_si": truth.tolist(),
        "position_error_m": float(np.linalg.norm(delta[:3])),
        "velocity_error_m_s": float(np.linalg.norm(delta[3:])),
        "fine_grid_points": len(clocks),
        "fine_grid_min_distance_m": float(distances.min()),
        "fine_grid_closest_sec": float(clocks[int(np.argmin(distances))]),
        "burn_sec": sum(m["end_sec"] - m["time_sec"] for m in burns),
        "propellant_used_kg": actual_fuel,
        "mass_balance_error_kg": actual_fuel - expected_fuel,
        "scope": "trainer-only common-clock point-separation crosscheck; fine grid is not independent physics or collision-probability validation",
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
        assert abs(d["mass_balance_error_kg"]) < 1e-9
        pair = record["metrics"]["orbit_constraints"]["keepout_pairs"][0]
        assert record["metrics"]["success"] is (
            pair["classification"] == "enclosed_safe"
            and d["position_error_m"] <= 30.0
            and d["velocity_error_m_s"] <= 0.3
        )
        folder = args.output / name
        folder.mkdir()
        for file, value in [
            ("privileged-case.json", case),
            ("episode.json", record),
            ("trainer-diagnostics.json", d),
        ]:
            atomic_write(folder / file, canonical_json(value))
        export_training(record, folder / "rl.jsonl")
        if record["metrics"]["success"]:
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
                    "scope": "synthetic two-spacecraft central-orbit keepout; all train/scripted_public; no LLM inference, contact dynamics, distributed control or flight safety guarantee",
                }
            ),
        )
        print(
            name,
            record["metrics"]["success"],
            pair["envelope"]["min_distance_lower_m"],
            pair["envelope"]["min_distance_upper_m"],
            pair["sampled_min_distance_m"],
            flush=True,
        )


if __name__ == "__main__":
    main()
