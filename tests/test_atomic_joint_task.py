"""Atomic execution/estimation commit, idempotency, rollback and cold replay."""

import copy
from concurrent.futures import ThreadPoolExecutor

import pytest

from space_env.navigation.joint_task import AtomicJointTaskSession
from space_env.simulation.snapshot import digest


@pytest.fixture(scope="module")
def configuration():
    from examples.modeling.controlled_joint_study import configuration as build

    cfg = build("dual_burn")
    cfg.pop("propulsion")
    return cfg


def step(session, key="burns", choices=None, duration=2.0):
    return session.step(
        {"a": ["burn_a"], "b": ["burn_b"]} if choices is None else choices,
        expected_revision=session.revision,
        idempotency_key=key,
        advance_sec=duration,
    )


def reseal(cp):
    cp["sha256"] = digest({k: v for k, v in cp.items() if k != "sha256"})
    return cp


def test_commit_has_one_clock_joint_view_and_owned_responses(configuration):
    s = AtomicJointTaskSession(**configuration)
    result = step(s)
    nav = result["observation"]["joint_navigation"]
    assert result["revision"] == s.revision == s._native.revision == 1
    assert nav["time_sec"] == result["observation"]["time_sec"] == 2.0
    assert nav["control_count"] == 2
    assert nav["nominal_mass_kg"]["a"] < 100.0
    assert "navigation" not in result["observation"]
    assert "role_observations" not in result
    before = s.checkpoint()
    result["observation"]["joint_navigation"]["joint"]["state_si"][0] = 999.0
    result["observation"]["control"]["roles"]["a"]["actors"].clear()
    assert s.checkpoint() == before


def test_duplicate_after_another_step_returns_original_response(configuration):
    s = AtomicJointTaskSession(**configuration)
    original = step(s)
    step(s, key="later", choices={"a": ["wait"]})
    before = s.checkpoint()
    again = s.step(
        {"a": ["burn_a"], "b": ["burn_b"]},
        expected_revision=0,
        idempotency_key="burns",
        advance_sec=2.0,
    )
    assert again == original
    assert s.checkpoint() == before
    with pytest.raises(ValueError, match="idempotency conflict"):
        s.step(
            {"a": ["burn_a"], "b": ["burn_b"]},
            expected_revision=1,
            idempotency_key="burns",
            advance_sec=2.0,
        )


@pytest.mark.parametrize("stage", ["native", "estimator", "serialization", "copy"])
def test_failures_after_native_execution_do_not_commit_either_side(
    configuration, monkeypatch, stage
):
    import space_env.navigation.joint_task as module
    from space_env.tasks.session import TaskSession

    s = AtomicJointTaskSession(**configuration)
    before = s.checkpoint()
    native_before = s._native.checkpoint(compact=True)
    joint_before = s._stream.checkpoint()
    captured = []
    with monkeypatch.context() as patch:
        if stage == "native":
            original = TaskSession.step

            def fail(native, *args, **kwargs):
                result = original(native, *args, **kwargs)
                captured.append(result["revision"])
                raise RuntimeError("injected after native")

            patch.setattr(TaskSession, "step", fail)
        elif stage == "estimator":
            original = AtomicJointTaskSession._ingest

            def fail(self, native, stream):
                view = original(self, native, stream)
                captured.append(view["nominal_mass_kg"]["a"])
                raise RuntimeError("injected after estimator")

            patch.setattr(AtomicJointTaskSession, "_ingest", fail)
        elif stage == "serialization":
            original = module.digest

            def fail(value):
                if (
                    isinstance(value, dict)
                    and value.get("schema")
                    == "space-env.atomic-joint-task-transition/1"
                ):
                    captured.append(value["revision"])
                    raise RuntimeError("injected serialization")
                return original(value)

            patch.setattr(module, "digest", fail)
        else:

            def fail(*args, **kwargs):
                captured.append(0)
                raise RuntimeError("injected copy")

            patch.setattr(TaskSession, "from_checkpoint", fail)
        with pytest.raises(RuntimeError, match="injected"):
            step(s)
    assert captured
    assert s.checkpoint() == before
    assert s._native.checkpoint(compact=True) == native_before
    assert s._stream.checkpoint() == joint_before
    assert step(s)["revision"] == 1


