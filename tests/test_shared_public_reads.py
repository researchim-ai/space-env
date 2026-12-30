"""No stale same-clock state, leaked mutable values or changed causal transitions."""

import pytest

from examples.modeling.shared_reads_study import paired
from examples.modeling.thermal_recovery_study import inputs
from space_env.industrial.adaptive_coverage import AdaptiveCoverageSession
from space_env.tasks.geodata_adaptive import compile_geo_adaptive


@pytest.mark.parametrize("profile", ["heated", "reserve", "priority-limited"])
def test_uncached_reference_has_identical_native_history(profile):
    values = list(inputs(profile))
    values[3]["event_wait"] = {}
    report = paired(compile_geo_adaptive(*values)["configuration"])
    assert report["terminal"] and report["exact_transition_and_checkpoint_parity"]
    assert report["shared"]["reads"]["observe"] < report["uncached"]["reads"]["observe"]


def test_same_clock_fault_invalidates_the_next_read_scope():
    session = AdaptiveCoverageSession(compile_geo_adaptive(*inputs())["configuration"])
    assert session.observe()["thermal"]["actors"]["a"]["faults"] == []
    runtime = session._runtime
    runtime.inject(
        [
            {
                "id": "fresh-fault",
                "type": "spacecraft_fault",
                "time_sec": 0.0,
                "source": "test",
                "reason": "same-clock change",
                "payload": {"actor": "a", "subsystem": "radio"},
            }
        ],
        expected_revision=runtime.revision,
        idempotency_key="fault",
    )
    assert session.observe()["thermal"]["actors"]["a"]["faults"] == ["radio"]
    assert session.observe()["native"]["time_sec"] == 0


def test_returned_observation_cannot_poison_later_reads():
    session = AdaptiveCoverageSession(compile_geo_adaptive(*inputs())["configuration"])
    expected = session.observe()
    corrupted = session.observe()
    corrupted["thermal"]["actors"]["a"]["nodes"]["hull"]["temperature_k"] = 999
    corrupted["planning_input"]["stations"]["Ground"]["outage"] = "poison"
    corrupted["adaptive"]["parents"].clear()
    assert session.observe() == expected
