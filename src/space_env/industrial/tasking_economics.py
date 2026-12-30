"""Evaluator-only contract scenarios, settled from full native episode replay.

Amounts are explicit minor currency units, not inferred provider prices. Energy
is an optional surrogate resource charge; this is never a full profit model.
"""

from __future__ import annotations

import copy
import json
import math
from decimal import ROUND_CEILING, Decimal, localcontext
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from space_env.industrial.agent import resume_episode
from space_env.industrial.campaign import CampaignConfiguration
from space_env.runtime.schema import StrictModel
from space_env.simulation.snapshot import atomic_write, canonical_json, digest
from space_env.tasks.geodata_mission import verify_geo_mission


class OrderTerms(StrictModel):
    request_id: str = Field(min_length=1, max_length=128)
    delivery_fee_minor: int = Field(ge=0, le=10**12, strict=True)
    missed_deadline_credit_minor: int = Field(ge=0, le=10**12, strict=True)


class UsageRates(StrictModel):
    # Integer minor units per 1000 seconds. Both meters are mandatory together.
    ground_minor_per_ks: int = Field(strict=True, ge=0, le=10**12)
    cpu_minor_per_ks: int = Field(strict=True, ge=0, le=10**12)


def _usage(episode, rates):
    report = episode._session._native._session._runtime._backend.report()
    receipts = report["receipts"]
    jobs = report["lifecycle"]["jobs"]
    with localcontext() as ctx:
        ctx.prec = 60
        ground = sum(
            (
                Decimal(str(r["end_sec"])) - Decimal(str(r["start_sec"]))
                for r in receipts
            ),
            Decimal(0),
        )
        cpu = sum((Decimal(str(j["work_sec"])) for j in jobs.values()), Decimal(0))

        def cost(seconds, rate):
            return int(
                (seconds * rate / 1000).to_integral_value(rounding=ROUND_CEILING)
            )

        return {
            "ground_terminal_sec": str(ground),
            "cpu_work_sec": str(cpu),
            "receipts": receipts,
            "jobs": jobs,
            "ground_cost_minor": cost(ground, rates.ground_minor_per_ks)
            if rates
            else None,
            "cpu_cost_minor": cost(cpu, rates.cpu_minor_per_ks) if rates else None,
        }


class TaskingContract(StrictModel):
    usage_rates: UsageRates | None = None
    cancellation: Literal["waive"] | None = None
    schema_version: Literal[1] = 1
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    case_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    provenance: Literal["synthetic", "caller-supplied"]
    description: str = Field(min_length=1, max_length=2000)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    minor_unit_exponent: int = Field(ge=0, le=6, strict=True)
    orders: tuple[OrderTerms, ...] = Field(min_length=1, max_length=64)
    # Decimal strings prevent binary floats silently changing monetary inputs.
    energy_minor_per_wh: str | None = Field(
        default=None, pattern=r"^(0|[1-9][0-9]{0,11})(\.[0-9]{1,9})?$"
    )

    @model_validator(mode="after")
    def unique_orders(self):
        if len({r.request_id for r in self.orders}) != len(self.orders):
            raise ValueError("duplicate contract request")
        return self


def _check_case(case, contract):
    if case.get("schema") != "space-env.geodata-mission/1":
        raise ValueError("contract requires a plain geographic mission")
    verify_geo_mission(case)
    quality = case.get("specification", {}).get("quality")
    if not isinstance(quality, dict) or quality.get("kind") != "optical":
        raise ValueError("contract requires explicit optical quality")
    if contract.case_sha256 != case["sha256"]:
        raise ValueError("contract case binding mismatch")
    if {r.request_id for r in contract.orders} != {
        r["request_id"] for r in case["mapping"]
    }:
        raise ValueError("contract must cover every declared order exactly once")


