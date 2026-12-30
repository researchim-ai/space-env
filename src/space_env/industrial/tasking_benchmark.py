"""Frozen EO order-to-delivery controls; native replay and full denominators."""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path
from time import perf_counter
from typing import Literal

from pydantic import Field, model_validator

from space_env.industrial.agent import resume_episode
from space_env.industrial.workbench import (
    MissionWorkbench,
    mission_report,
    save_mission,
    select_action,
    verify_mission,
)
from space_env.llm.episode import sources
from space_env.runtime.schema import FiniteScalar, StrictModel
from space_env.simulation.snapshot import atomic_write, canonical_json, digest
from space_env.tasks.geodata_mission import verify_geo_mission


class ScheduledAction(StrictModel):
    at_sec: FiniteScalar = Field(ge=0, le=259200)
    action: dict


class TaskingCase(StrictModel):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    case: dict
    schedule: tuple[ScheduledAction, ...] = Field(default=(), max_length=128)
    resume_after_calls: int | None = Field(default=None, ge=1, le=511, strict=True)

    @model_validator(mode="after")
    def timing(self):
        times = [r.at_sec for r in self.schedule]
        if times != sorted(set(times)):
            raise ValueError("schedule times must be strictly increasing")
        if (
            self.resume_after_calls is not None
            and self.resume_after_calls
            >= self.case.get("specification", {}).get("max_calls", 256)
        ):
            raise ValueError("resume point must be before the episode call budget")
        return self


class TaskingPolicy(StrictModel):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    kind: Literal["reactive", "wait", "callback", "scheduled"] = "reactive"


class TaskingBenchmarkSpec(StrictModel):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    cases: tuple[TaskingCase, ...] = Field(min_length=1, max_length=16)
    policies: tuple[TaskingPolicy, ...] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def bounded(self):
        if len(self.cases) * len(self.policies) > 64:
            raise ValueError("tasking benchmark attempt budget exceeded")
        for rows in [self.cases, self.policies]:
            if len({r.id for r in rows}) != len(rows):
                raise ValueError("duplicate case/policy ID")
        for row in self.cases:
            if any(p.kind == "scheduled" for p in self.policies) and not row.schedule:
                raise ValueError("scheduled policy requires an explicit case schedule")
            if row.resume_after_calls is not None and any(
                p.kind == "callback" for p in self.policies
            ):
                raise ValueError("callback policy state continuation is not supported")
            if row.case.get("schema") != "space-env.geodata-mission/1":
                raise ValueError("C01 requires a plain geographic mission")
            quality = row.case.get("specification", {}).get("quality")
            if not isinstance(quality, dict) or quality.get("kind") != "optical":
                raise ValueError("C01 requires explicit optical quality")
            verify_geo_mission(row.case)
        return self


def _orders(workbench, case):
    """Evaluator-only, after native replay; never supplied to a policy."""
    return _episode_orders(workbench.episode, case)


def _episode_orders(episode, case):
    report = mission_report(episode.record())
    runtime = episode._session._native._session._runtime
    native = runtime._backend.report()["lifecycle"]
    declared = case["configuration"]["scenario"]["definition"]["lifecycle"]["requests"]
    incoming = [
        e["payload"]["request"]
        for e in case["configuration"]["task"].get("environment_events", [])
        if e["type"] == "request_added"
    ]
    initial_ids = {r["id"] for r in declared}
    declared = [*declared, *incoming]
    expected = {r["request_id"] for r in case["mapping"]}
    if {r["id"] for r in declared} != expected or not initial_ids <= set(
        native["requests"]
    ) <= expected:
        raise ValueError("tasking order denominator mismatch")
    result = []
    for request in declared:
        rid = request["id"]
        state = native["requests"].get(rid)
        if state is None:
            if request["release_sec"] <= runtime.time_sec:
                raise ValueError("due arrival missing from lifecycle")
            state = {"status": "not_arrived"}
        coverage = report.get("coverage", {}).get("requests", {}).get(rid)
        usable = coverage["usable"]["delivered"] if coverage else None
        raw = native["artifacts"].get(request["raw_product_id"], {})
        captured = raw.get("created_sec")
        delivered = state.get("delivered_sec")
        complete = state["status"] == "completed"
        on_time = bool(
            complete
            and delivered is not None
            and request["release_sec"]
            <= delivered
            <= request["deadline_sec"] + 4 * math.ulp(request["deadline_sec"])
            and usable is not None
            and usable["fraction"] >= coverage["required_fraction"]
        )
        result.append(
            {
                "request_id": rid,
                "camera_id": raw.get("actor"),
                "status": state["status"],
                "priority": state.get("priority", request["priority"]),
                "reason": state.get("reason"),
                "release_sec": request["release_sec"],
                "deadline_sec": request["deadline_sec"],
                "acquisition_completed_sec": captured,
                "delivered_sec": delivered,
                "on_time_usable": on_time,
                "end_to_end_sec": delivered - request["release_sec"]
                if on_time
                else None,
                "post_acquisition_sec": delivered - captured
                if on_time and captured is not None
                else None,
                "usable_delivered_fraction": usable["fraction"] if usable else None,
                "usable_delivered_m2": usable["covered_area_m2"] if usable else None,
                "quality_evidence_present": usable["has_evidence"] if usable else False,
            }
        )
    return result


