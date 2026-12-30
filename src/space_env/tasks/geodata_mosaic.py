"""Fixed-input geographic mosaics using native multi-input transformation DAGs."""

import copy
import json
import math
from pathlib import Path

from pydantic import Field, model_validator

from space_env.industrial.campaign import AgentCampaignSession
from space_env.industrial.coverage import coverage_group_id as mosaic_id
from space_env.reference.area_coverage import AreaOfInterest, domain
from space_env.runtime.schema import FiniteScalar, StrictModel
from space_env.simulation.snapshot import atomic_write, canonical_json, digest
from space_env.tasks.geodata_mission import GeoMissionSpec, compile_geo_mission
from space_env.tasks.schema import TaskSpec


class GeoMosaicSpec(StrictModel):
    mission: GeoMissionSpec
    tile_edge_m: FiniteScalar = Field(ge=100, le=100000)
    max_tiles: int = Field(default=16, ge=1, le=64, strict=True)

    @model_validator(mode="after")
    def local_processing(self):
        if len(self.mission.cameras) != 1:
            raise ValueError("mosaic v1 requires one camera for local raw processing")
        return self


def partition_area(area, edge_m, max_tiles):
    """LAEA grid clips, no repair, truncation, coordinate/orbit relocation."""
    import shapely

    if (
        isinstance(edge_m, bool)
        or not math.isfinite(edge_m)
        or not 100 <= edge_m <= 100000
        or type(max_tiles) is not int
        or not 1 <= max_tiles <= 64
    ):
        raise ValueError("bounded tile edge and positive tile budget required")
    polygon, transform = domain(area)
    x0, y0, x1, y1 = polygon.bounds
    nx, ny = math.ceil((x1 - x0) / edge_m), math.ceil((y1 - y0) / edge_m)
    if nx * ny > 4096:
        raise ValueError("candidate tile grid exceeds 4096 cells")
    tiles = []
    for iy in range(ny):
        for ix in range(nx):
            cell = polygon.intersection(
                shapely.box(
                    x0 + ix * edge_m,
                    y0 + iy * edge_m,
                    x0 + (ix + 1) * edge_m,
                    y0 + (iy + 1) * edge_m,
                )
            )
            if cell.is_empty or cell.area <= 0:
                continue
            if len(tiles) >= max_tiles:
                raise ValueError("mosaic tile budget exceeded; no silent truncation")
            point = cell.representative_point()
            lon, lat = transform.transform(
                point.x, point.y, direction="INVERSE", errcheck=True
            )
            tiles.append(
                {
                    "cell": [ix, iy],
                    "geometry_m": json.loads(shapely.to_geojson(cell)),
                    "target": {"lon_deg": float(lon), "lat_deg": float(lat)},
                }
            )
    return tiles


