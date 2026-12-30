import copy
from decimal import ROUND_CEILING, Decimal

import pytest

from examples.modeling.tasking_benchmark_study import manifest
from examples.modeling.tasking_economics_study import synthetic_contract
from space_env.industrial.tasking_economics import (
    TaskingContract,
    evaluate_tasking_contract,
)
from space_env.industrial.workbench import MissionWorkbench
from space_env.simulation.snapshot import canonical_json, digest


@pytest.fixture(scope="module")
def executions():
    result = {}
    for name in ("clear", "budget"):
        case = manifest([name])["cases"][0]["case"]
        for policy in ("reactive", "wait") if name == "clear" else ("wait",):
            wb = MissionWorkbench.from_geographic_case(case)
            while not wb.episode.done:
                wb.baseline_step(
                    wb.agent_view()["observation"]["revision"], policy=policy
                )
            result[name, policy] = case, wb.record()
    return result


def evaluate(pair, **changes):
    case, record = pair
    spec = {**synthetic_contract(case), **changes}
    before = digest([case, record, spec])
    ledger = evaluate_tasking_contract(record, case, spec)
    assert digest([case, record, spec]) == before
    assert ledger["sha256"] == digest(
        {k: v for k, v in ledger.items() if k != "sha256"}
    )
    return ledger


def test_native_successful_order_revenue_and_all_actor_energy(executions):
    case, record = executions["clear", "reactive"]
    ledger = evaluate((case, record))
    summary = ledger["summary"]
    assert summary["delivered_on_time"] == 1
    assert summary["settled_delivery_fees_minor"] == 10000
    assert summary["settled_service_credits_minor"] == 0
    energy = record["metrics"]["resource_accounting"]["energy"]
    assert {r["actor_id"] for r in ledger["energy"]} == set(energy)
    cost = sum(
        int(
            (Decimal(str(r["consumed_wh"])) * Decimal("100.25")).to_integral_value(
                rounding=ROUND_CEILING
            )
        )
        for r in energy.values()
    )
    assert summary["modeled_energy_cost_minor"] == cost > 0
    assert summary["modeled_contribution_minor"] == 10000 - cost
    assert summary["full_operating_profit_minor"] is None
    assert ledger["record_sha256"] == record["sha256"]
    assert len({r["id"] for r in ledger["orders"] + ledger["energy"]}) == 1 + len(
        energy
    )


def test_terminal_deadline_is_missed_not_pending(executions):
    ledger = evaluate(executions["clear", "wait"])
    summary = ledger["summary"]
    assert (
        ledger["evaluated_at_sec"]
        == ledger["orders"][0]["native_evidence"]["deadline_sec"]
    )
    assert summary["missed_deadlines"] == 1 and summary["pending_deadlines"] == 0
    assert summary["settled_delivery_fees_minor"] == 0
    assert summary["settled_service_credits_minor"] == 2500
    assert summary["modeled_contribution_minor"] < -2500


def test_unfinished_order_budget_cannot_be_settled_as_missed(executions):
    ledger = evaluate(executions["budget", "wait"])
    summary = ledger["summary"]
    assert summary["pending_deadlines"] == 1 and summary["missed_deadlines"] == 0
    assert summary["settled_delivery_fees_minor"] is None
    assert summary["settled_service_credits_minor"] is None
    assert summary["modeled_contribution_minor"] is None


def test_unknown_energy_price_is_unavailable_not_free(executions):
    ledger = evaluate(executions["clear", "reactive"], energy_minor_per_wh=None)
    assert all(r["cost_minor"] is None for r in ledger["energy"])
    assert ledger["summary"]["settled_delivery_fees_minor"] == 10000
    assert ledger["summary"]["modeled_energy_cost_minor"] is None
    assert ledger["summary"]["modeled_contribution_minor"] is None


