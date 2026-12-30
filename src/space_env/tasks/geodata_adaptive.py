"""Compile a declared bounded candidate bank for online gap reacquisition."""

import copy
import json
from pathlib import Path

from space_env.industrial.adaptive_coverage import AdaptiveCoverageSession, AdaptiveSpec
from space_env.reference.area_coverage import AreaOfInterest, domain
from space_env.simulation.snapshot import atomic_write, canonical_json, digest
from space_env.tasks.geodata_mission import compile_geo_mission
from space_env.tasks.geodata_mosaic import partition_area


def compile_geo_adaptive(document, source, scene, specification):
    import shapely

    spec = AdaptiveSpec.model_validate(specification)
    if spec.mission.orders:
        raise ValueError("dynamic orders require plain geographic mission")
    base = compile_geo_mission(document, source, scene, spec.mission)
    scenario = copy.deepcopy(base["configuration"]["scenario"])
    definition = scenario["definition"]
    life = definition["lifecycle"]
    life["requests"], life["jobs"] = [], []
    areas = {a["id"]: a for a in life["areas_of_interest"]}
    candidates = []
    targets = {t["id"] for t in definition["acquisition_targets"]}
    for row in base["mapping"]:
        area = AreaOfInterest.model_validate(areas[row["aoi_id"]])
        polygon, transform = domain(area)
        pieces = partition_area(area, float(spec.candidate_edge_m), spec.max_candidates)
        # First seed is the original interior point; later points stay fixed.
        entries = [
            {
                "target": row["target"],
                "geometry_m": json.loads(shapely.to_geojson(polygon)),
                "seed": True,
            },
            *pieces,
        ]
        for index, p in enumerate(entries):
            if len(candidates) >= spec.max_candidates:
                raise ValueError("total candidate bank budget exceeded")
            stem = (
                "gap-candidate-"
                + digest(
                    {"area": area.id, "index": index, "geometry": p["geometry_m"]}
                )[:24]
            )
            target = (
                row["target"]
                if index == 0
                else {
                    "id": stem + "-target",
                    **p["target"],
                    "alt_m": 0.0,
                    "available_from_sec": float(spec.mission.release_sec),
                    "available_until_sec": float(spec.mission.deadline_sec),
                }
            )
            if index:
                if target["id"] in targets:
                    raise ValueError("candidate target ID collision")
                targets.add(target["id"])
                definition["acquisition_targets"].append(target)
            x, y = transform.transform(target["lon_deg"], target["lat_deg"])
            candidates.append(
                {
                    "id": stem,
                    "parent": area.id,
                    "target_id": target["id"],
                    "x_m": float(x),
                    "y_m": float(y),
                    "lon_deg": target["lon_deg"],
                    "lat_deg": target["lat_deg"],
                    "geometry_m": p["geometry_m"],
                }
            )
    configuration = {
        "scenario": scenario,
        "specification": spec.model_dump(mode="json"),
        "parents": [r["aoi_id"] for r in base["mapping"]],
        "candidates": candidates,
    }
    AdaptiveCoverageSession(configuration)
    body = {
        "schema": "space-env.geodata-adaptive/1",
        "configuration": configuration,
        "mapping": [{**r, "request_id": r["aoi_id"]} for r in base["mapping"]],
        "specification": spec.model_dump(mode="json"),
        "data_sources": base["data_sources"],
        "inputs": {
            "geojson": base["inputs"]["geojson"],
            "source": base["inputs"]["source"],
            "scene": base["inputs"]["scene"],
            "specification": spec.model_dump(mode="json"),
        },
        "public_contract": {
            "minimum_completed_parents": len(base["mapping"]),
            "min_fraction": spec.mission.min_fraction,
            "max_patches": spec.max_patches,
        },
        "public_brief": f"Deliver geometric coverage >= {spec.mission.min_fraction} of each parent AOI by t={spec.mission.deadline_sec}s. Issue online patch requests from current {spec.residual_basis} evidence remainder and fixed candidates, then execute native capture/processing/delivery. Acquired mode may pipeline pending products; success always requires destination ACK. Child acceptance is {spec.patch_min_fraction}; it never replaces the parent threshold. Source: {base['inputs']['source']['attribution']}; {base['inputs']['source']['license_url']}.",
        "scope": "One-camera direct-delivery bounded candidate-bank reacquisition; dynamic native request/job creation preserves existing products and clock. Sampled geometric objective, not image stitching, arbitrary target creation, quality-aware recovery or distributed autonomy.",
    }
    if spec.mission.quality is not None:
        quality = spec.mission.quality.model_dump(mode="json")
        body["public_contract"]["quality"] = quality
        body["public_brief"] = (
            body["public_brief"].replace(
                "Deliver geometric coverage", "Deliver usable quality-filtered coverage"
            )
            + " Declared quality: "
            + canonical_json(quality)
        )
        body["scope"] = (
            "Bounded candidate-bank usable-coverage reacquisition using immutable native spatial quality evidence. Existing optical/SAR surrogates, not calibrated imagery, arbitrary targets or distributed autonomy."
        )
    if spec.revisit is not None:
        body["public_contract"]["revisit"] = spec.revisit.model_dump(mode="json")
        body["public_contract"]["minimum_completed_windows"] = len(spec.revisit.windows)
        body["public_contract"]["revisit_reward"] = {
            "successful_window": 1.0,
            "terminal_missing_window": -1.0,
            "time_cost_over_full_mission": 0.01,
        }
        body["public_brief"] += (
            " Monitoring objective: satisfy EVERY declared window with new capture chains released no earlier than max(window release, window deadline minus max_age). ACK must arrive by that window deadline; old-window products never count for a new window. Public schedule: "
            + canonical_json(body["public_contract"]["revisit"])
        )
        body["scope"] = (
            "Bounded single-camera temporal monitoring on fixed caller dynamics. Fresh native requests/products per window, candidate reuse with capture-end spacing, public schedule and immutable settled results. No orbit reset, forecast, arbitrary targets or guaranteed multi-orbit feasibility."
        )
    if spec.fleet is not None:
        body["public_contract"]["fleet"] = spec.fleet.model_dump(
            mode="json", exclude={"faults"}
        )
        body["public_contract"]["cameras"] = list(spec.mission.cameras)
        body["public_brief"] += (
            " Fleet mode: supply request_actor with every new request_gap, choosing a currently available declared camera from public actor_options. Each chain stays local to its reserved camera until direct ACK delivery. Concurrent execution shares native ground resources; there is no raw migration. Actor health/readiness is current telemetry, not future feasibility."
        )
        body["scope"] = (
            "Central bounded multi-camera monitoring on caller assets. Explicit dispatch, local capture/CPU and direct shared-ground delivery, public current telemetry and atomic native batches. No distributed delayed control, automatic raw transfer or flight qualification."
        )
    if spec.access_calendar is not None:
        body["public_contract"]["access_calendar"] = spec.access_calendar.model_dump(
            mode="json"
        )
        body["public_brief"] += (
            " A declared nominal geometric access forecast is available. It is sampled and does not predict hidden events, slew, tracking, quality, resource availability or ACK delivery."
        )
        if spec.thermal_control is not None:
            # Keep existing calendar-only v1 case seals byte-for-byte stable.
            body["scope"] = body["scope"].replace(
                "No orbit reset, forecast,",
                "Nominal geometric forecast only; no orbit reset,",
            )
    if spec.thermal_control is not None:
        body["public_contract"]["thermal_control"] = spec.thermal_control.model_dump(
            mode="json"
        )
        body["public_brief"] += (
            " Current node temperatures, cold/hot hysteresis and paid thermostats are public. Request recover_actor with wait alone and one normal decision tick only when recovery_permitted. Recovery does not warm nodes, clear faults or repair hardware."
        )
    if spec.event_wait is not None:
        body["public_contract"]["event_wait"] = spec.event_wait.model_dump(mode="json")
        body["public_brief"] += (
            " Optional wait_for_event with wait alone advances native physics at bounded poll cadence until a sampled public change, public goal boundary, applied event, timeout or poll budget. Use actual elapsed_sec for duration-aware RL; no future failure schedule is exposed."
        )
    return {**body, "sha256": digest(body)}


