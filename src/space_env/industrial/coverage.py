"""Causal geometric evidence from public local lifecycle observations only."""

import copy
import json

from space_env.reference.area_coverage import AreaOfInterest, domain, merge_coverage
from space_env.reference.payload_quality import (
    QualityRequirement,
    _evidence_index,
    evidence_qualifies,
)
from space_env.simulation.snapshot import digest


def coverage_observation(runtime, observation):
    """Central ideal-local bridge; no truth/report, forecasts or partial captures."""
    native = observation["native"]
    visible = {e["id"] for e in native["entities"] if e["kind"] == "request"}
    actors = [e["id"] for e in native["entities"] if e["kind"] == "actor"]
    local = [
        {
            **runtime.observe(a)["actors"][a].get("lifecycle", {}),
            "inventory": runtime.inventory(a)["products"],
        }
        for a in actors
    ]
    return coverage_from_local(local, visible, native["time_sec"])


def coverage_from_local(local, visible, now):
    """Project already public observations, retaining native AOI/source bindings."""
    requests, areas, artifacts, inventory = {}, {}, {}, {}
    for view in local:
        for r in view.get("requests", []):
            if r["id"] in visible and r["release_sec"] <= now and r.get("coverage"):
                requests[r["id"]] = r
        for key, area in view.get("areas_of_interest", {}).items():
            if key in areas and areas[key] != area:
                raise ValueError("incompatible public AOI declarations")
            areas[key] = area
        for product in view.get("artifacts", []):
            if product.get("created_sec", now + 1) <= now:
                artifacts[product["id"]] = product
        for product in view.get("inventory", []):
            inventory[product["id"]] = product
    result = {}
    for rid, request in sorted(requests.items()):
        name = request["coverage"]["aoi_id"]
        area = AreaOfInterest.model_validate(areas[name])
        polygon, _ = domain(area)
        fingerprint = digest(area.model_dump(mode="json"))
        products = []
        for p in artifacts.values():
            row = p.get("area_coverage", {}).get(name)
            if rid not in p.get("request_ids", []) or row is None:
                continue
            if row["aoi_sha256"] != fingerprint or row["aoi_id"] != name:
                raise ValueError("coverage does not match public AOI")
            if any(s["end_sec"] > now for s in row.get("sources", {}).values()):
                raise ValueError("coverage source is in the future")
            products.append(p)

        def union(selected, *, name=name, polygon=polygon):
            return _summarize(
                [p["area_coverage"][name] for p in selected],
                name,
                polygon,
                [p["id"] for p in selected],
            )

        acquired = union(products)
        # Only acknowledged destination-bound artifacts are delivered evidence.
        acknowledged = [
            p
            for p in products
            if p["status"] == "delivered"
            and inventory.get(p["id"], {}).get("destination")
            == request["destination_id"]
            and inventory.get(p["id"], {}).get("acknowledged") is True
        ]
        delivered = union(acknowledged)
        result[rid] = {
            "aoi_id": name,
            "aoi_sha256": fingerprint,
            "aoi_area_m2": float(polygon.area),
            "required_fraction": request["coverage"]["min_fraction"],
            "acquired": acquired,
            "delivered": delivered,
        }
        if request.get("quality") is not None:
            criterion = QualityRequirement.model_validate(request["quality"])
            result[rid]["usable"] = {
                "criterion": criterion.model_dump(mode="json"),
                "acquired": usable_summary(products, criterion, area, now),
                "delivered": usable_summary(acknowledged, criterion, area, now),
            }
    grouped = {}
    for rid, request in requests.items():
        grouped.setdefault(
            (request["coverage"]["aoi_id"], request["delivery_product_id"]), []
        ).append(rid)
    groups = {}
    for (name, final), ids in sorted(grouped.items()):
        if len(ids) < 2:
            continue
        ids = sorted(ids)
        polygon, _ = domain(AreaOfInterest.model_validate(areas[name]))
        template = result[ids[0]]
        group = {
            k: copy.deepcopy(template[k])
            for k in ("aoi_id", "aoi_sha256", "aoi_area_m2")
        }
        for kind in ("acquired", "delivered"):
            parts = [
                result[rid][kind] for rid in ids if result[rid][kind]["has_evidence"]
            ]
            rows = [
                {
                    **group,
                    "geometry": v["geometry_m"],
                    "sources": v["sources"],
                    "sample_count": v["sample_count"],
                }
                for v in parts
            ]
            group[kind] = _summarize(
                rows,
                name,
                polygon,
                sorted({p for v in parts for p in v["product_ids"]}),
            )
        group.update(
            request_ids=ids,
            delivery_product_id=final,
            required_fraction=max(result[rid]["required_fraction"] for rid in ids),
            fulfilled=all(requests[rid]["status"] == "completed" for rid in ids),
        )
        quality = [result[rid].get("usable") for rid in ids]
        if any(q is not None for q in quality):
            criterion = next(q["criterion"] for q in quality if q is not None)
            if any(q is None or q["criterion"] != criterion for q in quality):
                raise ValueError("shared mosaic requires identical quality criteria")
            group["usable"] = {"criterion": criterion}
            for kind in ("acquired", "delivered"):
                group["usable"][kind] = merge_summaries(
                    [q[kind] for q in quality], group, polygon
                )
        groups[coverage_group_id(name, final)] = group
    return {
        "schema": "space-env.public-coverage/1",
        "at_sec": now,
        "requests": result,
        "groups": groups,
        "scope": "Materialized sampled footprint unions clipped to each AOI in its native LAEA metres. Acquired is historical evidence, including consumed/discarded products; delivered requires destination ACK. Geometry alone is not usable quality or request fulfilment. Optional usable layers filter immutable native evidence by the declared quality criterion; missing/unknown evidence earns no credit. Central ideal-local team knowledge, not delayed distributed telemetry.",
    }


