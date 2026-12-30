"""Bounded causal gap requests on one continuing native spacecraft runtime."""

import copy
import json
import math
from types import SimpleNamespace
from typing import Literal

from pydantic import Field, model_serializer, model_validator

from space_env.industrial.access_calendar import (
    CalendarSettings,
    build_calendar,
    current_calendar,
    next_calendar_boundary,
)
from space_env.industrial.campaign import CampaignAction
from space_env.industrial.coverage import (
    _summarize,
    coverage_observation,
    merge_summaries,
)
from space_env.industrial.event_wait import EventWaitSpec, run_event_wait
from space_env.industrial.fleet import (
    FleetSpec,
    actor_options,
    actor_status,
    environment_events,
    fault_retry,
    public_requests,
    validate_ground_batch,
)
from space_env.industrial.revisit import RevisitPlan, candidate_ready
from space_env.industrial.session import DecisionSession
from space_env.industrial.thermal_control import (
    ThermalControlSpec,
    thermal_observation,
    validate_thermal_control,
)
from space_env.planning.model import make_input
from space_env.reference.area_coverage import AreaOfInterest, domain
from space_env.reference.lifecycle import CustomerRequest, TransformationJob
from space_env.runtime import AccessPolicy, MissionRuntime
from space_env.runtime.schema import StrictModel
from space_env.simulation.snapshot import canonical_json, digest
from space_env.tasks.events import apply_environment, validate_environment
from space_env.tasks.geodata_mission import GeoMissionSpec
from space_env.tasks.observation import Projection, _ProjectionReads, admissible
from space_env.tasks.schema import TaskSpec


class AdaptiveSpec(StrictModel):
    mission: GeoMissionSpec
    candidate_edge_m: float = Field(ge=100, le=100000, strict=True)
    max_candidates: int = Field(default=32, ge=1, le=64, strict=True)
    max_patches: int = Field(default=4, ge=1, le=16, strict=True)
    patch_min_fraction: float = Field(default=0.01, gt=0, le=1, strict=True)
    residual_basis: Literal["acquired", "delivered"] = "acquired"
    revisit: RevisitPlan | None = None
    fleet: FleetSpec | None = None
    access_calendar: CalendarSettings | None = None
    thermal_control: ThermalControlSpec | None = None
    event_wait: EventWaitSpec | None = None

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        data = handler(self)
        if self.revisit is None:
            data.pop("revisit", None)
        if self.fleet is None:
            data.pop("fleet", None)
        if self.access_calendar is None:
            data.pop("access_calendar", None)
        if self.thermal_control is None:
            data.pop("thermal_control", None)
        if self.event_wait is None:
            data.pop("event_wait", None)
        return data

    @model_validator(mode="after")
    def locality(self):
        if (
            self.event_wait is not None
            and self.event_wait.poll_sec > self.mission.decision_sec
        ):
            raise ValueError(
                "event polling must not be slower than the normal decision tick"
            )
        if self.revisit is not None and any(
            w.release_sec < self.mission.release_sec
            or w.deadline_sec > self.mission.deadline_sec
            for w in self.revisit.windows
        ):
            raise ValueError("visit windows must fit declared mission interval")
        if self.fleet is not None:
            if len(self.mission.cameras) < 2 or self.mission.gateways:
                raise ValueError("fleet mode requires 2-4 cameras and direct delivery")
            if any(
                f.actor not in self.mission.cameras
                or f.at_sec >= self.mission.deadline_sec
                for f in self.fleet.faults
            ):
                raise ValueError(
                    "fleet faults must target declared cameras within mission"
                )
        elif len(self.mission.cameras) != 1 or self.mission.gateways:
            raise ValueError(
                "adaptive v1 requires one camera and direct ground delivery"
            )
        return self


class AdaptiveConfiguration(StrictModel):
    scenario: dict
    specification: AdaptiveSpec
    parents: tuple[str, ...] = Field(min_length=1, max_length=16)
    candidates: tuple[dict, ...] = Field(min_length=1, max_length=64)


class AdaptiveAction(CampaignAction):
    wait_for_event: bool = Field(default=False, strict=True)
    recover_actor: str | None = Field(default=None, min_length=1, max_length=128)
    request_gap: str | None = Field(default=None, min_length=1, max_length=128)
    request_actor: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def exclusive(self):
        if self.wait_for_event and (
            self.recover_actor is not None
            or self.request_gap is not None
            or self.choices != {"@central": ("wait",)}
        ):
            raise ValueError(
                "event wait requires wait alone without dispatch or recovery"
            )
        if self.recover_actor is not None and (
            self.request_gap is not None or self.choices != {"@central": ("wait",)}
        ):
            raise ValueError("thermal recovery requires wait alone and no gap request")
        if self.request_actor is not None and self.request_gap is None:
            raise ValueError("request_actor is only valid for a new gap request")
        if self.request_gap is not None and self.choices != {"@central": ("wait",)}:
            raise ValueError("a gap request cannot accompany execution commands")
        return self


