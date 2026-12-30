"""Loss of the final gateway after half a product reached the station."""

import argparse

from examples.modeling.relay_recovery import scenario
from space_env.scaling.multiday_eo import run_campaign
from space_env.simulation.snapshot import canonical_json


def example():
    cfg = scenario()
    fleet = cfg["fleet"]
    fleet["gateways"]["e"] = 0.8
    fleet["forwarding"]["c"].append("e")
    fleet["link_outages"].update({"a:e": [[0, 120]], "b:e": [[0, 120]]})
    fleet["losses"] = {"d": 36}
    cfg["archive"] = {"rate_bps": 40000, "latency_sec": 1, "assembly_sec": 5}
    return cfg


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output")
    args = parser.parse_args()
    result = run_campaign(example(), args.output)
    print(canonical_json({"orders": result["orders"], "archive": result["archive"]}))
