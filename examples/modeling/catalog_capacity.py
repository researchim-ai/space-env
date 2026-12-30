"""Re-plan from scratch under different ground capacities, including outage controls."""

import argparse
from pathlib import Path

from examples.modeling.archive_study import compare
from examples.modeling.catalog_study import workload
from space_env.simulation.snapshot import atomic_write, canonical_json


def study(output):
    root = Path(output)
    root.mkdir(exist_ok=False, parents=True)
    cases = []
    for rate in (15000, 25000, 50000, 100000):
        cfg = workload("landsat-9", disruption=True)
        cfg["archive"]["rate_bps"] = rate
        results = compare(root / str(rate), cfg)
        cases.append(
            {
                "rate_bps": rate,
                "policies": {
                    name: {k: row[k] for k in ("ground", "on_time", "reward")}
                    for name, row in results.items()
                },
            }
        )
    atomic_write(root / "capacity.json", canonical_json(cases))
    return cases


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output")
    print(canonical_json(study(parser.parse_args().output)))
