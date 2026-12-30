"""Endpoint truth scoring, causal public boundary, atomicity and SFT/RL replay."""

import copy

import pytest

from space_env.navigation.joint_campaign import AtomicJointCampaignSession
from space_env.simulation.snapshot import canonical_json, digest


@pytest.fixture(scope="module")
def config():
    from examples.modeling.joint_campaign_study import case

    return case("burn")[0]


def advance(s, choices=None):
    return s.step(
        {"a": ["wait"]} if choices is None else choices,
        expected_revision=s.revision,
        idempotency_key=str(s.revision),
        advance_sec=2.0,
    )


def finish(s):
    advance(s, {"a": ["burn_a"]})
    while not (s._terminated or s._truncated):
        result = advance(s)
    return result


def test_no_truth_evaluation_before_deadline_and_no_residual_in_public_view(
    config, monkeypatch
):
    import space_env.tasks.campaign as module

    s = AtomicJointCampaignSession(**config)
    calls = []
    original = module.evaluate_goal

    def checked(goal, runtime, **kwargs):
        assert runtime.time_sec >= 8.0
        calls.append(runtime.time_sec)
        return original(goal, runtime, **kwargs)

    monkeypatch.setattr(module, "evaluate_goal", checked)
    for index in range(3):
        result = advance(s, {"a": ["burn_a"]} if index == 0 else None)
        assert result["reward"] == 0.0 and not result["terminated"]
        assert s.metrics().get("orbit_constraints") is None
    assert not calls
    result = advance(s)
    assert calls and result["reward"] == 1.0 and s.metrics()["success"]
    public = canonical_json(result["observation"])
    for field in (
        "position_error_m",
        "min_distance_lower_m",
        "propellant_used_kg",
        "finite_burn_error",
        "true_bias",
    ):
        assert '"' + field + '"' not in public


@pytest.mark.parametrize(
    "profile,success,reward",
    [
        ("burn", True, 1.0),
        ("coast_fail", False, -1.0),
        ("cancel", True, 1.0),
        ("early_stop_fail", False, -1.0),
        ("engine_bias_fail", False, -1.0),
        ("fuel_fail", False, -2.0),
        ("clear_coast", True, 1.0),
        ("dropout", True, 1.0),
    ],
)
def test_native_outcomes_and_terminal_rewards(profile, success, reward):
    from examples.modeling.joint_campaign_study import run

    _, _, _, record = run(profile)
    assert record["metrics"]["success"] is success
    rewards = [e["response"]["reward"] for e in record["events"]]
    assert rewards == [0.0, 0.0, 0.0, reward]
    assert record["metrics"]["mission_return"] == reward
    if profile == "fuel_fail":
        assert record["metrics"]["orbit_constraints"]["satisfied"] is False
        assert any(
            "propellant" in f
            for f in record["metrics"]["orbit_constraints"]["failures"]
        )


def test_checkpoint_and_cached_terminal_reward(config):
    s = AtomicJointCampaignSession(**config)
    advance(s, {"a": ["burn_a"]})
    restored = AtomicJointCampaignSession.from_checkpoint(s.checkpoint())
    for _ in range(3):
        assert advance(s) == advance(restored)
    before = s.checkpoint()
    old = s.step(
        {"a": ["wait"]}, expected_revision=3, idempotency_key="3", advance_sec=2.0
    )
    assert old["reward"] == 1.0 and s.checkpoint() == before
    with pytest.raises(ValueError, match="done"):
        advance(s)


@pytest.mark.parametrize("stage", ["goal", "joint", "serialization"])
def test_evaluation_filter_and_serialization_failures_rollback_campaign(
    config, monkeypatch, stage
):
    import space_env.navigation.joint_task as task_module
    import space_env.tasks.campaign as campaign_module

    s = AtomicJointCampaignSession(**config)
    advance(s, {"a": ["burn_a"]})
    advance(s)
    advance(s)
    before = s.checkpoint()
    status = s._execution.status()
    with monkeypatch.context() as patch:
        if stage == "goal":

            def fail(*args, **kwargs):
                raise RuntimeError("injected goal evaluation")

            patch.setattr(campaign_module, "evaluate_goal", fail)
        elif stage == "joint":

            def fail(*args, **kwargs):
                raise RuntimeError("injected joint update")

            patch.setattr(s, "_ingest", fail)
        else:
            original = task_module.digest

            def fail(value):
                if (
                    isinstance(value, dict)
                    and value.get("schema")
                    == "space-env.atomic-joint-campaign-transition/1"
                ):
                    raise RuntimeError("injected response serialization")
                return original(value)

            patch.setattr(task_module, "digest", fail)
        with pytest.raises(RuntimeError, match="injected"):
            advance(s)
    assert s.checkpoint() == before and s._execution.status() == status
    assert advance(s)["reward"] == 1.0


