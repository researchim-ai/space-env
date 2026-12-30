import copy
import json
from decimal import Decimal

import pytest

from examples.modeling.tasking_pilot import example
from space_env.industrial.agent import resume_episode
from space_env.industrial.tasking_pilot import compile_pilot, run_pilot
from space_env.industrial.workbench import MissionWorkbench
from space_env.simulation.snapshot import canonical_json, digest
from space_env.tasks.geodata_mission import verify_geo_mission


@pytest.fixture(scope="module")
def data():
    return example()


def test_dynamic_comparison(data, tmp_path):
    before = digest(data)
    path = tmp_path / "comparison"
    report = run_pilot(data, path)
    assert digest(data) == before
    assert report["integrity_passed"]
    assert report == json.loads((path / "comparison.json").read_text())
    initial, reactive = [report["policies"][name] for name in ("initial", "reactive")]
    assert initial["missed_deadlines"] == 1
    assert reactive["delivered_on_time"] == 1
    assert initial["cancelled_orders"] == reactive["cancelled_orders"] == 1
    assert (
        report["reactive_minus_initial_minor"]
        == reactive["after_usage_minor"] - initial["after_usage_minor"]
    )
    ledger = json.loads((path / "000001/ledger.json").read_text())
    assert ledger["native_success"]
    cancelled, delivered = ledger["orders"]
    assert cancelled["native_evidence"]["acquisition_completed_sec"] == 2
    assert cancelled["service_credit_minor"] == cancelled["delivery_fee_minor"] == 0
    assert delivered["native_evidence"]["priority"] == 10
    usage = ledger["usage"]
    assert Decimal(usage["cpu_work_sec"]) == 2
    assert usage["cpu_cost_minor"] == 2
    fixed = json.loads((path / "000000/ledger.json").read_text())
    assert fixed["usage"]["cpu_cost_minor"] == 2
    assert fixed["usage"]["ground_cost_minor"] > 0
    assert usage["receipts"] and usage["ground_cost_minor"] > 0
    expected_product = delivered["request_id"].removesuffix("-request") + "-final"
    assert {r["product_id"] for r in usage["receipts"]} == {expected_product}
    assert (
        reactive["after_usage_minor"]
        == 10000
        - reactive["modeled_energy_cost_minor"]
        - 2
        - usage["ground_cost_minor"]
    )


def test_private_arrival_and_partial_resume(data):
    case, _, _ = compile_pilot(data)
    future = case["mapping"][1]["request_id"]
    wb = MissionWorkbench.from_geographic_case(case)
    for step in range(3):
        view = wb.agent_view()
        assert (future in canonical_json(view)) == (step == 2)
        assert "cancel_sec" not in canonical_json(view)
        wb.baseline_step(step)
    restored = resume_episode(wb.episode.record())
    assert restored.observe() == wb.episode.observe()
    wb.baseline_step(3)
    event = wb.episode._events[-1]
    restored.call(event["call_id"], event["arguments"])
    assert canonical_json(restored.record()) == canonical_json(wb.episode.record())


@pytest.mark.parametrize(
    "issue", ["duplicate", "missing", "late", "priority", "future", "unknown", "tariff"]
)
def test_invalid_import(data, issue):
    value = copy.deepcopy(data)
    orders = value["specification"]["orders"]
    if issue == "duplicate":
        orders.append(orders[0])
    elif issue == "missing":
        orders.pop()
    elif issue == "late":
        orders[0]["cancel_sec"] = 14
    elif issue == "priority":
        del orders[1]["new_priority"]
    elif issue == "future":
        value["initial_plan"][0]["commands"][0]["feature_id"] = orders[1]["feature_id"]
    elif issue == "unknown":
        value["initial_plan"][0]["commands"][0]["actor"] = "missing"
    else:
        value["usage_rates"]["cpu_minor_per_ks"] = True
    with pytest.raises(ValueError):
        compile_pilot(value)


def test_resealed_arrival_change_rejected(data):
    case, _, _ = compile_pilot(data)
    case["configuration"]["task"]["environment_events"][0]["payload"]["request"][
        "priority"
    ] = 99
    case["sha256"] = digest({k: v for k, v in case.items() if k != "sha256"})
    with pytest.raises(ValueError, match="compile replay"):
        verify_geo_mission(case)
