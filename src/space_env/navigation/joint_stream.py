"""Bounded causal packet replay for two-actor central-gravity estimation.

Replay starts at the declared prior, in acquisition order, not arrival order.
Only delivered packets enter the ledger. No control or future truth interface.
"""

from __future__ import annotations

import copy
from threading import RLock
from typing import Literal

import numpy as np
from pydantic import ConfigDict, Field, model_validator
from scipy.integrate import solve_ivp

from space_env.core.constants import MU_EARTH, R_EARTH_EQUATOR
from space_env.navigation.joint import JointCartesianEstimate, covariance_matrix
from space_env.runtime.schema import FiniteScalar, StrictModel
from space_env.simulation.snapshot import digest


class JointPositionPacket(StrictModel):
    model_config = ConfigDict(revalidate_instances="always")
    packet_id: str = Field(min_length=1, max_length=128)
    actor: str = Field(min_length=1, max_length=128)
    epoch_utc: str = Field(min_length=1, max_length=128)
    frame: Literal["GCRS"] = "GCRS"
    acquired_sec: float = Field(ge=0, le=1e9, strict=True)
    received_sec: float = Field(ge=0, le=1e9, strict=True)
    dropped: bool = Field(default=False, strict=True)
    value_si: tuple[FiniteScalar, FiniteScalar, FiniteScalar] | None = None
    noise_covariance_si: tuple[tuple[FiniteScalar, ...], ...] | None = None

    @model_validator(mode="after")
    def measurement(self):
        if self.received_sec < self.acquired_sec:
            raise ValueError("packet reception precedes acquisition")
        if self.dropped:
            if self.value_si is not None or self.noise_covariance_si is not None:
                raise ValueError("dropped packet must not contain a measurement")
        elif self.value_si is None or self.noise_covariance_si is None:
            raise ValueError("measurement value and covariance required")
        else:
            covariance_matrix(self.noise_covariance_si, 3)
        return self


