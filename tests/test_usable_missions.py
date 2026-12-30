"""Quality criteria reach native compilers, public residuals and atomic replay."""

import copy

import pytest

from examples.modeling.usable_coverage_study import inputs
from space_env.industrial.adaptive_coverage import (
    AdaptiveCoverageSession,
    adaptive_policy,
)
from space_env.industrial.agent import verify_episode
from space_env.industrial.session import restore
from space_env.industrial.workbench import MissionWorkbench
from space_env.simulation.snapshot import digest
from space_env.tasks.geodata_adaptive import compile_geo_adaptive
from space_env.tasks.geodata_mission import GeoMissionSpec, compile_geo_mission
from space_env.tasks.geodata_mosaic import compile_geo_mosaic


@pytest.fixture(scope="module")
def adaptive_case():
    return compile_geo_adaptive(*inputs("clearing"))


def test_fixed_and_mosaic_keep_explicit_quality_and_assets():
    doc, source, scene, spec = inputs()
    fixed = compile_geo_mission(doc, source, scene, spec)
    mosaic = compile_geo_mosaic(
        doc, source, scene, {"mission": spec, "tile_edge_m": 1000.0, "max_tiles": 16}
    )
    for case in (fixed, mosaic):
        d = case["configuration"]["scenario"]["definition"]
        for key in ("orbits", "spacecraft_bus", "acquisition_sensors"):
            assert d[key] == scene["definition"][key]
        assert all(
            r["quality"]["kind"] == "optical" for r in d["lifecycle"]["requests"]
        )
        assert case["public_contract"]["quality"]["kind"] == "optical"
        assert "quality criterion" in case["public_brief"]


def test_legacy_spec_serialization_omits_unrequested_quality():
    doc, source, scene, spec = inputs()
    spec.pop("quality")
    assert "quality" not in GeoMissionSpec.model_validate(spec).model_dump(mode="json")
    omitted = compile_geo_mission(doc, source, scene, spec)
    explicit_none = compile_geo_mission(doc, source, scene, {**spec, "quality": None})
    assert omitted == explicit_none
    assert "quality" not in omitted["specification"]


@pytest.mark.parametrize("compiler", [compile_geo_mission, compile_geo_adaptive])
def test_missing_model_rejected_before_executing(compiler):
    values = list(inputs("clearing" if compiler is compile_geo_adaptive else "clear"))
    values[2]["definition"]["lifecycle"]["payloads"]["a"].pop("imaging_model")
    with pytest.raises(ValueError, match="model"):
        compiler(*values)


def test_dynamic_configuration_cannot_bypass_quality_model(adaptive_case):
    cfg = copy.deepcopy(adaptive_case["configuration"])
    cfg["scenario"]["definition"]["lifecycle"]["payloads"]["a"].pop("imaging_model")
    with pytest.raises(ValueError, match="quality"):
        AdaptiveCoverageSession(cfg)


def test_initial_parent_and_proposal_have_usable_basis(adaptive_case):
    s = AdaptiveCoverageSession(adaptive_case["configuration"])
    v = s.observe()
    parent = next(iter(v["adaptive"]["parents"].values()))
    proposal = next(iter(v["adaptive"]["proposals"].values()))
    assert parent["completion_basis"] == proposal["coverage_basis"] == "usable"
    assert not parent["fulfilled"] and parent["usable"]["delivered"]["fraction"] == 0
    assert proposal["basis_sha256"]


def test_quality_projection_failure_rolls_back_native_injection(
    adaptive_case, monkeypatch
):
    from space_env.industrial import coverage

    s = AdaptiveCoverageSession(adaptive_case["configuration"])
    before = s.checkpoint()
    action = adaptive_policy(s.observe())

    def reject(*args, **kwargs):
        raise ValueError("quality projection budget failed")

    monkeypatch.setattr(coverage, "usable_summary", reject)
    with pytest.raises(ValueError, match="quality projection"):
        s.step(action, expected_revision=0, idempotency_key="rollback")
    assert s.checkpoint() == before


def test_cloudy_capture_does_not_end_parent_or_erase_residual(adaptive_case):
    s = AdaptiveCoverageSession(adaptive_case["configuration"])
    for i in range(3):
        s.step(
            adaptive_policy(s.observe()), expected_revision=i, idempotency_key=str(i)
        )
    v = s.observe()
    parent = next(iter(v["adaptive"]["parents"].values()))
    assert parent["acquired"]["fraction"] > 0.95
    assert parent["usable"]["acquired"]["fraction"] == 0
    assert not parent["fulfilled"]
    proposal = next(iter(v["adaptive"]["proposals"].values()))
    assert proposal["enabled"] and proposal["coverage_basis"] == "usable"
    restored = restore(s.checkpoint())
    assert restored.observe() == v and restored.checkpoint() == s.checkpoint()


def test_resealed_forged_usable_parent_is_rejected_by_native_replay(adaptive_case):
    w = MissionWorkbench.from_geographic_case(adaptive_case, transport={})
    for i in range(3):
        w.baseline_step(i)
    record = w.episode.record()
    assert verify_episode(record)["valid"]
    parent = next(
        iter(record["public_trace"][-1]["observation"]["adaptive"]["parents"].values())
    )
    parent["usable"]["delivered"]["fraction"] = 1.0
    parent["fulfilled"] = True
    record["sha256"] = digest({k: v for k, v in record.items() if k != "sha256"})
    with pytest.raises(ValueError, match="replay"):
        verify_episode(record)
