import sys

import pytest

from space_env.scaling.phased import PhasedFleetSpec, phased_fleet_workload
from space_env.scaling.profiling import StageProfiler, profile_workload
from space_env.scaling.worker import measure
from space_env.simulation.snapshot import digest


def small(mode="nominal"):
    return phased_fleet_workload(
        {
            "id": "phased-small",
            "actors": 2,
            "planes": 2,
            "products": 4,
            "horizon_sec": 12.0,
            "decision_sec": 2.0,
            "release_epochs": 2,
            "repeats": 1,
            "mode": mode,
            "min_completion_fraction": 1.0 if mode == "nominal" else 0.0,
        }
    )


@pytest.mark.parametrize("mode", ["nominal", "ground_outage"])
def test_native_profile_keeps_trace_resources_replay_and_exports(mode):
    workload = small(mode)
    before = digest(workload)
    plain = measure(workload)
    profiled = profile_workload(workload, top=8)
    result = profiled["result"]
    assert digest(workload) == before
    for key in [
        "native_backend_sha256",
        "trace_sha256",
        "gates",
        "verified_export_rows",
    ]:
        assert result[key] == plain[key]
    # These are host observations, deliberately affected by instrumentation.
    host = {"decision_wall_sec", "process_peak_rss_bytes"}
    assert {k: v for k, v in result["metrics"].items() if k not in host} == {
        k: v for k, v in plain["metrics"].items() if k not in host
    }
    assert result["passed"] and result["metrics"]["total"] == 4
    assert result["metrics"]["fulfilled"] == (4 if mode == "nominal" else 0)
    assert result["gates"]["native_replay"]
    stages = profiled["stages"]
    assert [r["stage"] for r in stages] == [
        "initialize",
        "execution",
        "fork",
        "checkpoint",
        "evidence",
        "replay",
        "export",
    ]
    assert all(len(r["top_functions"]) <= 8 and r["wall_sec"] >= 0 for r in stages)
    assert profiled["sha256"] == digest(
        {k: v for k, v in profiled.items() if k != "sha256"}
    )


def test_profile_finish_idempotent_and_same_stage_not_split():
    p = StageProfiler(2)
    p.emit("test")
    sum(range(10))
    p.emit("test", decisions=1)
    assert len(p.finish()) == 1
    assert p.finish() == p.rows
    assert sys.getprofile() is None


def test_failure_disables_profiler(monkeypatch):
    import space_env.scaling.worker

    def fail(value, *, progress):
        progress.emit("execution")
        raise ValueError("native failure")

    monkeypatch.setattr(space_env.scaling.worker, "measure", fail)
    with pytest.raises(ValueError, match="native failure"):
        profile_workload(small())
    assert sys.getprofile() is None


def test_existing_caller_profiler_is_preserved():
    import cProfile

    outer = cProfile.Profile()
    outer.enable()
    try:
        with pytest.raises(RuntimeError, match="active caller profiler"):
            profile_workload(small())

        def witness():
            return 1

        witness()
        assert any(row.code is witness.__code__ for row in outer.getstats())
    finally:
        outer.disable()


def test_profiled_local_restore_preserves_native_witnesses():
    w = small()
    plain = measure(w)
    w["resume_after_decisions"] = 1
    resumed = profile_workload(w)
    assert resumed["result"]["passed"]
    for key in ["trace_sha256", "native_backend_sha256"]:
        assert resumed["result"][key] == plain[key]
    assert {"prefix_execution", "prefix_checkpoint", "resume"} <= {
        r["stage"] for r in resumed["stages"]
    }


@pytest.mark.parametrize("top", [0, 101, True, 2.5, "4"])
def test_invalid_profile_budget(top):
    with pytest.raises(ValueError):
        StageProfiler(top)


@pytest.mark.parametrize(
    "change",
    [
        {"release_epochs": True},
        {"release_epochs": 1},
        {"products": 3},
        {"decision_sec": 8.0},
        {"min_completion_fraction": float("nan")},
        {"mode": "ground_outage", "min_completion_fraction": 1.0},
    ],
)
def test_phased_envelope(change):
    with pytest.raises(ValueError):
        PhasedFleetSpec.model_validate(
            {
                "actors": 2,
                "planes": 2,
                "products": 4,
                "horizon_sec": 12.0,
                "decision_sec": 2.0,
                "release_epochs": 2,
                **change,
            }
        )


def test_phased_deterministic_nondivisible_products_and_owned_input():
    spec = {
        "actors": 2,
        "planes": 2,
        "products": 7,
        "release_epochs": 3,
        "horizon_sec": 12.0,
        "decision_sec": 2.0,
    }
    before = digest(spec)
    w = phased_fleet_workload(spec)
    assert digest(spec) == before and w == phased_fleet_workload(spec)
    products = w["scenario"]["definition"]["products"]
    assert len(products) == 7
    for actor in w["scenario"]["actor_order"]:
        assert {p["ready_sec"] for p in products if p["actor"] == actor} == {
            0.0,
            4.0,
            8.0,
        }
    assert {p["deadline_sec"] for p in products} == {4.0, 8.0, 12.0}


def test_profile_explicitly_rejects_restart_producer_orchestration():
    w = small()
    w.update(resume_after_decisions=1, resume_in_new_process=True)
    with pytest.raises(ValueError, match="restart producer"):
        profile_workload(w)
