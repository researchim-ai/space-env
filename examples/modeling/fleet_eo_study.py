"""Reproducible simultaneous dispatch and serialized controls."""

import argparse

from space_env.scaling.multiday_eo import run_campaign
from space_env.simulation.snapshot import canonical_json


def example(parallel=True):
    return {
        "horizon_sec": 120,
        "fleet": {
            "parallel": parallel,
            "imagers": {"a": 0, "b": 0.2},
            "gateways": {"c": 0.4, "d": 0.6},
            "stations": {
                "West": {"lat_deg": 0, "lon_deg": 63},
                "East": {"lat_deg": 0, "lon_deg": 64, "outages": [[0, 35]]},
            },
            "link_outages": {"a:c": [[0, 45]]},
        },
        "orders": [
            {
                "id": f"tile{i}",
                "priority": 4 - i,
                "station": ("East", "West")[i % 2],
                "release_sec": 0 if i < 2 else 8,
                "deadline_sec": 100,
            }
            for i in range(4)
        ],
    }


def extended():
    config = example()
    config["horizon_sec"] = 172800
    config["orders"] += [
        {
            "id": f"pass{i}",
            "priority": i,
            "release_sec": 43200 * i,
            "deadline_sec": 43200 * (i + 1),
        }
        for i in range(1, 4)
    ]
    return config


def scale():
    return {
        "horizon_sec": 120,
        "fleet": {
            "imagers": {f"i{i}": -0.2 * i for i in range(8)},
            "gateways": {f"g{i}": 0.2 * (i + 1) for i in range(8)},
            "stations": {
                f"s{i}": {"lat_deg": i * 0.1, "lon_deg": 63 + i * 0.2} for i in range(8)
            },
        },
        "orders": [
            {"id": f"r{i}", "priority": 1, "release_sec": 0, "deadline_sec": 120}
            for i in range(8)
        ],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--serial", action="store_true")
    mode.add_argument("--extended", action="store_true")
    mode.add_argument("--scale", action="store_true")
    args = parser.parse_args()
    if args.extended:
        config = extended()
    elif args.scale:
        config = scale()
    else:
        config = example(not args.serial)
    print(canonical_json(run_campaign(config, args.output)["orders"]))
