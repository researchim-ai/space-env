"""Caller geographies to native requests, without relocating goals or assets."""

import copy
import json
from pathlib import Path

from pydantic import Field, model_serializer, model_validator

from space_env.integrations.geodata import import_geojson, mission_data_sources
from space_env.reference.acquisition import AcquisitionTarget
from space_env.reference.area_coverage import AreaOfInterest, domain
from space_env.reference.lifecycle import CustomerRequest, TransformationJob
from space_env.reference.payload_quality import QualityRequirement
from space_env.runtime.schema import FiniteScalar, StrictModel
from space_env.simulation.snapshot import atomic_write, canonical_json, digest
from space_env.tasks.schema import TaskSpec


class GeoOrder(StrictModel):
    feature_id: str = Field(min_length=1)
    part_index: int = Field(default=0, ge=0, strict=True)
    arrival_sec: FiniteScalar = Field(ge=0)
    priority: int = Field(ge=0, strict=True)
    cancel_sec: FiniteScalar | None = None
    reprioritize_sec: FiniteScalar | None = None
    new_priority: int | None = Field(default=None, ge=0, strict=True)


class GeoMissionSpec(StrictModel):
    orders: tuple[GeoOrder, ...] = Field(default=(), max_length=64)
    cameras: tuple[str, ...] = Field(min_length=1, max_length=4)
    gateways: tuple[str, ...] = Field(default=(), max_length=4)
    destination: str = Field(min_length=1, max_length=128)
    tag_filter: dict[str, tuple[str, ...]] = Field(default_factory=dict, max_length=16)
    release_sec: FiniteScalar = Field(default=0.0, ge=0)
    deadline_sec: FiniteScalar = Field(gt=0, le=259200)
    priority: int = Field(default=1, ge=0, strict=True)
    min_fraction: FiniteScalar = Field(default=0.95, gt=0, le=1)
    quality: QualityRequirement | None = None
    acquisition_sec: FiniteScalar = Field(default=2.0, gt=0, le=60)
    processing_sec: FiniteScalar = Field(default=2.0, gt=0, le=60)
    processing_power_w: FiniteScalar = Field(default=5.0, ge=0, le=100000)
    raw_size_bits: int = Field(default=1000000, gt=0, le=2**53, strict=True)
    final_size_bits: int = Field(default=500000, gt=0, le=2**53, strict=True)
    workspace_bits: int = Field(default=100000, ge=0, le=2**53, strict=True)
    slew_sec: FiniteScalar = Field(default=4.0, gt=0, le=60)
    transfer_sec: FiniteScalar = Field(default=6.0, gt=0, le=120)
    decision_sec: FiniteScalar = Field(default=1.0, ge=0.1, le=10)
    max_requests: int = Field(default=16, ge=1, le=64, strict=True)
    max_calls: int = Field(default=256, ge=1, le=512, strict=True)

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        # Preserve v1 case seals and IDs when quality was never requested.
        data = handler(self)
        if not self.orders:
            data.pop("orders", None)
        if self.quality is None:
            data.pop("quality", None)
        return data

    @model_validator(mode="after")
    def valid(self):
        for order in self.orders:
            if (order.reprioritize_sec is None) != (order.new_priority is None):
                raise ValueError("priority change requires both time and value")
            times = [
                order.arrival_sec,
                order.reprioritize_sec,
                order.cancel_sec,
                self.deadline_sec,
            ]
            times = [t for t in times if t is not None]
            if self.release_sec or times != sorted(set(times)):
                raise ValueError(
                    "dynamic orders require zero base release and strictly ordered times before deadline"
                )
        actors = (*self.cameras, *self.gateways)
        if len(set(actors)) != len(actors) or any(not a.strip() for a in actors):
            raise ValueError("distinct nonblank camera/gateway IDs required")
        if self.release_sec >= self.deadline_sec or not self.destination.strip():
            raise ValueError("ordered mission clock and destination required")
        if any(
            not k.strip()
            or not v
            or len(v) > 32
            or any(not s.strip() or len(s) > 1024 for s in v)
            for k, v in self.tag_filter.items()
        ):
            raise ValueError("bounded nonempty semantic filters required")
        return self


