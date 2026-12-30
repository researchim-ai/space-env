"""Paired delayed-feedback missions with estimated effective engine gain.

No hidden-parameter initialization, inference or training. Same geometry/seed;
failure baselines and blackout controls remain in the exported corpus.
"""

import argparse
import json
from pathlib import Path

from examples.modeling.joint_feedback_study import audit, generate
from space_env.simulation.snapshot import atomic_write, canonical_json

CASES = [
    (
        "under_delayed_nominal",
        {"profile": "underpowered", "sensor_profile": "delayed"},
        "feedback",
    ),
    (
        "under_delayed_estimated",
        {
            "profile": "underpowered",
            "sensor_profile": "delayed",
            "estimate_execution": True,
        },
        "feedback",
    ),
    (
        "over_delayed_estimated",
        {
            "profile": "overpowered",
            "sensor_profile": "delayed",
            "estimate_execution": True,
        },
        "feedback",
    ),
    (
        "nominal_estimated",
        {"profile": "nominal", "estimate_execution": True},
        "feedback",
    ),
    (
        "under_blackout_estimated",
        {
            "profile": "underpowered",
            "sensor_profile": "blackout",
            "estimate_execution": True,
        },
        "feedback",
    ),
    (
        "fuel_estimated",
        {"profile": "fuel_limited", "estimate_execution": True},
        "feedback",
    ),
]


def execution_summary(root):
    result = []
    for name, _, _ in CASES:
        record = json.loads((root / name / "episode.json").read_text())
        view = record["events"][-1]["response"]["observation"]
        result.append(
            {
                "name": name,
                "success": record["metrics"]["success"],
                "execution_estimate": view["joint_navigation"].get(
                    "execution_estimate"
                ),
                "constraints_satisfied": record["metrics"]["orbit_constraints"][
                    "satisfied"
                ],
            }
        )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--audit", action="store_true")
    args = parser.parse_args()
    if args.audit:
        result = audit(args.output, CASES)
        summary = execution_summary(args.output)
        if json.loads((args.output / "execution-summary.json").read_text()) != summary:
            raise ValueError("execution belief summary mismatch")
        atomic_write(args.output / "audit.json", canonical_json(result))
        print(canonical_json(result))
        return
    generate(args.output, CASES, __file__)
    atomic_write(
        args.output / "execution-summary.json",
        canonical_json(execution_summary(args.output)),
    )


if __name__ == "__main__":
    main()