def test_real_packet_budget_failure_rolls_back_native_fuel_and_command_ids(
    configuration,
):
    cfg = copy.deepcopy(configuration)
    cfg["settings"]["max_packets"] = 1
    cfg["task"]["durations_sec"] = []
    s = AtomicJointTaskSession(**cfg)
    before = s.checkpoint()
    with pytest.raises(ValueError, match="budget"):
        step(s)
    assert s.checkpoint() == before
    assert s._native.navigation_controls("a") == []
    assert s.observe()["joint_navigation"]["nominal_mass_kg"]["a"] == 100.0
    # Failed requests do not occupy the idempotency key or native command ID.
    result = step(s, duration=0.1)
    assert (
        result["revision"] == 1
        and result["observation"]["joint_navigation"]["control_count"] == 2
    )


@pytest.mark.parametrize("identity", ["sources", "environment_identity"])
def test_identity_change_during_preparation_rejects_commit(
    configuration, monkeypatch, identity
):
    import space_env.navigation.joint_task as module

    s = AtomicJointTaskSession(**configuration)
    before = s.checkpoint()
    original = getattr(module, identity)
    count = 0

    def changing():
        nonlocal count
        count += 1
        value = original()
        return value if count == 1 else {**value, "changed": True}

    with monkeypatch.context() as patch:
        patch.setattr(module, identity, changing)
        with pytest.raises(ValueError, match="changed during preparation"):
            step(s)
    assert count == 2 and s.checkpoint() == before


def test_native_rejection_is_a_committed_transition_not_a_python_failure(configuration):
    s = AtomicJointTaskSession(**configuration)
    step(s)
    result = step(s, key="busy")
    assert not result["feedback"]["accepted"]
    assert result["revision"] == 2 and result["observation"]["time_sec"] == 4.0
    assert result["observation"]["joint_navigation"]["control_count"] == 2


def test_checkpoint_continuation_and_cached_old_response(configuration):
    s = AtomicJointTaskSession(**configuration)
    first = step(s)
    cp = s.checkpoint()
    restored = AtomicJointTaskSession.from_checkpoint(cp)
    assert restored.checkpoint() == cp
    assert step(s, key="coast", choices={"a": ["wait"]}) == step(
        restored, key="coast", choices={"a": ["wait"]}
    )
    assert (
        restored.step(
            {"a": ["burn_a"], "b": ["burn_b"]},
            expected_revision=0,
            idempotency_key="burns",
            advance_sec=2.0,
        )
        == first
    )


@pytest.mark.parametrize(
    "mutation",
    ["state", "response", "source", "environment", "duplicate", "revision", "config"],
)
def test_resealed_checkpoint_tampering_rejected(configuration, mutation):
    s = AtomicJointTaskSession(**configuration)
    step(s)
    cp = s.checkpoint()
    if mutation == "state":
        cp["state_sha256"] = "0" * 64
    elif mutation == "response":
        cp["history"][0]["response_sha256"] = "0" * 64
    elif mutation == "source":
        cp["sources"] = {}
    elif mutation == "environment":
        cp["environment"] = {}
    elif mutation == "duplicate":
        cp["history"].append(copy.deepcopy(cp["history"][0]))
        cp["revision"] = 2
    elif mutation == "revision":
        cp["revision"] = False
    else:
        cp["configuration"]["task"]["id"] = "other-task"
    with pytest.raises(ValueError, match="mismatch"):
        AtomicJointTaskSession.from_checkpoint(reseal(cp))