def summarize_tasking(rows):
    """Errors remain in denominators; never count missing proof as success."""
    by_policy = {}
    for row in rows:
        summary = by_policy.setdefault(
            row["policy_id"],
            {
                "attempts": 0,
                "verified_attempts": 0,
                "execution_errors": 0,
                "total_orders": 0,
                "cancelled_orders": 0,
                "on_time_usable_orders": 0,
                "unverified_orders": 0,
                "call_budget_exhaustions": 0,
                "native_budget_truncations": 0,
                "rejected_tool_calls": 0,
                "end_to_end_sec_successful_only": [],
            },
        )
        summary["attempts"] += 1
        summary["total_orders"] += row["order_count"]
        if row["error"] is not None:
            summary["execution_errors"] += 1
            summary["unverified_orders"] += row["order_count"]
            continue
        summary["verified_attempts"] += 1
        summary["cancelled_orders"] += sum(
            o["status"] == "cancelled" for o in row["orders"]
        )
        summary["rejected_tool_calls"] += row["rejected_calls"]
        summary["call_budget_exhaustions"] += int(row["call_budget_exhausted"])
        summary["native_budget_truncations"] += int(row["native_truncated"])
        summary["on_time_usable_orders"] += sum(
            r["on_time_usable"] for r in row["orders"]
        )
        summary["end_to_end_sec_successful_only"].extend(
            r["end_to_end_sec"] for r in row["orders"] if r["on_time_usable"]
        )
    for summary in by_policy.values():
        active = summary["total_orders"] - summary["cancelled_orders"]
        summary["on_time_usable_fraction_non_cancelled"] = (
            summary["on_time_usable_orders"] / active
            if active and not summary["unverified_orders"]
            else None
        )
        summary["on_time_usable_fraction_all_orders"] = (
            summary["on_time_usable_orders"] / summary["total_orders"]
        )
    return by_policy


