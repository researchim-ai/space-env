"""Deduplication cannot bypass product-specific provenance, time or geometry."""

import copy
import json

import pytest
import shapely

from examples.modeling.quality_lineage_study import inputs, reference_summary
from space_env.industrial.coverage import usable_summary
from space_env.reference.payload_quality import (
    QualityEvidenceBudgetError,
    merge_evidence,
)
from space_env.simulation.snapshot import canonical_json, digest


@pytest.mark.parametrize("copies", [1, 4, 32])
def test_exact_reference_output_and_no_input_mutation(copies):
    values = inputs(copies, 8)
    original = copy.deepcopy(values[0])
    assert canonical_json(usable_summary(*values)) == canonical_json(
        reference_summary(*values)
    )
    assert values[0] == original


@pytest.mark.parametrize(
    "field,value", [("actor", "foreign"), ("start_sec", 1.5), ("end_sec", 0.5)]
)
def test_every_copy_still_checks_its_own_source(field, value):
    products, criterion, area, now = inputs(2, 4)
    products[1]["area_coverage"][area.id]["sources"]["raw"][field] = value
    with pytest.raises(ValueError, match="incompatible or future"):
        usable_summary(products, criterion, area, now)


def test_conflicting_duplicate_never_reuses_validated_hash():
    values = inputs(2, 4)
    values[0][1]["quality_evidence"][0]["cloud_state"] = "cloud"
    with pytest.raises(ValueError, match="lineage"):
        usable_summary(*values)


@pytest.mark.parametrize(
    "field,value", [("applicable", 1), ("time_sec", 1), ("gsd_m", 10)]
)
def test_python_equal_json_distinct_duplicate_still_checks_its_hash(field, value):
    values = inputs(2, 4)
    values[0][1]["quality_evidence"][0][field] = value
    for algorithm in (reference_summary, usable_summary):
        with pytest.raises(ValueError):
            algorithm(*values)


def test_same_evidence_with_different_coverage_is_clipped_per_product():
    values = inputs(2, 8)
    product = values[0][1]
    product["quality_evidence"] = product["quality_evidence"][:2]
    product["area_coverage"][values[2].id]["geometry"] = json.loads(
        shapely.to_geojson(shapely.box(0, 0, 100, 100))
    )
    assert canonical_json(usable_summary(*values)) == canonical_json(
        reference_summary(*values)
    )


def test_shared_geometry_cannot_hide_conflicting_source_metadata():
    values = inputs(2, 4)
    values[0][1]["area_coverage"][values[2].id]["sources"]["raw"]["sample_count"] = 99
    for algorithm in (reference_summary, usable_summary):
        with pytest.raises(ValueError):
            algorithm(*values)


def test_no_reuse_across_calls_or_returned_value_mutation():
    values = inputs(2, 4)
    result = usable_summary(*values)
    assert result["fraction"] > 0.99
    result["geometry_m"].clear()
    for product in values[0]:
        for row in product["quality_evidence"]:
            row["cloud_state"] = "cloud"
            row["id"] = digest({k: v for k, v in row.items() if k != "id"})
    assert usable_summary(*values)["fraction"] == 0


def test_public_merge_remains_owned_and_budget_checked():
    products, *_ = inputs(2, 4)
    result = merge_evidence(products, 4)
    assert len(result) == 4
    result[0]["geometry"].clear()
    assert all(p["quality_evidence"][0]["geometry"] for p in products)
    with pytest.raises(QualityEvidenceBudgetError):
        merge_evidence(products, 3)
