"""Emit a synthetic offline EO pilot input on stdout."""

import json

from examples.modeling.tasking_schedule_study import camera_case


def example():
    data = camera_case(False)["inputs"]
    first, second = [f["id"] for f in data["geojson"]["features"]]
    data["specification"].update(
        deadline_sec=14.0,
        orders=[
            {"feature_id": first, "arrival_sec": 0, "priority": 1, "cancel_sec": 3},
            {
                "feature_id": second,
                "arrival_sec": 2,
                "priority": 2,
                "reprioritize_sec": 4,
                "new_priority": 10,
            },
        ],
    )
    return dict(
        **data,
        initial_plan=[
            {"at_sec": t, "commands": [{"feature_id": first, "actor": "a", "kind": k}]}
            for t, k in [(0, "imaging"), (2, "transform"), (4, "downlink")]
        ],
        provenance="synthetic",
        currency="USD",
        minor_unit_exponent=2,
        delivery_fee_minor=10000,
        missed_deadline_credit_minor=2500,
        energy_minor_per_wh="100.25",
        usage_rates={"ground_minor_per_ks": 3000, "cpu_minor_per_ks": 1000},
        cancellation="waive",
    )


if __name__ == "__main__":
    print(json.dumps(example(), indent=2))