def coverage_group_id(aoi_id, final):
    return "mosaic-" + digest({"aoi_id": aoi_id, "delivery_product_id": final})[:24]


def merge_summaries(parts, binding, polygon):
    """Union public layers; retain raw lineage, never sum overlapping area."""
    return _summarize(
        [
            {
                **binding,
                "geometry": p["geometry_m"],
                "sources": p["sources"],
                "sample_count": p["sample_count"],
            }
            for p in parts
            if p["has_evidence"]
        ],
        binding["aoi_id"],
        polygon,
        [pid for p in parts for pid in p["product_ids"]],
    )


def usable_summary(products, criterion, area, now):
    """Qualify immutable public per-product evidence before union/ACK aggregation."""
    import shapely

    polygon, _ = domain(area)
    fingerprint = digest(area.model_dump(mode="json"))
    rows, evidence, qualifying = [], {}, set()
    # Validate conflicting duplicate IDs even across transformed/relayed copies.
    _evidence_index(products, 100000)
    geometries, clipped = {}, {}
    for product in products:
        coverage = product["area_coverage"][area.id]
        eligible, eligible_ids = [], []
        for row in product.get("quality_evidence", []):
            if row["aoi_id"] != area.id:
                continue
            source = coverage.get("sources", {}).get(row["raw_id"])
            if (
                row["id"] != digest({k: v for k, v in row.items() if k != "id"})
                or row["aoi_sha256"] != fingerprint
                or source is None
                or row["actor"] != source["actor"]
                or not source.get("start_sec", 0.0)
                <= row["time_sec"]
                <= source["end_sec"]
                <= now
            ):
                raise ValueError("incompatible or future public quality evidence")
            evidence[row["id"]] = row
            if evidence_qualifies(criterion, row):
                if row["id"] not in geometries:
                    geometries[row["id"]] = shapely.from_geojson(
                        json.dumps(row["geometry"])
                    )
                eligible.append(geometries[row["id"]])
                eligible_ids.append(row["id"])
                qualifying.add(row["id"])
        serialized = json.dumps(coverage["geometry"], sort_keys=True)
        key = (serialized, tuple(eligible_ids))
        if key not in clipped:
            geometry = (
                shapely.union_all(eligible)
                .intersection(shapely.from_geojson(serialized))
                .intersection(polygon)
            )
            clipped[key] = json.loads(shapely.to_geojson(geometry))
        rows.append({**coverage, "geometry": clipped[key]})
    out = _summarize(rows, area.id, polygon, [p["id"] for p in products])
    out.update(
        has_evidence=bool(evidence),
        evidence_records=len(evidence),
        qualifying_records=len(qualifying),
    )
    return out


def _summarize(rows, name, polygon, product_ids):
    import shapely

    merged = merge_coverage(rows).get(name) if rows else None
    geometry = (
        shapely.from_geojson(json.dumps(merged["geometry"]))
        if merged
        else shapely.Polygon()
    )
    remaining = polygon if geometry.is_empty else polygon.difference(geometry)
    return {
        "has_evidence": bool(rows),
        "geometry_m": merged["geometry"]
        if merged
        else {"type": "Polygon", "coordinates": []},
        "covered_area_m2": float(geometry.area),
        "fraction": min(1.0, float(geometry.area / polygon.area)),
        "sample_count": merged["sample_count"] if merged else 0,
        "sources": copy.deepcopy(merged.get("sources", {})) if merged else {},
        "product_ids": sorted(set(product_ids)),
        "remaining_geometry_m": json.loads(shapely.to_geojson(remaining)),
        "remaining_area_m2": float(remaining.area),
    }
