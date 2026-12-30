"""Two targets, local dispatch proposals, a forced second hop and a surprise outage."""

import argparse

from examples.modeling.fleet_eo_study import example
from space_env.scaling.fleet_eo import distributed_policy
from space_env.scaling.multiday_eo import run_campaign
from space_env.simulation.snapshot import canonical_json


def scenario():
    cfg = example()
    fleet = cfg["fleet"]
    fleet.update(
        imagers={"a": 0, "b": 0.2},
        targets={
            "delta": {"lat_deg": 0, "lon_deg": 63},
            "port": {"lat_deg": -2, "lon_deg": 64},
        },
        forwarding={"c": ["d"]},
        link_outages={"a:d": [[0, 120]], "b:d": [[0, 120]]},
    )
    fleet["stations"]["West"]["incidents"] = [[36, 60]]
    cfg["orders"] = cfg["orders"][:2]
    cfg["orders"][0].update(target="delta", station="West")
    cfg["orders"][1].update(
        target="port", station="East", release_sec=65, deadline_sec=120
    )
    return cfg


def propose(view):
    return min(view["options"], key=lambda op: (-op["priority"], op["id"]))["id"]


def run(output, *, backup=False, radio=False, coordination_sec=0):
    cfg = scenario()
    fleet = cfg["fleet"]
    if backup:
        cfg["orders"][0]["backup_stations"] = ["East"]
    if radio:
        fleet["radio_incidents"] = {"d": [[36, 50]]}
        fleet["stations"]["West"]["incidents"] = []
    fleet["coordination_sec"] = coordination_sec
    choose = distributed_policy(
        dict.fromkeys([*fleet["imagers"], *fleet["gateways"]], propose)
    )
    return run_campaign(cfg, output, choose=choose)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output")
    parser.add_argument("--backup", action="store_true")
    parser.add_argument(
        "--radio",
        action="store_true",
        help="Replace station incident with a gateway radio failure",
    )
    parser.add_argument("--coordination-sec", type=int, default=0)
    print(canonical_json(run(**vars(parser.parse_args()))["orders"]))
