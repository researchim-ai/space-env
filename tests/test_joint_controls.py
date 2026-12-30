"""Known-control replay: clock ties, mass, RTN Jacobian and cancellation."""

import copy

import numpy as np
import pytest

from space_env.core.propulsion import G0_M_S2
from space_env.navigation.joint import JointCartesianEstimate
from space_env.navigation.joint_controls import ControlledJointStream, JointControl
from space_env.navigation.joint_stream import JointPositionPacket
from space_env.simulation.snapshot import digest

EPOCH = "2026-07-18T12:00:00.000000000Z"


def prior():
    return JointCartesianEstimate(
        actors=("a", "b"),
        epoch_utc=EPOCH,
        at_sec=0.0,
        state_si=[
            -7e6,
            0.0,
            0.0,
            0.0,
            0.0,
            -7546.0,
            -7e6,
            5.0,
            100.0,
            0.0,
            0.0,
            -7548.0,
        ],
        covariance_si=np.kron(
            [[1.0, 0.6], [0.6, 1.0]], np.diag([16.0] * 3 + [0.04] * 3)
        ).tolist(),
    )


def propulsion():
    return {
        a: {
            "initial_mass_kg": 100.0,
            "dry_mass_kg": 90.0,
            "isp_s": 300.0,
            "max_thrust_n": 4.0,
        }
        for a in ("a", "b")
    }


def burn(actor="a", end=4.0, frame="RTN", start=0.0, identity="burn"):
    return {
        "actor": actor,
        "command_id": identity,
        "kind": "finite_burn",
        "start_sec": start,
        "end_sec": end,
        "frame": frame,
        "direction": [0.0, 1.0, 0.0],
        "thrust_n": 2.0,
    }


def kick(actor="a", time=0.0):
    return {
        "actor": actor,
        "command_id": "kick",
        "kind": "impulse",
        "start_sec": time,
        "delta_v_m_s": [0.0, 0.0, 0.2],
        "velocity_covariance_si": (np.eye(3) * 0.01).tolist(),
    }


def packet():
    return JointPositionPacket(
        actor="a",
        packet_id="late",
        epoch_utc=EPOCH,
        acquired_sec=1.0,
        received_sec=5.0,
        value_si=[-6999996.0, 0.1, -7546.0],
        noise_covariance_si=np.eye(3).tolist(),
    )


def test_impulse_at_endpoint_once_and_same_time_measurement_order():
    s = ControlledJointStream(prior(), propulsion())
    p = JointPositionPacket(
        actor="a",
        packet_id="zero",
        epoch_utc=EPOCH,
        acquired_sec=0.0,
        received_sec=0.0,
        value_si=[-7e6 + 0.1, 0.2, 0.3],
        noise_covariance_si=np.eye(3).tolist(),
    )
    updated, _ = prior().update(
        actor="a",
        value_si=p.value_si,
        noise_covariance_si=p.noise_covariance_si,
        at_sec=0.0,
        epoch_utc=EPOCH,
    )
    result = s.receive(at_sec=0.0, packets=[p], controls=[kick()])
    expected = np.array(updated.state_si)
    expected[5] += 0.2
    np.testing.assert_allclose(result["joint"]["state_si"], expected, atol=1e-12)
    assert result["joint"]["covariance_si"][5][5] == pytest.approx(
        updated.covariance_si[5][5] + 0.01
    )
    assert result["nominal_mass_kg"]["a"] == pytest.approx(
        100 * np.exp(-0.2 / (300 * G0_M_S2))
    )
    assert s.receive(at_sec=0.0, packets=[p], controls=[kick()]) == result


@pytest.mark.parametrize("frame", ["GCRS", "RTN"])
def test_finite_burn_matches_independent_rk4_and_mass_balance(frame):
    from space_env.navigation.models import predict
    from space_env.validation.rtn_reference import integrate_rtn

    s = ControlledJointStream(prior(), propulsion())
    result = s.receive(at_sec=8.0, packets=[], controls=[burn(frame=frame)])
    if frame == "RTN":
        expected = integrate_rtn(
            prior().state_si[:6],
            mass_kg=100.0,
            thrust_n=2.0,
            isp_s=300.0,
            duration_sec=4.0,
            horizon_sec=8.0,
            direction_rtn=(0.0, 1.0, 0.0),
        )
        np.testing.assert_allclose(
            result["joint"]["state_si"][:6], expected["state_si"], atol=2e-7, rtol=1e-12
        )
    other, _ = predict(prior().state_si[6:], np.eye(6), 8.0, 0.0)
    np.testing.assert_allclose(
        result["joint"]["state_si"][6:], other, atol=1e-7, rtol=1e-12
    )
    assert result["nominal_mass_kg"]["a"] == pytest.approx(
        100.0 - 8.0 / (300 * G0_M_S2)
    )
    assert result["nominal_mass_kg"]["b"] == 100.0
    assert np.linalg.eigvalsh(result["joint"]["covariance_si"]).min() > 0


