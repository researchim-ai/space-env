"""Bounded schedules, public reuse evidence and fresh native window settlement."""

import copy

import pytest

from examples.modeling.revisit_study import inputs
from space_env.api.mission_workbench import WorkbenchRegistry
from space_env.industrial.adaptive_coverage import (
    AdaptiveCoverageSession,
    AdaptiveSpec,
    adaptive_policy,
)
from space_env.industrial.agent import prepare_training, verify_episode
from space_env.industrial.revisit import RevisitPlan, VisitWindow, candidate_ready
from space_env.industrial.session import restore
from space_env.industrial.workbench import MissionWorkbench
from space_env.simulation.snapshot import digest
from space_env.tasks.geodata_adaptive import compile_geo_adaptive
from space_env.tasks.geodata_mission import GeoMissionSpec


def schedule():
    return {
        "windows": [
            {"id": "a", "release_sec": 0.0, "deadline_sec": 10.0},
            {"id": "b", "release_sec": 12.0, "deadline_sec": 32.0},
        ]
    }


@pytest.mark.parametrize(
    "change",
    [
        "one",
        "duplicate",
        "overlap",
        "reversed",
        "extra",
        "bool",
        "infinity",
        "negative_gap",
        "too_many",
        "zero_age",
        "blank",
    ],
)
def test_invalid_schedule(change):
    data = schedule()
    if change == "one":
        data["windows"].pop()
    elif change == "duplicate":
        data["windows"][1]["id"] = "a"
    elif change == "overlap":
        data["windows"][1]["release_sec"] = 9.0
    elif change == "reversed":
        data["windows"].reverse()
    elif change == "extra":
        data["weather_truth"] = True
    elif change == "bool":
        data["max_uses_per_candidate"] = True
    elif change == "infinity":
        data["idle_step_sec"] = float("inf")
    elif change == "negative_gap":
        data["min_capture_gap_sec"] = -1.0
    elif change == "too_many":
        data["windows"] *= 5
    elif change == "zero_age":
        data["windows"][1]["max_age_sec"] = 0.0
    else:
        data["windows"][1]["id"] = " "
    with pytest.raises(ValueError):
        RevisitPlan.model_validate(data)


def test_freshness_is_conservative_at_window_deadline():
    w = VisitWindow(id="fresh", release_sec=12.0, deadline_sec=32.0, max_age_sec=5.0)
    assert w.capture_not_before_sec == 27.0
    assert (
        VisitWindow(
            id="all", release_sec=12.0, deadline_sec=32.0, max_age_sec=100.0
        ).capture_not_before_sec
        == 12.0
    )


@pytest.mark.parametrize("now,ready", [(8.0, False), (9.0, True), (10.0, True)])
def test_reuse_waits_after_observed_capture_end(now, ready):
    plan = RevisitPlan.model_validate({**schedule(), "min_capture_gap_sec": 6.0})
    patches = [{"candidate_id": "c", "request_id": "r", "raw_id": "raw"}]
    coverage = {"requests": {"r": {"acquired": {"sources": {"raw": {"end_sec": 3.0}}}}}}
    value, at = candidate_ready("c", patches, coverage, {}, plan, now)
    assert value == ready and at == max(now, 9.0)


def test_pending_attempt_and_use_limit_are_not_fresh_evidence():
    plan = RevisitPlan.model_validate(schedule())
    patch = {"candidate_id": "c", "request_id": "r", "raw_id": "raw"}
    assert candidate_ready(
        "c", [patch], {"requests": {}}, {"r": {"status": "released"}}, plan, 20.0
    ) == (False, None)
    assert candidate_ready("c", [patch, patch], {"requests": {}}, {}, plan, 20.0) == (
        False,
        None,
    )
    assert candidate_ready(
        "c", [patch], {"requests": {}}, {"r": {"status": "failed"}}, plan, 20.0
    ) == (True, 20.0)


@pytest.fixture(scope="module")
def case():
    return compile_geo_adaptive(*inputs())


def step(s):
    return s.step(
        adaptive_policy(s.observe()),
        expected_revision=s.revision,
        idempotency_key=str(s.revision),
    )


def test_window_validation_and_legacy_serialization(case):
    cfg = copy.deepcopy(case["configuration"]["specification"])
    cfg["revisit"]["windows"][1]["deadline_sec"] = 33.0
    with pytest.raises(ValueError, match="mission interval"):
        AdaptiveSpec.model_validate(cfg)
    cfg.pop("revisit")
    legacy = AdaptiveSpec.model_validate(cfg)
    assert "revisit" not in legacy.model_dump(mode="json")
    s = AdaptiveCoverageSession({**case["configuration"], "specification": cfg})
    assert "revisit" not in s.observe() and "visits" not in s._witness()
    spec = GeoMissionSpec.model_validate({**cfg["mission"], "deadline_sec": 259200.0})
    assert spec.deadline_sec == 259200.0