def test_explicit_free_energy_and_zero_fees_are_valid(executions):
    case, record = executions["clear", "reactive"]
    terms = synthetic_contract(case)["orders"]
    terms[0]["delivery_fee_minor"] = 0
    ledger = evaluate((case, record), orders=terms, energy_minor_per_wh="0")
    assert ledger["summary"]["modeled_contribution_minor"] == 0


def test_repeated_evaluation_is_same_cumulative_ledger(executions):
    pair = executions["clear", "reactive"]
    assert canonical_json(evaluate(pair)) == canonical_json(evaluate(pair))


@pytest.mark.parametrize(
    "change",
    [
        "case",
        "missing",
        "extra",
        "duplicate",
        "unknown-rule",
        "float-money",
        "bool-money",
        "negative-money",
        "float-rate",
        "nan-rate",
        "exponent-rate",
        "currency",
        "provenance",
    ],
)
def test_contract_rejects_ambiguous_or_incomplete_terms(executions, change):
    case, record = executions["clear", "reactive"]
    spec = synthetic_contract(case)
    if change == "case":
        spec["case_sha256"] = "0" * 64
    elif change == "missing":
        spec["orders"] = []
    elif change in {"extra", "duplicate"}:
        spec["orders"].append(
            {
                **spec["orders"][0],
                "request_id": "unknown"
                if change == "extra"
                else spec["orders"][0]["request_id"],
            }
        )
    elif change == "unknown-rule":
        spec["cancellation_fee"] = 100
    elif change in {"float-money", "bool-money", "negative-money"}:
        spec["orders"][0]["delivery_fee_minor"] = {
            "float-money": 1.0,
            "bool-money": True,
            "negative-money": -1,
        }[change]
    elif change in {"float-rate", "nan-rate", "exponent-rate"}:
        spec["energy_minor_per_wh"] = {
            "float-rate": 0.1,
            "nan-rate": "NaN",
            "exponent-rate": "1e2",
        }[change]
    else:
        spec[change] = "unknown"
    with pytest.raises(ValueError):
        evaluate_tasking_contract(record, case, spec)


def test_resealed_fabricated_native_meter_rejected(executions):
    case, original = executions["clear", "reactive"]
    record = copy.deepcopy(original)
    record["metrics"]["resource_accounting"]["energy"]["a"]["consumed_wh"] = 0.0
    record["sha256"] = digest({k: v for k, v in record.items() if k != "sha256"})
    with pytest.raises(ValueError, match="replay"):
        evaluate_tasking_contract(record, case, synthetic_contract(case))


def test_real_record_cannot_be_bound_to_another_case(executions):
    other, record = executions["budget", "wait"]
    case, _ = executions["clear", "reactive"]
    assert other["sha256"] != case["sha256"]
    with pytest.raises(ValueError, match="contracted case"):
        evaluate_tasking_contract(record, case, synthetic_contract(case))


def test_running_prefix_is_not_a_settlement(executions):
    case, _ = executions["clear", "reactive"]
    wb = MissionWorkbench.from_geographic_case(case)
    wb.baseline_step(0)
    with pytest.raises(ValueError, match="finished"):
        evaluate_tasking_contract(wb.episode.record(), case, synthetic_contract(case))


def test_exact_large_integer_contract_and_subminor_rate(executions):
    case, record = executions["clear", "reactive"]
    terms = synthetic_contract(case)["orders"]
    terms[0]["delivery_fee_minor"] = 10**12
    ledger = evaluate((case, record), orders=terms, energy_minor_per_wh="0.000000001")
    assert ledger["summary"]["settled_delivery_fees_minor"] == 10**12
    assert all(r["cost_minor"] == 1 for r in ledger["energy"] if r["consumed_wh"] > 0)


def test_contract_roundtrip():
    case = manifest(["clear"])["cases"][0]["case"]
    spec = TaskingContract.model_validate(synthetic_contract(case))
    assert TaskingContract.model_validate_json(spec.model_dump_json()) == spec
