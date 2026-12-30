"""Causality, acquisition-order replay, packet identity and native integration."""

import copy

import numpy as np
import pytest

from space_env.navigation.joint import (
    JointCartesianEstimate,
    covariance_matrix,
    unknown_relative_covariance_bound,
)
from space_env.navigation.joint_stream import (
    JointNavigationStream,
    JointPositionPacket,
    native_position_packets,
    predict_central_joint,
)
from space_env.simulation.snapshot import digest

EPOCH = "2026-07-18T12:00:00.000000000Z"


def prior(covariance=None):
    p = np.kron([[1.0, 0.6], [0.6, 1.0]], np.diag([16.0] * 3 + [0.04] * 3))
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
        covariance_si=p.tolist() if covariance is None else covariance,
    )


def packet(actor="a", identity="0", acquired=0.0, received=0.0):
    return JointPositionPacket(
        actor=actor,
        packet_id=identity,
        epoch_utc=EPOCH,
        acquired_sec=acquired,
        received_sec=received,
        value_si=[-7e6 + 0.1, 0.2, 0.3] if actor == "a" else [-7e6, 5.1, 99.9],
        noise_covariance_si=np.eye(3).tolist(),
    )


def reseal(payload):
    payload["sha256"] = digest({k: v for k, v in payload.items() if k != "sha256"})
    return payload


def test_late_packet_replay_equals_chronological_fusion_and_batch_order():
    early = packet("a", acquired=0.0, received=3.0)
    later = packet("b", acquired=1.0, received=1.0)
    stream = JointNavigationStream(prior())
    interim = stream.receive(at_sec=1.0, packets=[later])
    assert interim["measurement_count"] == 1
    actual = stream.receive(at_sec=5.0, packets=[early])
    batch = JointNavigationStream(prior())
    assert batch.receive(at_sec=5.0, packets=[later, early]) == actual
    ontime = JointNavigationStream(prior())
    ontime.receive(at_sec=0.0, packets=[early.model_copy(update={"received_sec": 0.0})])
    assert ontime.receive(at_sec=5.0, packets=[later]) == actual
    assert actual["diagnostics"][0]["actor"] == "a"
    assert actual["time_sec"] == 5.0


def test_identical_retransmissions_do_not_shrink_covariance():
    s = JointNavigationStream(prior())
    value = packet()
    original = s.receive(at_sec=0.0, packets=[value])
    checkpoint = s.checkpoint()
    assert s.receive(at_sec=0.0, packets=[value, value]) == original
    assert s.checkpoint() == checkpoint


@pytest.mark.parametrize(
    "change",
    [
        {"received_sec": 0.1},
        {"value_si": [-7e6, 2.0, 1.0]},
        {"dropped": True, "value_si": None, "noise_covariance_si": None},
    ],
)
def test_conflicting_retransmission_rolls_back_entire_batch(change):
    s = JointNavigationStream(prior())
    s.receive(at_sec=0.0, packets=[packet()])
    before = s.checkpoint()
    value = packet().model_dump(mode="json")
    value.update(change)
    with pytest.raises(ValueError, match="conflicting"):
        s.receive(at_sec=2.0, packets=[packet("b"), value])
    assert s.checkpoint() == before


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"received_sec": 2.0}, "undelivered"),
        ({"actor": "outsider"}, "actor/epoch"),
        ({"epoch_utc": "2026-07-17T12:00:00Z"}, "actor/epoch"),
    ],
)
def test_future_and_incompatible_packets_rejected_atomically(change, reason):
    s = JointNavigationStream(prior())
    value = packet().model_dump(mode="json")
    value.update(change)
    before = s.checkpoint()
    with pytest.raises(ValueError, match=reason):
        s.receive(at_sec=1.0, packets=[value])
    assert s.checkpoint() == before