class AdaptiveCoverageSession(DecisionSession):
    kind = "adaptive_coverage"

    def __init__(self, configuration):
        import shapely

        self.spec = AdaptiveConfiguration.model_validate(copy.deepcopy(configuration))
        self.settings = self.spec.specification
        self.mission = self.settings.mission
        self._runtime = MissionRuntime(
            self.spec.scenario,
            access=AccessPolicy(truth=True, forecast=False),
            audit_mode="compact",
        )
        d = self.spec.scenario["definition"]
        life = d["lifecycle"]
        if self.settings.fleet is not None and any(
            a not in d.get("acquisition_sensors", {})
            or not life.get("payloads", {}).get(a, {}).get("footprint")
            for a in self.mission.cameras
        ):
            raise ValueError("fleet cameras require native sensors and footprints")
        if self.mission.quality is not None and any(
            (life.get("payloads", {}).get(a, {}).get("imaging_model") or {}).get("kind")
            != self.mission.quality.kind
            for a in self.mission.cameras
        ):
            raise ValueError("adaptive quality must match each declared camera model")
        if life.get("requests") or life.get("jobs") or d["operations"].get("products"):
            raise ValueError("adaptive session must start without demands or products")
        if self.mission.deadline_sec > self._runtime.horizon_sec:
            raise ValueError("adaptive deadline outside runtime horizon")
        areas = {a["id"]: a for a in life["areas_of_interest"]}
        if (
            len(set(self.spec.parents)) != len(self.spec.parents)
            or not set(self.spec.parents) <= areas.keys()
        ):
            raise ValueError("unique declared parent AOIs required")
        targets = {t["id"]: t for t in d["acquisition_targets"]}
        if (
            len(self.spec.candidates) > self.settings.max_candidates
            or len(self.spec.parents) > self.mission.max_requests
        ):
            raise ValueError("adaptive bank or parent budget exceeded")
        if not set(self.mission.cameras) <= set(
            self.spec.scenario["actor_order"]
        ) or self.mission.destination not in {
            s["name"] for s in d["operations"]["stations"]
        }:
            raise ValueError("unknown adaptive camera or destination")
        ids = set()
        for c in self.spec.candidates:
            if (
                set(c)
                != {
                    "id",
                    "parent",
                    "target_id",
                    "x_m",
                    "y_m",
                    "lon_deg",
                    "lat_deg",
                    "geometry_m",
                }
                or c["id"] in ids
                or c["parent"] not in self.spec.parents
                or c["target_id"] not in targets
            ):
                raise ValueError("invalid adaptive candidate bank")
            ids.add(c["id"])
            target = targets[c["target_id"]]
            polygon, transform = domain(
                AreaOfInterest.model_validate(areas[c["parent"]])
            )
            x, y = transform.transform(target["lon_deg"], target["lat_deg"])
            geometry = shapely.from_geojson(json.dumps(c["geometry_m"]))
            if (
                any(
                    type(c[k]) not in {int, float} or not math.isfinite(c[k])
                    for k in ("x_m", "y_m", "lon_deg", "lat_deg")
                )
                or c["lon_deg"] != target["lon_deg"]
                or c["lat_deg"] != target["lat_deg"]
                or math.hypot(x - c["x_m"], y - c["y_m"]) > 1e-4
                or not polygon.covers(shapely.Point(x, y))
                or not geometry.is_valid
                or geometry.area <= 0
                or geometry.difference(polygon).area > max(1e-6, polygon.area * 1e-12)
            ):
                raise ValueError(
                    "candidate geometry/point is not bound to its native parent target"
                )
        if {c["parent"] for c in self.spec.candidates} != set(self.spec.parents):
            raise ValueError("each parent needs a candidate")
        self._areas = {
            k: AreaOfInterest.model_validate(areas[k]) for k in self.spec.parents
        }
        self._patches = []
        self._visits = []
        self._fleet_events = ()
        if self.settings.thermal_control is not None:
            validate_thermal_control(self.spec.scenario, self.mission.cameras)
        self._fleet_driver = {"cursor": 0, "log": []}
        self._access_calendar = None
        if self.settings.access_calendar is not None:
            mission = self._runtime._backend.mission
            targets = self._runtime._backend.acquisition_targets
            self._access_calendar = build_calendar(
                {a: mission.ephemerides[a] for a in self.mission.cameras},
                [
                    targets[t]
                    for t in sorted({c["target_id"] for c in self.spec.candidates})
                ],
                {
                    a: self._runtime._backend.config.acquisition_sensors[a]
                    for a in self.mission.cameras
                },
                [mission.stations[self.mission.destination]],
                start_sec=float(self.mission.release_sec),
                end_sec=float(self.mission.deadline_sec),
                settings=self.settings.access_calendar,
            )
        if self.settings.fleet is not None:
            self._fleet_events = environment_events(self.settings.fleet)
            validate_environment(self._fleet_events, self._runtime)
            cursor, outcomes = apply_environment(self._runtime, self._fleet_events, 0)
            self._fleet_driver = {"cursor": cursor, "log": outcomes}
        self._start(self.spec.model_dump(mode="json"))

    def _catalogue(self, runtime, patches):
        actions = []
        camera = self.mission.cameras[0]

        def add(kind, patch, **fields):
            camera = patch.get("actor", self.mission.cameras[0])
            remaining = float(
                patch.get("deadline_sec", self.mission.deadline_sec) - runtime.time_sec
            )
            if (
                remaining <= 1e-9
                or kind == "imaging"
                and remaining < self.mission.acquisition_sec
            ):
                return
            fields["duration_sec"] = min(float(fields["duration_sec"]), remaining)
            command = {"actor_id": camera, "kind": kind, **fields}
            key = "gap-act-" + digest(command)[:24]
            command["command_id"] = key
            actions.append(
                {
                    "id": key,
                    "kind": "submit",
                    "role": camera,
                    "request_ref": patch["request_id"],
                    "commands": [command],
                }
            )

        for patch in patches:
            add(
                "slew",
                patch,
                duration_sec=self.mission.slew_sec,
                slew={"frame": "GCRS", "target_id": patch["target_id"]},
            )
            add(
                "imaging",
                patch,
                duration_sec=self.mission.acquisition_sec,
                request_id=patch["request_id"],
            )
            add(
                "transform",
                patch,
                duration_sec=float(self.mission.processing_sec + 1),
                job_id=patch["job_id"],
            )
            add(
                "downlink",
                patch,
                duration_sec=self.mission.transfer_sec,
                product_id=patch["final_id"],
                destination_id=self.mission.destination,
            )
        active = [
            r
            for r in runtime.command_status()
            if r["status"] in {"accepted", "running"}
        ]
        inventory = {p["id"]: p for p in runtime.inventory(camera)["products"]}
        # Reclaim only completed ACK radio windows; never cancel a capture/CPU job.
        if self.settings.fleet is not None:
            for actor in self.mission.cameras:
                owned = [r for r in active if r["command"]["actor_id"] == actor]
                local_inventory = {
                    p["id"]: p for p in runtime.inventory(actor)["products"]
                }
                bus = runtime.observe(actor)["actors"][actor]["spacecraft_bus"]
                if owned and (
                    bus["safe"]
                    or bus["faults"]
                    or all(
                        r["command"]["kind"] == "downlink"
                        and local_inventory.get(r["command"]["product_id"], {}).get(
                            "acknowledged"
                        )
                        for r in owned
                    )
                ):
                    actions.append(
                        {
                            "id": "gap-reclaim-" + digest(actor)[:24],
                            "kind": "cancel_actor",
                            "role": actor,
                            "actor": actor,
                        }
                    )
        elif active and all(
            r["command"]["actor_id"] == camera
            and r["command"]["kind"] == "downlink"
            and inventory.get(r["command"]["product_id"], {}).get("acknowledged")
            for r in active
        ):
            actions.append(
                {
                    "id": "gap-reclaim",
                    "kind": "cancel_actor",
                    "role": camera,
                    "actor": camera,
                }
            )
        task = TaskSpec.model_validate(
            {
                "id": "adaptive-coverage",
                "roles": {
                    a: {"actors": [a]} for a in self.spec.scenario["actor_order"]
                },
                "actions": actions,
                "pointing_masks": True,
                "decision_sec": float(self.mission.decision_sec),
                "max_decision_sec": float(self.mission.decision_sec),
                "max_actions": 128,
                "max_entities": 4096,
                "max_relations": 16384,
                "max_joint_actions": len(self.spec.scenario["actor_order"]),
            }
        )
        return task

    def _view(self, runtime, patches, revision, visits=None, fleet_driver=None):
        import shapely

        visits = self._visits if visits is None else visits
        fleet_driver = self._fleet_driver if fleet_driver is None else fleet_driver
        plan = self.settings.revisit
        window = (
            plan.windows[
                next(
                    (i for i, v in enumerate(visits) if not v["success"]),
                    min(len(visits), len(plan.windows) - 1),
                )
            ]
            if plan is not None
            else None
        )
        deadline = (
            window.deadline_sec if window is not None else self.mission.deadline_sec
        )
        # One synchronous read scope; discarded before any native mutation.
        reads = _ProjectionReads(runtime)
        task = self._catalogue(reads, patches)
        native = Projection(task).build(reads, "@central", revision, list(task.actions))
        view = {
            "schema": "space-env.adaptive-coverage-observation/1",
            "revision": revision,
            "native": native,
            "control": {
                "max_decision_sec": float(self.mission.decision_sec),
                "default_decision_sec": float(self.mission.decision_sec),
                "durations_sec": [],
            },
            "environment_events": [],
        }
        coverage = coverage_observation(reads, view)
        requests = public_requests(reads, self.mission.cameras)
        fleet = self.settings.fleet
        statuses = (
            actor_status(
                reads,
                self.mission.cameras,
                patches,
                requests,
                fleet.max_inflight_per_actor,
            )
            if fleet is not None
            else None
        )
        parents, proposals = {}, {}
        for name in self.spec.parents:
            if runtime.time_sec < self.mission.release_sec:
                continue
            area = self._areas[name]
            polygon, _ = domain(area)
            entries = [
                p
                for p in patches
                if p["parent"] == name
                and (window is None or p["window_id"] == window.id)
            ]
            parent = {
                "aoi_id": name,
                "aoi_sha256": digest(area.model_dump(mode="json")),
                "aoi_area_m2": float(polygon.area),
                "required_fraction": self.mission.min_fraction,
                "request_ids": [p["request_id"] for p in entries],
            }
            for kind in ("acquired", "delivered"):
                parts = [
                    coverage["requests"][p["request_id"]][kind]
                    for p in entries
                    if p["request_id"] in coverage["requests"]
                    and coverage["requests"][p["request_id"]][kind]["has_evidence"]
                ]
                rows = [
                    {
                        **parent,
                        "geometry": p["geometry_m"],
                        "sources": p["sources"],
                        "sample_count": p["sample_count"],
                    }
                    for p in parts
                ]
                parent[kind] = _summarize(
                    rows,
                    name,
                    polygon,
                    [pid for p in parts for pid in p["product_ids"]],
                )
            if self.mission.quality is not None:
                parent["usable"] = {
                    "criterion": self.mission.quality.model_dump(mode="json")
                }
                for kind in ("acquired", "delivered"):
                    parts = [
                        coverage["requests"][p["request_id"]]["usable"][kind]
                        for p in entries
                        if p["request_id"] in coverage["requests"]
                    ]
                    parent["usable"][kind] = merge_summaries(parts, parent, polygon)
                parent["completion_basis"] = "usable"
            objective = parent.get("usable", parent)
            parent["fulfilled"] = (
                objective["delivered"]["fraction"] >= self.mission.min_fraction
                and runtime.time_sec <= deadline
            )
            if entries:
                last = next(
                    c
                    for c in self.spec.candidates
                    if c["id"] == entries[-1]["candidate_id"]
                )
                parent["last_target"] = {
                    k: last[k] for k in ("lon_deg", "lat_deg", "x_m", "y_m")
                }
            parents[name] = parent
            pending = any(
                requests.get(p["request_id"], {}).get("status")
                not in {"completed", "failed", "cancelled", "expired"}
                for p in (entries if fleet is not None else patches)
            )
            used = {p["candidate_id"] for p in patches}
            used_here = {p["candidate_id"] for p in entries}
            basis_kind = (
                "acquired"
                if self.settings.residual_basis == "acquired" and pending
                else "delivered"
            )
            basis = objective[basis_kind]
            if fleet is not None and basis_kind == "acquired":
                reliable = [
                    p
                    for p in entries
                    if not statuses[p["actor"]]["safe"]
                    and not statuses[p["actor"]]["faults"]
                ]
                kind_key = "usable" if self.mission.quality is not None else None
                healthy_parts = []
                for p in reliable:
                    row = coverage["requests"].get(p["request_id"])
                    if row is not None:
                        healthy_parts.append(
                            (row[kind_key] if kind_key else row)["acquired"]
                        )
                basis = merge_summaries(
                    [*healthy_parts, objective["delivered"]], parent, polygon
                )
            pending_capture = any(
                requests.get(p["request_id"], {}).get("status")
                not in {"completed", "failed", "cancelled", "expired"}
                and not coverage["requests"]
                .get(p["request_id"], {})
                .get("acquired", {})
                .get("has_evidence", False)
                and (
                    fleet is None
                    or not statuses[p["actor"]]["safe"]
                    and not statuses[p["actor"]]["faults"]
                )
                for p in (entries if fleet is not None else patches)
            )
            blocked = (
                pending
                if self.settings.residual_basis == "delivered"
                else pending_capture
            )
            remaining = shapely.from_geojson(json.dumps(basis["remaining_geometry_m"]))
            options = []
            cooldowns = []
            for c in self.spec.candidates:
                if c["parent"] != name:
                    continue
                eligible = c["id"] not in used
                retry = fleet is not None and fault_retry(
                    c["id"],
                    entries,
                    statuses,
                    requests,
                    fleet.max_attempts_per_candidate,
                )
                if retry:
                    eligible = True
                if plan is not None:
                    eligible, ready_at = candidate_ready(
                        c["id"], patches, coverage, requests, plan, runtime.time_sec
                    )
                    eligible = eligible and (c["id"] not in used_here or retry)
                    if (
                        ready_at is not None
                        and ready_at > runtime.time_sec
                        and c["id"] not in used_here
                    ):
                        cooldowns.append(ready_at)
                if c["parent"] == name and eligible:
                    score = remaining.intersection(
                        shapely.from_geojson(json.dumps(c["geometry_m"]))
                    ).area
                    if score > 0:
                        options.append((-score, c["id"], c))
            chosen = min(options, key=lambda x: (x[0], x[1]))[2] if options else None
            actors = {}
            if fleet is not None:
                for _, _, c in sorted(options, key=lambda x: (x[0], x[1])):
                    current = actor_options(reads, statuses, c["target_id"])
                    if not actors:
                        actors = current
                    if any(a["available"] for a in current.values()):
                        chosen, actors = c, current
                        break
            reason = (
                "visit_wait"
                if window is not None
                and runtime.time_sec < window.capture_not_before_sec
                else "fulfilled"
                if parent["fulfilled"]
                else "pending_patch"
                if blocked
                else "await_delivery"
                if basis["fraction"] >= self.mission.min_fraction
                else "patch_budget"
                if len(patches) >= self.settings.max_patches
                else "deadline"
                if runtime.time_sec >= deadline
                else "cooldown"
                if chosen is None and cooldowns
                else "no_candidate"
                if chosen is None
                else "no_actor"
                if fleet is not None
                and not any(a["available"] for a in actors.values())
                else "ready"
            )
            proposals[name] = {
                "enabled": reason == "ready",
                "reason": reason,
                "candidate": copy.deepcopy(chosen),
                "target_inside_residual": bool(
                    chosen
                    and remaining.covers(shapely.Point(chosen["x_m"], chosen["y_m"]))
                ),
                "basis_kind": basis_kind,
                **(
                    {"coverage_basis": "usable"}
                    if self.mission.quality is not None
                    else {}
                ),
                "basis_sha256": digest(basis),
            }
            if fleet is not None:
                proposals[name]["actor_options"] = actors
                proposals[name]["planning_basis"] = (
                    "healthy_owned_acquired_or_ACK"
                    if basis_kind == "acquired"
                    else "ACK"
                )
            if window is not None:
                proposals[name].update(
                    window_id=window.id,
                    deadline_sec=float(deadline),
                    capture_not_before_sec=float(window.capture_not_before_sec),
                    next_candidate_sec=min(cooldowns, default=None),
                )
        view["coverage"] = {**coverage, "groups": parents}
        view["adaptive"] = {
            "parents": parents,
            "proposals": proposals,
            "patches": copy.deepcopy(patches),
            "max_patches": self.settings.max_patches,
            "deadline_sec": float(self.mission.deadline_sec),
            "scope": "Bounded predeclared candidates; proposals use declared current acquired/delivered residual, without forecasts. Acquired mode pipelines pending products and falls back to delivered after pending work ends. Parent success always requires destination ACK; child acceptance is a separate criterion.",
        }
        if plan is not None:
            boundaries = [
                t
                for w in plan.windows
                for t in (w.release_sec, w.capture_not_before_sec, w.deadline_sec)
                if t > runtime.time_sec
            ]
            active = any(
                r["status"] in {"accepted", "running"} for r in reads.command_status()
            )
            active = active or any(
                r["status"] not in {"completed", "failed", "cancelled", "expired"}
                for r in requests.values()
            )
            boundaries += [
                p["next_candidate_sec"]
                for p in proposals.values()
                if p.get("next_candidate_sec") is not None
                and p["next_candidate_sec"] > runtime.time_sec
            ]
            idle = (
                self.mission.decision_sec
                if active
                else max(self.mission.decision_sec, plan.idle_step_sec)
            )
            view["control"]["max_decision_sec"] = float(
                max(self.mission.decision_sec, plan.idle_step_sec)
            )
            view["control"]["idle_advance_sec"] = float(
                min(
                    idle,
                    min(boundaries, default=self.mission.deadline_sec)
                    - runtime.time_sec,
                )
            )
            view["revisit"] = {
                "schema": "space-env.revisit-observation/1",
                "schedule": plan.model_dump(mode="json"),
                "current_window_id": window.id,
                "settled": copy.deepcopy(visits),
                "total_windows": len(plan.windows),
                "scope": "Each window requires newly released capture chains and ACK by its deadline. Age is conservatively bounded at window deadline. Candidate reuse uses public capture-end spacing; no forecast or orbital reset.",
            }
        if fleet is not None:
            by_id = {f.id: f for f in fleet.faults}
            view["environment_events"] = [
                {
                    **copy.deepcopy(row),
                    "actor": by_id[row["id"]].actor,
                    "subsystem": by_id[row["id"]].subsystem,
                }
                for row in fleet_driver["log"]
            ]
            view["fleet"] = {
                "schema": "space-env.adaptive-fleet-observation/1",
                "actors": statuses,
                "max_inflight_per_actor": fleet.max_inflight_per_actor,
                "station": reads.station_observation(self.mission.destination),
                "assignments": {
                    p["request_id"]: {
                        "reserved_actor": p["actor"],
                        "native_actor": requests[p["request_id"]].get("actor"),
                        "status": requests[p["request_id"]]["status"],
                    }
                    for p in patches
                },
                "scope": "Central ideal-current team knowledge; explicit reserved actor, native acquisition owns materialized products. No delayed distributed control or raw transfer.",
            }
            view["request_assignments"] = {
                rid: {
                    "actor": row["native_actor"],
                    "eligible_actors": [row["reserved_actor"]],
                    "status": row["status"],
                }
                for rid, row in view["fleet"]["assignments"].items()
            }
        adapter = SimpleNamespace(
            _runtime=reads,
            _task=task,
            _actions=list(task.actions),
            observe=lambda: native,
        )
        view["planning_input"] = make_input(adapter, conditional_claims=True).view()
        if self.settings.thermal_control is not None:
            view["thermal"] = thermal_observation(
                reads,
                self.mission.cameras,
                runtime._backend.bus.models,
                self.settings.thermal_control.allow_recovery,
            )
        if self._access_calendar is not None:
            view["access_calendar"] = current_calendar(
                self._access_calendar,
                runtime.time_sec,
                {
                    c["target_id"]
                    for c in self.spec.candidates
                    if c["parent"] in parents
                },
                {self.mission.destination},
            )
            boundary = next_calendar_boundary(view["access_calendar"], runtime.time_sec)
            if boundary is not None and "idle_advance_sec" in view["control"]:
                view["control"]["idle_advance_sec"] = min(
                    view["control"]["idle_advance_sec"], boundary - runtime.time_sec
                )
        if self.settings.event_wait is not None:
            view["event_wait"] = {
                "schema": "space-env.event-wait-capability/1",
                **self.settings.event_wait.model_dump(mode="json"),
                "scope": "Wait alone until the next sampled public decision-state change, public goal boundary, applied environment event, timeout or poll budget. No physics skipping or future-event disclosure.",
            }
            view["control"]["max_decision_sec"] = max(
                view["control"]["max_decision_sec"],
                self.settings.event_wait.max_wait_sec,
            )
        return view

    def observe(self):
        with self._lock:
            return self._view(self._runtime, self._patches, self.revision)

    def _legacy_execute(self, action, candidate, patches, native):
        name = action.choices["@central"][0]
        if name != "wait":
            task = self._catalogue(candidate, patches)
            chosen = next((a for a in task.actions if a.id == name), None)
            if chosen is None or not admissible(candidate, task, chosen, "@central")[0]:
                raise ValueError("action unavailable in current catalogue")
            if chosen.kind == "cancel_actor":
                for row in candidate.command_status():
                    if row["command"]["actor_id"] == chosen.actor and row["status"] in {
                        "accepted",
                        "running",
                    }:
                        native("cancel", command_id=row["command"]["command_id"])
            else:
                native(
                    "submit",
                    commands=[
                        c.model_copy(
                            update={"command_id": f"adaptive/{self.revision}/{i}"}
                        ).model_dump(mode="json")
                        for i, c in enumerate(chosen.commands)
                    ],
                )

    def _apply(self, value):
        action = AdaptiveAction.model_validate(value)
        if action.wait_for_event and self.settings.event_wait is None:
            raise ValueError("event wait requires opt-in configuration")
        if action.recover_actor is not None and self.settings.thermal_control is None:
            raise ValueError("thermal recovery requires opt-in thermal control")
        if self.settings.fleet is None and action.request_actor is not None:
            raise ValueError("explicit actor selection requires fleet mode")
        plan = self.settings.revisit
        idle = (
            action.request_gap is None
            and action.recover_actor is None
            and not action.wait_for_event
            and action.choices == {"@central": ("wait",)}
        )
        if (
            action.recover_actor is not None
            and action.advance_sec != self.mission.decision_sec
        ):
            raise ValueError("thermal recovery requires one normal decision tick")
        limit = (
            max(self.mission.decision_sec, plan.idle_step_sec)
            if plan is not None and idle
            else self.mission.decision_sec
        )
        if action.wait_for_event:
            limit = self.settings.event_wait.max_wait_sec
        if (
            plan is not None
            and idle
            and (
                any(
                    r["status"] in {"accepted", "running"}
                    for r in self._runtime.command_status()
                )
                or any(
                    r["status"] not in {"completed", "failed", "cancelled", "expired"}
                    for r in public_requests(
                        self._runtime, self.mission.cameras
                    ).values()
                )
            )
        ):
            limit = self.mission.decision_sec
        if (
            set(action.choices) != {"@central"}
            or not 1
            <= len(action.choices["@central"])
            <= (len(self.mission.cameras) if self.settings.fleet is not None else 1)
            or action.advance_sec > limit
        ):
            raise ValueError("one bounded central action required")
        before = self.observe()
        candidate = self._runtime.fork()
        patches = copy.deepcopy(self._patches)
        visits = copy.deepcopy(self._visits)
        fleet_driver = copy.deepcopy(self._fleet_driver)

        def native(method, **kwargs):
            return getattr(candidate, method)(
                **kwargs,
                expected_revision=candidate.revision,
                idempotency_key=f"adaptive/{self.revision}/{candidate.revision}/{method}",
            )

        if action.recover_actor is not None:
            row = before["thermal"]["actors"].get(action.recover_actor)
            if row is None or not row["recovery_permitted"]:
                raise ValueError("actor is not currently recoverable")
            native(
                "inject",
                events=[
                    {
                        "id": "thermal-recover-"
                        + digest(
                            {"actor": action.recover_actor, "revision": self.revision}
                        )[:24],
                        "type": "spacecraft_recover",
                        "time_sec": candidate.time_sec,
                        "source": "adaptive-thermal/1",
                        "reason": "current public thermal hysteresis and SOC",
                        "payload": {"actor": action.recover_actor},
                    }
                ],
            )
        elif action.request_gap is not None:
            proposal = before["adaptive"]["proposals"].get(action.request_gap)
            if proposal is None or not proposal["enabled"]:
                raise ValueError("gap request is not currently enabled")
            c = proposal["candidate"]
            if self.settings.fleet is not None and (
                action.request_actor not in proposal["actor_options"]
                or not proposal["actor_options"][action.request_actor]["available"]
            ):
                raise ValueError("explicit currently available fleet actor required")
            stem = "patch-" + digest({"candidate": c["id"], "index": len(patches)})[:24]
            patch = {
                "parent": action.request_gap,
                "candidate_id": c["id"],
                "target_id": c["target_id"],
                "request_id": stem + "-request",
                "raw_id": stem + "-raw",
                "final_id": stem + "-final",
                "job_id": stem + "-job",
                "created_sec": candidate.time_sec,
                "basis_kind": proposal["basis_kind"],
                "basis_sha256": proposal["basis_sha256"],
            }
            if plan is not None:
                patch.update(
                    window_id=proposal["window_id"],
                    deadline_sec=proposal["deadline_sec"],
                )
            if self.settings.fleet is not None:
                patch["actor"] = action.request_actor
            r = CustomerRequest(
                id=patch["request_id"],
                target_id=c["target_id"],
                eligible_actors=(action.request_actor,)
                if self.settings.fleet is not None
                else self.mission.cameras,
                release_sec=float(candidate.time_sec),
                deadline_sec=float(
                    patch.get("deadline_sec", self.mission.deadline_sec)
                ),
                priority=self.mission.priority,
                acquisition_sec=float(self.mission.acquisition_sec),
                raw_product_id=patch["raw_id"],
                raw_size_bits=self.mission.raw_size_bits,
                delivery_product_id=patch["final_id"],
                destination_id=self.mission.destination,
                coverage={
                    "aoi_id": patch["parent"],
                    "min_fraction": self.settings.patch_min_fraction,
                },
                quality=self.mission.quality,
            )
            j = TransformationJob(
                id=patch["job_id"],
                inputs=[patch["raw_id"]],
                outputs=[
                    {"id": patch["final_id"], "size_bits": self.mission.final_size_bits}
                ],
                work_sec=float(self.mission.processing_sec),
                workspace_bits=self.mission.workspace_bits,
                power_w=float(self.mission.processing_power_w),
            )
            native(
                "inject",
                events=[
                    {
                        "id": stem + "-issued",
                        "type": "request_added",
                        "time_sec": candidate.time_sec,
                        "source": "adaptive-coverage/1",
                        "reason": "public "
                        + proposal["basis_kind"]
                        + " geometric remainder",
                        "payload": {
                            "request": r.model_dump(mode="json"),
                            "jobs": [j.model_dump(mode="json")],
                        },
                    }
                ],
            )
            patches.append(patch)
        else:
            if self.settings.fleet is not None:
                names = action.choices["@central"]
                if len(set(names)) != len(names) or (
                    "wait" in names and len(names) != 1
                ):
                    raise ValueError("unique joint intents; wait must be alone")
                task = self._catalogue(candidate, patches)
                chosen_actions = [
                    next((a for a in task.actions if a.id == name), None)
                    for name in names
                    if name != "wait"
                ]
                if any(a is None for a in chosen_actions) or len(
                    {a.role for a in chosen_actions}
                ) != len(chosen_actions):
                    raise ValueError("one declared fleet intent per actor required")
                for chosen in chosen_actions:
                    if chosen.kind == "cancel_actor":
                        if not admissible(candidate, task, chosen, "@central")[0]:
                            raise ValueError("cancellation unavailable")
                        for row in candidate.command_status():
                            if row["command"]["actor_id"] == chosen.actor and row[
                                "status"
                            ] in {"accepted", "running"}:
                                native(
                                    "cancel", command_id=row["command"]["command_id"]
                                )
                commands = []
                for chosen in chosen_actions:
                    if chosen.kind != "cancel_actor":
                        if not admissible(candidate, task, chosen, "@central")[0]:
                            raise ValueError("fleet action unavailable")
                        commands.extend(chosen.commands)
                if commands:
                    validate_ground_batch(candidate, commands)
                    native(
                        "submit",
                        commands=[
                            c.model_copy(
                                update={"command_id": f"adaptive/{self.revision}/{i}"}
                            ).model_dump(mode="json")
                            for i, c in enumerate(commands)
                        ],
                    )
            else:
                self._legacy_execute(action, candidate, patches, native)

        def advance_once(requested, current=None):
            nonlocal fleet_driver
            now = candidate.time_sec
            boundaries = []
            if plan is not None:
                boundaries = [
                    t
                    for w in plan.windows
                    for t in (w.release_sec, w.capture_not_before_sec, w.deadline_sec)
                    if t > now
                ]
            if action.wait_for_event:
                boundaries += [
                    t
                    for t in (self.mission.release_sec, self.mission.deadline_sec)
                    if t > now
                ]
                boundaries += [
                    p["next_candidate_sec"]
                    for p in current["adaptive"]["proposals"].values()
                    if p.get("next_candidate_sec") is not None
                    and p["next_candidate_sec"] > now
                ]
            dt = min(
                float(requested),
                float(self.mission.deadline_sec - now),
                min(boundaries, default=self.mission.deadline_sec) - now,
            )
            if dt <= 0:
                raise ValueError("deadline reached")
            if self.settings.fleet is not None:
                dt = min(
                    dt,
                    min(
                        (
                            f.at_sec
                            for f in self._fleet_events[fleet_driver["cursor"] :]
                        ),
                        default=self.mission.deadline_sec,
                    )
                    - now,
                )
            native("advance", dt_sec=dt)
            if self.settings.fleet is not None:
                cursor, outcomes = apply_environment(
                    candidate, self._fleet_events, fleet_driver["cursor"]
                )
                fleet_driver = {
                    "cursor": cursor,
                    "log": [*fleet_driver["log"], *outcomes],
                }
            projected = (
                self._view(candidate, patches, self.revision + 1, visits, fleet_driver)
                if self.settings.fleet is not None
                else self._view(candidate, patches, self.revision + 1, visits)
            )
            return projected, any(candidate.time_sec >= t for t in boundaries), dt

        wait_info = None
        if action.wait_for_event:

            def poll(requested, current):
                projected, boundary, _ = advance_once(requested, current)
                return projected, boundary

            dt, after, wait_info = run_event_wait(
                before,
                float(action.advance_sec),
                self.settings.event_wait,
                poll,
                self.mission.deadline_sec,
            )
        else:
            after, _, dt = advance_once(action.advance_sec)
        canonical_json(after)
        completed = sum(p["fulfilled"] for p in after["adaptive"]["parents"].values())
        previous = sum(p["fulfilled"] for p in before["adaptive"]["parents"].values())
        success = completed == len(self.spec.parents)
        if plan is not None:
            window = plan.windows[len(visits)]
            if success or candidate.time_sec >= window.deadline_sec:
                visits.append(
                    {
                        "window_id": window.id,
                        "settled_sec": candidate.time_sec,
                        "success": success,
                        "parents": copy.deepcopy(after["adaptive"]["parents"]),
                    }
                )
            success = len(visits) == len(plan.windows) and all(
                v["success"] for v in visits
            )
            # Validate post-settlement projection before committing the fork.
            canonical_json(
                self._view(candidate, patches, self.revision + 1, visits, fleet_driver)
                if self.settings.fleet is not None
                else self._view(candidate, patches, self.revision + 1, visits)
            )
        # Commit only after projection, native execution and geometry all succeed.
        reward = (
            float(
                sum(v["success"] for v in visits)
                - sum(v["success"] for v in self._visits)
            )
            if plan is not None
            else float(completed - previous)
        )
        self._runtime, self._patches = candidate, patches
        self._visits = visits
        self._fleet_driver = fleet_driver
        self._done = (
            success
            or candidate.time_sec >= self.mission.deadline_sec
            or bool(plan is not None and any(not v["success"] for v in visits))
        )
        time_cost = (
            0.01 * dt / (self.mission.deadline_sec - self.mission.release_sec)
            if plan is not None
            else 0.001 * dt
        )
        if plan is not None and self._done and not success:
            reward -= len(plan.windows) - sum(v["success"] for v in visits)
        return {
            "reward": reward - time_cost,
            "elapsed_sec": dt,
            "feedback": {
                "accepted": True,
                "code": "gap_request_created" if action.request_gap else "accepted",
                **({"event_wait": wait_info} if wait_info is not None else {}),
                "role": None,
            },
        }

    def metrics(self):
        v = self.observe()
        success = len(v["adaptive"]["parents"]) == len(self.spec.parents) and all(
            p["fulfilled"] for p in v["adaptive"]["parents"].values()
        )
        if self.settings.revisit is not None:
            success = len(self._visits) == len(self.settings.revisit.windows) and all(
                row["success"] for row in self._visits
            )
        report = self._runtime._backend.report()
        return {
            "success": success,
            "terminal": self._done,
            "failed": self._done and not success,
            "time_sec": self._runtime.time_sec,
            "completed_phases": [r["window_id"] for r in self._visits if r["success"]]
            if self.settings.revisit is not None
            else ["coverage"]
            if success
            else [],
            "total_phases": len(self.settings.revisit.windows)
            if self.settings.revisit is not None
            else 1,
            "adaptive": copy.deepcopy(v["adaptive"]),
            "resource_accounting": {
                "energy": copy.deepcopy(report["energy_ledger"]),
                "bus": copy.deepcopy(
                    report.get("spacecraft_bus", {}).get("ledgers", {})
                ),
            },
            "flight_calibrated": False,
            "patches_created": len(self._patches),
            **(
                {"thermal": copy.deepcopy(v["thermal"])}
                if self.settings.thermal_control is not None
                else {}
            ),
            **(
                {"fleet": copy.deepcopy(v["fleet"])}
                if self.settings.fleet is not None
                else {}
            ),
            **(
                {"revisit": copy.deepcopy(v["revisit"])}
                if self.settings.revisit is not None
                else {}
            ),
        }

    def _witness(self):
        return {
            "native": self._runtime.checkpoint(compact=True),
            "patches": copy.deepcopy(self._patches),
            "done": self._done,
            **(
                {"fleet_driver": copy.deepcopy(self._fleet_driver)}
                if self.settings.fleet is not None
                else {}
            ),
            **(
                {"visits": copy.deepcopy(self._visits)}
                if self.settings.revisit is not None
                else {}
            ),
        }


