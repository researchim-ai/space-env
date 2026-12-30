"""Analytic conic invariants, maneuver goals, fuel and public episode interfaces."""

import copy
import math

import pytest

from examples.modeling.orbital_missions_study import MISSIONS, run
from space_env.core.constants import MU_EARTH
from space_env.industrial.campaign import AgentCampaignSession
from space_env.industrial.session import restore
from space_env.reference.elements import elliptic_elements
from space_env.tasks import MissionTaskEnv, TaskSession
from space_env.tasks.goals import (
    MissionGoal,
    OrbitElementsGoal,
    goal_columns,
    goal_features,
)
from space_env.tasks.orbital_missions import (
    orbital_mission,
    orbital_mission_policy,
    orbital_recipe,
)


@pytest.mark.parametrize(
    "eccentricity,inclination", [(0, 0), (0.1, 30), (0.5, 90), (0.2, 179)]
)
def test_closed_form_conic_and_plane(eccentricity, inclination):
    a = 8000000.0
    r = a * (1 - eccentricity)
    speed = math.sqrt(MU_EARTH * (2 / r - 1 / a))
    angle = math.radians(inclination)
    elements = elliptic_elements(
        [r, 0, 0, 0, speed * math.cos(angle), speed * math.sin(angle)]
    )
    assert elements["semimajor_axis_m"] == pytest.approx(a, abs=1e-7, rel=0)
    assert elements["perigee_radius_m"] == pytest.approx(
        a * (1 - eccentricity), abs=1e-7
    )
    assert elements["apogee_radius_m"] == pytest.approx(
        a * (1 + eccentricity), abs=1e-7
    )
    assert elements["inclination_deg"] == pytest.approx(inclination, abs=1e-10)


@pytest.mark.parametrize(
    "state",
    [
        [0] * 6,
        [7000000, 0, 0, 1, 0, 0],
        [7000000, 0, 0, 0, 20000, 0],
        [float("nan")] * 6,
        [1, 2],
    ],
)
def test_invalid_or_unbound_state_rejected(state):
    with pytest.raises(ValueError):
        elliptic_elements(state)


@pytest.mark.parametrize("mission", MISSIONS)
@pytest.mark.parametrize("variant", ["nominal", "wrong-sign", "wait"])
def test_native_maneuver_intents_and_counterfactuals(mission, variant):
    case = orbital_mission({"mission": mission})
    record, native = run(case, variant)
    assert record["metrics"]["success"] is (variant == "nominal")
    assert not record["call_budget_exhausted"]
    assert abs(native["rocket_mass_error_kg"]) < 1e-9
    if variant == "nominal":
        row = native["goal"]["conditions"][0]
        assert abs(row["errors"]["perigee_radius_error_m"]) < 25
        assert abs(row["errors"]["apogee_radius_error_m"]) < 25
        assert row["errors"]["plane_error_deg"] < 0.001


def test_no_fuel_is_a_native_rejection_without_free_impulse():
    case = orbital_mission({"propellant_kg": 0.0})
    record, native = run(case)
    assert not record["metrics"]["success"]
    assert native["executed_delta_v_m_s"] == 0
    assert native["orbit"]["propellant_kg"] == 0
    assert any(not e["response"]["feedback"]["accepted"] for e in record["events"])


def test_gym_features_and_exact_goal_epoch_clipping():
    recipe = orbital_recipe({"mission": "plane_change"})
    env = MissionTaskEnv(recipe["scenario"], recipe["task"])
    obs, _ = env.reset()
    assert env.observation_space.contains(obs)
    columns = goal_columns(env._task.goal)
    assert obs["goal_feature_mask"][0, columns.index("target_perigee_radius_m")] == 1
    assert obs["goals"][0, columns.index("target_perigee_radius_m")] > 6000000
    task = copy.deepcopy(recipe["task"])
    condition = task["goal"]["conditions"][0]
    condition.update(at_sec=60.0, require_command=False, normal_gcrs=[0.0, 0.0, 1.0])
    session = TaskSession(recipe["scenario"], task)
    response = session.step(
        {"@central": ["wait"]},
        advance_sec=100.0,
        expected_revision=0,
        idempotency_key="epoch",
    )
    assert session._runtime.time_sec == 60.0
    assert response["goal"]["success"]


def test_checkpoint_between_hohmann_impulses():
    case = orbital_mission()
    session = AgentCampaignSession(case["configuration"])
    session.step(
        orbital_mission_policy(session.observe(), case["public_problem"]),
        expected_revision=0,
        idempotency_key="0",
    )
    other = restore(session.checkpoint())
    for _ in range(3):
        action = orbital_mission_policy(session.observe(), case["public_problem"])
        key = str(session.revision)
        assert session.step(
            action, expected_revision=session.revision, idempotency_key=key
        ) == other.step(action, expected_revision=other.revision, idempotency_key=key)
    assert session.metrics()["success"] and session.checkpoint() == other.checkpoint()


def test_goal_domain_rejects_invalid_plane_and_apsides():
    condition = orbital_recipe()["task"]["goal"]["conditions"][0]
    with pytest.raises(ValueError):
        OrbitElementsGoal.model_validate({**condition, "normal_gcrs": [1.0, 1.0, 0.0]})
    with pytest.raises(ValueError):
        OrbitElementsGoal.model_validate(
            {**condition, "perigee_radius_m": condition["apogee_radius_m"] + 1}
        )


def test_mixed_relative_and_elements_feature_layout_is_consistent():
    condition = orbital_recipe()["task"]["goal"]["conditions"][0]
    relative = {
        "id": "relative",
        "kind": "relative_orbit",
        "actor": "a",
        "reference_actor": "b",
        "at_sec": condition["at_sec"],
        "position_m": [1000.0, 0.0, 0.0],
        "velocity_m_s": [0.0, 0.0, 0.0],
        "position_tolerance_m": 1.0,
        "velocity_tolerance_m_s": 0.1,
    }
    goal = MissionGoal.model_validate(
        {"conditions": [condition, relative], "deadline_sec": condition["at_sec"]}
    )
    row = {
        "kind": "orbit_elements",
        "met": False,
        "recipe": goal.conditions[0].model_dump(mode="json"),
        "errors": {},
    }
    values, mask = goal_features(
        row, goal.deadline_sec, 0.0, relative=True, elements=True
    )
    columns = goal_columns(goal)
    assert len(values) == len(mask) == len(columns)
    assert mask[columns.index("target_perigee_radius_m")] == 1
    assert mask[columns.index("reference_index")] == 0


@pytest.mark.parametrize(
    "parameters",
    [
        {
            "mission": "orbit_raise",
            "initial_altitude_m": 2000000.0,
            "altitude_change_m": 500000.0,
        },
        {
            "mission": "orbit_lower",
            "initial_altitude_m": 700000.0,
            "altitude_change_m": 300000.0,
        },
        {"mission": "plane_change", "plane_change_deg": 3.0, "propellant_kg": 20.0},
    ],
)
def test_parameterized_maneuvers_beyond_default_fixtures(parameters):
    record, native = run(orbital_mission(parameters))
    assert record["metrics"]["success"]
    assert abs(native["rocket_mass_error_kg"]) < 1e-9
