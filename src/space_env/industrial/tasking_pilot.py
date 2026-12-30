"""Offline comparison of an imported initial plan and a reactive EO planner."""

import argparse
from pathlib import Path
from typing import Literal

from pydantic import Field

from space_env.industrial.tasking_benchmark import (
    TaskingBenchmarkSpec,
    run_tasking_benchmark,
)
from space_env.industrial.tasking_economics import (
    TaskingContract,
    UsageRates,
    evaluate_tasking_contract,
)
from space_env.llm.episode import _json
from space_env.runtime.schema import FiniteScalar, StrictModel
from space_env.simulation.snapshot import atomic_write, canonical_json, digest
from space_env.tasks.geodata_mission import GeoMissionSpec, compile_geo_mission


class PlanCommand(StrictModel):
    feature_id: str
    part_index: int = Field(default=0, ge=0, strict=True)
    actor: str
    kind: Literal["slew", "imaging", "transform", "downlink", "relay"]
    destination_id: str | None = None


class Slot(StrictModel):
    at_sec: FiniteScalar = Field(ge=0)
    commands: tuple[PlanCommand, ...] = Field(min_length=1, max_length=8)


class Pilot(StrictModel):
    geojson: dict
    source: dict
    scene: dict
    specification: GeoMissionSpec
    initial_plan: tuple[Slot, ...] = Field(min_length=1, max_length=128)
    provenance: Literal["synthetic", "caller-supplied"]
    currency: str
    minor_unit_exponent: int = Field(ge=0, le=6, strict=True)
    delivery_fee_minor: int = Field(strict=True, ge=0, le=10**12)
    missed_deadline_credit_minor: int = Field(strict=True, ge=0, le=10**12)
    energy_minor_per_wh: str
    usage_rates: UsageRates
    cancellation: Literal["waive"]


def compile_pilot(value):
    pilot = Pilot.model_validate(value)
    case = compile_geo_mission(
        pilot.geojson, pilot.source, pilot.scene, pilot.specification
    )
    ids = {(r["feature_id"], r["part_index"]): r["request_id"] for r in case["mapping"]}
    config = case["configuration"]
    initial = {
        r["id"]
        for r in config["scenario"]["definition"]["lifecycle"]["requests"]
        if r["release_sec"] == 0
    }
    schedule = []
    for slot in pilot.initial_plan:
        choices = []
        for cmd in slot.commands:
            rid = ids.get((cmd.feature_id, cmd.part_index))
            if rid not in initial:
                raise ValueError("initial plan references unknown or future order")
            matches = [
                a["id"]
                for a in config["task"]["actions"]
                if a.get("request_ref") == rid
                for c in a["commands"]
                if c["actor_id"] == cmd.actor
                and c["kind"] == cmd.kind
                and (
                    cmd.destination_id is None
                    or c.get("destination_id") == cmd.destination_id
                )
            ]
            if len(matches) != 1 or matches[0] in choices:
                raise ValueError("duplicate, ambiguous or unknown plan command")
            choices.append(matches[0])
        schedule.append(
            {
                "at_sec": slot.at_sec,
                "action": {
                    "choices": {"@central": choices},
                    "advance_sec": pilot.specification.decision_sec,
                },
            }
        )
    contract = TaskingContract(
        id="pilot",
        case_sha256=case["sha256"],
        description="Uniform order terms for offline comparison",
        orders=[
            {
                "request_id": rid,
                "delivery_fee_minor": pilot.delivery_fee_minor,
                "missed_deadline_credit_minor": pilot.missed_deadline_credit_minor,
            }
            for rid in ids.values()
        ],
        **pilot.model_dump(
            include={
                "provenance",
                "currency",
                "minor_unit_exponent",
                "energy_minor_per_wh",
                "usage_rates",
                "cancellation",
            }
        ),
    )
    return case, schedule, contract


def _prepare(value):
    case, schedule, contract = compile_pilot(value)
    manifest = TaskingBenchmarkSpec.model_validate(
        {
            "id": "offline",
            "cases": [{"id": "orders", "case": case, "schedule": schedule}],
            "policies": [
                {"id": "initial", "kind": "scheduled"},
                {"id": "reactive", "kind": "reactive"},
            ],
        },
    )
    return manifest, contract


def preflight_pilot(value):
    """Validate the actual benchmark input and list planning risks before rollout."""
    manifest, contract = _prepare(value)
    entry = manifest.cases[0]
    spec = entry.case["specification"]
    issues = []
    for i, slot in enumerate(entry.schedule):
        if slot.at_sec >= spec["deadline_sec"]:
            issues.append({"slot": i, "code": "at_or_after_deadline"})
        if i and slot.at_sec - entry.schedule[i - 1].at_sec < spec["decision_sec"]:
            issues.append({"slot": i, "code": "shorter_than_decision_interval"})
    if spec["max_calls"] * spec["decision_sec"] < spec["deadline_sec"]:
        issues.append({"code": "budget_cannot_reach_deadline"})
    body = {
        "schema": "space-env.pilot-preflight/1",
        "case_sha256": entry.case["sha256"],
        "contract_sha256": digest(contract.model_dump(mode="json")),
        "manifest_sha256": digest(manifest.model_dump(mode="json")),
        "provenance": contract.provenance,
        "orders": len(entry.case["mapping"]),
        "scheduled_slots": len(entry.schedule),
        "issues": issues,
        "scope": "Input validation only. Geometry, resource feasibility and actual delivery require simulation.",
    }
    return {**body, "sha256": digest(body)}


def run_pilot(value, output):
    manifest, contract = _prepare(value)
    output = Path(output)
    result = run_tasking_benchmark(manifest, output)
    atomic_write(
        output / "contract.json", canonical_json(contract.model_dump(mode="json"))
    )
    summaries = {}
    for row in result["rows"]:
        if row["error"] is not None:
            continue
        cell = output / row["cell"]
        record = _json((cell / "bundle" / "episode.json").read_text())
        ledger = evaluate_tasking_contract(record, manifest.cases[0].case, contract)
        atomic_write(cell / "ledger.json", canonical_json(ledger))
        summaries[row["policy_id"]] = {
            **ledger["summary"],
            "ledger_sha256": ledger["sha256"],
            "rejected_calls": row["rejected_calls"],
        }
    comparable = len(summaries) == 2 and all(
        r["after_usage_minor"] is not None for r in summaries.values()
    )
    body = {
        "schema": "space-env.offline-tasking-pilot/1",
        "benchmark_sha256": result["sha256"],
        "contract_sha256": digest(contract.model_dump(mode="json")),
        "provenance": contract.provenance,
        "currency": contract.currency,
        "minor_unit_exponent": contract.minor_unit_exponent,
        "policies": summaries,
        "integrity_passed": result["integrity_passed"],
        "reactive_minus_initial_minor": summaries["reactive"]["after_usage_minor"]
        - summaries["initial"]["after_usage_minor"]
        if comparable
        else None,
    }
    report = {**body, "sha256": digest(body)}
    atomic_write(output / "comparison.json", canonical_json(report))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path, nargs="?")
    parser.add_argument("--preflight", action="store_true")
    args = parser.parse_args()
    if args.preflight == (args.output is not None):
        parser.error("choose either --preflight or an output directory")
    data = _json(args.input.read_text())
    if args.preflight:
        print(canonical_json(preflight_pilot(data)))
        return
    report = run_pilot(data, args.output)
    print(canonical_json(report))
    if not report["integrity_passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