def compile_geo_mission(document, source, scene, specification):
    """Require an empty-demand scene; preserve all existing orbits/hardware.

    Representative target lies inside each polygon (not its hole or bbox).
    Native acquisition AND coverage, processing and delivery decide success.
    Multipart features create separate requests, not an aggregate coverage claim.
    """
    spec = GeoMissionSpec.model_validate(specification)
    base = copy.deepcopy(scene)
    result = copy.deepcopy(base)
    definition = result["definition"]
    life = definition.get("lifecycle")
    operations = definition.get("operations", {})
    if (
        result.get("backend") not in {"reference-spacecraft", "reference-dynamic"}
        or life is None
    ):
        raise ValueError("native spacecraft/dynamic scene with lifecycle required")
    if life.get("requests") or life.get("jobs") or operations.get("products"):
        raise ValueError(
            "provide empty demand/products; existing missions are never silently erased"
        )
    actors = set(result["actor_order"])
    if not {*spec.cameras, *spec.gateways} <= actors:
        raise ValueError("unknown camera/gateway")
    if spec.destination not in {s["name"] for s in operations["stations"]}:
        raise ValueError("unknown ground destination")
    if spec.deadline_sec > definition["horizon_sec"]:
        raise ValueError("deadline outside supplied scene horizon")
    for actor in spec.cameras:
        if not life.get("payloads", {}).get(actor, {}).get(
            "footprint"
        ) or actor not in definition.get("acquisition_sensors", {}):
            raise ValueError(
                "every eligible camera needs a native sensor and footprint"
            )
    if spec.gateways:
        links = {
            (r["source"], r["destination"])
            for r in operations.get("dtn_network", {}).get("links", [])
        }
        if not all((a, b) in links for a in spec.cameras for b in spec.gateways):
            raise ValueError(
                "declare existing camera-to-gateway links; topology is not fabricated"
            )
    bundle = import_geojson(document, source)
    selected = [
        r
        for r in bundle["areas"]
        if all(r["tags"].get(k) in v for k, v in spec.tag_filter.items())
    ]
    if not selected or len(selected) > spec.max_requests:
        raise ValueError(
            "semantic selection is empty or exceeds request budget; no silent truncation"
        )
    if len(life.get("areas_of_interest", [])) + len(selected) > 128:
        raise ValueError("native AOI budget exceeded")
    actions = []
    mapping = []
    existing_targets = {t["id"] for t in definition.get("acquisition_targets", [])}
    existing_areas = {a["id"] for a in life.get("areas_of_interest", [])}

    def action(actor, kind, rid, **fields):
        c = {"actor_id": actor, "kind": kind, **fields}
        key = "act-" + digest({"request": rid, "command": c})[:24]
        c["command_id"] = key
        actions.append(
            {
                "id": key,
                "role": actor,
                "kind": "submit",
                "request_ref": rid,
                "commands": [c],
            }
        )

    events = []
    orders = {(o.feature_id, o.part_index): o for o in spec.orders}
    if spec.orders and (
        len(orders) != len(spec.orders)
        or len(orders) != len(selected)
        or set(orders) != {(r["feature_id"], r["part_index"]) for r in selected}
    ):
        raise ValueError("orders must cover each selected feature part exactly once")
    life.setdefault("requests", [])
    life.setdefault("jobs", [])
    for row in selected:
        order = orders.get((row["feature_id"], row["part_index"]))
        aoi = AreaOfInterest.model_validate(row["aoi"])
        if aoi.id in existing_areas:
            raise ValueError("AOI ID collision")
        polygon, transform = domain(aoi)
        point = polygon.representative_point()
        lon, lat = transform.transform(
            point.x, point.y, direction="INVERSE", errcheck=True
        )
        stem = "geo-" + digest({"bundle": bundle["sha256"], "aoi": aoi.id})[:24]
        rid, target_id, raw, final, job = (
            stem + "-" + suffix
            for suffix in ("request", "target", "raw", "final", "job")
        )
        if target_id in existing_targets:
            raise ValueError("target ID collision")
        target = AcquisitionTarget(
            id=target_id,
            lat_deg=float(lat),
            lon_deg=float(lon),
            available_from_sec=float(spec.release_sec),
            available_until_sec=float(spec.deadline_sec),
        )
        request = CustomerRequest(
            id=rid,
            target_id=target_id,
            eligible_actors=spec.cameras,
            release_sec=order.arrival_sec if order else float(spec.release_sec),
            deadline_sec=float(spec.deadline_sec),
            priority=order.priority if order else spec.priority,
            acquisition_sec=float(spec.acquisition_sec),
            raw_product_id=raw,
            raw_size_bits=spec.raw_size_bits,
            delivery_product_id=final,
            destination_id=spec.destination,
            coverage={"aoi_id": aoi.id, "min_fraction": spec.min_fraction},
            quality=spec.quality,
        )
        work = TransformationJob(
            id=job,
            inputs=[raw],
            outputs=[{"id": final, "size_bits": spec.final_size_bits}],
            work_sec=float(spec.processing_sec),
            workspace_bits=spec.workspace_bits,
            power_w=float(spec.processing_power_w),
        )
        life.setdefault("areas_of_interest", []).append(aoi.model_dump(mode="json"))
        definition.setdefault("acquisition_targets", []).append(
            target.model_dump(mode="json")
        )
        req, job_spec = request.model_dump(mode="json"), work.model_dump(mode="json")
        if order and order.arrival_sec:
            events.append(
                {
                    "id": stem + "-arrival",
                    "at_sec": order.arrival_sec,
                    "type": "request_added",
                    "payload": {"request": req, "jobs": [job_spec]},
                }
            )
        else:
            life["requests"].append(req)
            life["jobs"].append(job_spec)
        if order and order.reprioritize_sec is not None:
            events.append(
                {
                    "id": stem + "-priority",
                    "at_sec": order.reprioritize_sec,
                    "type": "request_priority_changed",
                    "payload": {"request_id": rid, "priority": order.new_priority},
                }
            )
        if order and order.cancel_sec is not None:
            events.append(
                {
                    "id": stem + "-cancel",
                    "at_sec": order.cancel_sec,
                    "type": "request_cancelled",
                    "payload": {"request_id": rid},
                }
            )
        for actor in spec.cameras:
            action(
                actor,
                "slew",
                rid,
                duration_sec=spec.slew_sec,
                slew={"frame": "GCRS", "target_id": target_id},
            )
            action(
                actor, "imaging", rid, duration_sec=spec.acquisition_sec, request_id=rid
            )
            action(
                actor,
                "transform",
                rid,
                duration_sec=float(spec.processing_sec + 1.0),
                job_id=job,
            )
            if spec.gateways:
                for gateway in spec.gateways:
                    action(
                        actor,
                        "relay",
                        rid,
                        duration_sec=spec.transfer_sec,
                        product_id=final,
                        destination_id=gateway,
                        relay={"ttl_sec": float(spec.deadline_sec - spec.release_sec)},
                    )
            else:
                action(
                    actor,
                    "downlink",
                    rid,
                    duration_sec=spec.transfer_sec,
                    product_id=final,
                    destination_id=spec.destination,
                )
        for gateway in spec.gateways:
            action(
                gateway,
                "downlink",
                rid,
                duration_sec=spec.transfer_sec,
                product_id=final,
                destination_id=spec.destination,
            )
        mapping.append(
            {
                "aoi_id": aoi.id,
                "feature_id": row["feature_id"],
                "part_index": row["part_index"],
                "request_id": rid,
                "target": target.model_dump(mode="json"),
            }
        )
    for actor in result["actor_order"]:
        actions.append(
            {
                "id": "cancel-" + digest(actor)[:20],
                "role": actor,
                "kind": "cancel_actor",
                "actor": actor,
            }
        )
    if len(actions) > 1023:
        raise ValueError("native catalogue budget exceeded")
    lineage = {
        "schema": "space-env.geodata-mission-lineage/1",
        "geodata_bundle_sha256": bundle["sha256"],
        "source_document_sha256": bundle["source_document_sha256"],
        "base_scene_sha256": digest(base),
        "aoi_ids": [r["aoi_id"] for r in mapping],
    }
    result.setdefault("metadata", {})["geodata_mission"] = lineage
    result["lineage"] = (
        base.get("lineage", base["id"]) + "/geo-" + bundle["sha256"][:16]
    )
    task = TaskSpec.model_validate(
        {
            "id": "geo-mission",
            "roles": {
                a: {"actors": [a], "action_slots": 1} for a in result["actor_order"]
            },
            "actions": actions,
            "environment_events": sorted(events, key=lambda e: e["at_sec"]),
            "decision_sec": float(spec.decision_sec),
            "max_decision_sec": float(spec.decision_sec),
            "max_decisions": spec.max_calls,
            "max_entities": 4096,
            "max_relations": 16384,
            "max_actions": len(actions) + 1,
            "max_joint_actions": len(result["actor_order"]),
            "runtime_audit": "compact",
            "pointing_masks": True,
        }
    ).model_dump(mode="json", by_alias=True)
    configuration = {
        "scenario": result,
        "task": task,
        "seed": base.get("seed", 0),
        "publish_allocation": True,
        "campaign": {
            "id": "geo-delivery",
            "phases": [
                {
                    "id": "delivery",
                    "goal": {
                        "conditions": [
                            {
                                "id": "requested-products",
                                "kind": "delivery",
                                "waive_cancelled": bool(spec.orders),
                                "request_ids": [r["request_id"] for r in mapping],
                            }
                        ],
                        "deadline_sec": float(spec.deadline_sec),
                    },
                }
            ],
        },
    }
    from space_env.industrial.campaign import AgentCampaignSession

    AgentCampaignSession(
        configuration
    )  # Validate actual native contracts, not feasibility.
    notices = mission_data_sources(configuration)
    body = {
        "schema": "space-env.geodata-mission/1",
        "configuration": configuration,
        "mapping": mapping,
        "specification": spec.model_dump(mode="json"),
        "data_sources": notices,
        "inputs": {
            "geojson": json.loads(canonical_json(document)),
            "source": bundle["source"],
            "scene": base,
            "specification": spec.model_dump(mode="json"),
        },
        "selection": {
            "selected_parts": len(selected),
            "omitted_parts": len(bundle["areas"]) - len(selected),
            "tag_filter": spec.model_dump(mode="json")["tag_filter"],
        },
        "public_brief": f"Acquire, process and deliver {len(selected)} imported geographic areas before t={spec.deadline_sec}s, minimum coverage {spec.min_fraction}. Select eligible native commands; areas may be unreachable. Source: {bundle['source']['attribution']}; {bundle['source']['license_url']}. Terrain, GSD, clouds and revisit constraints are not inferred from map tags.",
        "public_contract": {"minimum_completed_requests": len(selected)},
        "scope": "fixed caller orbits/hardware, real input coordinates; point inside AOI is not proof of whole-area visibility or deliverability. Metadata-surrogate products, not rendered imagery. Imported data terms remain applicable.",
    }
    if spec.orders:
        body["public_brief"] = (
            f"Deliver all active orders by t={spec.deadline_sec}s. Replan on demand changes. Accepted cancellations waive delivery. Source: {bundle['source']['attribution']}, {bundle['source']['license_url']}."
        )
        body["public_contract"] = {
            "deliver_all_non_cancelled": True,
            "min_fraction": spec.min_fraction,
        }
    if spec.quality is not None:
        body["public_contract"]["quality"] = spec.quality.model_dump(mode="json")
        body["public_brief"] += (
            " Usable coverage must satisfy the declared sensor quality criterion: "
            + canonical_json(body["public_contract"]["quality"])
        )
    assert definition["orbits"] == base["definition"]["orbits"]
    return {**body, "sha256": digest(body)}