def test_late_packet_replays_both_controls_and_measurements():
    s = ControlledJointStream(prior(), propulsion())
    s.receive(at_sec=2.0, packets=[], controls=[burn()])
    result = s.receive(at_sec=8.0, packets=[packet()])
    batch = ControlledJointStream(prior(), propulsion())
    assert batch.receive(at_sec=8.0, packets=[packet()], controls=[burn()]) == result
    restored = ControlledJointStream.from_checkpoint(s.checkpoint())
    assert restored.observe() == result


def test_cancellation_shortens_and_never_resurrects_burn():
    s = ControlledJointStream(prior(), propulsion())
    s.receive(at_sec=2.0, packets=[], controls=[burn(end=6.0)])
    cancelled = burn(end=2.0)
    actual = s.receive(at_sec=4.0, packets=[], controls=[cancelled])
    reference = ControlledJointStream(prior(), propulsion())
    assert reference.receive(at_sec=4.0, packets=[], controls=[cancelled]) == actual
    cp = s.checkpoint()
    with pytest.raises(ValueError, match="conflicting control"):
        s.receive(at_sec=5.0, packets=[], controls=[burn(end=6.0)])
    assert s.checkpoint() == cp
    assert s.receive(at_sec=8.0, packets=[], controls=[cancelled])["nominal_mass_kg"][
        "a"
    ] == pytest.approx(100.0 - 4.0 / (300 * G0_M_S2))


def test_both_actors_can_burn_and_end_independently():
    s = ControlledJointStream(prior(), propulsion())
    result = s.receive(
        at_sec=8.0,
        packets=[],
        controls=[burn(), burn(actor="b", end=6.0, frame="GCRS")],
    )
    assert result["control_count"] == 2
    assert result["nominal_mass_kg"]["b"] < result["nominal_mass_kg"]["a"] < 100.0
    assert np.linalg.norm(np.asarray(result["joint"]["covariance_si"])[:6, 6:]) > 0


@pytest.mark.parametrize(
    "commands,reason",
    [
        ([burn(), burn(start=2.0, end=6.0, identity="overlap")], "overlapping"),
        ([burn(), kick(time=1.0)], "impulse during"),
        ([burn(actor="unknown")], "unknown actor"),
        ([burn(start=2.0, end=4.0)], "future"),
        ([{**burn(), "thrust_n": 5.0}], "hardware"),
    ],
)
def test_invalid_command_batches_are_atomic(commands, reason):
    s = ControlledJointStream(prior(), propulsion())
    cp = s.checkpoint()
    with pytest.raises(ValueError, match=reason):
        s.receive(
            at_sec=1.0 if reason == "future" else 8.0, packets=[], controls=commands
        )
    assert s.checkpoint() == cp


def test_exhaustion_rolls_back_controls_packets_and_clock():
    prop = propulsion()
    prop["a"]["initial_mass_kg"] = 90.0001
    s = ControlledJointStream(prior(), prop)
    cp = s.checkpoint()
    with pytest.raises(ValueError, match="exhausts"):
        s.receive(at_sec=8.0, packets=[packet()], controls=[burn()])
    assert s.checkpoint() == cp


def test_packet_failure_does_not_commit_new_command():
    s = ControlledJointStream(prior(), propulsion())
    cp = s.checkpoint()
    with pytest.raises(ValueError, match="undelivered"):
        s.receive(at_sec=2.0, packets=[packet()], controls=[burn()])
    assert s.checkpoint() == cp