def compile_geo_mosaic(document, source, scene, specification):
    spec = GeoMosaicSpec.model_validate(specification)
    mission = spec.mission
    if spec.mission.orders:
        raise ValueError("dynamic orders require plain geographic mission")
    base = compile_geo_mission(document, source, scene, mission)
    cfg = copy.deepcopy(base["configuration"])
    definition = cfg["scenario"]["definition"]
    life = definition["lifecycle"]
    parents = {a["id"]: a for a in life["areas_of_interest"]}
    parent_targets = {r["target"]["id"] for r in base["mapping"]}
    definition["acquisition_targets"] = [
        t for t in definition["acquisition_targets"] if t["id"] not in parent_targets
    ]
    target_ids = {t["id"] for t in definition["acquisition_targets"]}
    life["requests"], life["jobs"] = [], []
    actions = [a for a in cfg["task"]["actions"] if a["kind"] == "cancel_actor"]
    mapping, groups = [], []
    camera = mission.cameras[0]

    def action(actor, kind, ref, **fields):
        command = {"actor_id": actor, "kind": kind, **fields}
        key = "mact-" + digest({"ref": ref, "command": command})[:24]
        command["command_id"] = key
        actions.append(
            {
                "id": key,
                "role": actor,
                "kind": "submit",
                "request_ref": ref,
                "commands": [command],
            }
        )

    for parent in base["mapping"]:
        area = AreaOfInterest.model_validate(parents[parent["aoi_id"]])
        tiles = partition_area(
            area, float(spec.tile_edge_m), spec.max_tiles - len(mapping)
        )
        if len(mapping) + len(tiles) > mission.max_requests:
            raise ValueError("mosaic acquisitions exceed mission request budget")
        stem = (
            "gm-"
            + digest({"parent": parent, "specification": spec.model_dump(mode="json")})[
                :24
            ]
        )
        final, job = stem + "-final", stem + "-job"
        group = mosaic_id(area.id, final)
        raws, requests = [], []
        for index, tile in enumerate(tiles):
            tid = f"{stem}-tile-{index}"
            rid, raw, target_id = tid + "-request", tid + "-raw", tid + "-target"
            target = {
                "id": target_id,
                **tile["target"],
                "alt_m": 0.0,
                "available_from_sec": float(mission.release_sec),
                "available_until_sec": float(mission.deadline_sec),
            }
            if target_id in target_ids:
                raise ValueError("mosaic target ID collision")
            target_ids.add(target_id)
            definition["acquisition_targets"].append(target)
            template = base["configuration"]["scenario"]["definition"]["lifecycle"][
                "requests"
            ][len(groups)]
            life["requests"].append(
                {
                    **template,
                    "id": rid,
                    "target_id": target_id,
                    "raw_product_id": raw,
                    "delivery_product_id": final,
                }
            )
            raws.append(raw)
            requests.append(rid)
            mapping.append(
                {
                    **parent,
                    "request_id": rid,
                    "target": target,
                    "mosaic_id": group,
                    "tile_index": index,
                    "tile_cell": tile["cell"],
                    "tile_geometry_m": tile["geometry_m"],
                }
            )
            action(
                camera,
                "slew",
                rid,
                duration_sec=mission.slew_sec,
                slew={"frame": "GCRS", "target_id": target_id},
            )
            action(
                camera,
                "imaging",
                rid,
                duration_sec=mission.acquisition_sec,
                request_id=rid,
            )
        life["jobs"].append(
            {
                "id": job,
                "inputs": raws,
                "outputs": [{"id": final, "size_bits": mission.final_size_bits}],
                "work_sec": float(mission.processing_sec),
                "workspace_bits": mission.workspace_bits,
                "power_w": float(mission.processing_power_w),
            }
        )
        action(
            camera,
            "transform",
            requests[0],
            duration_sec=float(mission.processing_sec + 1),
            job_id=job,
        )
        if mission.gateways:
            for gateway in mission.gateways:
                action(
                    camera,
                    "relay",
                    requests[0],
                    duration_sec=mission.transfer_sec,
                    product_id=final,
                    destination_id=gateway,
                    relay={
                        "ttl_sec": float(mission.deadline_sec - mission.release_sec)
                    },
                )
                action(
                    gateway,
                    "downlink",
                    requests[0],
                    duration_sec=mission.transfer_sec,
                    product_id=final,
                    destination_id=mission.destination,
                )
        else:
            action(
                camera,
                "downlink",
                requests[0],
                duration_sec=mission.transfer_sec,
                product_id=final,
                destination_id=mission.destination,
            )
        groups.append(
            {
                "id": group,
                "aoi_id": area.id,
                "request_ids": requests,
                "delivery_product_id": final,
                "job_id": job,
                "tiles": len(tiles),
            }
        )
    if len(actions) > 1023:
        raise ValueError("mosaic action catalogue exceeds native budget")
    cfg["task"] = TaskSpec.model_validate(
        {
            **cfg["task"],
            "id": "geo-mosaic",
            "actions": actions,
            "max_actions": len(actions) + 1,
        }
    ).model_dump(mode="json", by_alias=True)
    cfg["campaign"]["phases"][0]["goal"]["conditions"][0]["request_ids"] = [
        r["request_id"] for r in mapping
    ]
    cfg["scenario"]["metadata"]["geodata_mosaic"] = {
        "schema": "space-env.geodata-mosaic-lineage/1",
        "groups": groups,
    }
    AgentCampaignSession(cfg)
    body = {
        "schema": "space-env.geodata-mosaic/1",
        "configuration": cfg,
        "mapping": mapping,
        "groups": groups,
        "specification": spec.model_dump(mode="json"),
        "data_sources": base["data_sources"],
        "inputs": {
            "geojson": base["inputs"]["geojson"],
            "source": base["inputs"]["source"],
            "scene": base["inputs"]["scene"],
            "specification": spec.model_dump(mode="json"),
        },
        "public_contract": {
            "minimum_completed_requests": len(mapping),
            "mosaic_count": len(groups),
        },
        "public_brief": f"Acquire {len(mapping)} tile targets for {len(groups)} geographic mosaics; process each complete input set locally and deliver the shared product by t={mission.deadline_sec}s. Native union must cover {mission.min_fraction} of each ORIGINAL AOI. A grid cell or target is not proof of coverage. Source: {base['inputs']['source']['attribution']}; {base['inputs']['source']['license_url']}.",
        "scope": "Fixed caller assets, one camera per compilation, bounded clipped LAEA tiling and native multi-input metadata processing. No raw migration, automatic gap reacquisition, image stitching, orbital redesign or feasibility guarantee.",
    }
    if mission.quality is not None:
        body["public_contract"]["quality"] = mission.quality.model_dump(mode="json")
        body["public_brief"] += (
            " Usable union must satisfy the declared quality criterion: "
            + canonical_json(body["public_contract"]["quality"])
        )
    return {**body, "sha256": digest(body)}


def verify_geo_mosaic(case):
    if not isinstance(case, dict) or case.get("sha256") != digest(
        {k: v for k, v in case.items() if k != "sha256"}
    ):
        raise ValueError("mosaic case seal mismatch")
    i = case["inputs"]
    if (
        compile_geo_mosaic(i["geojson"], i["source"], i["scene"], i["specification"])
        != case
    ):
        raise ValueError("mosaic compile replay mismatch")
    return {
        "valid": True,
        "mosaics": len(case["groups"]),
        "acquisitions": len(case["mapping"]),
    }


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("geojson", "source", "scene", "spec", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("choose a new output")
    values = {}
    for key in ("geojson", "source", "scene", "spec"):
        path = getattr(args, key)
        if path.stat().st_size > 16 * 1024 * 1024:
            parser.error("input exceeds 16 MiB")
        values[key] = json.loads(path.read_text())
    result = compile_geo_mosaic(
        values["geojson"], values["source"], values["scene"], values["spec"]
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(args.output, canonical_json(result))
    print(
        canonical_json(
            {
                "mosaics": len(result["groups"]),
                "acquisitions": len(result["mapping"]),
                "sha256": result["sha256"],
            }
        )
    )


if __name__ == "__main__":
    main()
