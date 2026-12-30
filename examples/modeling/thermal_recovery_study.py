"""Explicit synthetic cold/hot limits, real native paid heaters and safe latch."""

import argparse
from pathlib import Path

from examples.modeling.multiorbit_monitoring_study import inputs as orbit_inputs
from space_env.industrial.workbench import MissionWorkbench, save_mission
from space_env.reference.thermal_network import HEAT_SOURCES
from space_env.simulation.snapshot import atomic_write, canonical_json
from space_env.tasks.geodata_adaptive import compile_geo_adaptive


def inputs(profile="heated"):
    if profile not in {
        "heated",
        "unheated",
        "reserve",
        "priority-limited",
        "no-recovery",
        "overheated",
    }:
        raise ValueError("unknown thermal control")
    doc, source, scene, spec = orbit_inputs("radiator-upgrade")
    d = scene["definition"]
    d["horizon_sec"] = 45.0
    initial = 292.0 if profile == "overheated" else 244.0
    nodes = {}
    for name, capacity, priority in [("hull", 20.0, 0), ("camera", 10.0, 1)]:
        nodes[name] = {
            "initial_k": initial,
            "capacity_j_per_k": capacity,
            "cold_trip_k": 245.0,
            "cold_resume_k": 250.0,
            "resume_k": 275.0,
            "trip_k": 285.0,
            "emission_area_m2": 0.01,
            "emissivity": 0.85,
            "solar_area_m2": 0.01,
            "absorptivity": 0.1,
            "normal_body": [0.0, 0.0, 1.0] if name == "hull" else [1.0, 0.0, 0.0],
        }
        if profile != "unheated":
            nodes[name].update(
                heater_power_w=20.0,
                heater_on_below_k=255.0,
                heater_off_above_k=260.0,
                heater_priority=priority,
            )
    d["spacecraft_bus"]["a"]["thermal_network"] = {
        "model_id": "synthetic-two-node-cold-operations/1",
        "parameter_status": "synthetic",
        "source": "Declared two-node radiation/heater assumptions, not flight-qualified operating ranges",
        "nodes": nodes,
        "links": [{"a": "hull", "b": "camera", "conductance_w_per_k": 0.2}],
        "routing": {
            k: {"camera" if k == "payload" else "hull": 1.0} for k in HEAT_SOURCES
        },
        "heater_min_soc": 0.1,
    }
    d["spacecraft_bus"]["a"]["attitude"]["max_rate_deg_s"] = 5.0
    d["spacecraft_bus"]["a"]["power"]["max_load_w"] = (
        30.0 if profile == "priority-limited" else 100.0
    )
    v = d["operations"]["vehicles"]["a"]
    v["battery_wh"] = 5.0
    v["initial_soc"] = 0.08 if profile == "reserve" else 0.8
    spec["mission"].update(deadline_sec=45.0, max_calls=128)
    spec.pop("revisit")
    spec["thermal_control"] = {"allow_recovery": profile != "no-recovery"}
    return doc, source, scene, spec


def run(profile):
    case = compile_geo_adaptive(*inputs(profile))
    w = MissionWorkbench.from_geographic_case(case, transport={})
    while not w.episode.done:
        response = w.baseline_step(w.episode.observe()["revision"])
        if "error" in response:
            raise ValueError("thermal native decision rejected")
    return case, w.record()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument(
        "--profiles",
        nargs="+",
        default=[
            "heated",
            "unheated",
            "reserve",
            "priority-limited",
            "no-recovery",
            "overheated",
        ],
    )
    a = p.parse_args()
    a.output.mkdir(parents=True, exist_ok=False)
    rows = []
    for profile in a.profiles:
        case, record = run(profile)
        atomic_write(a.output / (profile + "-case.json"), canonical_json(case))
        atomic_write(a.output / (profile + "-record.json"), canonical_json(record))
        print(
            profile,
            record["metrics"]["success"],
            record["metrics"]["time_sec"],
            len(record["events"]),
            flush=True,
        )
        if (
            record["metrics"]["success"] != (profile in {"heated", "priority-limited"})
            or record["call_budget_exhausted"]
        ):
            raise ValueError("unexpected result; original episode retained")
        manifest = save_mission(record, a.output / profile)
        rows.append(
            {
                "profile": profile,
                "verified": manifest["verified"],
                "formats": [
                    x
                    for x in ["rl", "sft"]
                    if (a.output / profile / (x + ".jsonl")).exists()
                ],
            }
        )
    atomic_write(
        a.output / "study.json",
        canonical_json(
            {
                "rows": rows,
                "scope": "Short synthetic two-node radiative LEO control with explicit hot/cold hysteresis and paid automatic heaters. No real hardware calibration, controlled imagery or multiday qualification.",
            }
        ),
    )


if __name__ == "__main__":
    main()
