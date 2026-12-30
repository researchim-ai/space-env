"""Atomic joint navigation plus trainer-only native endpoint campaign scoring."""

import copy
import math

from space_env.navigation.execution_estimate import restore_controlled_joint
from space_env.navigation.joint_task import AtomicJointTaskSession
from space_env.tasks.campaign import CampaignSession, CampaignSpec
from space_env.tasks.orbit_constraints import commanded_burn_accounting


class AtomicJointCampaignSession(AtomicJointTaskSession):
    """One sensor endpoint phase; declared targets public, truth residuals private."""

    _checkpoint_schema = "space-env.atomic-joint-campaign-checkpoint/1"
    _transition_schema = "space-env.atomic-joint-campaign-transition/1"

    def __init__(
        self,
        scenario,
        task,
        prior,
        campaign,
        settings=None,
        seed=None,
        execution_estimation=None,
    ):
        campaign = CampaignSpec.model_validate(copy.deepcopy(campaign))
        if not campaign.sensor_orbit_evaluation or len(campaign.phases) != 1:
            raise ValueError(
                "joint campaign requires explicit one-phase sensor endpoint evaluation"
            )
        super().__init__(
            scenario,
            task,
            prior,
            settings=settings,
            seed=seed,
            execution_estimation=execution_estimation,
        )
        self._campaign_spec = campaign
        self._execution = CampaignSession(
            scenario, task, campaign.model_dump(mode="json", by_alias=True), seed=seed
        )
        self._native = self._execution._session
        self._ingest(self._native, self._stream)
        self._configuration["campaign"] = campaign.model_dump(
            mode="json", by_alias=True
        )

    def _prepare_candidate(self, request):
        execution = CampaignSession.from_checkpoint(self._execution.checkpoint())
        stream = restore_controlled_joint(self._stream.checkpoint())
        before = execution.status()
        output = execution.step(**request)
        result, status = output["transition"], output["campaign"]
        self._ingest(execution._session, stream)
        constraints = execution.constraint_status()
        penalty = 0.0 if constraints is None else constraints["penalty"]
        at_deadline = (
            status["time_sec"] >= self._campaign_spec.phases[0].goal.deadline_sec - 1e-9
        )
        truncated = result["truncated"] and not at_deadline
        result = {
            **result,
            "reward": float(
                result["reward"]
                + len(status["completed_phases"])
                - len(before["completed_phases"])
                - int(status["failed"])
                - penalty
            ),
            "terminated": status["terminal"] and not truncated,
            "truncated": truncated,
            "discount": 0.0 if status["terminal"] else result["discount"],
        }
        return execution._session, stream, result, execution

    def _transition_view(
        self, native, stream, revision, terminated, truncated, execution
    ):
        result = super()._transition_view(
            native, stream, revision, terminated, truncated, execution
        )
        if execution is None:  # Base setup validates its initial observation first.
            return result
        phase = self._campaign_spec.phases[0]
        if self._spec.execution_estimation is not None:
            result["control"]["execution_estimation"] = (
                self._spec.execution_estimation.model_dump(mode="json")
            )
        result["schema"] = "space-env.atomic-joint-campaign-observation/1"
        result["known_controls"] = [
            c for a in self._spec.prior.actors for c in native.navigation_controls(a)
        ]
        result["control"]["prediction_acceleration_psd_si"] = [
            list(r) for r in self._spec.settings.acceleration_psd_si
        ]
        if self._campaign_spec.orbit_constraints is not None:
            result["guidance_budget"] = commanded_burn_accounting(
                native._runtime, self._campaign_spec.orbit_constraints.actor
            )
        result["mission"] = {
            "id": self._campaign_spec.id,
            "deadline_sec": phase.goal.deadline_sec,
            "conditions": [c.model_dump(mode="json") for c in phase.goal.conditions],
            "constraints": None
            if self._campaign_spec.orbit_constraints is None
            else self._campaign_spec.orbit_constraints.model_dump(mode="json"),
            "evaluation": "trainer-only endpoint truth; no physical residuals or continuous physical safety guarantee",
        }
        result["scope"] = (
            "central joint-estimate campaign control; declared targets/limits public, truth residuals private; one native endpoint phase, no flight qualification"
        )
        return result

    def metrics(self):
        """Trainer diagnostics; never merged into observe() or tool feedback."""
        with self._lock:
            status = self._execution.status()
            constraints = self._execution.constraint_status()
            native_return = math.fsum(
                row["transition"]["reward"] for row in self._native._transitions
            )
            result = {
                "success": status["success"],
                "failed": status["failed"],
                "terminal": status["terminal"],
                "completed_phases": status["completed_phases"],
                "time_sec": status["time_sec"],
                "native_return": native_return,
                "mission_return": native_return
                + len(status["completed_phases"])
                - int(status["failed"])
                - (0.0 if constraints is None else constraints["penalty"]),
                "flight_calibrated": False,
                "joint_estimated_control": True,
            }
            if constraints is not None:
                result["orbit_constraints"] = constraints
            return result
