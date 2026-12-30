"""Batch rows use one complete replay, retaining single-export validation."""

import copy
import json

import pytest

from space_env.industrial.agent import export_training, prepare_training
from space_env.simulation.snapshot import canonical_json, digest
from tests.test_industrial_agent import successful


def test_batch_replays_once_and_matches_both_single_exports(monkeypatch, tmp_path):
    from space_env.industrial import agent

    record = successful().record()
    verify = agent.verify_episode
    calls = []

    def counted(snapshot):
        calls.append(snapshot["sha256"])
        return verify(snapshot)

    monkeypatch.setattr(agent, "verify_episode", counted)
    batch = prepare_training(record)
    assert len(calls) == 1 and batch["verified"]["valid"]
    assert set(batch["rows"]) == {"rl", "sft"}
    for format, row in batch["rows"].items():
        path = tmp_path / (format + ".jsonl")
        export_training(record, path, format=format)
        assert path.read_text() == canonical_json(row) + "\n"
    batch["record"]["metrics"]["success"] = False
    assert record["metrics"]["success"] is True


def test_resealed_forged_metrics_cannot_prepare_rows():
    record = copy.deepcopy(successful().record())
    record["metrics"]["success"] = False
    record["sha256"] = digest({k: v for k, v in record.items() if k != "sha256"})
    with pytest.raises(ValueError, match="replay"):
        prepare_training(record)


def test_rejected_tool_call_excludes_sft():
    from space_env.industrial import ProximitySession
    from space_env.industrial.agent import IndustrialEpisode

    episode = IndustrialEpisode(
        ProximitySession(), policy_origin="scripted_public", max_calls=1
    )
    episode.call("invalid", "{}")
    result = prepare_training(json.loads(json.dumps(episode.record())))
    assert set(result["rows"]) == {"rl"}


def test_non_training_split_rejected():
    with pytest.raises(ValueError, match="train split"):
        prepare_training(successful(split="test").record())
