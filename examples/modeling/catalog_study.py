"""Public TLE anchor, synthetic repeat-pass workload and offline fleet evaluation."""

import argparse
from typing import get_args

from examples.modeling.archive_study import compare, example
from space_env.scaling.catalog_fleet import Anchor, subpoints
from space_env.scaling.ground_archive import archive_policy
from space_env.scaling.multiday_eo import run_campaign
from space_env.simulation.snapshot import canonical_json


def workload(key, *, extended=False, disruption=True):
    cfg = example(congested=True)
    fleet = cfg["fleet"]
    times = [0, 43200, 86400, 129600] if extended else [0]
    points = subpoints(key, times)
    fleet.update(
        catalog_anchor=key,
        allow_predicted_eop=True,
        stations={f"Hub{i}": p.copy() for i, p in enumerate(points)},
        targets={f"site{i}": p for i, p in enumerate(points)},
    )
    if disruption:
        fleet["stations"]["Hub0"]["incidents"] = [[26, 36]]
    cfg["orders"] = [
        {
            **order,
            "id": f"{order['id']}_{i}",
            "release_sec": t,
            "deadline_sec": t + order["deadline_sec"],
            "station": f"Hub{i}",
            "target": f"site{i}",
        }
        for i, t in enumerate(times)
        for order in cfg["orders"]
    ]
    if extended:
        cfg["horizon_sec"] = 172800
    if extended and disruption:
        fleet["losses"] = {"d": 86408}
        fleet["radio_incidents"] = {"e": [[43226, 43240]]}
    return cfg


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output")
    parser.add_argument("--anchor", choices=get_args(Anchor), default="sentinel-2a")
    parser.add_argument("--extended", action="store_true")
    parser.add_argument("--nominal", action="store_true")
    args = parser.parse_args()
    cfg = workload(args.anchor, extended=args.extended, disruption=not args.nominal)
    if args.extended:
        result = run_campaign(cfg, args.output, choose=archive_policy)
        print(
            canonical_json(
                {"ground": result["completed"], "archive": result["archive"]["on_time"]}
            )
        )
    else:
        print(canonical_json(compare(args.output, cfg)))