def test_dropped_notices_dont_update_state_and_cannot_have_values():
    p = JointPositionPacket(
        actor="a",
        packet_id="missing",
        epoch_utc=EPOCH,
        acquired_sec=0.0,
        received_sec=1.0,
        dropped=True,
    )
    s = JointNavigationStream(prior())
    actual = s.receive(at_sec=1.0, packets=[p])
    blank = JointNavigationStream(prior()).receive(at_sec=1.0, packets=[])
    assert actual["joint"] == blank["joint"]
    assert actual["measurement_count"] == 0 and actual["dropped_count"] == 1
    with pytest.raises(ValueError, match="must not contain"):
        JointPositionPacket.model_validate({**p.model_dump(), "value_si": [0.0] * 3})


def test_failed_update_does_not_commit_time_or_ledger():
    s = JointNavigationStream(prior(np.zeros((12, 12)).tolist()))
    p = packet().model_dump()
    p["noise_covariance_si"] = np.zeros((3, 3)).tolist()
    before = s.checkpoint()
    with pytest.raises(ValueError, match="positive definite"):
        s.receive(at_sec=1.0, packets=[p])
    assert s.checkpoint() == before


def test_packet_ledger_budget_exhaustion_and_backwards_clock():
    s = JointNavigationStream(prior(), {"max_packets": 1})
    s.receive(at_sec=1.0, packets=[packet()])
    before = s.checkpoint()
    with pytest.raises(ValueError, match="ledger budget"):
        s.receive(at_sec=2.0, packets=[packet("b")])
    with pytest.raises(ValueError, match="monotonic"):
        s.receive(at_sec=0.0, packets=[])
    assert s.checkpoint() == before


def test_observations_and_checkpoint_are_owned_copies():
    s = JointNavigationStream(prior())
    s.receive(at_sec=1.0, packets=[packet()])
    before = s.checkpoint()
    view = s.observe()
    view["diagnostics"][0]["innovation_si"][0] = 123.0
    view["joint"]["covariance_si"][0][0] = -1.0
    assert s.checkpoint() == before
    restored = JointNavigationStream.from_checkpoint(before)
    assert restored.receive(
        at_sec=4.0, packets=[packet("b", received=3.0)]
    ) == s.receive(at_sec=4.0, packets=[packet("b", received=3.0)])


@pytest.mark.parametrize("field", ["observation_sha256", "model_sources", "packets"])
def test_resealed_checkpoint_tampering_rejected(field):
    s = JointNavigationStream(prior())
    s.receive(at_sec=1.0, packets=[packet()])
    cp = s.checkpoint()
    if field == "observation_sha256":
        cp[field] = "0" * 64
    elif field == "model_sources":
        cp[field] = {}
    else:
        cp[field].append(copy.deepcopy(cp[field][0]))
    with pytest.raises(ValueError, match="mismatch"):
        JointNavigationStream.from_checkpoint(reseal(cp))


def test_central_joint_matches_independent_marginal_propagation_when_uncorrelated():
    from space_env.navigation.models import predict

    p = np.diag([16.0] * 3 + [0.04] * 3)
    initial = prior(np.kron(np.eye(2), p).tolist())
    actual = predict_central_joint(initial, 8.0, np.eye(6) * 1e-4)
    for offset in (0, 6):
        x, cov = predict(initial.state_si[offset : offset + 6], p, 8.0, 1e-4)
        np.testing.assert_allclose(
            actual.state_si[offset : offset + 6], x, atol=1e-7, rtol=1e-12
        )
        np.testing.assert_allclose(
            np.asarray(actual.covariance_si)[offset : offset + 6, offset : offset + 6],
            cov,
            atol=1e-8,
            rtol=1e-9,
        )
    np.testing.assert_array_equal(
        np.asarray(actual.covariance_si)[:6, 6:], np.zeros((6, 6))
    )


def test_common_acceleration_noise_reaches_cross_covariance():
    initial = prior(np.eye(12).tolist())
    q = np.kron([[1.0, 0.75], [0.75, 1.0]], np.eye(3) * 0.01)
    common = predict_central_joint(initial, 2.0, q)
    independent = predict_central_joint(initial, 2.0, np.eye(6) * 0.01)
    assert np.linalg.norm(np.asarray(common.covariance_si)[:6, 6:]) > 0.01
    assert np.trace(common.relative()["covariance_si"]) < np.trace(
        independent.relative()["covariance_si"]
    )


