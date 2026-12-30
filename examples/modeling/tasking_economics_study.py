"""Synthetic contract sensitivity on fixed tasking controls; not market prices."""

import argparse
import json
from pathlib import Path

from examples.modeling.tasking_schedule_study import manifest
from space_env.industrial.tasking_benchmark import run_tasking_benchmark
from space_env.industrial.tasking_economics import evaluate_tasking_contract
from space_env.simulation.snapshot import atomic_write, canonical_json, digest


def synthetic_contract(case):
    return {
        "id": "synthetic-order-energy-example",
        "case_sha256": case["sha256"],
        "provenance": "synthetic",
        "description": "Invented fees and surrogate energy cost for contract arithmetic only; not a quote or measured customer economics.",
        "currency": "USD",
        "minor_unit_exponent": 2,
        "orders": [
            {
                "request_id": row["request_id"],
                "delivery_fee_minor": 10000,
                "missed_deadline_credit_minor": 2500,
            }
            for row in case["mapping"]
        ],
        "energy_minor_per_wh": "100.25",
    }


def study(output):
    value = manifest()
    value["policies"] = [{"id": "fixed-plan", "kind": "scheduled"}]
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    benchmark = run_tasking_benchmark(value, output / "benchmark")
    if not benchmark["integrity_passed"]:
        raise ValueError("tasking execution failed; inspect benchmark result")
    ledgers = []
    for row, entry in zip(benchmark["rows"], value["cases"], strict=True):
        cell = output / "benchmark" / row["cell"]
        record = json.loads((cell / "bundle" / "episode.json").read_text())
        contract = synthetic_contract(entry["case"])
        ledger = evaluate_tasking_contract(record, entry["case"], contract)
        atomic_write(cell / "contract.json", canonical_json(contract))
        atomic_write(cell / "ledger.json", canonical_json(ledger))
        ledgers.append(
            {
                "case_id": row["case_id"],
                "ledger_sha256": ledger["sha256"],
                **ledger["summary"],
            }
        )
    # Same native cumulative episode must give exactly the same ledger, not
    # additional revenue/cost when the runner cold-replays a partial CPU job.
    dual, resumed = ledgers[1], ledgers[3]
    if dual["ledger_sha256"] != resumed["ledger_sha256"]:
        raise ValueError("direct/resumed economics mismatch")
    body = {
        "schema": "space-env.tasking-economics-study/1",
        "benchmark_sha256": benchmark["sha256"],
        "rows": ledgers,
        "direct_resumed_ledger_parity": True,
        "scope": "Synthetic controls and contract, resumed case is a duplicate control, not an independent sample. No aggregate revenue across these cases.",
    }
    result = {**body, "sha256": digest(body)}
    atomic_write(output / "result.json", canonical_json(result))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(canonical_json(study(args.output)), flush=True)


if __name__ == "__main__":
    main()
