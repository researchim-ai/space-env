"""Opt-in joint estimator over native coasting Cartesian sensor histories.

Owns its NavigationSession; no command submission/attached controlled executor.
Uses raw received packets, never truth or native marginal EKF posteriors.
"""

from __future__ import annotations

import copy
import math
from threading import RLock

import numpy as np

from space_env.navigation.joint import JointCartesianEstimate
from space_env.navigation.joint_stream import (
    JointNavigationStream,
    JointStreamSettings,
    native_position_packets,
)
from space_env.navigation.models import SensorSpec
from space_env.navigation.session import NavigationSession
from space_env.reference.dynamic import DynamicMissionSpec
from space_env.simulation.snapshot import digest


class JointCoastNavigation:
    def __init__(self, scenario, sensors, prior, settings=None):
        prior = JointCartesianEstimate.model_validate(prior)
        if set(sensors) != set(prior.actors):
            raise ValueError("exactly the two joint actor sensors required")
        if scenario["backend"] != "reference-dynamic":
            raise ValueError("joint coast requires native dynamic scenario")
        config = DynamicMissionSpec.model_validate(scenario["definition"])
        default_psd = np.zeros((6, 6))
        normalized_sensors = {}
        for i, actor in enumerate(prior.actors):
            orbit = config.orbits[actor]
            model = orbit.force_model()
            if any((model.j2, model.drag, model.srp, model.third_body)):
                raise ValueError("joint coast supports central gravity only")
            if orbit.initial.epoch_utc != prior.epoch_utc:
                raise ValueError("native and joint epochs must be identical")
            sensor = SensorSpec.model_validate(sensors[actor])
            normalized_sensors[actor] = sensor.model_dump(mode="json")
            default_psd[3 * i : 3 * i + 3, 3 * i : 3 * i + 3] = (
                np.eye(3) * sensor.acceleration_psd_m2_s3
            )
            if sensor.kind != "cartesian_position":
                raise ValueError("joint coast requires Cartesian position sensors")
            p = np.asarray(prior.covariance_si)
            if tuple(sensor.initial_estimate_si) != prior.state_si[
                6 * i : 6 * i + 6
            ] or not np.array_equal(
                sensor.initial_covariance_si, p[6 * i : 6 * i + 6, 6 * i : 6 * i + 6]
            ):
                raise ValueError("joint prior must match declared sensor marginals")
        options = JointStreamSettings.model_validate(
            {
                "horizon_sec": config.horizon_sec,
                "acceleration_psd_si": default_psd.tolist(),
            }
            if settings is None
            else settings
        )
        if options.horizon_sec != config.horizon_sec:
            raise ValueError("joint and native horizons must match")
        self._configuration = {
            "scenario": copy.deepcopy(scenario),
            "sensors": normalized_sensors,
            "prior": prior.model_dump(mode="json"),
            "settings": options.model_dump(mode="json"),
        }
        self._lock = RLock()
        self._native = NavigationSession(scenario, normalized_sensors)
        self._stream = JointNavigationStream(prior, options)
        self._ingest(self._native, self._stream, 0.0)
        self.revision = 0
        self._calls = []
        self._cache = {}

    def _ingest(self, native, stream, clock):
        packets = []
        for actor in self._configuration["prior"]["actors"]:
            packets.extend(
                native_position_packets(
                    actor,
                    native.measurement_history(actor),
                    self._configuration["prior"]["epoch_utc"],
                )
            )
        return stream.receive(at_sec=clock, packets=packets)

    def observe(self):
        with self._lock:
            return {"revision": self.revision, **self._stream.observe()}

    def advance(self, dt_sec, *, expected_revision, idempotency_key):
        with self._lock:
            if (
                isinstance(dt_sec, bool)
                or not isinstance(dt_sec, (float, int))
                or not math.isfinite(dt_sec)
                or dt_sec <= 1e-9
            ):
                raise ValueError("positive finite joint coast advance required")
            if type(expected_revision) is not int:
                raise ValueError("integer revision required")
            if (
                not isinstance(idempotency_key, str)
                or not 1 <= len(idempotency_key) <= 128
            ):
                raise ValueError("bounded idempotency key required")
            request = {
                "dt_sec": float(dt_sec),
                "expected_revision": expected_revision,
                "idempotency_key": idempotency_key,
            }
            if idempotency_key in self._cache:
                old, response = self._cache[idempotency_key]
                if old != request:
                    raise ValueError("joint coast idempotency conflict")
                return copy.deepcopy(response)
            if expected_revision != self.revision or len(self._calls) >= 128:
                raise ValueError("joint coast revision or call budget mismatch")
            # Prepare both candidates before either can commit. Public native
            # cold replay is intentionally simple and expensive, bounded to 128
            # decisions. No hidden runtime fork or truth-state extraction.
            native = NavigationSession.from_checkpoint(self._native.checkpoint())
            stream = JointNavigationStream.from_checkpoint(self._stream.checkpoint())
            response = native.advance(**request)
            self._ingest(native, stream, response["time_sec"])
            observation = {"revision": self.revision + 1, **stream.observe()}
            digest(observation)
            self._native, self._stream = native, stream
            self.revision += 1
            self._calls.append(request)
            self._cache[idempotency_key] = (request, copy.deepcopy(observation))
            return observation

    def checkpoint(self):
        from space_env.llm.episode import sources

        with self._lock:
            body = {
                "schema": "space-env.joint-coast-checkpoint/1",
                "configuration": copy.deepcopy(self._configuration),
                "calls": copy.deepcopy(self._calls),
                "observation_sha256": digest(self.observe()),
                "model_sources": sources(),
            }
            return {**body, "sha256": digest(body)}

    @classmethod
    def from_checkpoint(cls, payload):
        from space_env.llm.episode import sources

        keys = {
            "schema",
            "configuration",
            "calls",
            "observation_sha256",
            "model_sources",
            "sha256",
        }
        if (
            not isinstance(payload, dict)
            or set(payload) != keys
            or payload["schema"] != "space-env.joint-coast-checkpoint/1"
            or payload["model_sources"] != sources()
            or payload["sha256"]
            != digest({k: v for k, v in payload.items() if k != "sha256"})
        ):
            raise ValueError("joint coast checkpoint schema/source/seal mismatch")
        if not isinstance(payload["calls"], list) or len(payload["calls"]) > 128:
            raise ValueError("joint coast checkpoint call budget exceeded")
        result = cls(**payload["configuration"])
        for call in payload["calls"]:
            result.advance(**call)
        if result.checkpoint() != payload:
            raise ValueError("joint coast checkpoint replay mismatch")
        return result
