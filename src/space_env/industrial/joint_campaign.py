"""Provider-independent JSON tool adapter for atomic joint endpoint campaigns."""

import copy

from space_env.industrial.campaign import CampaignAction
from space_env.industrial.session import environment_identity
from space_env.llm.episode import sources
from space_env.navigation.joint_campaign import AtomicJointCampaignSession
from space_env.simulation.snapshot import digest


class JointCampaignSession:
    kind = "joint_campaign"

    def __init__(self, configuration):
        self._native = AtomicJointCampaignSession(**copy.deepcopy(configuration))

    @property
    def revision(self):
        return self._native.revision

    @property
    def _done(self):
        return self._native._terminated or self._native._truncated

    def observe(self):
        return self._native.observe()

    def metrics(self):
        return self._native.metrics()

    def step(self, action, *, expected_revision, idempotency_key):
        action = CampaignAction.model_validate(action)
        return self._native.step(
            action.choices,
            advance_sec=action.advance_sec,
            expected_revision=expected_revision,
            idempotency_key=idempotency_key,
        )

    def checkpoint(self):
        state = self._native.checkpoint()
        body = {
            "schema": "space-env.joint-campaign-adapter/1",
            "kind": self.kind,
            "configuration": copy.deepcopy(state["configuration"]),
            "sources": copy.deepcopy(state["sources"]),
            "environment": copy.deepcopy(state["environment"]),
            "state": state,
        }
        return {**body, "sha256": digest(body)}

    @classmethod
    def from_checkpoint(cls, value):
        keys = {
            "schema",
            "kind",
            "configuration",
            "sources",
            "environment",
            "state",
            "sha256",
        }
        if (
            not isinstance(value, dict)
            or set(value) != keys
            or value["schema"] != "space-env.joint-campaign-adapter/1"
            or value["kind"] != cls.kind
            or value["sources"] != sources()
            or value["environment"] != environment_identity()
            or value["sha256"]
            != digest({k: v for k, v in value.items() if k != "sha256"})
        ):
            raise ValueError(
                "joint campaign adapter schema/source/environment/seal mismatch"
            )
        result = cls.__new__(cls)
        result._native = AtomicJointCampaignSession.from_checkpoint(value["state"])
        if result.checkpoint() != value:
            raise ValueError("joint campaign adapter replay mismatch")
        return result
