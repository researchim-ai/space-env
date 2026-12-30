"""Atomic native task execution plus two-actor known-control joint estimation.

Central controller only. Candidate executors are privately restored and only
published together after the complete public transition has been validated.
"""

from __future__ import annotations

import copy
from threading import RLock

import numpy as np
from pydantic import Field

from space_env.industrial.session import environment_identity
from space_env.llm.episode import sources
from space_env.navigation.execution_estimate import (
    ExecutionControlledJointStream,
    ExecutionEstimationSettings,
    restore_controlled_joint,
)
from space_env.navigation.joint import JointCartesianEstimate, covariance_matrix
from space_env.navigation.joint_controls import ControlledJointStream
from space_env.navigation.joint_stream import (
    JointStreamSettings,
    native_position_packets,
)
from space_env.reference.dynamic import DynamicMissionSpec
from space_env.runtime.schema import StrictModel
from space_env.simulation.snapshot import digest
from space_env.tasks.schema import TaskDecision, TaskSpec
from space_env.tasks.session import TaskSession


class AtomicJointTaskConfiguration(StrictModel):
    scenario: dict
    task: TaskSpec
    prior: JointCartesianEstimate
    settings: JointStreamSettings | None = None
    seed: int | None = Field(default=None, ge=0, lt=2**63, strict=True)
    execution_estimation: ExecutionEstimationSettings | None = None


