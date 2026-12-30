"""Causal geometry, ACK boundary, lineage deduplication and replay integrity."""

import copy
import json

import pytest
import shapely

from examples.modeling.geodata_mission_study import inputs
from space_env.industrial.agent import prepare_training
from space_env.industrial.coverage import coverage_from_local
from space_env.industrial.workbench import (
    MissionWorkbench,
    mission_report,
    mission_timeline,
)
from space_env.reference.area_coverage import AreaOfInterest, domain
from space_env.simulation.snapshot import canonical_json, digest
from space_env.tasks.geodata_mission import compile_geo_mission


def local_fixture():
    a = AreaOfInterest(
        id="aoi",
        anchor_lon_deg=0.0,
        anchor_lat_deg=0.0,
        shell=((0.0, 0.0), (0.01, 0.0), (0.01, 0.01), (0.0, 0.01), (0.0, 0.0)),
    )
    polygon, _ = domain(a)
    x0, y0, x1, y1 = polygon.bounds
    part = polygon.intersection(shapely.box(x0 - 1, y0 - 1, (x0 + x1) / 2, y1 + 1))
    row = {
        "aoi_id": "aoi",
        "aoi_sha256": digest(a.model_dump(mode="json")),
        "aoi_area_m2": polygon.area,
        "covered_area_m2": part.area,
        "fraction": part.area / polygon.area,
        "sample_count": 3,
        "sources": {"raw": {"sample_count": 3, "actor": "camera", "end_sec": 2.0}},
        "geometry": json.loads(shapely.to_geojson(part)),
    }
    artifact = {
        "id": "raw",
        "request_ids": ["r"],
        "actor": "camera",
        "created_sec": 2.0,
        "status": "resident",
        "area_coverage": {"aoi": row},
    }
    return [
        {
            "requests": [
                {
                    "id": "r",
                    "release_sec": 0.0,
                    "coverage": {"aoi_id": "aoi", "min_fraction": 0.95},
                    "destination_id": "Ground",
                    "delivery_product_id": "final",
                    "status": "released",
                }
            ],
            "areas_of_interest": {"aoi": a.model_dump(mode="json")},
            "artifacts": [artifact],
            "inventory": [
                {"id": "raw", "destination": "Ground", "acknowledged": False}
            ],
        }
    ]


def test_before_materialization_and_release_no_evidence_or_future_ids():
    local = local_fixture()
    assert (
        coverage_from_local(local, {"r"}, 1.0)["requests"]["r"]["acquired"][
            "has_evidence"
        ]
        is False
    )
    local[0]["requests"][0]["release_sec"] = 4.0
    assert coverage_from_local(local, {"r"}, 3.0)["requests"] == {}
    assert coverage_from_local(local, set(), 5.0)["requests"] == {}


def test_union_not_sum_and_shared_source_samples_not_counted_twice():
    local = local_fixture()
    raw = local[0]["artifacts"][0]
    raw["status"] = "transformed_in"
    final = copy.deepcopy(raw)
    final.update(id="final", status="resident", created_sec=3.0)
    local[0]["artifacts"].append(final)
    before = copy.deepcopy(local)
    r = coverage_from_local(local, {"r"}, 4.0)["requests"]["r"]
    assert 0.49 < r["acquired"]["fraction"] < 0.51
    assert r["acquired"]["sample_count"] == 3
    assert r["acquired"]["product_ids"] == ["final", "raw"]
    assert not r["delivered"]["has_evidence"]
    assert local == before


@pytest.mark.parametrize(
    "ack,destination,delivered",
    [(False, "Ground", False), (True, "Wrong", False), (True, "Ground", True)],
)
def test_status_alone_is_not_destination_ack(ack, destination, delivered):
    local = local_fixture()
    local[0]["artifacts"][0]["status"] = "delivered"
    local[0]["inventory"][0].update(acknowledged=ack, destination=destination)
    r = coverage_from_local(local, {"r"}, 3.0)["requests"]["r"]
    assert r["delivered"]["has_evidence"] is delivered
    if delivered:
        assert r["delivered"]["fraction"] == r["acquired"]["fraction"]


@pytest.mark.parametrize("field", ["hash", "source"])
def test_incompatible_or_future_lineage_rejected(field):
    local = local_fixture()
    row = local[0]["artifacts"][0]["area_coverage"]["aoi"]
    if field == "hash":
        row["aoi_sha256"] = "wrong"
    else:
        row["sources"]["raw"]["end_sec"] = 4.0
    with pytest.raises(ValueError):
        coverage_from_local(local, {"r"}, 3.0)


@pytest.fixture(scope="module")
def completed():
    w = MissionWorkbench.from_geographic_case(compile_geo_mission(*inputs()))
    frames = []
    while True:
        v = w.observe()
        frames.append(v)
        if v["done"]:
            break
        w.baseline_step(v["observation"]["revision"])
    return w, frames


def test_live_native_coverage_precedes_delivery_and_reaches_training(completed):
    w, frames = completed
    first = frames[0]["geography"]["regions"][0]["coverage"]
    assert not first["acquired"]["has_evidence"]
    assert any(
        f["geography"]["regions"][0]["coverage"]["acquired"]["has_evidence"]
        and not f["geography"]["regions"][0]["coverage"]["delivered"]["has_evidence"]
        for f in frames
    )
    last = frames[-1]["geography"]["regions"][0]["coverage"]
    assert last["delivered"]["fraction"] >= last["required_fraction"]
    first_capture = next(
        f["geography"]["regions"][0]["coverage"]["acquired"]
        for f in frames
        if f["geography"]["regions"][0]["coverage"]["acquired"]["has_evidence"]
    )
    assert last["acquired"]["sample_count"] == first_capture["sample_count"]
    record = w.record()
    batch = prepare_training(record)
    assert batch["verified"]["valid"] and "sft" in batch["rows"]
    assert "space-env.public-coverage/1" in canonical_json(
        batch["rows"]["sft"]["messages"]
    )
    assert (
        mission_report(record)["coverage"] == mission_timeline(record)[-1]["coverage"]
    )


def test_resealed_public_coverage_forgery_rejected(completed):
    record = copy.deepcopy(completed[0].record())
    event = record["events"][0]
    view = event["response"]["observation"]["coverage"]
    next(iter(view["requests"].values()))["acquired"]["fraction"] = 1.0
    record["sha256"] = digest({k: v for k, v in record.items() if k != "sha256"})
    with pytest.raises(ValueError, match="replay"):
        prepare_training(record)


def test_legacy_agent_observation_does_not_publish_coverage():
    assert "coverage" not in MissionWorkbench({"max_calls": 1}).observe()["observation"]