def test_adapter_uses_raw_values_not_native_posterior_diagnostics():
    row = {
        "sample_id": 0,
        "kind": "cartesian_position",
        "frame": "GCRS",
        "acquired_sec": 0.0,
        "received_sec": 1.0,
        "dropped": False,
        "value": [-7e6, 1.0, 0.0],
        "noise_covariance": np.eye(3).tolist(),
        "filter": {"estimate_si": [999.0] * 6},
    }
    before = copy.deepcopy(row)
    p = native_position_packets("a", [row], EPOCH)[0]
    assert p.value_si == tuple(row["value"])
    assert "filter" not in p.model_dump()
    assert row == before
    with pytest.raises(ValueError, match="Cartesian GCRS"):
        native_position_packets("a", [{**row, "kind": "range_range_rate"}], EPOCH)


def test_extreme_covariance_normalization_fails_cleanly_and_finite_symmetrization():
    matrix = np.eye(12) * 1e-300
    matrix[0, 6] = matrix[6, 0] = 1e300
    with pytest.raises(ValueError, match="numeric range"):
        covariance_matrix(matrix, 12)
    assert np.isfinite(covariance_matrix(np.eye(12) * 1e308, 12)).all()
    with pytest.raises(ValueError, match="numeric range"):
        unknown_relative_covariance_bound(np.eye(6) * 1e308, np.eye(6) * 1e308)


def test_model_copy_cannot_bypass_packet_validation():
    s = JointNavigationStream(prior())
    malformed = packet().model_copy(update={"received_sec": -1.0})
    with pytest.raises(ValueError):
        s.receive(at_sec=0.0, packets=[malformed])
    assert s.observe()["received_packet_count"] == 0


def test_model_copy_cannot_bypass_prior_validation():
    malformed = prior().model_copy(update={"covariance_si": ((-1.0,),)})
    with pytest.raises(ValueError):
        JointNavigationStream(malformed)


def test_relative_packet_after_delay_matches_direct_joint_update():
    p = JointPositionPacket(
        actor="relative",
        packet_id="camera-0",
        epoch_utc=EPOCH,
        acquired_sec=0.0,
        received_sec=3.0,
        value_si=[0.0, 5.1, 99.9],
        noise_covariance_si=(np.eye(3) * 0.1).tolist(),
    )
    direct, _ = prior().update(
        actor="relative",
        value_si=p.value_si,
        noise_covariance_si=p.noise_covariance_si,
        at_sec=0.0,
        epoch_utc=EPOCH,
    )
    expected = predict_central_joint(direct, 4.0, np.zeros((6, 6)))
    s = JointNavigationStream(prior())
    s.receive(at_sec=2.0, packets=[])
    actual = s.receive(at_sec=4.0, packets=[p])
    assert actual["joint"] == expected.model_dump(mode="json")
    assert actual["diagnostics"][0]["actor"] == "relative"


def test_stream_rejects_nonorbital_prior():
    value = prior().model_dump(mode="json")
    value["state_si"][:3] = [0.0, 0.0, 0.0]
    with pytest.raises(ValueError, match="applicability"):
        JointNavigationStream(value)


