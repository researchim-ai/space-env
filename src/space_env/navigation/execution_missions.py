"""Sensor-estimated delivery with privileged constant execution-error scenarios."""

from typing import Literal

from pydantic import Field

from space_env.navigation.rtn_missions import estimated_rtn_mission
from space_env.reference.execution import FiniteBurnError
from space_env.runtime.schema import StrictModel


class ExecutionMissionSpec(StrictModel):
    error: FiniteBurnError = Field(default_factory=FiniteBurnError)
    sensor_profile: Literal[
        "nominal", "delayed", "blackout", "cancel", "no_contact"
    ] = "nominal"
    seed: int = Field(default=17, ge=0, lt=2**31, strict=True)


def execution_rtn_mission(configuration=None):
    spec = ExecutionMissionSpec.model_validate(
        {} if configuration is None else configuration
    )
    case = estimated_rtn_mission({"profile": spec.sensor_profile, "seed": spec.seed})
    scenario = case["configuration"]["scenario"]
    scenario["definition"]["orbits"]["a"]["propulsion"]["finite_burn_error"] = (
        spec.error.model_dump(mode="json")
    )
    case["configuration"]["task"]["model_requirements"].append(
        {"feature": "finite_burn_execution_bias", "actors": ["a"]}
    )
    case["public_brief"] = (
        "Deliver ready-data to Ground after t=20 and before t=35 during the "
        "commanded 0.5 N transverse RTN burn. Execute the public schedule and "
        "abort instruction. Actuation may differ from the nominal command; "
        "use published sensor estimates. Hidden execution parameters and true "
        "trajectory are not available. Tracking quality is separate from delivery. "
        "This exercise uses fixed execution biases, not ADCS dynamics or jitter."
    )
    return case
