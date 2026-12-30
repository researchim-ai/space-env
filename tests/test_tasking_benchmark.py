import copy

import pytest
from pydantic import ValidationError

from examples.modeling.tasking_benchmark_study import manifest
from space_env.industrial.tasking_benchmark import (
    TaskingBenchmarkSpec,
    run_tasking_benchmark,
)
from space_env.industrial.workbench import select_action, verify_mission
from space_env.simulation.snapshot import digest


@pytest.fixture(scope="module")
def small():
    return manifest(["clear"])


@pytest.fixture(scope="module")
def benchmark(small, tmp_path_factory):
    path = tmp_path_factory.mktemp("tasking") / "result"
    before = digest(small)
    result = run_tasking_benchmark(small, path)
    assert digest(small) == before
    return path, result


def test_native_delivery_and_idle_control_share_case_and_budget(benchmark):
    path, result = benchmark
    assert result["integrity_passed"] and len(result["rows"]) == 2
    reactive, idle = result["rows"]
    assert reactive["case_sha256"] == idle["case_sha256"]
    assert reactive["max_calls"] == idle["max_calls"] == 32
    order = reactive["orders"][0]
    assert order["on_time_usable"] and order["quality_evidence_present"]
    assert (
        order["delivered_sec"]
        >= order["acquisition_completed_sec"]
        >= order["release_sec"]
    )
    assert order["end_to_end_sec"] == order["delivered_sec"] - order["release_sec"]
    assert order["usable_delivered_fraction"] >= 0.95
    assert idle["orders"][0]["on_time_usable"] is False
    assert idle["orders"][0]["end_to_end_sec"] is None
    assert reactive["training_formats"] == ["rl", "sft"]
    assert idle["training_formats"] == ["rl"]
    assert verify_mission(path / reactive["cell"] / "bundle") == reactive["verified"]
    assert result["sha256"] == digest(
        {k: v for k, v in result.items() if k != "sha256"}
    )


def test_summary_denominators_and_failed_latencies(benchmark):
    _, result = benchmark
    for policy in result["summary"].values():
        assert (
            policy["attempts"]
            == policy["verified_attempts"]
            == policy["total_orders"]
            == 1
        )
        assert policy["execution_errors"] == policy["unverified_orders"] == 0
    assert result["summary"]["reactive"]["on_time_usable_fraction_all_orders"] == 1
    assert result["summary"]["idle-control"]["on_time_usable_fraction_all_orders"] == 0
    assert result["summary"]["idle-control"]["end_to_end_sec_successful_only"] == []


def test_existing_output_cannot_be_overwritten(small, benchmark):
    path, _ = benchmark
    before = (path / "result.json").read_bytes()
    with pytest.raises(FileExistsError):
        run_tasking_benchmark(small, path)
    assert (path / "result.json").read_bytes() == before


@pytest.mark.parametrize(
    "change",
    ["duplicate-case", "duplicate-policy", "no-quality", "adaptive", "seal", "empty"],
)
def test_manifest_rejects_bad_contract(small, change):
    value = copy.deepcopy(small)
    if change == "duplicate-case":
        value["cases"].append(value["cases"][0])
    elif change == "duplicate-policy":
        value["policies"].append(value["policies"][0])
    elif change == "no-quality":
        value["cases"][0]["case"]["specification"]["quality"] = None
    elif change == "adaptive":
        value["cases"][0]["case"]["schema"] = "space-env.geodata-adaptive/1"
    elif change == "seal":
        value["cases"][0]["case"]["sha256"] = "0" * 64
    else:
        value["cases"] = []
    with pytest.raises((ValueError, ValidationError)):
        TaskingBenchmarkSpec.model_validate(value)


def test_callback_has_only_owned_agent_view(small, tmp_path):
    value = copy.deepcopy(small)
    value["policies"] = [{"id": "client", "kind": "callback"}]
    calls = []

    def factory():
        def decide(view):
            assert (
                not {"case_id", "configuration", "sources", "record", "geography"}
                & view.keys()
            )
            calls.append(view["calls"])
            action = select_action(view["observation"], {}, "reactive")
            view["observation"]["revision"] = 99999
            view["observation"]["native"]["time_sec"] = 99999
            return action

        return decide

    result = run_tasking_benchmark(
        value, tmp_path / "callback", policy_factories={"client": factory}
    )
    assert (
        result["integrity_passed"] and result["rows"][0]["orders"][0]["on_time_usable"]
    )
    assert calls == list(range(len(calls)))