@pytest.fixture(scope="module")
def native_configuration():
    from space_env.navigation.keepout_missions import keepout_mission

    cfg = keepout_mission()["configuration"]
    scenario, sensors = cfg["scenario"], cfg["task"]["navigation_sensors"]
    scenario["definition"]["horizon_sec"] = 8.0
    for actor, sensor in sensors.items():
        sensor.update(
            cadence_sec=2.0,
            latency_sec=1.5 if actor == "a" else 0.25,
            continuous_power_w=0.0,
            minimum_soc=0.0,
        )
    a, b = [np.asarray(sensors[k]["initial_covariance_si"]) for k in ("a", "b")]
    cross = np.diag(np.sqrt(np.diag(a) * np.diag(b))) * 0.6
    joint = JointCartesianEstimate(
        actors=("a", "b"),
        epoch_utc=scenario["definition"]["orbits"]["a"]["initial"]["epoch_utc"],
        at_sec=0.0,
        state_si=sensors["a"]["initial_estimate_si"]
        + sensors["b"]["initial_estimate_si"],
        covariance_si=np.block([[a, cross], [cross.T, b]]).tolist(),
    )
    return {
        "scenario": scenario,
        "sensors": sensors,
        "prior": joint.model_dump(mode="json"),
    }


def test_native_joint_delivery_checkpoint_and_idempotency(native_configuration):
    from space_env.navigation.joint_coast import JointCoastNavigation

    s = JointCoastNavigation(**native_configuration)
    assert s.observe()["measurement_count"] == 0
    a = s.advance(1.0, expected_revision=0, idempotency_key="one")
    assert a["measurement_count"] == 1
    assert a["diagnostics"][0]["actor"] == "b"
    a["joint"]["state_si"][0] = 999.0
    original = s.checkpoint()
    assert (
        s.advance(1.0, expected_revision=0, idempotency_key="one")["joint"]["state_si"][
            0
        ]
        < 0
    )
    assert s.checkpoint() == original
    with pytest.raises(ValueError, match="idempotency conflict"):
        s.advance(2.0, expected_revision=0, idempotency_key="one")
    restored = JointCoastNavigation.from_checkpoint(original)
    actual = s.advance(3.0, expected_revision=1, idempotency_key="two")
    assert restored.advance(3.0, expected_revision=1, idempotency_key="two") == actual
    assert actual["measurement_count"] == 4
    text = str(actual)
    assert "truth" not in text and "true_bias" not in text
    assert s.observe() == actual


def test_native_joint_failure_does_not_advance_native_or_stream(native_configuration):
    from space_env.navigation.joint_coast import JointCoastNavigation

    cfg = copy.deepcopy(native_configuration)
    cfg["settings"] = {"horizon_sec": 8.0, "max_packets": 1}
    s = JointCoastNavigation(**cfg)
    before = s.checkpoint()
    with pytest.raises(ValueError, match="budget"):
        s.advance(4.0, expected_revision=0, idempotency_key="overflow")
    assert s.checkpoint() == before
    assert s._native.observe("a")["time_sec"] == 0.0


@pytest.mark.parametrize(
    "mutation,reason",
    [("force", "central gravity"), ("epoch", "epochs"), ("marginal", "marginals")],
)
def test_unsupported_native_contract_rejected(native_configuration, mutation, reason):
    from space_env.navigation.joint_coast import JointCoastNavigation

    cfg = copy.deepcopy(native_configuration)
    if mutation == "force":
        cfg["scenario"]["definition"]["orbits"]["a"]["forces"]["j2"] = True
    elif mutation == "epoch":
        cfg["prior"]["epoch_utc"] = "2026-07-17T00:00:00Z"
    else:
        cfg["prior"]["state_si"][0] += 1.0
    with pytest.raises(ValueError, match=reason):
        JointCoastNavigation(**cfg)


def test_native_checkpoint_forged_observation_hash_rejected(native_configuration):
    from space_env.navigation.joint_coast import JointCoastNavigation

    s = JointCoastNavigation(**native_configuration)
    cp = s.checkpoint()
    cp["observation_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="replay mismatch"):
        JointCoastNavigation.from_checkpoint(reseal(cp))


def test_native_out_of_horizon_advance_is_atomic(native_configuration):
    from space_env.navigation.joint_coast import JointCoastNavigation

    s = JointCoastNavigation(**native_configuration)
    before = s.checkpoint()
    with pytest.raises(ValueError, match="horizon"):
        s.advance(9.0, expected_revision=0, idempotency_key="too-far")
    assert s.checkpoint() == before