def evaluate_tasking_contract(record, case, specification):
    """Replay owned inputs; no caller-asserted metrics or verification shortcut.

    One ledger per complete cumulative record, never incremental invoices. Pending
    deadlines stay unsettled even when the agent has exhausted its tool budget.
    """
    contract = TaskingContract.model_validate(copy.deepcopy(specification))
    case = copy.deepcopy(case)
    _check_case(case, contract)
    episode = resume_episode(record)
    if not episode.done:
        raise ValueError("contract settlement requires a finished episode record")
    configuration = copy.deepcopy(case["configuration"])
    configuration["publish_coverage"] = True
    expected = CampaignConfiguration.model_validate(configuration).model_dump(
        mode="json", by_alias=True
    )
    actual = episode.record()
    if (
        actual["initial"]["kind"] != "native_campaign"
        or canonical_json(actual["initial"]["configuration"])
        != canonical_json(expected)
        or actual["max_calls"] != case["specification"]["max_calls"]
    ):
        raise ValueError("episode does not execute the contracted case and budget")
    from space_env.industrial.tasking_benchmark import _episode_orders

    native_orders = _episode_orders(episode, case)
    terms = {r.request_id: r for r in contract.orders}
    now = actual["metrics"]["time_sec"]
    entries = []
    pending = 0
    for order in native_orders:
        price = terms[order["request_id"]]
        if order["status"] == "cancelled":
            if contract.cancellation is None:
                raise ValueError("explicit cancellation terms required")
            outcome, revenue, credit = "cancelled", 0, 0
        elif order["on_time_usable"]:
            outcome, revenue, credit = "delivered_on_time", price.delivery_fee_minor, 0
        elif now >= order["deadline_sec"]:
            outcome, revenue, credit = (
                "missed_deadline",
                0,
                price.missed_deadline_credit_minor,
            )
        else:
            outcome, revenue, credit = "pending_deadline", None, None
            pending += 1
        entries.append(
            {
                "id": "order-" + digest(order["request_id"]),
                "request_id": order["request_id"],
                "outcome": outcome,
                "delivery_fee_minor": revenue,
                "service_credit_minor": credit,
                "native_evidence": order,
            }
        )

    accounting = actual["metrics"]["resource_accounting"]
    energy = accounting.get("energy")
    actor_ids = set(expected["scenario"]["actor_order"])
    meters_available = isinstance(energy, dict) and set(energy) == actor_ids
    energy_entries = []
    for actor in sorted(actor_ids):
        consumed = energy[actor].get("consumed_wh") if meters_available else None
        if consumed is not None and (
            type(consumed) not in (int, float)
            or not math.isfinite(consumed)
            or consumed < 0
        ):
            raise ValueError("invalid native energy meter")
        cost = None
        if consumed is not None and contract.energy_minor_per_wh is not None:
            with localcontext() as context:
                context.prec = 60
                cost = int(
                    (
                        Decimal(str(consumed)) * Decimal(contract.energy_minor_per_wh)
                    ).to_integral_value(rounding=ROUND_CEILING)
                )
        energy_entries.append(
            {
                "id": "energy-" + digest(actor),
                "actor_id": actor,
                "consumed_wh": consumed,
                "cost_minor": cost,
                "meter": f"metrics.resource_accounting.energy.{actor}.consumed_wh",
            }
        )
    revenue = sum(r["delivery_fee_minor"] or 0 for r in entries)
    credit = sum(r["service_credit_minor"] or 0 for r in entries)
    energy_cost = (
        sum(r["cost_minor"] for r in energy_entries)
        if all(r["cost_minor"] is not None for r in energy_entries)
        else None
    )
    usage = _usage(episode, contract.usage_rates)
    net = (
        revenue - credit - energy_cost
        if not pending and energy_cost is not None
        else None
    )
    body = {
        "schema": "space-env.tasking-economics/1",
        "usage": usage,
        "contract": contract.model_dump(mode="json"),
        "contract_sha256": digest(contract.model_dump(mode="json")),
        "case_sha256": case["sha256"],
        "record_sha256": actual["sha256"],
        "sources": actual["initial"]["sources"],
        "native_success": actual["metrics"]["success"],
        "evaluated_at_sec": now,
        "orders": entries,
        "energy": energy_entries,
        "summary": {
            "total_orders": len(entries),
            "delivered_on_time": sum(
                r["outcome"] == "delivered_on_time" for r in entries
            ),
            "missed_deadlines": sum(r["outcome"] == "missed_deadline" for r in entries),
            "cancelled_orders": sum(r["outcome"] == "cancelled" for r in entries),
            "pending_deadlines": pending,
            "confirmed_delivery_fees_minor": revenue,
            "confirmed_service_credits_minor": credit,
            "settled_delivery_fees_minor": revenue if not pending else None,
            "settled_service_credits_minor": credit if not pending else None,
            "modeled_energy_cost_minor": energy_cost,
            "modeled_contribution_minor": net,
            "after_usage_minor": net
            - usage["ground_cost_minor"]
            - usage["cpu_cost_minor"]
            if net is not None and contract.usage_rates
            else None,
            "full_operating_profit_minor": None,
        },
        "excluded_costs": [
            "ground reservations and contact billing",
            "storage and CPU overhead",
            *([] if contract.usage_rates else ["CPU work and ground transmission"]),
            "spacecraft and launch",
            "operations and integration",
            "model inference",
        ],
        "rounding": "Ceil once per actor for energy and once per usage category over the complete episode",
        "scope": "Scenario contract only. Optical metadata-surrogate delivery. Energy covers every declared actor, including idle bus use; no per-order allocation. No provider billing, tax, full profit, customer ROI or independent calibration claim. Ledger replaces earlier cumulative ledgers for this run; do not sum prefix/resume duplicates.",
    }
    return {**body, "sha256": digest(body)}


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("record", type=Path)
    parser.add_argument("case", type=Path)
    parser.add_argument("contract", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = evaluate_tasking_contract(
        json.loads(args.record.read_text()),
        json.loads(args.case.read_text()),
        json.loads(args.contract.read_text()),
    )
    args.output.mkdir(parents=True, exist_ok=False)
    atomic_write(args.output / "ledger.json", canonical_json(result))
    print(canonical_json(result["summary"]))


if __name__ == "__main__":
    main()
