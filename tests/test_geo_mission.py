"""Geographic compiler invariants, native delivery and source-aware data export."""

import copy
import json

import pytest

from examples.modeling.geodata_mission_study import inputs
from space_env.industrial.workbench import save_mission, verify_mission
from space_env.integrations.geodata import mission_data_sources
from space_env.reference.area_coverage import AreaOfInterest, domain
from space_env.simulation.snapshot import canonical_json, digest
from space_env.tasks.geodata_mission import (
    compile_geo_mission,
    run_geo_mission,
    verify_geo_mission,
)


@pytest.fixture(scope="module")
def case():
    return compile_geo_mission(*inputs())


def test_fixed_assets_and_actual_interior_point(case):
    import shapely

    doc, source, scene, spec = inputs()
    before = copy.deepcopy(scene)
    result = compile_geo_mission(doc, source, scene, spec)
    assert scene == before
    definition = result["configuration"]["scenario"]["definition"]
    for key in ("orbits", "spacecraft_bus", "acquisition_sensors", "operations"):
        assert definition[key] == scene["definition"][key]
    area = AreaOfInterest.model_validate(
        definition["lifecycle"]["areas_of_interest"][0]
    )
    polygon, transform = domain(area)
    target = result["mapping"][0]["target"]
    assert polygon.contains(
        shapely.Point(*transform.transform(target["lon_deg"], target["lat_deg"]))
    )
    assert verify_geo_mission(case)["valid"]
    assert verify_geo_mission(json.loads(canonical_json(case)))["valid"]


def test_point_is_not_placed_in_polygon_hole():
    import shapely

    doc, source, scene, spec = inputs()
    shell = doc["features"][0]["geometry"]["coordinates"][0]
    x = sum(p[0] for p in shell[:4]) / 4
    y = sum(p[1] for p in shell[:4]) / 4
    doc["features"][0]["geometry"]["coordinates"].append(
        [
            [x - 0.001, y - 0.001],
            [x + 0.001, y - 0.001],
            [x + 0.001, y + 0.001],
            [x - 0.001, y + 0.001],
            [x - 0.001, y - 0.001],
        ]
    )
    case = compile_geo_mission(doc, source, scene, spec)
    a = case["configuration"]["scenario"]["definition"]["lifecycle"][
        "areas_of_interest"
    ][0]
    poly, t = domain(AreaOfInterest.model_validate(a))
    target = case["mapping"][0]["target"]
    assert poly.contains(
        shapely.Point(*t.transform(target["lon_deg"], target["lat_deg"]))
    )


@pytest.mark.parametrize(
    "change",
    ["requests", "camera", "sensor", "station", "deadline", "filter", "budget", "link"],
)
def test_invalid_contracts_and_no_silent_erasure(change):
    doc, source, scene, spec = inputs()
    if change == "requests":
        scene["definition"]["lifecycle"]["requests"] = [{"id": "existing"}]
    elif change == "camera":
        spec["cameras"] = ["unknown"]
    elif change == "sensor":
        scene["definition"]["lifecycle"]["payloads"]["a"]["footprint"] = None
    elif change == "station":
        spec["destination"] = "unknown"
    elif change == "deadline":
        spec["deadline_sec"] = 21.0
    elif change == "filter":
        spec["tag_filter"] = {"landuse": ["forest"]}
    elif change == "budget":
        spec["max_requests"] = 1
        f = copy.deepcopy(doc["features"][0])
        f["id"] = "second"
        doc["features"].append(f)
    else:
        spec["gateways"] = ["b"]
        scene["definition"]["operations"]["dtn_network"]["links"] = []
    with pytest.raises(ValueError):
        compile_geo_mission(doc, source, scene, spec)


def test_resealed_relocated_target_is_not_the_compiled_mission(case):
    changed = copy.deepcopy(case)
    changed["configuration"]["scenario"]["definition"]["acquisition_targets"][0][
        "lat_deg"
    ] += 20.0
    changed["sha256"] = digest({k: v for k, v in changed.items() if k != "sha256"})
    with pytest.raises(ValueError, match="compile replay"):
        verify_geo_mission(changed)


@pytest.fixture(scope="module")
def reachable(case):
    return run_geo_mission(case)


def test_native_data_sources_survive_training_and_bundle(reachable, tmp_path):
    assert reachable["metrics"]["success"]
    output = tmp_path / "mission"
    save_mission(reachable, output)
    assert verify_mission(output)["valid"]
    notice = json.loads((output / "data-sources.json").read_text())
    for format in ("rl", "sft"):
        row = json.loads((output / (format + ".jsonl")).read_text())
        assert row["data_sources"] == notice
        assert "synthetic" in canonical_json(notice)
        assert "configuration" not in row
    # Rehashed notices cannot override notices derived from the native scenario.
    fake = copy.deepcopy(notice)
    fake["sources"][0]["license_id"] = "invented"
    (output / "data-sources.json").write_text(canonical_json(fake))
    manifest = json.loads((output / "manifest.json").read_text())
    manifest["files"]["data-sources.json"] = digest(fake)
    manifest["sha256"] = digest({k: v for k, v in manifest.items() if k != "sha256"})
    (output / "manifest.json").write_text(canonical_json(manifest))
    with pytest.raises(ValueError, match="notices"):
        verify_mission(output)


def test_missing_imported_notices_rejected(case):
    cfg = copy.deepcopy(case["configuration"])
    cfg["scenario"]["definition"]["lifecycle"]["areas_of_interest"][0]["source"] = (
        "removed"
    )
    with pytest.raises(ValueError, match="lost"):
        mission_data_sources(cfg)


def test_notices_survive_manual_attachment_without_builder_flag(case):
    cfg = copy.deepcopy(case["configuration"])
    cfg["scenario"]["metadata"].pop("geodata_mission")
    assert mission_data_sources(cfg) == case["data_sources"]


def test_rejected_scripted_decision_fails_fast(case, monkeypatch):
    from space_env.industrial import allocation

    calls = []

    def invalid(view):
        calls.append(view["revision"])
        return {"action": {"choices": {"@central": ["unknown"]}, "advance_sec": 1.0}}

    monkeypatch.setattr(allocation, "allocation_decision", invalid)
    with pytest.raises(RuntimeError, match="decision rejected"):
        run_geo_mission(case)
    assert calls == [0]


def test_semantic_selection_and_declared_processing_cost():
    doc, source, scene, spec = inputs()
    other = copy.deepcopy(doc["features"][0])
    other["id"] = "forest"
    other["properties"]["landuse"] = "forest"
    doc["features"].append(other)
    spec["processing_power_w"] = 8.0
    case = compile_geo_mission(doc, source, scene, spec)
    assert case["selection"]["omitted_parts"] == 1
    assert case["selection"]["selected_parts"] == 1
    assert (
        case["configuration"]["scenario"]["definition"]["lifecycle"]["jobs"][0][
            "power_w"
        ]
        == 8.0
    )


@pytest.mark.parametrize("profile", ["far-side", "too-large"])
def test_unreachable_or_insufficient_coverage_stays_unsuccessful(profile):
    record, evaluation = run_geo_mission(
        compile_geo_mission(*inputs(profile)), include_evaluation=True
    )
    assert record["metrics"]["success"] is False
    assert not record["call_budget_exhausted"]
    if profile == "too-large":
        assert any(
            r.get("reason") == "coverage_requirement"
            for r in evaluation["requests"].values()
        )
