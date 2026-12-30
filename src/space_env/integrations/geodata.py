"""Offline WGS84 GeoJSON polygons to native coverage AOIs, with source notices.

No tile access, network, imagery or legal classification of downstream datasets.
Source/licence fields are caller declarations, not verification of data rights.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from pydantic import Field, model_validator

from space_env.reference.area_coverage import AreaOfInterest, domain, geometry_manifest
from space_env.runtime.schema import StrictModel
from space_env.simulation.snapshot import atomic_write, canonical_json, digest

TAGS = (
    "name",
    "landuse",
    "building",
    "natural",
    "water",
    "leisure",
    "man_made",
    "aeroway",
    "power",
    "industrial",
    "harbour",
)
MAX_BYTES = 16 * 1024 * 1024


class GeoSource(StrictModel):
    provider: Literal["openstreetmap", "synthetic", "other"]
    source_url: str = Field(min_length=1, max_length=2048)
    snapshot_utc: str = Field(min_length=1, max_length=64)
    license_id: str = Field(min_length=1, max_length=128)
    license_url: str = Field(min_length=1, max_length=2048)
    attribution: str = Field(min_length=1, max_length=2048)

    @model_validator(mode="after")
    def valid(self):
        for value in (self.source_url, self.license_id, self.attribution):
            if not value.strip():
                raise ValueError("nonblank source, licence and attribution required")
        timestamp = datetime.fromisoformat(self.snapshot_utc.replace("Z", "+00:00"))
        if timestamp.tzinfo is None or timestamp.utcoffset().total_seconds() != 0:
            raise ValueError("UTC snapshot timestamp required")
        url = urlparse(self.source_url)
        licence_url = urlparse(self.license_url)
        if licence_url.scheme not in {"https", "http"} or not licence_url.netloc:
            raise ValueError("HTTP(S) licence link required")
        if not (
            (url.scheme in {"https", "http"} and url.netloc)
            or (self.provider == "synthetic" and url.scheme == "urn" and url.path)
        ):
            raise ValueError("source requires HTTP(S) provenance URL or synthetic URN")
        if self.provider == "openstreetmap" and (
            self.license_id != "ODbL-1.0"
            or "openstreetmap" not in self.attribution.lower()
            or self.license_url != "https://opendatacommons.org/licenses/odbl/1-0/"
        ):
            raise ValueError(
                "OSM source requires ODbL-1.0 and OpenStreetMap attribution"
            )
        return self


def import_geojson(document, source):
    """Import ALL features or fail; Polygon/MultiPolygon only, no geometry repair.

    Every feature needs a stable id or properties['@id']. Multipart features
    become separate AOIs, with one common anchor and preserved part indices.
    """
    source = GeoSource.model_validate(source)
    serialized = canonical_json(document)
    if len(serialized.encode()) > MAX_BYTES:
        raise ValueError("GeoJSON exceeds 16 MiB budget")
    document = json.loads(serialized)  # Owned JSON snapshot; no caller references.
    if (
        not isinstance(document, dict)
        or document.get("type") != "FeatureCollection"
        or "crs" in document
    ):
        raise ValueError("WGS84 RFC7946 FeatureCollection without crs required")
    features = document.get("features")
    if not isinstance(features, list) or not 1 <= len(features) <= 256:
        raise ValueError("1..256 features required")
    input_hash = digest(document)
    areas = []
    ids = set()
    total_vertices = 0
    notice = {**source.model_dump(mode="json"), "source_document_sha256": input_hash}
    for feature in features:
        if (
            not isinstance(feature, dict)
            or feature.get("type") != "Feature"
            or "crs" in feature
        ):
            raise ValueError("GeoJSON Feature required")
        properties = feature.get("properties")
        if properties is None:
            properties = {}
        if not isinstance(properties, dict):
            raise TypeError("object properties required")
        identifier = feature.get("id", properties.get("@id"))
        if (
            type(identifier) not in (str, int)
            or not str(identifier).strip()
            or len(str(identifier)) > 128
        ):
            raise ValueError("stable bounded feature id or @id required")
        identifier = str(identifier)
        if identifier in ids:
            raise ValueError("duplicate feature identifier")
        ids.add(identifier)
        geometry = feature.get("geometry")
        if (
            not isinstance(geometry, dict)
            or "crs" in geometry
            or geometry.get("type") not in {"Polygon", "MultiPolygon"}
        ):
            raise ValueError(
                "Polygon/MultiPolygon required; points/lines need explicit modelling"
            )
        coordinates = geometry.get("coordinates")
        parts = [coordinates] if geometry["type"] == "Polygon" else coordinates
        if not isinstance(parts, list) or not 1 <= len(parts) <= 64:
            raise ValueError("bounded polygon parts required")
        tags = {}
        for key in TAGS:
            if key in properties:
                if not isinstance(properties[key], str) or len(properties[key]) > 1024:
                    raise ValueError("bounded string semantic tags required")
                tags[key] = properties[key]
        anchor = None
        polygons = []
        for part_index, rings in enumerate(parts):
            if (
                len(areas) >= 512
                or not isinstance(rings, list)
                or not 1 <= len(rings) <= 33
            ):
                raise ValueError("AOI or ring budget exceeded")
            for ring in rings:
                if not isinstance(ring, list) or not 4 <= len(ring) <= 2048:
                    raise ValueError("bounded explicitly closed ring required")
                total_vertices += len(ring)
                if total_vertices > 50000:
                    raise ValueError("total vertex budget exceeded")
                if any(not isinstance(p, list) or len(p) != 2 for p in ring):
                    raise ValueError("2D longitude/latitude coordinates required")
            if anchor is None:
                anchor = rings[0][0]
            aoi = AreaOfInterest(
                id="geo-"
                + digest({"source": notice, "feature": identifier, "part": part_index})[
                    :24
                ],
                anchor_lon_deg=anchor[0],
                anchor_lat_deg=anchor[1],
                shell=rings[0],
                holes=rings[1:],
                source_status="synthetic"
                if source.provider == "synthetic"
                else "published",
                source=canonical_json(
                    {**notice, "feature_id": identifier, "part_index": part_index}
                ),
            )
            polygon, _ = domain(
                aoi
            )  # Existing geodesic densification/LAEA/validity gates.
            polygons.append(polygon)
            areas.append(
                {
                    "feature_id": identifier,
                    "part_index": part_index,
                    "tags": dict(tags),
                    "aoi": aoi.model_dump(mode="json"),
                    "projected_area_m2": float(polygon.area),
                }
            )
        if len(polygons) > 1:
            import shapely

            if not shapely.MultiPolygon(polygons).is_valid:
                raise ValueError("multipart interiors overlap or topology is invalid")
    body = {
        "schema": "space-env.geodata-areas/1",
        "source": source.model_dump(mode="json"),
        "source_document_sha256": input_hash,
        "geometry_engine": geometry_manifest(),
        "areas": areas,
        "scope": "offline 2D WGS84 polygons as separate native coverage AOIs; declared provenance only, not verified completeness/accuracy/licence clearance, imagery, terrain, target visibility or executable mission. Downstream datasets retain separate licensing obligations.",
    }
    return {**body, "sha256": digest(body)}


def verify_geodata(bundle, document, source):
    if not isinstance(bundle, dict) or bundle.get("sha256") != digest(
        {k: v for k, v in bundle.items() if k != "sha256"}
    ):
        raise ValueError("geodata seal mismatch")
    if import_geojson(document, source) != bundle:
        raise ValueError("geodata source/geometry replay mismatch")
    return {"valid": True, "areas": len(bundle["areas"]), "sha256": bundle["sha256"]}


def mission_data_sources(configuration):
    """Recover imported AOI notices without exposing coordinates/hidden demands.

    Recognises importer provenance even when a caller attaches an AOI manually.
    This records declarations, not a legal determination of the derived dataset.
    """
    scene = configuration.get("scenario", {})
    life = scene.get("definition", {}).get("lifecycle", {})
    notices = {}
    recognised = set()
    for aoi in life.get("areas_of_interest", []):
        raw = aoi.get("source", "")
        try:
            declaration = json.loads(raw)
        except (ValueError, TypeError):
            continue
        if (
            not isinstance(declaration, dict)
            or "source_document_sha256" not in declaration
        ):
            continue
        source = GeoSource.model_validate(
            {k: declaration.get(k) for k in GeoSource.model_fields}
        )
        fingerprint = declaration["source_document_sha256"]
        if (
            not isinstance(fingerprint, str)
            or len(fingerprint) != 64
            or any(c not in "0123456789abcdef" for c in fingerprint)
        ):
            raise ValueError("invalid geodata source fingerprint")
        notice = {
            **source.model_dump(mode="json"),
            "source_document_sha256": fingerprint,
        }
        notices[digest(notice)] = notice
        recognised.add(aoi["id"])
    lineage = scene.get("metadata", {}).get("geodata_mission")
    if lineage is not None:
        expected = lineage.get("aoi_ids") if isinstance(lineage, dict) else None
        if (
            not isinstance(expected, list)
            or not expected
            or not set(expected) <= recognised
        ):
            raise ValueError("geodata mission lost imported AOI notices")
    if not notices:
        return None
    return {
        "schema": "space-env.mission-data-sources/1",
        "sources": [notices[k] for k in sorted(notices)],
        "applies_to": "imported ground geography; code licence does not relicense these data",
        "distribution": "not automatically cleared; retain source terms for downstream datasets",
    }


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("geojson", type=Path)
    parser.add_argument(
        "--source", type=Path, required=True, help="GeoSource JSON declaration"
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("choose a new output file")
    if args.geojson.stat().st_size > MAX_BYTES or args.source.stat().st_size > 8192:
        parser.error("input file budget exceeded")
    document = json.loads(args.geojson.read_text())
    source = json.loads(args.source.read_text())
    bundle = import_geojson(document, source)
    verified = verify_geodata(bundle, document, source)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(args.output, canonical_json(bundle))
    print(canonical_json(verified))


if __name__ == "__main__":
    main()
