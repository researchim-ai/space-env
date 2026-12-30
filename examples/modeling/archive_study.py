"""Paired ground bottleneck study with replay and dataset export."""

import argparse
from pathlib import Path

from examples.modeling.multiday_eo_export import export
from space_env.scaling.ground_archive import archive_policy
from space_env.scaling.multiday_eo import run_campaign
from space_env.simulation.snapshot import atomic_write, canonical_json


def example(tight=False, congested=False):
    tight = tight or congested
    return {
        "horizon_sec": 120,
        "fleet": {
            "imagers": {"a": 0, "b": 0.2, "c": 0.4},
            "gateways": {"d": 0.6, "e": 0.8, "f": 1.0},
            "stations": {"Hub": {"lat_deg": 0, "lon_deg": 64}},
        },
        "orders": [
            {
                "id": name,
                "priority": priority,
                "release_sec": 0,
                "deadline_sec": deadline,
            }
            for name, priority, deadline in [
                ("routine", 4, 85 if congested else 95 if tight else 120),
                ("urgent", 3, 52),
                ("followup", 2, 65 if tight else 85),
            ]
        ],
        "archive": {"rate_bps": 25000, "assembly_sec": 2, "latency_sec": 1},
    }


def deadline_policy(view):
    return min(
        view["options"], key=lambda op: (op["deadline_sec"], -op["priority"], op["id"])
    )["id"]


def compare(output, config):
    root = Path(output)
    root.mkdir(parents=True, exist_ok=False)
    results = {}
    for name, policy in (
        ("priority", None),
        ("deadline", deadline_policy),
        ("archive", archive_policy),
    ):
        report = run_campaign(config, root / name, choose=policy)
        data = export(root / name, root / (name + "-data"))
        results[name] = {
            "ground": report["completed"],
            "on_time": data["archive_on_time"],
            "reward": data["return"],
            "products": report["archive"]["products"],
        }
    atomic_write(root / "comparison.json", canonical_json(results))
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--tight", action="store_true")
    mode.add_argument("--congested", action="store_true")
    args = parser.parse_args()
    print(canonical_json(compare(args.output, example(args.tight, args.congested))))