def _adaptive_policy_tick(view):
    from space_env.industrial.allocation import allocation_decision

    if "thermal" in view:
        for actor, state in sorted(view["thermal"]["actors"].items()):
            if state["recovery_permitted"]:
                return {
                    "choices": {"@central": ["wait"]},
                    "recover_actor": actor,
                    "advance_sec": view["control"]["default_decision_sec"],
                }
        if all(state["safe"] for state in view["thermal"]["actors"].values()):
            return {
                "choices": {"@central": ["wait"]},
                "advance_sec": max(
                    1e-9,
                    view["control"].get(
                        "idle_advance_sec", view["control"]["default_decision_sec"]
                    ),
                ),
            }

    def parent_order(item):
        name, _ = item
        if "fleet" not in view:
            return (0, name)
        ids = view["adaptive"]["parents"][name]["request_ids"]
        return (
            sum(
                view["fleet"]["assignments"][rid]["status"]
                not in {"completed", "failed", "cancelled", "expired"}
                for rid in ids
            ),
            name,
        )

    for name, p in sorted(view["adaptive"]["proposals"].items(), key=parent_order):
        if p["enabled"]:
            result = {
                "choices": {"@central": ["wait"]},
                "advance_sec": view["control"]["default_decision_sec"],
                "request_gap": name,
            }
            if "fleet" in view:
                result["request_actor"] = min(
                    (a for a, r in p["actor_options"].items() if r["available"]),
                    key=lambda a: (view["fleet"]["actors"][a]["assigned_patches"], a),
                )
            return result
    action = allocation_decision(
        {**view, "schema": "space-env.agent-campaign-observation/1"}
    )["action"]
    action["advance_sec"] = min(
        action["advance_sec"], view["control"]["default_decision_sec"]
    )
    if "revisit" in view and action["choices"] == {"@central": ["wait"]}:
        action["advance_sec"] = max(1e-9, view["control"]["idle_advance_sec"])
    return action


def adaptive_policy(view):
    """Deterministic baseline, optionally group pure short waits into native polls."""
    action = _adaptive_policy_tick(view)
    capability = view.get("event_wait")
    if (
        capability
        and action["choices"] == {"@central": ["wait"]}
        and not action.get("request_gap")
        and not action.get("recover_actor")
        and action["advance_sec"] <= view["control"]["default_decision_sec"]
    ):
        action = {
            **action,
            "wait_for_event": True,
            "advance_sec": capability["max_wait_sec"],
        }
    return action