def test_unresolved_enclosure_is_failure_not_training_success(config):
    cfg = copy.deepcopy(config)
    cfg["campaign"]["orbit_constraints"]["keepout_pairs"][0]["envelope"] = {
        "max_pieces": 1
    }
    s = AtomicJointCampaignSession(**cfg)
    result = finish(s)
    assert not s.metrics()["success"] and result["reward"] == -2.0
    assert any("unresolved" in f for f in s.metrics()["orbit_constraints"]["failures"])


def test_truncation_before_goal_is_not_success(config):
    cfg = copy.deepcopy(config)
    cfg["task"]["max_decisions"] = 1
    s = AtomicJointCampaignSession(**cfg)
    result = advance(s)
    assert result["truncated"] and not result["terminated"]
    assert result["reward"] == -1.0 and not s.metrics()["success"]


def test_deadline_before_native_horizon_is_terminal(config):
    cfg = copy.deepcopy(config)
    cfg["scenario"]["definition"]["horizon_sec"] = 10.0
    cfg["settings"]["horizon_sec"] = 10.0
    s = AtomicJointCampaignSession(**cfg)
    result = finish(s)
    assert result["terminated"] and result["observation"]["time_sec"] == 8.0


def test_goal_at_decision_limit_is_natural_termination(config):
    cfg = copy.deepcopy(config)
    cfg["scenario"]["definition"]["horizon_sec"] = 10.0
    cfg["settings"]["horizon_sec"] = 10.0
    cfg["task"]["max_decisions"] = 4
    s = AtomicJointCampaignSession(**cfg)
    result = finish(s)
    assert s.metrics()["success"] and result["terminated"] and not result["truncated"]


@pytest.mark.parametrize("field", ["rewards", "return", "success"])
def test_training_metadata_forgery_rejected(field):
    from examples.modeling.joint_campaign_study import audit_training_row

    record = {
        "sha256": "0" * 64,
        "messages": [],
        "events": [{"response": {"reward": 1.0}}],
        "metrics": {"success": True, "terminal": True},
        "call_budget_exhausted": False,
    }
    row = {
        "schema": "space-env.industrial-training/1",
        "format": "rl",
        "kind": "joint_campaign",
        "source_record_sha256": record["sha256"],
        "messages": [],
        "policy_origin": "scripted_public",
        "rewards": [1.0],
        "return": 1.0,
        "terminal": True,
        "success": True,
        "call_budget_exhausted": False,
    }
    audit_training_row(record, row, "rl")
    row[field] = (
        [999.0] if field == "rewards" else (False if field == "success" else 999.0)
    )
    with pytest.raises(ValueError, match="row mismatch"):
        audit_training_row(record, row, "rl")


def test_real_filter_budget_failure_leaves_campaign_initial(config):
    cfg = copy.deepcopy(config)
    cfg["settings"]["max_packets"] = 1
    s = AtomicJointCampaignSession(**cfg)
    before = s.checkpoint()
    with pytest.raises(ValueError, match="budget"):
        advance(s, {"a": ["burn_a"]})
    assert s.checkpoint() == before and s._execution.status()["time_sec"] == 0.0


def test_adapter_tool_export_and_negative_sft_policy(tmp_path):
    from examples.modeling.joint_campaign_study import run
    from space_env.industrial.agent import export_training, verify_episode
    from space_env.industrial.session import restore

    for profile in ("burn", "coast_fail"):
        _, _, _, record = run(profile)
        assert verify_episode(record)["valid"]
        export_training(record, tmp_path / (profile + "-rl.jsonl"))
        if profile == "burn":
            export_training(record, tmp_path / "burn-sft.jsonl", format="sft")
        else:
            with pytest.raises(ValueError, match="SFT needs"):
                export_training(record, tmp_path / "bad-sft.jsonl", format="sft")
        restored = restore(record["final"])
        assert restored.metrics() == record["metrics"]


@pytest.mark.parametrize("mutation", ["state", "response", "mission", "adapter"])
def test_resealed_replay_tampering_rejected(config, mutation):
    from space_env.industrial.joint_campaign import JointCampaignSession
    from space_env.industrial.session import restore

    session = JointCampaignSession(config)
    session.step(
        {"choices": {"a": ["burn_a"]}, "advance_sec": 2.0},
        expected_revision=0,
        idempotency_key="0",
    )
    cp = session.checkpoint()
    state = cp["state"]
    if mutation == "state":
        state["state_sha256"] = "0" * 64
    elif mutation == "response":
        state["history"][0]["response_sha256"] = "0" * 64
    elif mutation == "mission":
        state["configuration"]["campaign"]["id"] = "changed"
    else:
        cp["configuration"]["task"]["id"] = "changed"
    state["sha256"] = digest({k: v for k, v in state.items() if k != "sha256"})
    cp["sha256"] = digest({k: v for k, v in cp.items() if k != "sha256"})
    with pytest.raises(ValueError, match="mismatch"):
        restore(cp)
