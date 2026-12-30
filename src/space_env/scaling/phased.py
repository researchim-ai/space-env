"""Synthetic fixed-ephemeris fleets with multiple product-release epochs."""

from __future__ import annotations

from pydantic import Field, model_validator

from space_env.runtime import reference_scenario
from space_env.scaling.workloads import FleetWorkloadSpec, fleet_workload


class PhasedFleetSpec(FleetWorkloadSpec):
    actors: int = Field(default=4, ge=1, le=64, strict=True)
    planes: int = Field(default=2, ge=1, le=16, strict=True)
    products: int = Field(default=12, ge=2, le=1023, strict=True)
    horizon_sec: float = Field(default=7200.0, gt=0, le=21600, strict=True)
    decision_sec: float = Field(default=60.0, gt=0, le=3600, strict=True)
    release_epochs: int = Field(default=3, ge=2, le=8, strict=True)
    min_completion_fraction: float = Field(default=0.25, ge=0, le=1, strict=True)

    @model_validator(mode="after")
    def epoch_bounds(self):
        if self.products < self.actors * self.release_epochs:
            raise ValueError("each actor must have at least one product per epoch")
        if self.horizon_sec / self.release_epochs < self.decision_sec:
            raise ValueError("each epoch must contain a decision interval")
        if self.mode == "ground_outage" and self.min_completion_fraction != 0:
            raise ValueError("outage control requires an explicit zero service floor")
        return self


def phased_fleet_workload(value):
    cfg = PhasedFleetSpec.model_validate(value)
    base = cfg.model_dump(exclude={"release_epochs", "min_completion_fraction"})
    workload = fleet_workload(base)
    native = workload["scenario"]["definition"]
    width = cfg.horizon_sec / cfg.release_epochs
    for index, product in enumerate(native["products"]):
        # Complete actor rounds prevent later epochs from starving one actor.
        epoch = (index // cfg.actors) % cfg.release_epochs
        product["ready_sec"] = epoch * width
        product["deadline_sec"] = (epoch + 1) * width
    workload["scenario"] = reference_scenario(
        native, id=cfg.id, lineage="phased-" + cfg.id
    )
    workload["family"] = "synthetic-phased-fleet-" + cfg.mode
    workload["source"] += (
        "; fixed product-release epochs, no resource reset or site relocation"
    )
    workload["min_completion_fraction"] = cfg.min_completion_fraction
    if cfg.mode == "ground_outage":
        workload["max_completion_fraction"] = 0.0
    return workload
