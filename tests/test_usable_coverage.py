"""Public immutable quality evidence, geometric separation and ACK boundaries."""

import copy
import json

import pytest
import shapely

from space_env.industrial.coverage import coverage_from_local
from space_env.simulation.snapshot import digest
from tests.test_public_coverage import local_fixture

QUALITY = {"kind": "optical", "min_sun_elevation_deg": 5.0, "max_gsd_m": 10.0}


def fixture():
    local = local_fixture()
    local[0]["requests"][0]["quality"] = QUALITY.copy()
    raw = local[0]["artifacts"][0]
    c = raw["area_coverage"]["aoi"]
    e = {
        "aoi_id": "aoi",
        "aoi_sha256": c["aoi_sha256"],
        "raw_id": "raw",
        "actor": "camera",
        "time_sec": 1.0,
        "kind": "optical",
        "cloud_state": "clear",
        "applicable": True,
        "min_sampled_sun_elevation_deg": 5.0,
        "gsd_m": 10.0,
        "geometry": copy.deepcopy(c["geometry"]),
    }
    raw["quality_evidence"] = [{"id": digest(e), **e}]
    return local


def seal(row):
    row["id"] = digest({k: v for k, v in row.items() if k != "id"})


def observe(local, now=3.0):
    return coverage_from_local(local, {"r"}, now)["requests"]["r"]


def test_geometric_and_usable_preserved_without_mutating_inputs():
    local = fixture()
    original = copy.deepcopy(local)
    r = observe(local)
    assert all(r["usable"]["criterion"][k] == v for k, v in QUALITY.items())
    assert r["usable"]["acquired"]["fraction"] == r["acquired"]["fraction"]
    assert r["usable"]["acquired"]["qualifying_records"] == 1
    assert not r["usable"]["delivered"]["has_evidence"]
    assert local == original


@pytest.mark.parametrize(
    "field,value",
    [
        ("cloud_state", "cloud"),
        ("cloud_state", "unknown"),
        ("gsd_m", 10.01),
        ("min_sampled_sun_elevation_deg", 4.99),
        ("applicable", False),
        ("kind", "sar"),
    ],
)
def test_unqualified_evidence_earns_no_usable_credit(field, value):
    local = fixture()
    row = local[0]["artifacts"][0]["quality_evidence"][0]
    row[field] = value
    seal(row)
    r = observe(local)
    assert r["acquired"]["fraction"] > 0.49
    assert r["usable"]["acquired"]["fraction"] == 0
    assert r["usable"]["acquired"]["has_evidence"]
    assert r["usable"]["acquired"]["remaining_area_m2"] == r["aoi_area_m2"]


def test_absent_quality_model_evidence_does_not_imply_clear():
    local = fixture()
    local[0]["artifacts"][0].pop("quality_evidence")
    r = observe(local)
    assert r["acquired"]["fraction"] > 0
    assert r["usable"]["acquired"]["fraction"] == 0
    assert not r["usable"]["acquired"]["has_evidence"]


@pytest.mark.parametrize(
    "ack,destination,usable",
    [(False, "Ground", False), (True, "Other", False), (True, "Ground", True)],
)
def test_destination_ack_is_still_required(ack, destination, usable):
    local = fixture()
    local[0]["artifacts"][0]["status"] = "delivered"
    local[0]["inventory"][0].update(acknowledged=ack, destination=destination)
    assert observe(local)["usable"]["delivered"]["has_evidence"] == usable


def test_delivered_cloudy_geometry_stays_unusable():
    local = fixture()
    local[0]["artifacts"][0]["status"] = "delivered"
    local[0]["inventory"][0]["acknowledged"] = True
    row = local[0]["artifacts"][0]["quality_evidence"][0]
    row["cloud_state"] = "cloud"
    seal(row)
    r = observe(local)
    assert r["delivered"]["fraction"] > 0.49
    assert r["usable"]["delivered"]["fraction"] == 0


def test_quality_geometry_clipped_to_its_product_and_area():
    local = fixture()
    row = local[0]["artifacts"][0]["quality_evidence"][0]
    row["geometry"] = json.loads(shapely.to_geojson(shapely.box(-1e5, -1e5, 1e5, 1e5)))
    seal(row)
    r = observe(local)
    assert r["usable"]["acquired"]["fraction"] == r["acquired"]["fraction"]


def test_duplicate_processed_lineage_not_double_counted():
    local = fixture()
    raw = local[0]["artifacts"][0]
    final = copy.deepcopy(raw)
    raw["status"] = "transformed_in"
    final.update(id="final", created_sec=3.0)
    local[0]["artifacts"].append(final)
    r = observe(local)
    q = r["usable"]["acquired"]
    assert q["fraction"] == r["acquired"]["fraction"]
    assert q["evidence_records"] == q["qualifying_records"] == 1
    assert q["sample_count"] == 3


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", "bad"),
        ("time_sec", 4.0),
        ("time_sec", -1.0),
        ("actor", "other"),
        ("raw_id", "foreign"),
        ("aoi_sha256", "0" * 64),
    ],
)
def test_mismatched_or_future_quality_evidence_fails_closed(field, value):
    local = fixture()
    row = local[0]["artifacts"][0]["quality_evidence"][0]
    row[field] = value
    if field != "id":
        seal(row)
    with pytest.raises(ValueError):
        observe(local)


def test_unreleased_or_unmaterialized_quality_is_not_visible():
    local = fixture()
    assert not observe(local, 1.0)["usable"]["acquired"]["has_evidence"]
    local[0]["requests"][0]["release_sec"] = 4.0
    assert not coverage_from_local(local, {"r"}, 3.0)["requests"]


def test_sar_uses_declared_resolution_and_not_cloud_state():
    local = fixture()
    local[0]["requests"][0]["quality"] = {
        "kind": "sar",
        "max_ground_range_resolution_m": 2.0,
        "max_azimuth_resolution_m": 3.0,
    }
    row = local[0]["artifacts"][0]["quality_evidence"][0]
    row.update(
        kind="sar",
        cloud_state="not_applicable",
        ground_range_resolution_m=2.0,
        azimuth_resolution_m=3.0,
    )
    seal(row)
    assert observe(local)["usable"]["acquired"]["fraction"] > 0.49
    row["azimuth_resolution_m"] = 3.1
    seal(row)
    assert observe(local)["usable"]["acquired"]["fraction"] == 0


def test_shared_mosaic_rejects_mixed_quality_criteria():
    local = fixture()
    second = copy.deepcopy(local[0]["requests"][0])
    second.update(id="r2", quality=None)
    local[0]["requests"].append(second)
    local[0]["artifacts"][0]["request_ids"].append("r2")
    with pytest.raises(ValueError, match="identical quality"):
        coverage_from_local(local, {"r", "r2"}, 3.0)


def test_legacy_without_quality_has_no_usable_layer():
    assert "usable" not in observe(local_fixture())