def test_impulse_then_burn_has_rocket_mass_and_no_duplicate_delta_v():
    s = ControlledJointStream(prior(), propulsion())
    s.receive(at_sec=2.0, packets=[], controls=[kick()])
    result = s.receive(at_sec=8.0, packets=[], controls=[burn(start=2.0, end=6.0)])
    assert result["nominal_mass_kg"]["a"] == pytest.approx(
        100 * np.exp(-0.2 / (300 * G0_M_S2)) - 8 / (300 * G0_M_S2)
    )
    batch = ControlledJointStream(prior(), propulsion())
    assert (
        batch.receive(
            at_sec=8.0, packets=[], controls=[kick(), burn(start=2.0, end=6.0)]
        )
        == result
    )


@pytest.mark.parametrize("mutation", ["observation", "command", "duplicate"])
def test_resealed_checkpoint_forgery_rejected(mutation):
    s = ControlledJointStream(prior(), propulsion())
    s.receive(at_sec=4.0, packets=[], controls=[burn()])
    cp = s.checkpoint()
    if mutation == "observation":
        cp["observation_sha256"] = "0" * 64
    elif mutation == "command":
        cp["controls"][0]["thrust_n"] = 1.0
    else:
        cp["controls"].append(copy.deepcopy(cp["controls"][0]))
    cp["sha256"] = digest({k: v for k, v in cp.items() if k != "sha256"})
    with pytest.raises(ValueError, match="mismatch"):
        ControlledJointStream.from_checkpoint(cp)


@pytest.mark.parametrize(
    "change",
    [
        {"direction": [2.0, 0.0, 0.0]},
        {"frame": "BODY"},
        {"end_sec": -1.0},
        {"velocity_covariance_si": np.eye(3).tolist()},
    ],
)
def test_invalid_burn_models(change):
    with pytest.raises(ValueError):
        JointControl.model_validate({**burn(), **change})


@pytest.mark.parametrize(
    "profile",
    ["rtn_blackout", "rtn_cancel", "dual_burn", "impulse_then_rtn", "biased_rtn"],
)
def test_native_known_control_bridge_and_replay(profile):
    from examples.modeling.controlled_joint_study import run

    _cfg, trace, histories, controls, checkpoint, d = run(profile)
    assert d["checkpoint_continuation_equal"] and d["batch_stream_equal"]
    assert len(trace) == 5 and trace[-1]["time_sec"] == 8.0
    assert trace[-1]["control_count"] == (
        2 if profile in {"dual_burn", "impulse_then_rtn"} else 1
    )
    for actor in ("a", "b"):
        assert all(row["received_sec"] <= 8.0 for row in histories[actor])
        if profile != "biased_rtn":
            assert d["actual_mass_kg"][actor] == pytest.approx(
                d["nominal_mass_kg"][actor], abs=1e-10
            )
    if profile == "rtn_blackout":
        assert d["position_error_m"]["a"] < 1e-6
        assert d["measurement_count"] == 0
    elif profile == "rtn_cancel":
        assert controls[0]["end_sec"] == 2.0
        assert d["nominal_mass_kg"]["a"] == pytest.approx(100.0 - 4.0 / (300 * G0_M_S2))
    elif profile == "biased_rtn":
        assert d["actual_mass_kg"]["a"] < d["nominal_mass_kg"]["a"]
        assert "thrust_scale" not in str(controls)
    assert "actual_mass_kg" not in str(trace) and "finite_burn_error" not in str(trace)
    assert ControlledJointStream.from_checkpoint(checkpoint).observe() == trace[-1]


def test_task_navigation_exports_are_owned_and_cancellation_is_remembered():
    from examples.modeling.controlled_joint_study import configuration
    from space_env.tasks.session import TaskSession

    cfg = configuration("rtn_cancel")
    task = TaskSession(cfg["scenario"], cfg["task"])
    task.step(
        {"a": ["burn_a"]}, expected_revision=0, idempotency_key="burn", advance_sec=2.0
    )
    task.step(
        {"a": ["stop"]}, expected_revision=1, idempotency_key="stop", advance_sec=2.0
    )
    task.step(
        {"a": ["wait"]}, expected_revision=2, idempotency_key="coast", advance_sec=2.0
    )
    original = task.navigation_controls("a")
    assert original[0]["end_sec"] == 2.0
    altered = task.navigation_controls("a")
    altered[0]["end_sec"] = 999.0
    assert task.navigation_controls("a") == original
    samples = task.navigation_history("a")
    samples.clear()
    assert task.navigation_history("a")
