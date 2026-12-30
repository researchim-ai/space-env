"""Simulate delayed ground service and successive EO orders on one clock."""

import argparse
from pathlib import Path

from space_env.llm.episode import _json
from space_env.scaling.multiday_eo import run_campaign
from space_env.simulation.snapshot import canonical_json


def example():
    return {
        "horizon_sec": 172800,
        "ground_closed_until_sec": 600,
        "orders": [
            {"id": "survey", "release_sec": 0, "deadline_sec": 60000, "priority": 1},
            {"id": "urgent", "release_sec": 8, "deadline_sec": 50000, "priority": 5},
            {"id": "west", "release_sec": 43200, "deadline_sec": 86400, "priority": 3},
            {
                "id": "repeat",
                "release_sec": 86400,
                "deadline_sec": 129600,
                "priority": 2,
            },
            {
                "id": "late",
                "release_sec": 129600,
                "deadline_sec": 172800,
                "priority": 4,
            },
        ],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--orders", type=Path)
    args = parser.parse_args()
    cfg = _json(args.orders.read_text()) if args.orders else example()
    result = run_campaign(cfg, args.output)
    print(canonical_json(result["orders"]))
