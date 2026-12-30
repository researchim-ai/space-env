"""Compare identical policy inputs across catalog anchors and paired outages."""

import argparse
from pathlib import Path
from typing import get_args

from examples.modeling.archive_study import compare
from examples.modeling.catalog_study import workload
from space_env.scaling.catalog_fleet import Anchor, snapshot
from space_env.simulation.snapshot import atomic_write, canonical_json, digest


def study(output):
    root = Path(output)
    root.mkdir(exist_ok=False, parents=True)
    cases = []
    totals = {}
    for key in get_args(Anchor):
        for fault in (False, True):
            cfg = workload(key, disruption=fault)
            name = key + ("-outage" if fault else "-nominal")
            results = compare(root / name, cfg)
            cases.append(
                {
                    "id": name,
                    "orbit_source": snapshot(key)[2],
                    "input_sha256": digest(cfg),
                    "results": results,
                }
            )
            for policy, row in results.items():
                total = totals.setdefault(
                    policy, {"orders": 0, "ground": 0, "on_time": 0, "reward": 0}
                )
                total["orders"] += len(cfg["orders"])
                for field in ("ground", "on_time", "reward"):
                    total[field] += row[field]
    body = {
        "schema": "space-env.catalog-matrix/1",
        "scope": "Historical TLE initial conditions with synthetic phased fleets, colocated sites, deadlines and outages. Deterministic heuristics only.",
        "cases": cases,
        "totals": totals,
    }
    atomic_write(root / "matrix.json", canonical_json(body))
    return body


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output")
    print(canonical_json(study(parser.parse_args().output)["totals"]))