def test_first_delivery_is_not_success_for_all_windows(case):
    s = AdaptiveCoverageSession(case["configuration"])
    while not s._visits:
        step(s)
    v = s.observe()
    assert s._visits[0]["success"] and not s._done and not s.metrics()["success"]
    assert v["revisit"]["current_window_id"] == "refresh"
    p = next(iter(v["adaptive"]["parents"].values()))
    assert p["delivered"]["fraction"] == p["usable"]["delivered"]["fraction"] == 0
    old = next(iter(v["revisit"]["settled"][0]["parents"].values()))
    assert old["usable"]["delivered"]["fraction"] == 1
    assert next(iter(v["adaptive"]["proposals"].values()))["reason"] == "visit_wait"
    assert restore(s.checkpoint()).observe() == v


def test_no_large_idle_advance_while_request_is_pending(case):
    s = AdaptiveCoverageSession(case["configuration"])
    step(s)
    before = s.checkpoint()
    assert s.observe()["control"]["idle_advance_sec"] == 1.0
    with pytest.raises(ValueError):
        s.step(
            {"choices": {"@central": ["wait"]}, "advance_sec": 60.0},
            expected_revision=1,
            idempotency_key="skip",
        )
    assert s.checkpoint() == before


def test_freshness_boundary_clips_idle_and_does_not_reuse_old_products(case):
    cfg = copy.deepcopy(case["configuration"])
    cfg["specification"]["revisit"]["windows"][0]["max_age_sec"] = 2.0
    s = AdaptiveCoverageSession(cfg)
    first = s.step(
        {"choices": {"@central": ["wait"]}, "advance_sec": 60.0},
        expected_revision=0,
        idempotency_key="boundary",
    )
    assert first["observation"]["native"]["time_sec"] == 8.0
    assert not s._patches
    assert next(iter(s.observe()["adaptive"]["proposals"].values()))["enabled"]


def test_missed_first_window_cannot_be_repaired_in_the_future(case):
    s = AdaptiveCoverageSession(case["configuration"])
    response = s.step(
        {"choices": {"@central": ["wait"]}, "advance_sec": 60.0},
        expected_revision=0,
        idempotency_key="missed",
    )
    assert s._done and s._runtime.time_sec == 10.0
    assert s.observe()["revisit"]["current_window_id"] == "initial"
    assert response["reward"] < -2.0 and not s.metrics()["success"]


def test_long_idle_is_native_coast_clipped_at_public_boundary(case):
    cfg = copy.deepcopy(case["configuration"])
    cfg["specification"]["revisit"]["windows"][0]["release_sec"] = 5.0
    s = AdaptiveCoverageSession(cfg)
    response = s.step(
        {"choices": {"@central": ["wait"]}, "advance_sec": 60.0},
        expected_revision=0,
        idempotency_key="coast",
    )
    assert response["elapsed_sec"] == 5.0 and not s._patches
    assert s.observe()["native"]["time_sec"] == 5.0
    assert restore(s.checkpoint()).checkpoint() == s.checkpoint()


def test_post_settlement_projection_failure_rolls_back_entire_ledger(case, monkeypatch):
    s = AdaptiveCoverageSession(case["configuration"])
    for _ in range(6):
        step(s)
    before = s.checkpoint()
    original = s._view

    def reject(runtime, patches, revision, visits=None):
        if visits:
            raise ValueError("settlement projection")
        return original(runtime, patches, revision, visits)

    monkeypatch.setattr(s, "_view", reject)
    with pytest.raises(ValueError, match="settlement projection"):
        step(s)
    assert s.checkpoint() == before


def test_resealed_fake_visit_rejected_and_incomplete_training_is_rl(case):
    w = MissionWorkbench.from_geographic_case(case, transport={})
    for revision in range(7):
        w.baseline_step(revision)
    record = w.episode.record()
    assert verify_episode(record)["valid"]
    assert set(prepare_training(record)["rows"]) == {"rl"}
    fake = record["public_trace"][-1]["observation"]["revisit"]
    fake["settled"].append({**fake["settled"][0], "window_id": "refresh"})
    record["sha256"] = digest({k: v for k, v in record.items() if k != "sha256"})
    with pytest.raises(ValueError, match="replay"):
        verify_episode(record)


def test_api_accepts_public_schedule_and_retry_does_not_duplicate(case):
    registry = WorkbenchRegistry()
    base = "/api/mission-workflows"
    payload = {"creation_key": "visits", "case": case, "transport": {}}
    status, view = registry.handle("POST", base + "/geographic", payload)
    assert status == 201 and view["observation"]["revisit"]["total_windows"] == 2
    assert registry.handle("POST", base + "/geographic", payload)[1] == view
    route = base + "/" + view["session_id"]
    assert registry.handle("GET", route + "/episode")[0] == 409
    result = registry.handle(
        "POST", route + "/baseline-step", {"expected_revision": 0}
    )[1]
    assert len(result["observation"]["adaptive"]["patches"]) == 1
