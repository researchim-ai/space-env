"""Materialized synthetic lineage stress fixture; no imagery, inference or native flight claim."""

import argparse
import copy
import json
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

import shapely

from space_env.industrial.coverage import _summarize, usable_summary
from space_env.llm.episode import sources
from space_env.reference.area_coverage import AreaOfInterest, domain
from space_env.reference.payload_quality import (
    QualityRequirement,
    evidence_qualifies,
    merge_evidence,
)
from space_env.simulation.snapshot import atomic_write, canonical_json, digest


def reference_summary(products, criterion, area, now):
    """Qualify immutable public per-product evidence before union/ACK aggregation."""
    import shapely

    polygon, _ = domain(area)
    fingerprint = digest(area.model_dump(mode="json"))
    rows, evidence, qualifying = [], {}, set()
    # Validate conflicting duplicate IDs even across transformed/relayed copies.
    merge_evidence(products, 100000)
    for product in products:
        coverage = product["area_coverage"][area.id]
        eligible = []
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
                eligible.append(shapely.from_geojson(json.dumps(row["geometry"])))
                qualifying.add(row["id"])
        geometry = (
            shapely.union_all(eligible)
            .intersection(shapely.from_geojson(json.dumps(coverage["geometry"])))
            .intersection(polygon)
        )
        rows.append({**coverage, "geometry": json.loads(shapely.to_geojson(geometry))})
    out = _summarize(rows, area.id, polygon, [p["id"] for p in products])
    out.update(
        has_evidence=bool(evidence),
        evidence_records=len(evidence),
        qualifying_records=len(qualifying),
    )
    return out


def inputs(copies=64, records=16):
    area = AreaOfInterest(
        id="lineage",
        anchor_lon_deg=0.0,
        anchor_lat_deg=0.0,
        shell=((0, 0), (0.01, 0), (0.01, 0.01), (0, 0.01), (0, 0)),
    )
    polygon, _ = domain(area)
    criterion = QualityRequirement(
        kind="optical", min_sun_elevation_deg=5.0, max_gsd_m=10.0
    )
    fingerprint = digest(area.model_dump(mode="json"))
    coverage = {
        "aoi_id": area.id,
        "aoi_sha256": fingerprint,
        "aoi_area_m2": float(polygon.area),
        "geometry": json.loads(shapely.to_geojson(polygon)),
        "sample_count": records,
        "sources": {
            "raw": {
                "actor": "camera",
                "start_sec": 0.0,
                "end_sec": 2.0,
                "sample_count": records,
            }
        },
    }
    evidence = []
    x0, y0, x1, y1 = polygon.bounds
    for i in range(records):
        cell = polygon.intersection(
            shapely.box(
                x0 + (x1 - x0) * i / records,
                y0 - 1,
                x0 + (x1 - x0) * (i + 1) / records,
                y1 + 1,
            )
        )
        row = {
            "aoi_id": area.id,
            "aoi_sha256": fingerprint,
            "actor": "camera",
            "raw_id": "raw",
            "time_sec": 1.0,
            "kind": "optical",
            "cloud_state": "clear",
            "applicable": True,
            "min_sampled_sun_elevation_deg": 5.0,
            "gsd_m": 10.0,
            "mask_id": str(i),
            "geometry": json.loads(shapely.to_geojson(cell)),
        }
        evidence.append({**row, "id": digest(row)})
    products = [
        {
            "id": str(i),
            "area_coverage": {area.id: copy.deepcopy(coverage)},
            "quality_evidence": copy.deepcopy(evidence),
        }
        for i in range(copies)
    ]
    return products, criterion, area, 3.0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--native-profiles", nargs="*", choices=("clear", "clearing"), default=[]
    )
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    rows = []
    for copies, records in [(1, 16), (16, 16), (64, 32)]:
        values = inputs(copies, records)
        before = digest(values[0])
        results = []
        measurements = {}
        for name, function in [
            ("reference", reference_summary),
            ("optimized", usable_summary),
        ]:
            counts = {"geometry_decodes": 0}
            parse = shapely.from_geojson

            def counted(*a, _counts=counts, _parse=parse, **kw):
                _counts["geometry_decodes"] += 1
                return _parse(*a, **kw)

            start = perf_counter()
            with patch.object(shapely, "from_geojson", counted):
                result = function(*values)
            measurements[name] = {"seconds": perf_counter() - start, **counts}
            results.append(result)
        assert canonical_json(results[0]) == canonical_json(results[1])
        assert before == digest(values[0])
        rows.append(
            {
                "copies": copies,
                "unique_evidence": records,
                "exact_output_and_input_parity": True,
                "result_sha256": digest(results[0]),
                **measurements,
            }
        )
        print(canonical_json(rows[-1]), flush=True)
    native_rows = []
    for profile in args.native_profiles:
        import space_env.industrial.coverage as projection
        from examples.modeling.usable_coverage_study import inputs as native_inputs
        from space_env.industrial.workbench import MissionWorkbench
        from space_env.tasks.geodata_adaptive import compile_geo_adaptive
        from space_env.tasks.geodata_mission import compile_geo_mission

        compiler = (
            compile_geo_adaptive if profile == "clearing" else compile_geo_mission
        )
        case = compiler(*native_inputs(profile))
        records = []
        for function in (reference_summary, usable_summary):
            with patch.object(projection, "usable_summary", function):
                workbench = MissionWorkbench.from_geographic_case(case, transport={})
                while not workbench.episode.done:
                    response = workbench.baseline_step(
                        workbench.episode.observe()["revision"]
                    )
                    if "error" in response:
                        raise ValueError("native quality action rejected")
                records.append(workbench.record())
        assert canonical_json(records[0]) == canonical_json(records[1])
        assert (
            records[1]["metrics"]["success"] and not records[1]["call_budget_exhausted"]
        )
        native_rows.append(
            {
                "profile": profile,
                "exact_complete_record_parity": True,
                "record_sha256": records[1]["sha256"],
                "decisions": len(records[1]["events"]),
                "time_sec": records[1]["metrics"]["time_sec"],
            }
        )
        print(canonical_json(native_rows[-1]), flush=True)
    body = {
        "schema": "space-env.quality-lineage-study/1",
        "rows": rows,
        "native_rows": native_rows,
        "sources": sources(),
        "scope": "Original usable_summary algorithm versus ephemeral lineage reuse on materialized synthetic shared-raw products. Single local measurements, not complete-mission speed or latency SLA. Union, sources and evidence counts preserved.",
    }
    atomic_write(
        args.output / "summary.json", canonical_json({**body, "sha256": digest(body)})
    )


if __name__ == "__main__":
    main()
