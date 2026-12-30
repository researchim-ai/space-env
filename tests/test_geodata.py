"""Offline geodata boundary, licence notices, topology and native coverage."""

import copy

import pytest

pytest.importorskip("shapely")
pytest.importorskip("pyproj")

from space_env.integrations.geodata import GeoSource, import_geojson, verify_geodata
from space_env.reference.area_coverage import AreaOfInterest, coverage_from_samples
from space_env.simulation.snapshot import digest


def source(provider="synthetic"):
    return {
        "provider": provider,
        "source_url": "urn:space-env:geodata-test"
        if provider == "synthetic"
        else "https://example.org/declared-osm-extract",
        "snapshot_utc": "2026-11-20T00:00:00Z",
        "license_id": "Apache-2.0" if provider == "synthetic" else "ODbL-1.0",
        "license_url": "https://www.apache.org/licenses/LICENSE-2.0"
        if provider == "synthetic"
        else "https://opendatacommons.org/licenses/odbl/1-0/",
        "attribution": "space-env synthetic fixture"
        if provider == "synthetic"
        else "© OpenStreetMap contributors",
    }


def polygon(x=10.0, y=45.0, d=0.01):
    return [[x, y], [x + d, y], [x + d, y + d], [x, y + d], [x, y]]


def document():
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "id": "synthetic-area-1",
                "properties": {"landuse": "industrial"},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [polygon(), polygon(10.002, 45.002, 0.001)],
                },
            }
        ],
    }


def test_holes_notices_owned_snapshot_and_native_coverage():
    value = document()
    before = copy.deepcopy(value)
    bundle = import_geojson(value, source())
    assert value == before and verify_geodata(bundle, value, source())["valid"]
    row = bundle["areas"][0]
    assert row["tags"]["landuse"] == "industrial"
    aoi = AreaOfInterest.model_validate(row["aoi"])
    assert len(aoi.holes) == 1 and aoi.source_status == "synthetic"
    assert "Apache-2.0" in aoi.source and bundle["source_document_sha256"] in aoi.source
    # Existing metric coverage kernel uses imported WGS84 shell, including hole clipping.
    result = coverage_from_samples(
        aoi, [{"status": "ok", "time_sec": 0.0, "shell": polygon()}]
    )
    assert result["fraction"] == pytest.approx(1.0)
    value["features"][0]["properties"]["landuse"] = "changed"
    assert row["tags"]["landuse"] == "industrial"


def test_declared_osm_metadata_and_stable_at_id_are_preserved():
    value = document()
    feature = value["features"][0]
    feature.pop("id")
    feature["properties"]["@id"] = "way/123"
    bundle = import_geojson(value, source("openstreetmap"))
    assert bundle["areas"][0]["feature_id"] == "way/123"
    assert bundle["areas"][0]["aoi"]["source_status"] == "published"
    assert "OpenStreetMap" in bundle["areas"][0]["aoi"]["source"]
    assert (
        "https://opendatacommons.org/licenses/odbl/1-0/"
        in bundle["areas"][0]["aoi"]["source"]
    )


def test_multipart_topology_and_antimeridian():
    value = document()
    value["features"][0]["geometry"] = {
        "type": "MultiPolygon",
        "coordinates": [[polygon()], [polygon(10.1)]],
    }
    bundle = import_geojson(value, source())
    assert [r["part_index"] for r in bundle["areas"]] == [0, 1]
    assert len({r["aoi"]["id"] for r in bundle["areas"]}) == 2
    value["features"][0]["geometry"]["coordinates"][1] = [polygon(10.005)]
    with pytest.raises(ValueError, match="multipart"):
        import_geojson(value, source())
    value["features"][0]["geometry"] = {
        "type": "Polygon",
        "coordinates": [
            [
                [179.99, 1.0],
                [-179.99, 1.0],
                [-179.99, 1.01],
                [179.99, 1.01],
                [179.99, 1.0],
            ]
        ],
    }
    assert import_geojson(value, source())["areas"][0]["projected_area_m2"] > 0


@pytest.mark.parametrize(
    "mutation",
    [
        "crs",
        "point",
        "unclosed",
        "self_crossing",
        "outside",
        "altitude",
        "duplicate_id",
        "missing_id",
        "bad_properties",
        "empty",
        "oversized",
    ],
)
def test_invalid_geojson_rejected_without_partial_results(mutation):
    value = document()
    f = value["features"][0]
    if mutation == "crs":
        value["crs"] = {"name": "EPSG:3857"}
    elif mutation == "point":
        f["geometry"] = {"type": "Point", "coordinates": [10.0, 45.0]}
    elif mutation == "unclosed":
        f["geometry"]["coordinates"][0].pop()
    elif mutation == "self_crossing":
        f["geometry"]["coordinates"] = [
            [[10.0, 45.0], [10.01, 45.01], [10.01, 45.0], [10.0, 45.01], [10.0, 45.0]]
        ]
    elif mutation == "outside":
        f["geometry"]["coordinates"][0][0][1] = 95.0
    elif mutation == "altitude":
        f["geometry"]["coordinates"][0][0].append(100.0)
    elif mutation == "duplicate_id":
        value["features"].append(copy.deepcopy(f))
    elif mutation == "missing_id":
        f.pop("id")
    elif mutation == "bad_properties":
        f["properties"] = []
    elif mutation == "empty":
        value["features"] = []
    else:
        value["features"] = [copy.deepcopy(f) for _ in range(257)]
    with pytest.raises((TypeError, ValueError)):
        import_geojson(value, source())


@pytest.mark.parametrize(
    "field,value",
    [
        ("license_id", "Apache-2.0"),
        ("license_url", "https://example.org/wrong"),
        ("attribution", "someone"),
        ("snapshot_utc", "2026-11-20"),
        ("source_url", "file:///tmp/a"),
    ],
)
def test_osm_provenance_contract(field, value):
    declared = source("openstreetmap")
    declared[field] = value
    with pytest.raises(ValueError):
        GeoSource.model_validate(declared)


def test_resealed_geodata_forgery_is_rejected_by_original_geometry():
    value = document()
    bundle = import_geojson(value, source())
    bundle["areas"][0]["projected_area_m2"] *= 2
    bundle["sha256"] = digest({k: v for k, v in bundle.items() if k != "sha256"})
    with pytest.raises(ValueError, match="replay"):
        verify_geodata(bundle, value, source())
