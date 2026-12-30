"""Unassigned five-spacecraft delivery campaign for Mission Workbench."""

import copy

from space_env.tasks.choice_missions import choice_mission


def allocation_mission(profile="allocation", *, catalogue_seed=0, seed=0):
    if profile not in {
        "allocation",
        "allocation-fault",
        "allocation-restricted",
        "allocation-blocked",
    }:
        raise ValueError("unknown allocation profile")
    base = choice_mission({"cameras": 3, "catalogue_seed": catalogue_seed})
    scenario, task = base["scenario"], base["task"]
    definition = scenario["definition"]
    requests = definition["lifecycle"]["requests"]
    cameras = requests[0]["eligible_actors"]
    if profile == "allocation-restricted":
        for i, r in enumerate(requests):
            r["eligible_actors"] = [
                cameras[i % len(cameras)],
                cameras[(i + 1) % len(cameras)],
            ]
        eligible = {r["id"]: r["eligible_actors"] for r in requests}
        task["actions"] = [
            a
            for a in task["actions"]
            if not (
                a.get("request_ref") in eligible
                and a.get("commands")
                and a["commands"][0]["kind"]
                in {"slew", "imaging", "transform", "relay"}
                and a["commands"][0]["actor_id"] not in eligible[a["request_ref"]]
            )
        ]
    if profile == "allocation-fault":
        task["environment_events"] = [
            {
                "id": "camera-payload-fault",
                "at_sec": 0.0,
                "type": "spacecraft_fault",
                "payload": {"actor": cameras[0], "subsystem": "payload"},
            }
        ]
    if profile == "allocation-blocked":
        for link in definition["operations"]["dtn_network"]["links"]:
            link["outages"] = [[0.0, 60.0]]
    task.update(max_decisions=128, decision_sec=1.0, runtime_audit="compact")
    goal = {
        "deadline_sec": 60.0,
        "conditions": [
            {
                "id": "all-deliveries",
                "kind": "delivery",
                "request_ids": [r["id"] for r in requests],
            }
        ],
    }
    configuration = {
        "scenario": scenario,
        "task": task,
        "campaign": {
            "id": "unassigned-delivery",
            "phases": [{"id": "delivery", "goal": goal}],
        },
        "seed": seed,
        "publish_allocation": True,
        "publish_route_topology": True,
        "publish_detour_graph": True,
    }
    return {
        "configuration": copy.deepcopy(configuration),
        "public_contract": {
            "minimum_completed_requests": len(requests),
            "mission_deadline_sec": 60.0,
            "wave_gap_sec": 12.0,
        },
        "public_brief": (
            "Deliver six released customer requests through any currently eligible camera and gateway before their public deadlines. "
            "Three cameras and two relays share memory, processing, ISL and ground resources. "
            "Choose joint catalogue commands from current public telemetry. New requests become visible at release. "
            "Assignments are committed by native acquisition; final delivery requires ground acknowledgement. "
            "No future fault times, outcome labels or private evaluator goals are provided. "
            "Geometry is a constructed close formation with two release waves, not arbitrary global coverage."
        ),
    }
