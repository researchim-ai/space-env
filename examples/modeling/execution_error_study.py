"""Replayable public-policy delivery corpus with hidden fixed actuation biases."""

import argparse
import math
import shutil
from pathlib import Path

from examples.modeling.rtn_uncertainty_study import run as run_navigation
from space_env.industrial.agent import export_training
from space_env.navigation.execution_missions import execution_rtn_mission
from space_env.simulation.snapshot import atomic_write, canonical_json


def cases():
    profiles = {
        "nominal": {},
        "underthrust": {"thrust_scale": 0.5},
        "overthrust": {"thrust_scale": 1.5},
        "misaligned": {"rotation_vector_rad": [0.15, 0.0, 0.0]},
        "low_isp": {"isp_scale": 0.5},
        "combined": {
            "thrust_scale": 0.5,
            "isp_scale": 0.8,
            "rotation_vector_rad": [0.15, 0.0, 0.0],
        },
    }
    for name, error in profiles.items():
        yield name, execution_rtn_mission({"error": error})
    for profile in ("delayed", "blackout", "cancel", "no_contact"):
        yield (
            "combined_" + profile,
            execution_rtn_mission(
                {"error": profiles["combined"], "sensor_profile": profile}
            ),
        )


def run(case):
    record, diagnostics = run_navigation(case)
    propulsion = case["configuration"]["scenario"]["definition"]["orbits"]["a"][
        "propulsion"
    ]
    error = propulsion["finite_burn_error"]
    duration = diagnostics["executed_burn_sec"]
    initial_mass = propulsion["dry_mass_kg"] + propulsion["propellant_kg"]
    nominal = initial_mass - 0.5 * duration / (propulsion["isp_s"] * 9.80665)
    expected = initial_mass - 0.5 * error["thrust_scale"] * duration / (
        propulsion["isp_s"] * error["isp_scale"] * 9.80665
    )
    actual = nominal + diagnostics.pop("mass_error_kg")
    diagnostics.update(
        actual_mass_kg=actual,
        expected_actual_mass_kg=expected,
        mass_balance_error_kg=actual - expected,
        nominal_mass_discrepancy_kg=actual - nominal,
        scope="trainer-only truth/error diagnostics; actual constant biased force and mass versus nominal EKF controls; no calibrated uncertainty or adaptive control claim",
    )
    return record, diagnostics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(__file__, args.output / "executed-driver.py")
    rows = []
    for name, case in cases():
        record, diagnostics = run(case)
        assert record["metrics"]["success"] is (case["profile"] != "no_contact")
        assert not record["call_budget_exhausted"]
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
        # A delivery demonstration, not a demonstration of bias compensation.
        if name == "nominal":
            export_training(record, folder / "sft.jsonl", format="sft")
        rows.append(
            {
                "name": name,
                "profile": case["profile"],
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
                    "scope": "scripted_public delivery during hidden constant execution errors; no LLM inference/training, closed-loop compensation or flight calibration",
                }
            ),
        )
        print(
            name,
            record["metrics"]["success"],
            diagnostics["position_error_m"],
            flush=True,
        )


if __name__ == "__main__":
    main()