def test_concurrent_identical_requests_commit_one_burn(configuration):
    s = AtomicJointTaskSession(**configuration)

    def invoke(_):
        return s.step(
            {"a": ["burn_a"], "b": ["burn_b"]},
            expected_revision=0,
            idempotency_key="same",
            advance_sec=2.0,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = list(pool.map(invoke, range(2)))
    assert a == b and s.revision == 1 and len(s.checkpoint()["history"]) == 1
    assert len(s._native.navigation_controls("a")) == 1


def test_concurrent_different_requests_respect_revision(configuration):
    s = AtomicJointTaskSession(**configuration)

    def invoke(key):
        try:
            return s.step(
                {"a": ["wait"]},
                expected_revision=0,
                idempotency_key=key,
                advance_sec=2.0,
            )
        except ValueError as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(invoke, ["one", "two"]))
    assert sum(isinstance(v, dict) for v in results) == 1
    assert any("stale revision" in v for v in results if isinstance(v, str))
    assert s.revision == 1


@pytest.mark.parametrize("shorten", ["horizon", "decisions"])
def test_terminal_and_truncation_reject_new_calls_but_keep_cached_response(
    configuration, shorten
):
    cfg = copy.deepcopy(configuration)
    if shorten == "horizon":
        cfg["scenario"]["definition"]["horizon_sec"] = 2.0
        cfg["settings"]["horizon_sec"] = 2.0
    else:
        cfg["task"]["max_decisions"] = 1
    s = AtomicJointTaskSession(**cfg)
    result = step(s, choices={"a": ["wait"]})
    assert result["terminated"] if shorten == "horizon" else result["truncated"]
    assert (
        s.step(
            {"a": ["wait"]},
            expected_revision=0,
            idempotency_key="burns",
            advance_sec=2.0,
        )
        == result
    )
    with pytest.raises(ValueError, match="done"):
        step(s, key="extra", choices={"a": ["wait"]})


@pytest.mark.parametrize(
    "mutation,reason",
    [
        ("force", "central gravity"),
        ("epoch", "epochs"),
        ("marginal", "marginals"),
        ("max_decisions", "128 decisions"),
        ("frame_profile", "estimator profile"),
        ("extra_orbit", "exactly two"),
        ("horizon", "horizons"),
        ("sensor", "Cartesian position"),
    ],
)
def test_setup_rejects_inconsistent_contracts(configuration, mutation, reason):
    cfg = copy.deepcopy(configuration)
    if mutation == "force":
        cfg["scenario"]["definition"]["orbits"]["a"]["forces"]["j2"] = True
    elif mutation == "epoch":
        cfg["prior"]["epoch_utc"] = "2026-07-17T00:00:00Z"
    elif mutation == "marginal":
        cfg["prior"]["state_si"][0] += 1.0
    elif mutation == "max_decisions":
        cfg["task"]["max_decisions"] = 129
    elif mutation == "frame_profile":
        cfg["task"]["navigation_sensors"]["a"]["control_profile"] = (
            "inertial_finite_burn"
        )
    elif mutation == "extra_orbit":
        cfg["scenario"]["definition"]["orbits"]["c"] = copy.deepcopy(
            cfg["scenario"]["definition"]["orbits"]["a"]
        )
    elif mutation == "horizon":
        cfg["settings"]["horizon_sec"] = 9.0
    else:
        sensor = cfg["task"]["navigation_sensors"]["a"]
        sensor.update(
            kind="range_range_rate", reference_actor="b", standard_deviation=[1.0, 0.1]
        )
    with pytest.raises(ValueError, match=reason):
        AtomicJointTaskSession(**cfg)


def test_inputs_and_observations_do_not_alias(configuration):
    cfg = copy.deepcopy(configuration)
    s = AtomicJointTaskSession(**cfg)
    before = s.checkpoint()
    cfg["task"]["actions"].clear()
    view = s.observe()
    view["control"]["catalogue"].clear()
    view["joint_navigation"]["joint"]["state_si"][0] = 0.0
    assert s.checkpoint() == before
