import json

import pytest

from examples.modeling.catalog_data import collect, resolve
from space_env.simulation.snapshot import digest


def label(choice):
    return {
        "messages": [
            {"role": "system", "content": "dispatch"},
            {
                "role": "user",
                "content": json.dumps({"options": [{"id": "a"}, {"id": "b"}]}),
            },
            {"role": "assistant", "content": json.dumps({"id": choice})},
        ]
    }


def test_label_conflicts_and_duplicates():
    clean, stats = resolve([label("a"), label("a"), label("b")])
    assert not clean
    assert stats == {"duplicates": 1, "ambiguous_prompts": 1, "raw": 3, "retained": 0}
    assert resolve([label("b"), label("b")])[0] == [label("b")]
    with pytest.raises(ValueError, match="invalid choice"):
        resolve([label("x")])


def test_merge_keeps_episode_boundaries_and_detects_changes(tmp_path):
    root = tmp_path / "matrix"
    path = root / "case/priority-data"
    path.mkdir(parents=True)
    episode = [{"reward": 1, "terminated": True}]
    manifest = {
        "schema": "space-env.fleet-eo-data/1",
        "reward_basis": "archive_on_time",
        "campaign_sha256": "case",
        "rl_sha256": digest(episode),
        "rl_steps": 1,
        "sft_choices": 0,
        "sft_sha256": digest([]),
    }
    (path / "manifest.json").write_text(json.dumps(manifest))
    (path / "rl.jsonl").write_text(json.dumps(episode[0]))
    result = collect([root, root], tmp_path / "data")
    assert result["episodes"] == result["rl_steps"] == 1
    assert (
        json.loads((tmp_path / "data/episodes.jsonl").read_text())["steps"] == episode
    )
    (path / "rl.jsonl").write_text("{}")
    with pytest.raises(ValueError, match="export mismatch"):
        collect([root], tmp_path / "tamper")
    assert not (tmp_path / "tamper").exists()