def verify_geo_adaptive(case):
    if not isinstance(case, dict) or case.get("sha256") != digest(
        {k: v for k, v in case.items() if k != "sha256"}
    ):
        raise ValueError("adaptive case seal mismatch")
    i = case["inputs"]
    if (
        compile_geo_adaptive(i["geojson"], i["source"], i["scene"], i["specification"])
        != case
    ):
        raise ValueError("adaptive compile replay mismatch")
    return {
        "valid": True,
        "parents": len(case["mapping"]),
        "candidates": len(case["configuration"]["candidates"]),
    }


def main():
    import argparse

    p = argparse.ArgumentParser(description=__doc__)
    for n in ("geojson", "source", "scene", "spec", "output"):
        p.add_argument("--" + n, type=Path, required=True)
    a = p.parse_args()
    if a.output.exists():
        p.error("choose a new output")
    values = {}
    for n in ("geojson", "source", "scene", "spec"):
        f = getattr(a, n)
        if f.stat().st_size > 16 * 1024 * 1024:
            p.error("input exceeds 16 MiB")
        values[n] = json.loads(f.read_text())
    case = compile_geo_adaptive(
        values["geojson"], values["source"], values["scene"], values["spec"]
    )
    a.output.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(a.output, canonical_json(case))
    print(
        canonical_json(
            {
                "parents": len(case["mapping"]),
                "candidates": len(case["configuration"]["candidates"]),
            }
        )
    )


if __name__ == "__main__":
    main()
