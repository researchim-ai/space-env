"""One bounded mission workflow: public tools, native execution, replay and data.

Presets compose existing five-spacecraft EO/processing/custody/RF campaigns.
They are constructed synthetic opportunities, not arbitrary mission synthesis.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import stat
from pathlib import Path
from threading import RLock
from typing import Literal

from pydantic import Field, model_validator

from space_env.industrial.agent import (
    TOOL,
    IndustrialEpisode,
    prepare_training,
)
from space_env.industrial.campaign import AgentCampaignSession
from space_env.industrial.detour import detour_policy
from space_env.runtime.schema import FiniteScalar, StrictModel
from space_env.simulation.snapshot import atomic_write, canonical_json, digest
from space_env.tasks.detour_campaign import detour_campaign
from space_env.tasks.observation import STATES

PROFILES = {
    "nominal": {"forward_link_available": True},
    "detour": {},
    "recovery": {"backup_link_available": False, "forward_recovery_delay_sec": 10.0},
    "blocked": {"backup_link_available": False},
    "allocation": {},
    "allocation-fault": {},
    "allocation-restricted": {},
    "allocation-blocked": {},
}
SCOPE = (
    "Five-spacecraft synthetic EO/processing/ISL-custody/ground delivery campaign. "
    "Public reactive or allocation catalogue heuristic, not global optimization, "
    "learned policy, arbitrary scenario synthesis or flight calibration. Fixed constructed "
    "opportunities; EO profiles fix owners, allocation profiles choose eligible camera owners; no reset between phases. Future events and evaluator goals are private. "
    "No LLM inference/training; SFT only successful error-free train records, RL keeps failures."
)


class MissionWorkbenchSpec(StrictModel):
    profile: Literal[
        "nominal",
        "detour",
        "recovery",
        "blocked",
        "allocation",
        "allocation-fault",
        "allocation-restricted",
        "allocation-blocked",
    ] = "detour"
    horizon_sec: FiniteScalar = Field(default=120.0, ge=60, le=600)
    release_sec: FiniteScalar = Field(default=30.0, ge=12, le=500)
    seed: int = Field(default=0, ge=0, le=2**31 - 1, strict=True)
    max_calls: int = Field(default=256, ge=1, le=512, strict=True)
    catalogue_seed: int = Field(default=0, ge=0, le=1000000, strict=True)

    @model_validator(mode="before")
    @classmethod
    def profile_defaults(cls, value):
        if (
            isinstance(value, dict)
            and isinstance(value.get("profile"), str)
            and value["profile"].startswith("allocation")
        ):
            return {"horizon_sec": 60.0, "release_sec": 12.0, **value}
        return value

    @model_validator(mode="after")
    def timing_contract(self):
        if self.profile.startswith("allocation"):
            if self.horizon_sec != 60.0 or self.release_sec != 12.0:
                raise ValueError(
                    "allocation profiles require horizon 60s / wave gap 12s"
                )
        elif self.horizon_sec < 120 or self.release_sec < 20:
            raise ValueError("EO profiles require horizon >=120s and release >=20s")
        return self


def mission_presets():
    return {
        "schema": "space-env.mission-workbench-presets/1",
        "scope": SCOPE,
        "presets": [
            {
                "id": name,
                "specification": MissionWorkbenchSpec(profile=name).model_dump(
                    mode="json"
                ),
            }
            for name in PROFILES
        ],
    }


def compile_mission(specification=None):
    spec = MissionWorkbenchSpec.model_validate(
        {} if specification is None else specification
    )
    if spec.profile.startswith("allocation"):
        from space_env.tasks.allocation_mission import allocation_mission

        return allocation_mission(
            spec.profile, catalogue_seed=spec.catalogue_seed, seed=spec.seed
        )
    case = detour_campaign(
        {
            "horizon_sec": spec.horizon_sec,
            "release_sec": spec.release_sec,
            **PROFILES[spec.profile],
        }
    )
    case["configuration"]["seed"] = spec.seed
    return case


def select_action(observation, contract, policy):
    if policy == "reactive":
        if "adaptive" in observation:
            from space_env.industrial.adaptive_coverage import adaptive_policy

            return adaptive_policy(observation)
        if "planning_input" in observation:
            from space_env.industrial.allocation import allocation_decision

            return allocation_decision(observation)["action"]
        return detour_policy(observation, contract)
    if policy == "wait":
        return {
            "choices": {"@central": ["wait"]},
            "advance_sec": min(10.0, observation["control"]["max_decision_sec"]),
        }
    raise ValueError("policy must be reactive or wait")


class MissionWorkbench:
    """One live episode. No filesystem writes; retry cache covers full envelopes."""

    def __init__(self, specification=None, *, transport=None):
        self.spec = MissionWorkbenchSpec.model_validate(
            {} if specification is None else specification
        )
        case = compile_mission(self.spec)
        self._initialize(case, self.spec.max_calls, SCOPE, transport=transport)

    @classmethod
    def from_geographic_case(cls, case, *, transport=None):
        """Own and recompile untrusted case before starting any live decisions."""
        from space_env.tasks.geodata_mission import GeoMissionSpec, verify_geo_mission

        case = copy.deepcopy(case)
        mosaic = (
            isinstance(case, dict)
            and case.get("schema") == "space-env.geodata-mosaic/1"
        )
        adaptive = (
            isinstance(case, dict)
            and case.get("schema") == "space-env.geodata-adaptive/1"
        )
        try:
            if adaptive:
                from space_env.tasks.geodata_adaptive import verify_geo_adaptive

                verify_geo_adaptive(case)
            elif mosaic:
                from space_env.tasks.geodata_mosaic import verify_geo_mosaic

                verify_geo_mosaic(case)
            else:
                verify_geo_mission(case)
        except (AttributeError, IndexError) as exc:
            raise ValueError("malformed geographic case input") from exc
        instance = cls.__new__(cls)
        instance.spec = GeoMissionSpec.model_validate(
            case["specification"]["mission"]
            if mosaic or adaptive
            else case["specification"]
        )
        if not adaptive:
            case["configuration"]["publish_coverage"] = True
        instance._initialize(
            case, instance.spec.max_calls, case["scope"], transport=transport
        )
        instance._geography = instance._geographic_regions(case)
        return instance

    @staticmethod
    def _geographic_regions(case):
        import shapely

        from space_env.reference.area_coverage import AreaOfInterest, domain

        definition = case["configuration"]["scenario"]["definition"]
        areas = {a["id"]: a for a in definition["lifecycle"]["areas_of_interest"]}
        regions = []
        for row in case["mapping"]:
            area = AreaOfInterest.model_validate(areas[row["aoi_id"]])
            polygon, transform = domain(area)
            target = row["target"]
            x, y = transform.transform(target["lon_deg"], target["lat_deg"])
            regions.append(
                {
                    "request_id": row["request_id"],
                    "feature_id": row["feature_id"],
                    "part_index": row["part_index"],
                    "aoi_id": area.id,
                    "anchor": {
                        "lon_deg": area.anchor_lon_deg,
                        "lat_deg": area.anchor_lat_deg,
                    },
                    "geometry_m": json.loads(shapely.to_geojson(polygon)),
                    "area_m2": float(polygon.area),
                    **(
                        {
                            k: copy.deepcopy(row[k])
                            for k in ("mosaic_id", "tile_index", "tile_geometry_m")
                        }
                        if "mosaic_id" in row
                        else {}
                    ),
                    "target": {
                        "lon_deg": target["lon_deg"],
                        "lat_deg": target["lat_deg"],
                        "x_m": x,
                        "y_m": y,
                    },
                }
            )
        return {
            "schema": "space-env.workbench-geography/1",
            "projection": "WGS84 ellipsoidal LAEA, metres; separate anchor per area",
            "regions": regions,
            "data_sources": case["data_sources"],
            "scope": "Declared AOI outlines/targets plus materialized sampled coverage from public local products, separately for historical acquisition and destination-ACK delivery. Native LAEA metres; not imagery, terrain, quality certification or continuous-coverage proof.",
        }

    def _initialize(self, case, max_calls, scope, *, transport=None):
        from space_env.industrial.adaptive_coverage import AdaptiveCoverageSession

        self._adaptive = case.get("schema") == "space-env.geodata-adaptive/1"
        self._scope, self._geography = scope, None
        self._max_calls = max_calls
        self.contract = copy.deepcopy(case["public_contract"])
        self.brief = case["public_brief"]
        self.episode = IndustrialEpisode(
            (AdaptiveCoverageSession if self._adaptive else AgentCampaignSession)(
                case["configuration"]
            ),
            split="train",
            policy_origin="scripted_public",
            max_calls=max_calls,
            transport=transport,
            task_text=self.brief
            + " Public service contract: "
            + canonical_json(self.contract),
        )
        self._lock, self._cache = RLock(), {}
        self._owner = None
        self._training = None

    def observe(self):
        with self._lock:
            view = {
                "schema": "space-env.mission-workbench/1",
                "brief": self.brief,
                "public_contract": copy.deepcopy(self.contract),
                "observation": self.episode._session.observe(),
                "tool": self.episode.tool_schema(),
                "done": self.episode.done,
                "calls": len(self.episode._events),
                "max_calls": self._max_calls,
                "scope": self._scope,
            }
            if self.episode._transport is not None:
                view["agent_transport"] = self.episode._transport.model_dump(
                    mode="json"
                )
                view["agent_observation"] = self.episode.observe()
                view["baseline_information"] = (
                    "Scripted teacher sees the full current public observation; compact transport is not a model performance claim."
                )
            if self._geography is not None:
                visible = {
                    r["id"]
                    for r in view["observation"]["native"]["entities"]
                    if r["kind"] == "request"
                }
                if self._adaptive:
                    visible = set(view["observation"]["adaptive"]["parents"])
                view["geography"] = copy.deepcopy(
                    {
                        **self._geography,
                        "regions": [
                            r
                            for r in self._geography["regions"]
                            if r["request_id"] in visible
                        ],
                    }
                )
                for region in view["geography"]["regions"]:
                    region["coverage"] = copy.deepcopy(
                        view["observation"]
                        .get("coverage", {})
                        .get("requests", {})
                        .get(region["request_id"])
                    )
                    if self._adaptive:
                        region["coverage"] = copy.deepcopy(
                            view["observation"]["adaptive"]["parents"][
                                region["request_id"]
                            ]
                        )
                        if region["coverage"].get("last_target"):
                            region["target"] = copy.deepcopy(
                                region["coverage"]["last_target"]
                            )
                    if "mosaic_id" in region:
                        region["coverage"] = copy.deepcopy(
                            view["observation"]
                            .get("coverage", {})
                            .get("groups", {})
                            .get(region["mosaic_id"], region["coverage"])
                        )
            return view

    def agent_view(self):
        """Model-facing transport only; never wrap this in the operator view."""
        with self._lock:
            return {
                "schema": "space-env.workbench-agent/1",
                "observation": self.episode.observe(),
                "tool": self.episode.tool_schema(),
                "read_tool": self.episode.read_tool_schema(),
                "instruction": self.episode._messages[0]["content"],
                "task_text": self.episode.task_text,
                "done": self.episode.done,
                "calls": len(self.episode._events),
                "max_calls": self._max_calls,
            }

    def step(self, call_id, arguments, *, owner="human", name=TOOL):
        """External human/LLM provenance is fixed before its first recorded action.

        Public API manual commands are human, not attested model inference.
        Baseline calls are scripted_public; ownership cannot change mid-episode.
        """
        if owner not in {"scripted_public", "human", "external_llm"}:
            raise ValueError("explicit policy provenance required")
        if not isinstance(call_id, str) or not 1 <= len(call_id) <= 128:
            raise ValueError("bounded call_id required")
        body = {"arguments": arguments, "owner": owner}
        if name != TOOL:
            body["name"] = name
        with self._lock:
            if call_id in self._cache:
                old, result = self._cache[call_id]
                if old != digest(body):
                    raise ValueError("call_id conflict")
                return copy.deepcopy(result)
            if self._owner is not None and self._owner != owner:
                raise ValueError("cannot mix policy provenance in one episode")
            if self.episode.done:
                raise ValueError("episode done")
            self.episode.policy_origin = owner
            result = self.episode.call(call_id, canonical_json(arguments), name=name)
            self._owner = owner
            self._cache[call_id] = (digest(body), copy.deepcopy(result))
            return result

    def baseline_step(self, expected_revision, *, policy="reactive"):
        with self._lock:
            # This teacher intentionally retains full current public information.
            observation = self.episode._session.observe()
            if (
                type(expected_revision) is not int
                or expected_revision != observation["revision"]
            ):
                raise ValueError("stale revision")
            index = len(self.episode._events)
            return self.step(
                f"baseline-{index}",
                {
                    "expected_revision": expected_revision,
                    "idempotency_key": f"baseline-{index}",
                    "action": select_action(observation, self.contract, policy),
                },
                owner="scripted_public",
            )

    def record(self):
        with self._lock:
            if not self.episode.done:
                raise ValueError("finish the episode before trainer record export")
            return self.episode.record()

    def training_export(self):
        """Trainer-only terminal export, replay once per immutable live episode."""
        with self._lock:
            if not self.episode.done:
                raise ValueError("finish the episode before training export")
            if self._training is None:
                prepared = prepare_training(self.record())
                self._training = {
                    "schema": "space-env.workbench-training/1",
                    "verified": prepared["verified"],
                    "rows": prepared["rows"],
                }
            return copy.deepcopy(self._training)


def run_mission(specification=None, *, policy="reactive"):
    workbench = MissionWorkbench(specification)
    while not workbench.episode.done:
        workbench.baseline_step(workbench.episode.observe()["revision"], policy=policy)
    return workbench.record()


def mission_timeline(record):
    """Only causal public views/actions; no private future configuration or goals."""
    if "transport" in record:
        views = [row["observation"] for row in record["public_trace"]]
        decisions = [
            None
            if row["event_index"] is None
            else json.loads(record["events"][row["event_index"]]["arguments"])["action"]
            for row in record["public_trace"]
        ]
    else:
        views, decisions = _message_views(record)
    return _timeline_rows(views, decisions)


def _message_views(record):
    views = [json.loads(record["messages"][1]["content"])["observation"]]
    views.extend(
        e["response"]["observation"]
        for e in record["events"]
        if "observation" in e["response"]
    )
    decisions = [
        None,
        *[
            json.loads(e["arguments"])["action"]
            for e in record["events"]
            if "observation" in e["response"]
        ],
    ]
    return views, decisions


def _timeline_rows(views, decisions):
    names = {v: k for k, v in STATES.items()}
    rows = []
    previous = {}
    for view, decision in zip(views, decisions, strict=True):
        requests = {
            r["id"]: {
                "status": names.get(r["values"].get("status_code"), "unknown"),
                "priority": r["values"].get("priority"),
                "deadline_sec": r["values"].get("deadline_sec"),
            }
            for r in view["native"]["entities"]
            if r["kind"] == "request"
        }
        rows.append(
            {
                "revision": view["revision"],
                "at_sec": view["native"]["time_sec"],
                "observation_sha256": digest(view),
                "requests": requests,
                "executed_action": copy.deepcopy(decision),
                "request_changes": {
                    k: v for k, v in requests.items() if previous.get(k) != v
                },
                "custody_paths": copy.deepcopy(
                    view.get("detour_graph", {}).get("custody_paths", {})
                ),
                "request_assignments": copy.deepcopy(
                    view.get("request_assignments", {})
                ),
                "environment_events": copy.deepcopy(view.get("environment_events", [])),
                **(
                    {"coverage": copy.deepcopy(view["coverage"])}
                    if "coverage" in view
                    else {}
                ),
                **(
                    {"adaptive": copy.deepcopy(view["adaptive"])}
                    if "adaptive" in view
                    else {}
                ),
                **(
                    {"revisit": copy.deepcopy(view["revisit"])}
                    if "revisit" in view
                    else {}
                ),
                **({"fleet": copy.deepcopy(view["fleet"])} if "fleet" in view else {}),
                **(
                    {"access_calendar": copy.deepcopy(view["access_calendar"])}
                    if "access_calendar" in view
                    else {}
                ),
                **(
                    {"thermal": copy.deepcopy(view["thermal"])}
                    if "thermal" in view
                    else {}
                ),
                **(
                    {"event_wait": copy.deepcopy(view["event_wait"])}
                    if "event_wait" in view
                    else {}
                ),
            }
        )
        previous = requests
    return rows


def mission_report(record):
    timeline = mission_timeline(record)
    metrics = record["metrics"]
    result = {
        "schema": "space-env.mission-workbench-report/1",
        "scope": SCOPE,
        "record_sha256": record["sha256"],
        "calls": len(record["events"]),
        "success": metrics["success"],
        "terminal": metrics["terminal"],
        "call_budget_exhausted": record["call_budget_exhausted"],
        "time_sec": metrics["time_sec"],
        "requests": timeline[-1]["requests"],
        "request_assignments": timeline[-1]["request_assignments"],
        "completed_requests": sum(
            r["status"] == "completed" for r in timeline[-1]["requests"].values()
        ),
        "completed_phases": metrics["completed_phases"],
        "network_accounting": copy.deepcopy(metrics.get("network_accounting")),
        "resource_accounting": copy.deepcopy(metrics["resource_accounting"]),
        "sft_eligible": record["split"] == "train"
        and record["policy_origin"] != "unspecified"
        and bool(metrics["success"])
        and not record["call_budget_exhausted"]
        and all(
            "error" not in e["response"]
            and e["response"].get("feedback", {}).get("accepted") is not False
            for e in record["events"]
        ),
    }
    from space_env.integrations.geodata import mission_data_sources

    notices = mission_data_sources(record["initial"]["configuration"])
    if notices is not None:
        result["data_sources"] = notices
        result["scope"] = (
            "Native mission with imported ground AOIs on declared caller assets; source notices are not rights clearance, imagery or physical accuracy validation."
        )
    if "coverage" in timeline[-1]:
        result["coverage"] = copy.deepcopy(timeline[-1]["coverage"])
        if result["coverage"].get("groups"):
            result["completed_mosaics"] = sum(
                g["fulfilled"] for g in result["coverage"]["groups"].values()
            )
    if "adaptive" in timeline[-1]:
        result["adaptive"] = copy.deepcopy(timeline[-1]["adaptive"])
        result["completed_parents"] = sum(
            p["fulfilled"] for p in result["adaptive"]["parents"].values()
        )
        result.pop("completed_mosaics", None)
    if "revisit" in timeline[-1]:
        result["revisit"] = copy.deepcopy(timeline[-1]["revisit"])
        result["completed_windows"] = sum(
            v["success"] for v in result["revisit"]["settled"]
        )
    if "fleet" in timeline[-1]:
        result["fleet"] = copy.deepcopy(timeline[-1]["fleet"])
    if "access_calendar" in timeline[-1]:
        result["access_calendar"] = copy.deepcopy(timeline[-1]["access_calendar"])
    if "thermal" in timeline[-1]:
        result["thermal"] = copy.deepcopy(timeline[-1]["thermal"])
    if "event_wait" in timeline[-1]:
        from space_env.industrial.event_wait import wait_report

        result["event_wait"] = wait_report(record["events"])
    return result


def save_mission(record, output):
    """Exclusive directory, completeness manifest written LAST; never overwrite."""
    prepared = prepare_training(record)
    record, verified = prepared["record"], prepared["verified"]
    report = mission_report(record)
    directory = Path(output)
    directory.mkdir(parents=True, exist_ok=False)
    atomic_write(directory / "episode.json", canonical_json(record))
    atomic_write(directory / "report.json", canonical_json(report))
    atomic_write(directory / "timeline.json", canonical_json(mission_timeline(record)))
    if "data_sources" in report:
        atomic_write(
            directory / "data-sources.json", canonical_json(report["data_sources"])
        )
    for format, row in prepared["rows"].items():
        atomic_write(directory / (format + ".jsonl"), canonical_json(row) + "\n")
    files = {
        p.name: digest(json.loads(p.read_text())) for p in sorted(directory.iterdir())
    }
    body = {
        "schema": "space-env.mission-workbench-bundle/1",
        "files": files,
        "verified": verified,
        "scope": report["scope"],
        "record_sha256": record["sha256"],
    }
    manifest = {**body, "sha256": digest(body)}
    atomic_write(directory / "manifest.json", canonical_json(manifest))
    return manifest


class BundleReadLimits(StrictModel):
    """Local input admission budgets; not a replay CPU/RSS sandbox."""

    max_file_bytes: int = Field(default=256 * 1024**2, ge=1, strict=True)
    max_total_bytes: int = Field(default=1024**3, ge=1, strict=True)
    max_manifest_bytes: int = Field(default=1024**2, ge=1, strict=True)
    max_json_depth: int = Field(default=128, ge=1, le=256, strict=True)


def _bundle_member_size(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("bundle member must be a regular file")
    return info.st_size


def _bundle_depth(raw, limit):
    # Inspect before json.loads: quotes/escapes must not count as containers.
    depth, quoted, escaped = 0, False, False
    for byte in raw:
        if quoted:
            if escaped:
                escaped = False
            elif byte == 92:
                escaped = True
            elif byte == 34:
                quoted = False
        elif byte == 34:
            quoted = True
        elif byte in (91, 123):
            depth += 1
            if depth > limit:
                raise ValueError("bundle JSON depth limit exceeded")
        elif byte in (93, 125):
            depth -= 1


def _bundle_json(path, *, limits=None, remaining_bytes=None):
    """Strict local JSON member; reject static links/non-files before reading."""
    limits = limits or BundleReadLimits()
    cap = min(limits.max_file_bytes, limits.max_total_bytes)
    if path.name == "manifest.json":
        cap = min(cap, limits.max_manifest_bytes)
    if remaining_bytes is not None:
        cap = min(cap, remaining_bytes)
    if _bundle_member_size(path) > cap:
        raise ValueError("bundle byte limit exceeded: " + path.name)
    with path.open("rb") as stream:
        raw = stream.read(cap + 1)
    if len(raw) > cap:
        raise ValueError("bundle byte limit exceeded: " + path.name)
    _bundle_depth(raw, limits.max_json_depth)

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate bundle JSON key")
            result[key] = value
        return result

    def constant(value):
        raise ValueError("nonfinite bundle JSON constant: " + value)

    document = json.loads(
        raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=constant
    )
    return document, hashlib.sha256(raw).hexdigest(), len(raw)


def _bundle_inventory(directory):
    names = set()
    with os.scandir(directory) as entries:
        for entry in entries:
            names.add(entry.name)
            if len(names) > 7:
                raise ValueError("bundle file coverage mismatch")
    return names


def _bundle_preflight(directory, limits=None, *, retain_documents=True):
    limits = limits or BundleReadLimits()
    mandatory = {"episode.json", "report.json", "timeline.json", "rl.jsonl"}
    allowed = mandatory | {"sft.jsonl", "data-sources.json"}
    manifest_path = directory / "manifest.json"
    manifest, manifest_hash, manifest_size = _bundle_json(manifest_path, limits=limits)
    if (
        not isinstance(manifest, dict)
        or set(manifest)
        != {"schema", "files", "verified", "scope", "record_sha256", "sha256"}
        or manifest.get("schema") != "space-env.mission-workbench-bundle/1"
        or manifest.get("sha256")
        != digest({k: v for k, v in manifest.items() if k != "sha256"})
    ):
        raise ValueError("bundle manifest mismatch")
    files = manifest["files"]
    if (
        not isinstance(files, dict)
        or not mandatory <= files.keys()
        or not files.keys() <= allowed
        or _bundle_inventory(directory) != files.keys() | {"manifest.json"}
    ):
        raise ValueError("bundle file coverage mismatch")
    # Admit the entire inventory before parsing any large document. Recheck
    # actual bytes below as files can grow after this metadata inspection.
    total = manifest_size
    for name in files:
        size = _bundle_member_size(directory / name)
        if size > limits.max_file_bytes:
            raise ValueError("bundle file byte limit exceeded: " + name)
        total += size
    if total > limits.max_total_bytes:
        raise ValueError("bundle total byte limit exceeded")
    documents, hashes = {}, {"manifest.json": manifest_hash}
    consumed = manifest_size
    for name, sha in sorted(files.items()):
        if (
            not isinstance(sha, str)
            or len(sha) != 64
            or any(c not in "0123456789abcdef" for c in sha)
        ):
            raise ValueError("bundle content digest malformed")
        document, hashes[name], size = _bundle_json(
            directory / name,
            limits=limits,
            remaining_bytes=limits.max_total_bytes - consumed,
        )
        consumed += size
        if digest(document) != sha:
            raise ValueError("bundle content mismatch")
        if name == "episode.json" and (
            not isinstance(document, dict)
            or document.get("sha256") != manifest["record_sha256"]
            or document.get("sha256")
            != digest({k: v for k, v in document.items() if k != "sha256"})
        ):
            raise ValueError("bundle episode seal mismatch")
        if retain_documents and name not in {"rl.jsonl", "sft.jsonl"}:
            documents[name] = document
        del document
    return manifest, documents, hashes


def verify_mission(output, *, limits: BundleReadLimits | None = None):
    if limits is not None and not isinstance(limits, BundleReadLimits):
        raise TypeError("limits must be BundleReadLimits")
    directory = Path(output)
    manifest, documents, hashes = _bundle_preflight(directory, limits)
    record = documents["episode.json"]
    prepared = prepare_training(record)
    record, verified = prepared["record"], prepared["verified"]
    report = mission_report(record)
    expected = {"episode.json", "report.json", "timeline.json", "rl.jsonl"} | (
        {"sft.jsonl"} if report["sft_eligible"] else set()
    )
    if "data_sources" in report:
        expected.add("data-sources.json")
    if set(manifest["files"]) != expected or _bundle_inventory(
        directory
    ) != expected | {"manifest.json"}:
        raise ValueError("bundle file coverage mismatch")
    if (
        canonical_json(manifest["verified"]) != canonical_json(verified)
        or manifest["record_sha256"] != record["sha256"]
        or manifest["scope"] != report["scope"]
    ):
        raise ValueError("bundle provenance mismatch")
    if canonical_json(documents["report.json"]) != canonical_json(
        report
    ) or canonical_json(documents["timeline.json"]) != canonical_json(
        mission_timeline(record)
    ):
        raise ValueError("bundle public summary mismatch")
    if "data_sources" in report and canonical_json(
        documents["data-sources.json"]
    ) != canonical_json(report["data_sources"]):
        raise ValueError("bundle data source notices mismatch")
    for format, row in prepared["rows"].items():
        if (
            hashlib.sha256((canonical_json(row) + "\n").encode()).hexdigest()
            != hashes[format + ".jsonl"]
        ):
            raise ValueError("bundle training export mismatch")
    # Do not return a verification of a directory changed during native replay.
    _, _, current_hashes = _bundle_preflight(directory, limits, retain_documents=False)
    if current_hashes != hashes:
        raise ValueError("bundle changed during verification")
    return verified


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("presets")
    run = sub.add_parser("run")
    run.add_argument("--spec", type=Path)
    run.add_argument("--profile", choices=list(PROFILES), default="detour")
    run.add_argument("--policy", choices=["reactive", "wait"], default="reactive")
    run.add_argument("--output", type=Path, required=True)
    verify = sub.add_parser("verify")
    verify.add_argument("directory", type=Path)
    verify.add_argument("--max-file-bytes", type=int, default=256 * 1024**2)
    verify.add_argument("--max-total-bytes", type=int, default=1024**3)
    verify.add_argument("--max-manifest-bytes", type=int, default=1024**2)
    verify.add_argument("--max-json-depth", type=int, default=128)
    verify.add_argument(
        "--timeout-sec",
        type=float,
        help="verify in a separate worker with a wall-time deadline",
    )
    args = parser.parse_args()
    if args.command == "presets":
        result = mission_presets()
    elif args.command == "verify":
        verifier, options = verify_mission, {}
        if args.timeout_sec is not None:
            from space_env.industrial.bundle_worker import verify_mission_isolated

            verifier, options = (
                verify_mission_isolated,
                {"timeout_sec": args.timeout_sec},
            )
        result = verifier(
            args.directory,
            limits=BundleReadLimits(
                max_file_bytes=args.max_file_bytes,
                max_total_bytes=args.max_total_bytes,
                max_manifest_bytes=args.max_manifest_bytes,
                max_json_depth=args.max_json_depth,
            ),
            **options,
        )
    else:
        if args.output.exists():
            parser.error("choose a new output directory")
        spec = (
            json.loads(args.spec.read_text())
            if args.spec
            else {"profile": args.profile}
        )
        record = run_mission(spec, policy=args.policy)
        result = {
            "manifest": save_mission(record, args.output),
            "report": mission_report(record),
        }
    print(canonical_json(result))


if __name__ == "__main__":
    main()
