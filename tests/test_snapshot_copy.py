"""Owned graph, extension fallback, transaction rollback and native witnesses."""

import copy

import numpy as np
import pytest

from examples.modeling.snapshot_copy_study import reference_algorithms, workload
from space_env.planning import PlanningRun
from space_env.runtime import AccessPolicy, MissionRuntime, RuntimeContractError
from space_env.simulation.snapshot import canonical_json


def runtime():
    w = workload("nominal", 2, 12.0)
    return MissionRuntime(
        w["scenario"], access=AccessPolicy(truth=True), audit_mode="compact"
    )


def test_fork_checkpoint_matches_original_and_all_copied_config_is_owned():
    parent = runtime()
    before = parent.checkpoint()
    fast = parent.fork()
    with reference_algorithms():
        original = parent.fork()
    assert canonical_json(fast.checkpoint()) == canonical_json(original.checkpoint())
    assert parent.checkpoint() == before
    name = next(iter(parent._backend.mission.ephemerides))
    # Control-plane originals, parsed definitions and mission input payloads
    # must each be owned; no sharing of JSON merely because it looks static.
    fast._original["definition"]["ephemerides"][name]["sha256"] = "changed-original"
    fast._spec.definition["ephemerides"][name]["sha256"] = "changed-spec"
    fast._backend.mission.spec["ephemerides"][name]["sha256"] = "changed-native"
    assert parent.checkpoint() == before


def test_capture_preserves_cycles_aliases_arrays_and_extension_hooks():
    parent = runtime()
    mission = parent._backend.mission
    shared = {"array": np.arange(6), "items": [1, {"a": 2}]}
    mission.probe = {"a": shared, "b": shared, "self": mission}
    mission.probe["cycle"] = mission.probe
    captured = parent._backend.capture()
    assert captured.probe["self"] is captured
    assert captured.probe["cycle"] is captured.probe
    assert captured.probe["a"] is captured.probe["b"]
    assert not np.shares_memory(captured.probe["a"]["array"], shared["array"])
    captured.probe["a"]["items"][1]["a"] = 99
    assert shared["items"][1]["a"] == 2


def test_control_plane_shared_definition_child_remains_one_owned_graph():
    parent = runtime()
    shared = {"nested": [True, 1, 1.0]}
    parent._spec.definition["probe"] = shared
    parent._original["probe"] = shared
    child = parent.fork()
    assert child._spec.definition["probe"] is child._original["probe"]
    assert child._original["probe"] is not shared
    assert [type(x) for x in child._original["probe"]["nested"]] == [bool, int, float]


def test_unknown_mission_subclass_uses_deepcopy_hook():
    parent = runtime()
    base = type(parent._backend.mission)
    called = []

    class Extension(base):
        def __deepcopy__(self, memo):
            called.append(True)
            clone = object.__new__(type(self))
            memo[id(self)] = clone
            clone.__dict__ = copy.deepcopy(self.__dict__, memo)
            return clone

    parent._backend.mission.__class__ = Extension
    clone = parent._backend.capture()
    assert type(clone) is Extension and called == [True]
    assert clone.spec is not parent._backend.mission.spec


def test_failed_native_mutation_rolls_back_owned_capture(monkeypatch):
    parent = runtime()
    before = parent.checkpoint()

    def broken(dt, active):
        mission = parent._backend.mission
        mission.clock += 1
        mission.remaining[next(iter(mission.remaining))] = -999
        mission.spec["products"][0]["priority"] = 999
        raise ValueError("controlled native failure")

    monkeypatch.setattr(parent._backend, "advance", broken)
    with pytest.raises(RuntimeContractError):
        parent.advance(2.0, expected_revision=0, idempotency_key="rollback")
    assert parent.checkpoint() == before


@pytest.mark.parametrize("mode", ["nominal", "ground_outage"])
def test_full_planning_checkpoint_and_restore_equal_reference(mode):
    w = workload(mode, 2, 12.0)
    fast = PlanningRun(w["scenario"], w["task"], w["policy"])
    fast.run()
    record = fast.checkpoint(compact=True)
    with reference_algorithms():
        original = PlanningRun(w["scenario"], w["task"], w["policy"])
        original.run()
        reference = original.checkpoint(compact=True)
        # Host timings/RSS are deliberately measured independently. Compare all
        # semantic fields without rewriting either original sealed checkpoint.
        excluded = {"measurements", "sha256"}
        assert canonical_json(
            {k: v for k, v in reference.items() if k not in excluded}
        ) == canonical_json({k: v for k, v in record.items() if k not in excluded})
    restored = PlanningRun.from_checkpoint(record)
    assert canonical_json(restored.checkpoint(compact=True)) == canonical_json(record)