class AtomicJointTaskSession:
    """Bounded transactional control session, not a distributed campaign.

    A native command rejection is a committed feedback/time transition. A Python
    failure anywhere in candidate preparation leaves both originals untouched.
    Full cold replay for copying is intentionally bounded to 128 decisions.
    """

    _checkpoint_schema = "space-env.atomic-joint-task-checkpoint/1"
    _transition_schema = "space-env.atomic-joint-task-transition/1"

    def __init__(
        self, scenario, task, prior, settings=None, seed=None, execution_estimation=None
    ):
        spec = AtomicJointTaskConfiguration.model_validate(
            copy.deepcopy(
                {
                    "scenario": scenario,
                    "task": task,
                    "prior": prior,
                    "settings": settings,
                    "seed": seed,
                    "execution_estimation": execution_estimation,
                }
            )
        )
        if spec.scenario.get("backend") != "reference-dynamic":
            raise ValueError("atomic joint task requires reference-dynamic backend")
        dynamic = DynamicMissionSpec.model_validate(spec.scenario["definition"])
        actors = spec.prior.actors
        if set(dynamic.orbits) != set(actors) or set(
            spec.task.navigation_sensors
        ) != set(actors):
            raise ValueError("exactly two joint orbits and Cartesian sensors required")
        if (
            spec.task.max_decisions > 128
            or spec.task.goal is not None
            or spec.task.environment_events
        ):
            raise ValueError(
                "atomic joint task supports <=128 decisions, no goals/environment injections"
            )
        owned = {a for role in spec.task.roles.values() for a in role.actors}
        if owned != set(actors):
            raise ValueError("task roles must control exactly the joint actors")
        for action in spec.task.actions:
            if action.kind == "inject" or action.request_ref is not None:
                raise ValueError(
                    "atomic joint catalogue cannot inject or bind requests"
                )
            if action.kind == "cancel_actor" and action.actor not in actors:
                raise ValueError("cancellation actor outside joint configuration")
            for command in action.commands:
                if command.actor_id not in actors or command.kind not in {
                    "impulse",
                    "finite_burn",
                }:
                    raise ValueError(
                        "atomic joint catalogue supports known propulsion commands only"
                    )
                if command.kind == "finite_burn":
                    required = {
                        "GCRS": "inertial_finite_burn",
                        "RTN": "rtn_finite_burn",
                    }[command.burn.frame]
                    if (
                        spec.task.navigation_sensors[command.actor_id].control_profile
                        != required
                    ):
                        raise ValueError(
                            "sensor control profile must match catalogue burn frame"
                        )
                elif np.linalg.norm(command.impulse.delta_v_m_s) > 100:
                    raise ValueError(
                        "atomic joint impulse catalogue exceeds 100 m/s profile"
                    )
        propulsion, psd = {}, np.zeros((6, 6))
        p = np.asarray(spec.prior.covariance_si)
        for i, actor in enumerate(actors):
            orbit = dynamic.orbits[actor]
            model, sensor = orbit.force_model(), spec.task.navigation_sensors[actor]
            if any((model.j2, model.drag, model.srp, model.third_body)):
                raise ValueError("atomic joint task supports central gravity only")
            if orbit.initial.epoch_utc != spec.prior.epoch_utc:
                raise ValueError("native and joint epochs must be identical")
            if sensor.kind != "cartesian_position":
                raise ValueError(
                    "atomic joint task requires Cartesian position sensors"
                )
            covariance_matrix(sensor.impulse_velocity_cov_m2_s2, 3)
            if sensor.initial_estimate_si != spec.prior.state_si[
                6 * i : 6 * i + 6
            ] or not np.array_equal(
                sensor.initial_covariance_si, p[6 * i : 6 * i + 6, 6 * i : 6 * i + 6]
            ):
                raise ValueError("joint prior must match declared sensor marginals")
            prop = orbit.propulsion
            propulsion[actor] = {
                "initial_mass_kg": prop.dry_mass_kg + prop.propellant_kg,
                "dry_mass_kg": prop.dry_mass_kg,
                "isp_s": prop.isp_s,
                "max_thrust_n": prop.max_thrust_n,
            }
            psd[3 * i : 3 * i + 3, 3 * i : 3 * i + 3] = (
                np.eye(3) * sensor.acceleration_psd_m2_s3
            )
        options = spec.settings or JointStreamSettings(
            horizon_sec=dynamic.horizon_sec, acceleration_psd_si=psd.tolist()
        )
        if options.horizon_sec != dynamic.horizon_sec:
            raise ValueError("joint and native horizons must match")
        configuration = spec.model_dump(mode="json", by_alias=True)
        configuration["settings"] = options.model_dump(mode="json")
        self._configuration = configuration
        self._nominal_propulsion = copy.deepcopy(propulsion)
        self._spec = AtomicJointTaskConfiguration.model_validate(configuration)
        self._lock = RLock()
        self._sources, self._environment = sources(), environment_identity()
        self._native = TaskSession(
            configuration["scenario"], configuration["task"], seed=spec.seed
        )
        self._stream = (
            ControlledJointStream(spec.prior, propulsion, options)
            if spec.execution_estimation is None
            else ExecutionControlledJointStream(
                spec.prior, propulsion, options, spec.execution_estimation
            )
        )
        self._ingest(self._native, self._stream)
        self.revision = 0
        self._terminated = self._truncated = False
        self._execution = None
        self._history, self._cache = [], {}
        digest(self.observe())

    def _ingest(self, native, stream):
        packets, controls = [], []
        for actor in self._spec.prior.actors:
            packets.extend(
                native_position_packets(
                    actor, native.navigation_history(actor), self._spec.prior.epoch_utc
                )
            )
            controls.extend(native.navigation_controls(actor))
        return stream.receive(
            at_sec=native.observe()["time_sec"], packets=packets, controls=controls
        )

    def _view(self, native, stream, revision, terminated, truncated):
        joint = stream.observe()
        if (
            native.revision != revision
            or native.observe()["time_sec"] != joint["time_sec"]
        ):
            raise ValueError("atomic joint native/estimator clock or revision mismatch")
        return {
            "schema": "space-env.atomic-joint-task-observation/1",
            "revision": revision,
            "time_sec": joint["time_sec"],
            "task_id": self._spec.task.id,
            "terminated": terminated,
            "truncated": truncated,
            "joint_navigation": joint,
            "control": {
                "roles": {
                    k: {"actors": list(v.actors), "action_slots": v.action_slots}
                    for k, v in self._spec.task.roles.items()
                },
                "catalogue": [{"id": "wait", "kind": "wait"}]
                + [a.model_dump(mode="json") for a in self._spec.task.actions],
                "decision_sec": self._spec.task.decision_sec,
                "horizon_sec": self._spec.settings.horizon_sec,
                "nominal_propulsion": copy.deepcopy(self._nominal_propulsion),
                "max_decision_sec": self._spec.task.max_decision_sec,
                "durations_sec": list(self._spec.task.durations_sec),
                "remaining_decisions": self._spec.task.max_decisions - revision,
                "mask_scope": "static role/catalogue contract; native admission may reject",
            },
            "scope": "central joint estimated-state control; independent native marginal posteriors/truth are not observations; central gravity, nominal known propulsion, no campaign goal or flight-safety guarantee",
        }

    def observe(self):
        with self._lock:
            return self._transition_view(
                self._native,
                self._stream,
                self.revision,
                self._terminated,
                self._truncated,
                self._execution,
            )

    def _transition_view(
        self, native, stream, revision, terminated, truncated, execution
    ):
        return self._view(native, stream, revision, terminated, truncated)

    def _prepare_candidate(self, request):
        native = TaskSession.from_checkpoint(self._native.checkpoint(compact=True))
        stream = restore_controlled_joint(self._stream.checkpoint())
        result = native.step(**request)
        self._ingest(native, stream)
        return native, stream, result, None

    def step(self, choices, *, expected_revision, idempotency_key, advance_sec=None):
        request = TaskDecision(
            choices=choices,
            expected_revision=expected_revision,
            idempotency_key=idempotency_key,
            advance_sec=advance_sec,
        ).model_dump(mode="json")
        with self._lock:
            if (
                sources() != self._sources
                or environment_identity() != self._environment
            ):
                raise ValueError("atomic joint source/environment identity changed")
            if idempotency_key in self._cache:
                previous, response = self._cache[idempotency_key]
                if previous != request:
                    raise ValueError("atomic joint idempotency conflict")
                return copy.deepcopy(response)
            if expected_revision != self.revision:
                raise ValueError("atomic joint stale revision")
            if self._terminated or self._truncated or len(self._history) >= 128:
                raise ValueError("atomic joint episode done or call budget exceeded")
            native, stream, result, execution = self._prepare_candidate(request)
            view = self._transition_view(
                native,
                stream,
                self.revision + 1,
                result["terminated"],
                result["truncated"],
                execution,
            )
            response = {
                "schema": self._transition_schema,
                "revision": self.revision + 1,
                "elapsed_sec": result["elapsed_sec"],
                "reward": result["reward"],
                "discount": result["discount"],
                "terminated": result["terminated"],
                "truncated": result["truncated"],
                "feedback": copy.deepcopy(result["feedback"]),
                "observation": view,
            }
            response_hash = digest(response)
            if (
                sources() != self._sources
                or environment_identity() != self._environment
            ):
                raise ValueError(
                    "atomic joint source/environment changed during preparation"
                )
            # All fallible work completes before committing either candidate.
            history = [
                *self._history,
                {"request": copy.deepcopy(request), "response_sha256": response_hash},
            ]
            cache = {
                **self._cache,
                idempotency_key: (copy.deepcopy(request), copy.deepcopy(response)),
            }
            self._native, self._stream = native, stream
            self._execution = execution
            self.revision += 1
            self._terminated, self._truncated = (
                result["terminated"],
                result["truncated"],
            )
            self._history, self._cache = history, cache
            return response

    def _witness(self):
        witness = {
            "native": self._native.checkpoint(compact=True),
            "joint": self._stream.checkpoint(),
            "revision": self.revision,
            "terminated": self._terminated,
            "truncated": self._truncated,
        }
        if self._execution is not None:
            witness["execution"] = self._execution.checkpoint()
        return witness

    def checkpoint(self):
        with self._lock:
            if (
                sources() != self._sources
                or environment_identity() != self._environment
            ):
                raise ValueError("atomic joint checkpoint source/environment changed")
            body = {
                "schema": self._checkpoint_schema,
                "configuration": copy.deepcopy(self._configuration),
                "sources": copy.deepcopy(self._sources),
                "environment": copy.deepcopy(self._environment),
                "history": copy.deepcopy(self._history),
                "revision": self.revision,
                "state_sha256": digest(self._witness()),
            }
            return {**body, "sha256": digest(body)}

    @classmethod
    def from_checkpoint(cls, payload):
        keys = {
            "schema",
            "configuration",
            "sources",
            "environment",
            "history",
            "revision",
            "state_sha256",
            "sha256",
        }
        if (
            not isinstance(payload, dict)
            or set(payload) != keys
            or payload["schema"] != cls._checkpoint_schema
            or payload["sources"] != sources()
            or payload["environment"] != environment_identity()
            or payload["sha256"]
            != digest({k: v for k, v in payload.items() if k != "sha256"})
        ):
            raise ValueError(
                "atomic joint checkpoint schema/source/environment/seal mismatch"
            )
        if (
            not isinstance(payload["history"], list)
            or len(payload["history"]) > 128
            or type(payload["revision"]) is not int
            or payload["revision"] != len(payload["history"])
        ):
            raise ValueError("atomic joint checkpoint history/revision budget mismatch")
        result = cls(**payload["configuration"])
        for row in payload["history"]:
            if not isinstance(row, dict) or set(row) != {"request", "response_sha256"}:
                raise ValueError("atomic joint checkpoint history row mismatch")
            response = result.step(**row["request"])
            if digest(response) != row["response_sha256"]:
                raise ValueError("atomic joint transition replay mismatch")
        if result.checkpoint() != payload:
            raise ValueError("atomic joint state replay mismatch")
        return result