class JointStreamSettings(StrictModel):
    model_config = ConfigDict(revalidate_instances="always")
    horizon_sec: float = Field(default=100.0, gt=0, le=3600, strict=True)
    max_packets: int = Field(default=256, ge=1, le=2048, strict=True)
    # Acceleration errors [a.ax,a.ay,a.az,b.ax,b.ay,b.az], continuous white PSD.
    acceleration_psd_si: tuple[tuple[FiniteScalar, ...], ...] = (
        (0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
    ) * 6

    @model_validator(mode="after")
    def noise(self):
        covariance_matrix(self.acceleration_psd_si, 6)
        return self


def predict_central_joint(prior, at_sec, acceleration_psd_si):
    """Nonlinear two-body means and small-error joint covariance, no controls."""
    if isinstance(at_sec, bool) or not np.isfinite(at_sec):
        raise ValueError("finite central prediction clock required")
    if at_sec == prior.at_sec:
        return prior
    if not prior.at_sec < at_sec <= prior.at_sec + 3600:
        raise ValueError("bounded forward central prediction required")
    noise = np.zeros((12, 12))
    velocity = [3, 4, 5, 9, 10, 11]
    noise[np.ix_(velocity, velocity)] = covariance_matrix(acceleration_psd_si, 6)

    def derivative(clock, value):
        means = value[:12]
        jac = np.zeros((12, 12))
        rate = np.zeros(12)
        for offset in (0, 6):
            r = means[offset : offset + 3]
            v = means[offset + 3 : offset + 6]
            radius = np.linalg.norm(r)
            if not R_EARTH_EQUATOR < radius <= 1e9 or np.linalg.norm(v) > 1e5:
                raise ValueError("joint estimate outside Earth-orbit applicability")
            rate[offset : offset + 3] = v
            rate[offset + 3 : offset + 6] = -MU_EARTH * r / radius**3
            jac[offset : offset + 3, offset + 3 : offset + 6] = np.eye(3)
            jac[offset + 3 : offset + 6, offset : offset + 3] = MU_EARTH * (
                3 * np.outer(r, r) / radius**5 - np.eye(3) / radius**3
            )
        p = value[12:].reshape(12, 12)
        return np.concatenate((rate, (jac @ p + p @ jac.T + noise).ravel()))

    solution = solve_ivp(
        derivative,
        (prior.at_sec, at_sec),
        np.concatenate((prior.state_si, np.asarray(prior.covariance_si).ravel())),
        method="DOP853",
        rtol=1e-10,
        atol=1e-10,
        max_step=5.0,
    )
    if not solution.success or not np.isfinite(solution.y[:, -1]).all():
        raise ValueError("joint central prediction failed")
    final = solution.y[:, -1]
    return JointCartesianEstimate(
        actors=prior.actors,
        epoch_utc=prior.epoch_utc,
        at_sec=at_sec,
        state_si=final[:12].tolist(),
        covariance_si=covariance_matrix(final[12:].reshape(12, 12), 12).tolist(),
    )


def native_position_packets(actor, history, epoch_utc):
    """Adapt received NavigationSession history; never use its EKF posterior.

    Dropped sample notices retain identity. Filter diagnostics/unavailability
    labels are not measurements. Partial public last-sample views are not a
    substitute for complete history.
    """
    packets = []
    for row in history:
        if type(row.get("sample_id")) is not int or row["sample_id"] < 0:
            raise ValueError("nonnegative native sample identity required")
        if row.get("kind") != "cartesian_position" or row.get("frame") != "GCRS":
            raise ValueError("native adapter requires Cartesian GCRS position packets")
        packets.append(
            JointPositionPacket(
                actor=actor,
                packet_id=str(row["sample_id"]),
                epoch_utc=epoch_utc,
                acquired_sec=row["acquired_sec"],
                received_sec=row["received_sec"],
                dropped=row["dropped"],
                value_si=None if row["dropped"] else row["value"],
                noise_covariance_si=None if row["dropped"] else row["noise_covariance"],
            )
        )
    return packets


class JointNavigationStream:
    """Transactional received-packet ledger, deterministic bounded full replay.

    Packet key is (actor, packet_id). Identical retransmission is a no-op;
    conflicting payload/reception time is an error. Replays are small-EKF
    approximations, not a nonlinear smoother or a collision risk model.
    """

    def __init__(self, prior, settings=None):
        self._prior = JointCartesianEstimate.model_validate(prior)
        self._settings = JointStreamSettings.model_validate(
            {} if settings is None else settings
        )
        if self._prior.at_sec != 0.0:
            raise ValueError("stream prior must start at zero")
        for offset in (0, 6):
            x = np.asarray(self._prior.state_si[offset : offset + 6])
            if (
                not R_EARTH_EQUATOR < np.linalg.norm(x[:3]) <= 1e9
                or np.linalg.norm(x[3:]) > 1e5
            ):
                raise ValueError("joint prior outside Earth-orbit applicability")
        self._posterior = self._prior
        self._packets = {}
        self._diagnostics = []
        self._lock = RLock()

    def receive(self, *, at_sec, packets):
        with self._lock:
            if (
                isinstance(at_sec, bool)
                or not np.isfinite(at_sec)
                or not self._posterior.at_sec <= at_sec <= self._settings.horizon_sec
            ):
                raise ValueError("stream clock must be monotonic and within horizon")
            if (
                not isinstance(packets, (list, tuple))
                or len(packets) > self._settings.max_packets
            ):
                raise ValueError("packet batch budget exceeded")
            ledger = dict(self._packets)
            for value in packets:
                packet = JointPositionPacket.model_validate(value)
                if (
                    packet.actor not in (*self._prior.actors, "relative")
                    or packet.epoch_utc != self._prior.epoch_utc
                ):
                    raise ValueError("packet actor/epoch mismatch")
                if (
                    packet.received_sec > at_sec
                    or packet.acquired_sec > self._settings.horizon_sec
                ):
                    raise ValueError("undelivered or out-of-horizon packet forbidden")
                key = (packet.actor, packet.packet_id)
                if key in ledger and ledger[key] != packet:
                    raise ValueError("conflicting packet identity")
                ledger[key] = packet
            if len(ledger) > self._settings.max_packets:
                raise ValueError("packet ledger budget exceeded")
            if (
                ledger == self._packets
                and at_sec == self._posterior.at_sec
                and self._reuse_allowed()
            ):
                return self.observe()
            posterior, diagnostics = self._evaluate(ledger, at_sec)
            # Validate everything the public view will compute before commit.
            digest(
                {
                    "joint": posterior.model_dump(mode="json"),
                    "relative": posterior.relative(),
                    "diagnostics": diagnostics,
                }
            )
            self._posterior, self._packets, self._diagnostics = (
                posterior,
                ledger,
                diagnostics,
            )
            return self.observe()

    def _reuse_allowed(self):
        return True

    def _evaluate(self, ledger, at_sec):
        posterior = self._prior
        diagnostics = []
        for packet in sorted(
            ledger.values(), key=lambda p: (p.acquired_sec, p.actor, p.packet_id)
        ):
            if packet.dropped:
                continue
            posterior = predict_central_joint(
                posterior, packet.acquired_sec, self._settings.acceleration_psd_si
            )
            posterior, info = posterior.update(
                actor=packet.actor,
                value_si=packet.value_si,
                noise_covariance_si=packet.noise_covariance_si,
                at_sec=packet.acquired_sec,
                epoch_utc=packet.epoch_utc,
            )
            diagnostics.append({"packet_id": packet.packet_id, **info})
        posterior = predict_central_joint(
            posterior, at_sec, self._settings.acceleration_psd_si
        )
        return posterior, diagnostics

    def observe(self):
        with self._lock:
            return {
                "schema": "space-env.joint-navigation-observation/1",
                "time_sec": self._posterior.at_sec,
                "joint": self._posterior.model_dump(mode="json"),
                "relative": self._posterior.relative(),
                "received_packet_count": len(self._packets),
                "measurement_count": len(self._diagnostics),
                "dropped_count": sum(p.dropped for p in self._packets.values()),
                "diagnostics": copy.deepcopy(self._diagnostics),
                "scope": "two-body coasting EKF, delivered packets only; full bounded acquisition-order replay, independent measurement noise; no maneuver support or physical safety guarantee",
            }

    def checkpoint(self):
        from space_env.llm.episode import sources

        with self._lock:
            body = {
                "schema": "space-env.joint-navigation-checkpoint/1",
                "prior": self._prior.model_dump(mode="json"),
                "settings": self._settings.model_dump(mode="json"),
                "packets": [
                    p.model_dump(mode="json") for _, p in sorted(self._packets.items())
                ],
                "time_sec": self._posterior.at_sec,
                "observation_sha256": digest(self.observe()),
                "model_sources": sources(),
            }
            return {**body, "sha256": digest(body)}

    @classmethod
    def from_checkpoint(cls, payload):
        from space_env.llm.episode import sources

        keys = {
            "schema",
            "prior",
            "settings",
            "packets",
            "time_sec",
            "observation_sha256",
            "model_sources",
            "sha256",
        }
        if (
            not isinstance(payload, dict)
            or set(payload) != keys
            or payload["schema"] != "space-env.joint-navigation-checkpoint/1"
            or payload["model_sources"] != sources()
            or payload["sha256"]
            != digest({k: v for k, v in payload.items() if k != "sha256"})
        ):
            raise ValueError("joint checkpoint schema/source/seal mismatch")
        result = cls(payload["prior"], payload["settings"])
        result.receive(at_sec=payload["time_sec"], packets=payload["packets"])
        if result.checkpoint() != payload:
            raise ValueError("joint checkpoint replay mismatch")
        return result
