"""Declared synthetic equatorial assets, real continuing multi-orbit execution."""

import argparse
import math
from pathlib import Path

from examples.modeling.geodata_mission_study import inputs as geo_inputs
from space_env.core.constants import MU_EARTH
from space_env.industrial.workbench import (
    MissionWorkbench,
    save_mission,
    verify_mission,
)
from space_env.simulation.snapshot import atomic_write, canonical_json, digest
from space_env.tasks.geodata_adaptive import compile_geo_adaptive


def inputs(profile="radiator-upgrade"):
    if profile not in {
        "monitoring",
        "thermal-limited",
        "radiator-upgrade",
        "patch-budget",
    }:
        raise ValueError("unknown multi-orbit profile")
    document, source, scene, mission = geo_inputs()
    # Author-declared one-camera equatorial test profile, never compiler relocation.
    scene["actor_order"] = ["a"]
    d = scene["definition"]
    for field in ("orbits", "spacecraft_bus", "acquisition_sensors"):
        d[field] = {"a": d[field]["a"]}
    d["execution"]["actors"] = {"a": d["execution"]["actors"]["a"]}
    ops = d["operations"]
    ops["vehicles"] = {"a": ops["vehicles"]["a"]}
    ops.pop("dtn_network", None)
    ops["radio_network"]["sample_sec"] = 1.0
    ops["radio_network"]["max_intervals"] = 200000
    ops["radio_network"]["transmitters"] = {
        "a": ops["radio_network"]["transmitters"]["a"]
    }
    orbit = d["orbits"]["a"]
    radius = 7000000.0
    orbit["initial"]["v_m_s"] = [0.0, -math.sqrt(MU_EARTH / radius), 0.0]
    orbit["forces"] = {"j2": False}
    orbit["integration"].update(max_step_sec=30.0, sample_sec=30.0)
    nominal_period = 2 * math.pi / (math.sqrt(MU_EARTH / radius**3) - 7.292115e-5)
    end = 2 * nominal_period + 100.0
    d["horizon_sec"] = end
    d["lifecycle"]["payloads"] = {"a": d["lifecycle"]["payloads"]["a"]}
    # Explicit large battery test assumption, not a qualified flight power design.
    ops["vehicles"]["a"]["battery_wh"] = 1000.0
    d["spacecraft_bus"]["a"]["attitude"]["max_rate_deg_s"] = 90.0
    d["spacecraft_bus"]["a"]["thermal_network"]["max_total_evaluations"] = 10000000
    if profile in {"radiator-upgrade", "patch-budget"}:
        # Explicit hardware counterfactual; same orbit, goals and thermal limits.
        network = d["spacecraft_bus"]["a"]["thermal_network"]
        network["nodes"]["radiator"]["emission_area_m2"] = 0.2
        for link in network["links"]:
            if {link["a"], link["b"]} == {"hull", "radiator"}:
                link["conductance_w_per_k"] = 1.0
    mission.update(deadline_sec=end, acquisition_sec=4.0, max_calls=256)
    spec = {
        "mission": mission,
        "candidate_edge_m": 1000.0,
        "max_candidates": 16,
        "max_patches": 1 if profile == "patch-budget" else 6,
        "access_calendar": {},
        "revisit": {
            "windows": [
                {
                    "id": f"pass-{i}",
                    "release_sec": max(0.0, i * nominal_period - 20.0),
                    "deadline_sec": 60.0 if i == 0 else i * nominal_period + 100.0,
                }
                for i in range(3)
            ],
            "max_uses_per_candidate": 3,
            "idle_step_sec": 3600.0,
        },
    }
    return document, source, scene, spec


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument(
        "--profiles",
        nargs="+",
        default=["radiator-upgrade", "thermal-limited", "patch-budget"],
    )
    p.add_argument(
        "--accept-baseline-outcome",
        action="store_true",
        help="Keep actual terminal failures as RL controls, without relabeling success",
    )
    p.add_argument(
        "--native-readback",
        action="store_true",
        help="Repeat full native replay after export; default already replays before export and verifies disk hashes",
    )
    a = p.parse_args()
    a.output.mkdir(parents=True, exist_ok=False)
    rows = []
    for profile in a.profiles:
        case = compile_geo_adaptive(*inputs(profile))
        atomic_write(a.output / (profile + "-case.json"), canonical_json(case))
        w = MissionWorkbench.from_geographic_case(case, transport={})
        while not w.episode.done:
            result = w.baseline_step(w.episode.observe()["revision"])
            if "error" in result:
                atomic_write(
                    a.output / (profile + "-failed-step.json"),
                    canonical_json({"result": result, "record": w.episode.record()}),
                )
                raise ValueError("native multi-orbit step rejected")
            if w.episode._session.revision % 10 == 0:
                print(
                    profile,
                    "progress",
                    w.episode._session._runtime.time_sec,
                    flush=True,
                )
        record = w.record()
        atomic_write(a.output / (profile + "-record.json"), canonical_json(record))
        print(
            profile,
            record["metrics"]["success"],
            record["metrics"]["time_sec"],
            len(record["events"]),
            flush=True,
        )
        manifest = save_mission(record, a.output / profile)
        directory = a.output / profile
        import json

        if {f.name for f in directory.iterdir()} != set(manifest["files"]) | {
            "manifest.json"
        }:
            raise ValueError("saved bundle file coverage mismatch")
        if json.loads((directory / "manifest.json").read_text()) != manifest:
            raise ValueError("saved manifest mismatch")
        for name, expected in manifest["files"].items():
            if digest(json.loads((directory / name).read_text())) != expected:
                raise ValueError("saved bundle digest mismatch")
        verified = (
            verify_mission(directory) if a.native_readback else manifest["verified"]
        )
        rows.append(
            {
                "profile": profile,
                "verified": verified,
                "metrics": record["metrics"],
                "verification_scope": "native replay before export + canonical disk file readback"
                + (" + native replay after readback" if a.native_readback else ""),
            }
        )
        if record["call_budget_exhausted"] or (
            not a.accept_baseline_outcome
            and record["metrics"]["success"] != (profile == "radiator-upgrade")
        ):
            raise ValueError(
                "unexpected multi-orbit result; retained record and verified bundle"
            )
    atomic_write(
        a.output / "study.json",
        canonical_json(
            {
                "rows": rows,
                "scope": "Synthetic one-camera equatorial three-pass controls over nominal two synodic periods. No hidden orbit reset, learned policy, flight power calibration or 24–72h mission qualification.",
            }
        ),
    )


if __name__ == "__main__":
    main()
