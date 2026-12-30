"""End-to-end orchestration, public isolation, replay and training integrity."""

import copy
import json

import pytest

from space_env.industrial.workbench import (
    MissionWorkbench,
    MissionWorkbenchSpec,
    compile_mission,
    mission_presets,
    mission_report,
    mission_timeline,
    run_mission,
    save_mission,
    verify_mission,
)
from space_env.simulation.snapshot import canonical_json, digest


@pytest.fixture(scope="module")
def short_record():
    return run_mission({"max_calls": 2})


def test_compilation_and_public_boundary():
    assert len(mission_presets()["presets"]) == 8
    assert len(compile_mission()["configuration"]["scenario"]["actor_order"]) == 5
    w = MissionWorkbench({"max_calls": 2})
    view = w.observe()
    assert "configuration" not in view and "campaign" not in view
    assert "late-final" not in canonical_json(view["observation"])
    assert "future" not in view["observation"]
    view["public_contract"]["minimum_completed_requests"] = 999
    assert w.observe()["public_contract"]["minimum_completed_requests"] != 999
    with pytest.raises(ValueError, match="finish"):
        w.record()


@pytest.mark.parametrize(
    "spec",
    [
        {"max_calls": True},
        {"max_calls": 513},
        {"profile": "moon"},
        {"seed": True},
        {"horizon_sec": 119},
        {"release_sec": 119},
        {"unexpected": 1},
    ],
)
def test_invalid_configuration(spec):
    with pytest.raises(ValueError):
        compile_mission(spec)


def test_complete_envelope_retry_and_provenance_lock():
    w = MissionWorkbench({"max_calls": 3})
    payload = {
        "expected_revision": 0,
        "idempotency_key": "first",
        "action": {"choices": {"@central": ["wait"]}, "advance_sec": 1.0},
    }
    first = w.step("call", payload, owner="human")
    assert w.step("call", payload, owner="human") == first
    assert len(w.episode._events) == 1
    altered = copy.deepcopy(payload)
    altered["expected_revision"] = 1
    with pytest.raises(ValueError, match="conflict"):
        w.step("call", altered, owner="human")
    with pytest.raises(ValueError, match="provenance"):
        w.baseline_step(1)
    with pytest.raises(ValueError, match="stale"):
        w.baseline_step(0)
    assert len(w.episode._events) == 1


def test_budget_failure_is_retained_and_not_sft(short_record, tmp_path):
    report = mission_report(short_record)
    assert (
        report["call_budget_exhausted"]
        and not report["success"]
        and not report["sft_eligible"]
    )
    out = tmp_path / "run"
    save_mission(short_record, out)
    assert verify_mission(out)["valid"]
    assert (out / "rl.jsonl").is_file() and not (out / "sft.jsonl").exists()
    timeline = mission_timeline(short_record)
    assert len(timeline) == 3 and timeline[0]["executed_action"] is None
    assert all("late-a" not in row["requests"] for row in timeline)
    with pytest.raises(FileExistsError):
        save_mission(short_record, out)


@pytest.mark.parametrize("forgery", ["timeline", "reward", "sft", "manifest_path"])
def test_fully_resealed_bundle_forgery_rejected(short_record, tmp_path, forgery):
    out = tmp_path / "forged"
    save_mission(short_record, out)
    manifest = json.loads((out / "manifest.json").read_text())
    name = "timeline.json" if forgery == "timeline" else "rl.jsonl"
    if forgery == "sft":
        (out / "sft.jsonl").write_text("{}\n")
        manifest["files"]["sft.jsonl"] = digest({})
    elif forgery == "manifest_path":
        manifest["files"]["../outside.json"] = digest({})
    else:
        value = json.loads((out / name).read_text())
        if forgery == "timeline":
            value[0]["requests"] = {}
        else:
            value["return"] = 999.0
        (out / name).write_text(canonical_json(value))
        manifest["files"][name] = digest(value)
    manifest["sha256"] = digest({k: v for k, v in manifest.items() if k != "sha256"})
    (out / "manifest.json").write_text(canonical_json(manifest))
    with pytest.raises(ValueError):
        verify_mission(out)


def test_unknown_policy_does_not_execute():
    w = MissionWorkbench({"max_calls": 1})
    with pytest.raises(ValueError, match="policy"):
        w.baseline_step(0, policy="oracle")
    assert w.observe()["calls"] == 0


def test_model_validation_is_strict():
    with pytest.raises(ValueError):
        MissionWorkbenchSpec(max_calls=4.0)
