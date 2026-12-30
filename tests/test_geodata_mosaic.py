"""Tessellation, native multi-capture DAG, whole-parent credit and replay."""

import copy
import json

import pytest
import shapely

from examples.modeling.geographic_mosaic_study import inputs
from space_env.api.mission_workbench import WorkbenchRegistry
from space_env.industrial.agent import prepare_training
from space_env.industrial.workbench import MissionWorkbench, mission_report
from space_env.reference.area_coverage import AreaOfInterest, domain
from space_env.simulation.snapshot import canonical_json, digest
from space_env.tasks.geodata_mosaic import (
    compile_geo_mosaic,
    partition_area,
    verify_geo_mosaic,
)


@pytest.fixture(scope="module")
def case():
    return compile_geo_mosaic(*inputs())


def test_partition_preserves_holes_area_and_interior_targets():
    area = AreaOfInterest(
        id="hole",
        anchor_lon_deg=179.95,
        anchor_lat_deg=0.0,
        shell=(
            (179.95, 0.0),
            (-179.95, 0.0),
            (-179.95, 0.1),
            (179.95, 0.1),
            (179.95, 0.0),
        ),
        holes=(
            (
                (179.98, 0.02),
                (-179.98, 0.02),
                (-179.98, 0.08),
                (179.98, 0.08),
                (179.98, 0.02),
            ),
        ),
    )
    polygon, t = domain(area)
    tiles = partition_area(area, 5000.0, 32)
    geometries = [shapely.from_geojson(json.dumps(v["geometry_m"])) for v in tiles]
    union = shapely.union_all(geometries)
    assert polygon.symmetric_difference(union).area < polygon.area * 1e-12
    assert abs(sum(g.area for g in geometries) - polygon.area) < polygon.area * 1e-12
    for tile, g in zip(tiles, geometries, strict=True):
        target = tile["target"]
        assert g.contains(
            shapely.Point(*t.transform(target["lon_deg"], target["lat_deg"]))
        )


def test_fixed_assets_shared_final_and_original_aoi_requirement(case):
    _, _, scene, _ = inputs()
    d = case["configuration"]["scenario"]["definition"]
    assert len(case["mapping"]) == 4 and len(case["groups"]) == 1
    for key in ("orbits", "operations", "spacecraft_bus", "acquisition_sensors"):
        assert d[key] == scene["definition"][key]
    life = d["lifecycle"]
    job = life["jobs"][0]
    assert len(job["inputs"]) == 4 and len(life["jobs"]) == 1
    assert len({r["coverage"]["aoi_id"] for r in life["requests"]}) == 1
    assert {r["delivery_product_id"] for r in life["requests"]} == {
        job["outputs"][0]["id"]
    }
    assert {r["coverage"]["min_fraction"] for r in life["requests"]} == {0.95}
    assert verify_geo_mosaic(json.loads(canonical_json(case)))["valid"]


@pytest.mark.parametrize(
    "change", ["actors", "tile-budget", "request-budget", "grid-budget", "nan", "zero"]
)
def test_invalid_or_over_budget_compilation_is_not_truncated(change):
    doc, source, scene, spec = inputs()
    if change == "actors":
        spec["mission"]["cameras"] = ["a", "b"]
    elif change == "tile-budget":
        spec["max_tiles"] = 1
    elif change == "request-budget":
        spec["mission"]["max_requests"] = 1
    elif change == "grid-budget":
        spec["tile_edge_m"] = 100.0
    elif change == "nan":
        spec["tile_edge_m"] = float("nan")
    else:
        spec["tile_edge_m"] = 0.0
    before = copy.deepcopy(scene)
    with pytest.raises(ValueError):
        compile_geo_mosaic(doc, source, scene, spec)
    assert scene == before


def test_resealed_tile_relocation_is_rejected(case):
    bad = copy.deepcopy(case)
    bad["mapping"][0]["target"]["lon_deg"] += 1
    bad["sha256"] = digest({k: v for k, v in bad.items() if k != "sha256"})
    with pytest.raises(ValueError, match="replay"):
        verify_geo_mosaic(bad)


def test_api_mosaic_case_and_nested_inputs(case):
    registry = WorkbenchRegistry()
    for key, field, value in (
        ("case", "case", case),
        ("inputs", "inputs", case["inputs"]),
    ):
        status, v = registry.handle(
            "POST",
            "/api/mission-workflows/geographic",
            {"creation_key": key, field: value},
        )
        assert status == 201 and len(v["geography"]["regions"]) == 4
        group = next(iter(v["observation"]["coverage"]["groups"].values()))
        assert len(group["request_ids"]) == 4 and not group["fulfilled"]
        assert v["geography"]["regions"][0]["coverage"] == group


@pytest.fixture(scope="module")
def completed(case):
    w = MissionWorkbench.from_geographic_case(case)
    frames = []
    while True:
        v = w.observe()
        frames.append(v)
        if v["done"]:
            break
        response = w.baseline_step(v["observation"]["revision"])
        assert "error" not in response
    return w, frames


def test_multiple_real_captures_and_residual_progress(completed):
    w, frames = completed
    groups = [
        next(iter(f["observation"]["coverage"]["groups"].values())) for f in frames
    ]
    ratios = [g["acquired"]["fraction"] for g in groups]
    assert any(0 < x < 0.95 for x in ratios)
    assert groups[-1]["fulfilled"] and groups[-1]["delivered"]["fraction"] >= 0.95
    assert groups[0]["acquired"]["remaining_area_m2"] == groups[0]["aoi_area_m2"]
    assert (
        groups[-1]["acquired"]["remaining_area_m2"] < groups[-1]["aoi_area_m2"] * 0.05
    )
    assert len(groups[-1]["acquired"]["sources"]) == 4
    assert groups[-1]["acquired"]["sample_count"] == sum(
        s["sample_count"] for s in groups[-1]["acquired"]["sources"].values()
    )
    record = w.record()
    batch = prepare_training(record)
    assert batch["verified"]["success"] and "sft" in batch["rows"]
    assert mission_report(record)["completed_mosaics"] == 1


def test_future_group_hidden_until_release():
    doc, source, scene, spec = inputs()
    spec["mission"]["release_sec"] = 3.0
    case = compile_geo_mosaic(doc, source, scene, spec)
    w = MissionWorkbench.from_geographic_case(case)
    v = w.observe()
    assert (
        v["geography"]["regions"] == [] and v["observation"]["coverage"]["groups"] == {}
    )
    for g in case["groups"]:
        assert g["id"] not in canonical_json(v)