def test_callback_failure_remains_in_denominator(small, tmp_path):
    value = copy.deepcopy(small)
    value["policies"] = [{"id": "broken", "kind": "callback"}]

    def factory():
        def decide(view):
            raise RuntimeError("policy unavailable")

        return decide

    result = run_tasking_benchmark(
        value, tmp_path / "failed", policy_factories={"broken": factory}
    )
    assert not result["integrity_passed"]
    assert "policy unavailable" in result["rows"][0]["error"]
    summary = result["summary"]["broken"]
    assert (
        summary["total_orders"]
        == summary["unverified_orders"]
        == summary["execution_errors"]
        == 1
    )
    assert summary["on_time_usable_orders"] == 0


def test_missing_callback_fails_before_output_creation(small, tmp_path):
    value = copy.deepcopy(small)
    value["policies"] = [{"id": "client", "kind": "callback"}]
    with pytest.raises(ValueError, match="factories"):
        run_tasking_benchmark(value, tmp_path / "unused")
    assert not (tmp_path / "unused").exists()


def test_budget_exhaustion_is_not_physical_infeasibility(tmp_path):
    value = manifest(["budget"])
    result = run_tasking_benchmark(value, tmp_path / "budget")
    assert result["integrity_passed"]
    for row in result["rows"]:
        assert (row["call_budget_exhausted"] or row["native_truncated"]) and row[
            "calls"
        ] == 1
        assert row["training_formats"] == ["rl"]
        assert not row["orders"][0]["on_time_usable"]
    assert all(
        v["call_budget_exhaustions"] + v["native_budget_truncations"] >= 1
        for v in result["summary"].values()
    )


def test_unreleased_order_has_unknown_coverage_and_stays_in_denominator(tmp_path):
    from space_env.tasks.geodata_mission import compile_geo_mission

    value = manifest(["budget"])
    inputs = copy.deepcopy(value["cases"][0]["case"]["inputs"])
    inputs["specification"]["release_sec"] = 5.0
    value["cases"][0]["case"] = compile_geo_mission(
        inputs["geojson"], inputs["source"], inputs["scene"], inputs["specification"]
    )
    value["policies"] = value["policies"][:1]
    result = run_tasking_benchmark(value, tmp_path / "future")
    assert result["integrity_passed"]
    row = result["rows"][0]
    assert row["native_truncated"]
    assert row["orders"][0]["usable_delivered_fraction"] is None
    assert row["orders"][0]["usable_delivered_m2"] is None
    assert result["summary"]["reactive"]["total_orders"] == 1


def test_callback_instances_are_fresh_per_case(tmp_path):
    value = manifest(["budget"])
    value["cases"].append({**value["cases"][0], "id": "another"})
    value["policies"] = [{"id": "client", "kind": "callback"}]
    histories = []

    def factory():
        history = []
        histories.append(history)

        def decide(view):
            history.append(view["calls"])
            return select_action(view["observation"], {}, "reactive")

        return decide

    result = run_tasking_benchmark(
        value, tmp_path / "fresh", policy_factories={"client": factory}
    )
    assert result["integrity_passed"] and histories == [[0], [0]]


def test_rejected_action_remains_verified_failure_without_sft(tmp_path):
    value = manifest(["budget"])
    value["policies"] = [{"id": "bad-action", "kind": "callback"}]

    def factory():
        return lambda view: {
            "choices": {"@central": ["not-in-catalogue"]},
            "advance_sec": 1.0,
        }

    result = run_tasking_benchmark(
        value, tmp_path / "rejected", policy_factories={"bad-action": factory}
    )
    assert result["integrity_passed"]
    row = result["rows"][0]
    assert row["rejected_calls"] == 1 and row["training_formats"] == ["rl"]
    assert result["summary"]["bad-action"]["rejected_tool_calls"] == 1