def run_tasking_benchmark(value, output, *, policy_factories=None):
    """Trusted local callbacks receive only owned public agent views.

    Factory called once per cell, never passed case IDs/configuration. Python
    callbacks are not a security sandbox or an attestation of model inference.
    """
    spec = TaskingBenchmarkSpec.model_validate(value)
    factories = policy_factories or {}
    needed = {p.id for p in spec.policies if p.kind == "callback"}
    if set(factories) != needed or any(not callable(f) for f in factories.values()):
        raise ValueError("callback factories must exactly cover callback policies")
    directory = Path(output)
    directory.mkdir(parents=True, exist_ok=False)
    frozen = spec.model_dump(mode="json")
    atomic_write(
        directory / "manifest.json",
        canonical_json({**frozen, "sha256": digest(frozen)}),
    )
    initial_sources = sources()
    rows = []
    for entry in spec.cases:
        for policy in spec.policies:
            row = {
                "case_id": entry.id,
                "policy_id": policy.id,
                "case_sha256": entry.case["sha256"],
                "order_count": len(entry.case["mapping"]),
                "error": None,
            }
            row["cell"] = f"{len(rows):06d}"
            cell = directory / row["cell"]
            cell.mkdir()
            start = perf_counter()
            try:
                # All policies get the same full *public* observation. Compact
                # transport needs a read-tool capable policy and is not scored
                # against this full-information teacher as if they were equal.
                wb = MissionWorkbench.from_geographic_case(entry.case)
                decide = factories[policy.id]() if policy.kind == "callback" else None
                cursor, resumed = 0, None
                while not wb.episode.done:
                    view = wb.agent_view()
                    if policy.kind == "scheduled":
                        now = view["observation"]["native"]["time_sec"]
                        if (
                            cursor < len(entry.schedule)
                            and now >= entry.schedule[cursor].at_sec
                        ):
                            action = copy.deepcopy(entry.schedule[cursor].action)
                            cursor += 1
                        else:
                            action = select_action(
                                view["observation"], wb.contract, "wait"
                            )
                            if cursor < len(entry.schedule):
                                action["advance_sec"] = min(
                                    action["advance_sec"],
                                    entry.schedule[cursor].at_sec - now,
                                )
                    else:
                        action = (
                            decide(copy.deepcopy(view))
                            if decide is not None
                            else select_action(
                                view["observation"], wb.contract, policy.kind
                            )
                        )
                    index = view["calls"]
                    wb.step(
                        f"tasking-{index}",
                        {
                            "expected_revision": view["observation"]["revision"],
                            "idempotency_key": f"tasking-{index}",
                            "action": action,
                        },
                        owner="scripted_public",
                    )
                    if (
                        entry.resume_after_calls == len(wb.episode._events)
                        and not wb.episode.done
                    ):
                        prefix = wb.episode.record()
                        atomic_write(cell / "prefix.json", canonical_json(prefix))
                        wb.episode = resume_episode(prefix)
                        resumed = {
                            "prefix_sha256": prefix["sha256"],
                            "calls": len(prefix["events"]),
                            "time_sec": prefix["metrics"]["time_sec"],
                            "schedule_cursor": cursor,
                            "method": "in-process cold native prefix replay",
                        }
                record = wb.record()
                manifest = save_mission(record, cell / "bundle")
                verified = verify_mission(cell / "bundle")
                row.update(
                    verified=verified,
                    orders=_orders(wb, entry.case),
                    calls=len(record["events"]),
                    resume=resumed,
                    scheduled_attempts=cursor if policy.kind == "scheduled" else None,
                    scheduled_unreached=len(entry.schedule) - cursor
                    if policy.kind == "scheduled"
                    else None,
                    max_calls=record["max_calls"],
                    rejected_calls=sum(
                        "error" in e["response"]
                        or e["response"].get("feedback", {}).get("accepted") is False
                        for e in record["events"]
                    ),
                    call_budget_exhausted=record["call_budget_exhausted"],
                    native_truncated=any(
                        t["transition"]["truncated"]
                        for t in wb.episode._session._native._session._transitions
                    ),
                    resource_accounting=copy.deepcopy(
                        record["metrics"]["resource_accounting"]
                    ),
                    training_formats=sorted(
                        n.removesuffix(".jsonl")
                        for n in manifest["files"]
                        if n.endswith(".jsonl")
                    ),
                    manifest_sha256=manifest["sha256"],
                )
            except Exception as exc:  # noqa: BLE001 -- preserve arbitrary callback failures in the denominator
                row["error"] = f"{type(exc).__name__}: {exc}"[:2000]
            row["wall_sec"] = perf_counter() - start
            rows.append(row)
            atomic_write(cell / "result.json", canonical_json(row))
    if sources() != initial_sources:
        raise ValueError("sources changed during tasking benchmark")
    body = {
        "schema": "space-env.tasking-benchmark/1",
        "manifest_sha256": digest(frozen),
        "sources": initial_sources,
        "rows": rows,
        "summary": summarize_tasking(rows),
        "integrity_passed": all(r["error"] is None for r in rows),
        "scope": "C01 optical metadata workflow on caller-frozen geographic scenes. Full native bundle save/readback replay; business delivery is usable destination delivery by deadline. No price, customer profit, LLM performance, real imagery or flight calibration claim. Callback code is trusted local code; no hard policy-time limit.",
    }
    result = {**body, "sha256": digest(body)}
    atomic_write(directory / "result.json", canonical_json(result))
    return result


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = run_tasking_benchmark(json.loads(args.manifest.read_text()), args.output)
    print(
        canonical_json(
            {
                "integrity_passed": result["integrity_passed"],
                "summary": result["summary"],
            }
        )
    )


if __name__ == "__main__":
    main()
