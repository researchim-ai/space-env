"""Bounded central dispatch from current public spacecraft telemetry only."""

import copy
from typing import Literal

from pydantic import Field, model_validator

from space_env.runtime.schema import FiniteScalar, StrictModel
from space_env.tasks.events import TaskEnvironmentEvent

TERMINAL = {"completed", "failed", "cancelled", "expired"}


class FleetFault(StrictModel):
    id: str = Field(min_length=1, max_length=128)
    at_sec: FiniteScalar = Field(ge=0, le=259200)
    actor: str = Field(min_length=1, max_length=128)
    subsystem: Literal["bus", "adcs", "payload", "cpu", "radio", "propulsion"]
    active: bool = Field(default=True, strict=True)


class FleetSpec(StrictModel):
    max_inflight_per_actor: int = Field(default=1, ge=1, le=2, strict=True)
    max_attempts_per_candidate: int = Field(default=2, ge=1, le=4, strict=True)
    faults: tuple[FleetFault, ...] = Field(default=(), max_length=16)

    @model_validator(mode="after")
    def ordered(self):
        if any(not f.id.strip() for f in self.faults):
            raise ValueError("nonblank fleet event ID required")
        if len({f.id for f in self.faults}) != len(self.faults) or list(
            self.faults
        ) != sorted(self.faults, key=lambda f: (f.at_sec, f.id)):
            raise ValueError("unique fleet fault IDs in time/ID order required")
        active = set()
        for f in self.faults:
            key = (f.actor, f.subsystem)
            if (key in active) == f.active:
                raise ValueError("fault transitions must alternate fault and recovery")
            if f.active:
                active.add(key)
            else:
                active.remove(key)
        return self


def public_requests(runtime, cameras):
    rows = {}
    for actor in cameras:
        for row in runtime.observe(actor)["actors"][actor]["lifecycle"]["requests"]:
            if row["id"] in rows and rows[row["id"]] != row:
                raise ValueError("inconsistent public fleet request state")
            rows[row["id"]] = row
    return rows


def actor_status(runtime, cameras, patches, requests, limit):
    out = {}
    for actor in cameras:
        view = runtime.observe(actor)["actors"][actor]
        bus = view["spacecraft_bus"]
        owned = [p for p in patches if p["actor"] == actor]
        busy = sum(requests[p["request_id"]]["status"] not in TERMINAL for p in owned)
        reason = (
            "safe_mode"
            if bus["safe"]
            else "fault"
            if bus["faults"]
            else "inflight_limit"
            if busy >= limit
            else "ready"
        )
        out[actor] = {
            "available": reason == "ready",
            "reason": reason,
            "inflight": busy,
            "assigned_patches": len(owned),
            "soc": view["soc"],
            "safe": bus["safe"],
            "faults": copy.deepcopy(bus["faults"]),
        }
    return out


def actor_options(runtime, statuses, target_id):
    out = {}
    for actor, state in statuses.items():
        row = {"available": state["available"], "reason": state["reason"]}
        if row["available"]:
            pointing = runtime.pointing_observation(actor, target_id=target_id)
            geometry = pointing["geometry"]
            row.update(
                geometry=copy.deepcopy(geometry),
                boresight_error_deg=pointing["boresight_error_deg"],
            )
            if (
                not geometry
                or not geometry["available"]
                or not geometry["feasible_geometry"]
            ):
                row.update(available=False, reason="current_geometry")
        out[actor] = row
    return out


def environment_events(spec):
    return tuple(
        TaskEnvironmentEvent(
            id=f.id,
            at_sec=f.at_sec,
            type="spacecraft_fault" if f.active else "spacecraft_fault_cleared",
            payload={"actor": f.actor, "subsystem": f.subsystem},
        )
        for f in spec.faults
    )


def fault_retry(candidate_id, entries, statuses, requests, limit):
    previous = [p for p in entries if p["candidate_id"] == candidate_id]
    return (
        bool(previous)
        and len(previous) < limit
        and all(
            requests[p["request_id"]]["status"] in {"failed", "cancelled", "expired"}
            or statuses[p["actor"]]["safe"]
            or statuses[p["actor"]]["faults"]
            for p in previous
        )
    )


def validate_ground_batch(runtime, commands):
    """Conservative current terminal reservations; native RF still owns rates."""
    stations = {c.destination_id for c in commands if c.kind == "downlink"}
    for name in stations:
        station = runtime.station_observation(name)
        users = {b["actor"] for b in station["bookings"]}
        users.update(
            row["command"]["actor_id"]
            for row in runtime.command_status()
            if row["status"] in {"accepted", "running"}
            and row["command"]["kind"] == "downlink"
            and row["command"]["destination_id"] == name
        )
        users.update(
            c.actor_id
            for c in commands
            if c.kind == "downlink" and c.destination_id == name
        )
        if station["outage"] or len(users) > station["terminals"]:
            raise ValueError("shared current ground terminal capacity exceeded")
