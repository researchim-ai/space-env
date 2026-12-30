"""Report-free internal ticks retain public reports and atomic RF rollback."""

import copy

import pytest

from examples.modeling.fleet_monitoring_study import inputs
from space_env.industrial.adaptive_coverage import AdaptiveCoverageSession
from space_env.tasks.geodata_adaptive import compile_geo_adaptive


@pytest.fixture
def runtime():
    return AdaptiveCoverageSession(
        compile_geo_adaptive(*inputs())["configuration"]
    )._runtime


def test_report_modes_have_identical_native_state(runtime):
    a = runtime.fork()._backend.mission
    b = runtime.fork()._backend.mission
    returned = a.step(2.0, {})
    assert b.step(2.0, {}, _emit_report=False) == {}
    assert a.report() == b.report()
    assert returned == b.report()
    assert a.clock == b.clock == 2.0


def test_internal_step_never_materializes_report(runtime, monkeypatch):
    mission = runtime._backend.mission

    def fail():
        raise AssertionError("discarded report materialized")

    monkeypatch.setattr(mission, "report", fail)
    mission.step(2.0, {}, _emit_report=False)
    assert mission.clock == 2.0


def test_radio_history_and_live_state_roll_back_after_append(runtime, monkeypatch):
    mission = runtime._backend.mission
    mission.step(2.0, {})
    before = copy.deepcopy(mission.report())
    radio = mission.radio_network
    intervals = radio.intervals
    transitions = radio.transitions
    original = radio.integrate

    def fail(*args, **kwargs):
        original(*args, **kwargs)
        raise ValueError("injected after RF history append")

    monkeypatch.setattr(radio, "integrate", fail)
    with pytest.raises(ValueError, match="injected"):
        mission.step(2.0, {}, _emit_report=False)
    assert mission.report() == before
    assert radio.intervals is intervals and radio.transitions is transitions


def test_default_report_failure_still_rolls_back(runtime, monkeypatch):
    mission = runtime._backend.mission
    before = copy.deepcopy(mission.report())
    report = mission.report

    def fail():
        raise ValueError("report projection failed")

    monkeypatch.setattr(mission, "report", fail)
    with pytest.raises(ValueError, match="projection"):
        mission.step(2.0, {})
    monkeypatch.setattr(mission, "report", report)
    assert mission.report() == before


def test_report_selector_is_strict_and_rejected_without_effect(runtime):
    mission = runtime._backend.mission
    before = mission.report()
    with pytest.raises(ValueError):
        mission.step(2.0, {}, _emit_report=1)
    assert mission.report() == before