def verify_geo_mission(case):
    if not isinstance(case, dict) or case.get("sha256") != digest(
        {k: v for k, v in case.items() if k != "sha256"}
    ):
        raise ValueError("geodata mission seal mismatch")
    inputs = case["inputs"]
    if (
        compile_geo_mission(
            inputs["geojson"],
            inputs["source"],
            inputs["scene"],
            inputs["specification"],
        )
        != case
    ):
        raise ValueError("geodata mission compile replay mismatch")
    return {"valid": True, "requests": len(case["mapping"]), "sha256": case["sha256"]}


def run_geo_mission(case, *, include_evaluation=False, publish_coverage=True):
    from space_env.industrial.agent import IndustrialEpisode
    from space_env.industrial.allocation import allocation_decision
    from space_env.industrial.campaign import AgentCampaignSession

    if type(include_evaluation) is not bool:
        raise TypeError("boolean evaluation selector required")
    if type(publish_coverage) is not bool:
        raise TypeError("boolean coverage selector required")
    mosaic = (
        isinstance(case, dict) and case.get("schema") == "space-env.geodata-mosaic/1"
    )
    adaptive = (
        isinstance(case, dict) and case.get("schema") == "space-env.geodata-adaptive/1"
    )
    if adaptive:
        from space_env.industrial.adaptive_coverage import (
            AdaptiveCoverageSession,
            adaptive_policy,
        )
        from space_env.tasks.geodata_adaptive import verify_geo_adaptive

        if not publish_coverage:
            raise ValueError("adaptive control requires public coverage")
        verify_geo_adaptive(case)
    elif mosaic:
        from space_env.tasks.geodata_mosaic import verify_geo_mosaic

        verify_geo_mosaic(case)
    else:
        verify_geo_mission(case)
    spec = GeoMissionSpec.model_validate(
        case["specification"]["mission"]
        if mosaic or adaptive
        else case["specification"]
    )
    episode = IndustrialEpisode(
        AdaptiveCoverageSession(case["configuration"])
        if adaptive
        else AgentCampaignSession(
            {**case["configuration"], "publish_coverage": publish_coverage}
        ),
        max_calls=spec.max_calls,
        policy_origin="scripted_public",
        task_text=case["public_brief"],
    )
    while not episode.done:
        view = episode.observe()
        index = len(episode._events)
        response = episode.call(
            str(index),
            canonical_json(
                {
                    "expected_revision": view["revision"],
                    "idempotency_key": str(index),
                    "action": adaptive_policy(view)
                    if adaptive
                    else allocation_decision(view)["action"],
                }
            ),
        )
        if response.get("error"):
            # A scripted demonstration must not silently label a runtime or
            # sampling-budget failure as an infeasible geographic request.
            raise RuntimeError(
                "geographic teacher decision rejected; inspect native budgets/contracts"
            )
    record = episode.record()
    if not include_evaluation:
        return record
    # Trainer-only diagnostic, obtained AFTER all policy decisions are complete.
    runtime = (
        episode._session._runtime
        if adaptive
        else episode._session._native._session._runtime
    )
    native = runtime._backend.report()["lifecycle"]
    return record, {"requests": native["requests"], "artifacts": native["artifacts"]}


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("geojson", "source", "scene", "spec", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("choose a new output")
    inputs = {}
    for key in ("geojson", "source", "scene", "spec"):
        path = getattr(args, key)
        if path.stat().st_size > 16 * 1024 * 1024:
            parser.error("input exceeds 16 MiB")
        inputs[key] = json.loads(path.read_text())
    case = compile_geo_mission(
        inputs["geojson"], inputs["source"], inputs["scene"], inputs["spec"]
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(args.output, canonical_json(case))
    print(canonical_json({"requests": len(case["mapping"]), "sha256": case["sha256"]}))


if __name__ == "__main__":
    main()
