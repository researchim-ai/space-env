"""Cheap rejection precedes replay; resealing never replaces native validation."""

import json
import os
import shutil

import pytest

from space_env.industrial import workbench
from space_env.simulation.snapshot import canonical_json, digest


@pytest.fixture(scope="module")
def original_bundle(tmp_path_factory):
    directory = tmp_path_factory.mktemp("bundle") / "original"
    workbench.save_mission(workbench.run_mission({"max_calls": 1}), directory)
    return directory


@pytest.fixture
def bundle(original_bundle, tmp_path):
    directory = tmp_path / "copy"
    shutil.copytree(original_bundle, directory)
    return directory


def reseal(directory, name=None, value=None):
    manifest = json.loads((directory / "manifest.json").read_text())
    if name is not None:
        (directory / name).write_text(canonical_json(value))
        manifest["files"][name] = digest(value)
    manifest["sha256"] = digest({k: v for k, v in manifest.items() if k != "sha256"})
    (directory / "manifest.json").write_text(canonical_json(manifest))


def never_replay(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("corrupt bundle reached native replay")

    monkeypatch.setattr(workbench, "prepare_training", forbidden)


@pytest.mark.parametrize(
    "damage", ["content", "missing", "extra", "path", "directory", "symlink", "fifo"]
)
def test_bad_members_rejected_without_replay(bundle, monkeypatch, damage, tmp_path):
    path = bundle / "report.json"
    if damage == "content":
        path.write_text("{}")
    elif damage == "missing":
        path.unlink()
    elif damage == "extra":
        (bundle / "unlisted.json").write_text("{}")
    elif damage == "path":
        reseal(bundle, "../outside.json", {})
    else:
        content = path.read_bytes()
        path.unlink()
        if damage == "directory":
            path.mkdir()
        elif damage == "symlink":
            target = tmp_path / "target.json"
            target.write_bytes(content)
            path.symlink_to(target)
        else:
            os.mkfifo(path)
    never_replay(monkeypatch)
    with pytest.raises(ValueError):
        workbench.verify_mission(bundle)


@pytest.mark.parametrize(
    "raw", ['{"x":{"a":1,"a":1}}', '{"bad":NaN}', '{"bad":1e309}', "[] trailing"]
)
def test_strict_json_rejected_without_replay(bundle, monkeypatch, raw):
    (bundle / "report.json").write_text(raw)
    never_replay(monkeypatch)
    with pytest.raises(ValueError):
        workbench.verify_mission(bundle)


def test_duplicate_manifest_key_rejected_without_replay(bundle, monkeypatch):
    raw = (bundle / "manifest.json").read_text()
    (bundle / "manifest.json").write_text(
        '{"schema":"space-env.mission-workbench-bundle/1",' + raw[1:]
    )
    never_replay(monkeypatch)
    with pytest.raises(ValueError, match="duplicate"):
        workbench.verify_mission(bundle)


@pytest.mark.parametrize("value", [None, [], {"rl.jsonl": "G" * 64}])
def test_malformed_file_inventory_never_replays(bundle, monkeypatch, value):
    manifest = json.loads((bundle / "manifest.json").read_text())
    manifest["files"] = value
    manifest["sha256"] = digest({k: v for k, v in manifest.items() if k != "sha256"})
    (bundle / "manifest.json").write_text(canonical_json(manifest))
    never_replay(monkeypatch)
    with pytest.raises(ValueError):
        workbench.verify_mission(bundle)


def test_valid_static_bundle_replays_exactly_once(bundle, monkeypatch):
    # Noncanonical summary formatting was and remains supported.
    path = bundle / "report.json"
    path.write_text(json.dumps(json.loads(path.read_text()), indent=2))
    original = workbench.prepare_training
    calls = []

    def counted(record):
        calls.append(record["sha256"])
        return original(record)

    monkeypatch.setattr(workbench, "prepare_training", counted)
    assert workbench.verify_mission(bundle)["valid"]
    assert len(calls) == 1


@pytest.mark.parametrize("location", ["report", "manifest"])
def test_fully_resealed_python_equal_json_distinct_summary_rejected(
    bundle, monkeypatch, location
):
    if location == "report":
        value = json.loads((bundle / "report.json").read_text())
        value["success"] = int(value["success"])
        reseal(bundle, "report.json", value)
    else:
        manifest = json.loads((bundle / "manifest.json").read_text())
        manifest["verified"]["valid"] = 1
        manifest["sha256"] = digest(
            {k: v for k, v in manifest.items() if k != "sha256"}
        )
        (bundle / "manifest.json").write_text(canonical_json(manifest))
    original = workbench.prepare_training
    calls = []

    def counted(record):
        calls.append(True)
        return original(record)

    monkeypatch.setattr(workbench, "prepare_training", counted)
    with pytest.raises(ValueError):
        workbench.verify_mission(bundle)
    assert len(calls) == 1


@pytest.mark.parametrize("mutation", ["whitespace", "resealed"])
def test_change_during_replay_cannot_return_valid(bundle, monkeypatch, mutation):
    original = workbench.prepare_training

    def changed(record):
        result = original(record)
        path = bundle / "report.json"
        if mutation == "whitespace":
            path.write_text(" " + path.read_text())
        else:
            value = json.loads(path.read_text())
            value["success"] = True
            reseal(bundle, "report.json", value)
        return result

    monkeypatch.setattr(workbench, "prepare_training", changed)
    with pytest.raises(ValueError, match="changed"):
        workbench.verify_mission(bundle)


def test_resealed_episode_still_requires_native_replay(bundle):
    value = json.loads((bundle / "episode.json").read_text())
    value["metrics"]["success"] = True
    value["sha256"] = digest({k: v for k, v in value.items() if k != "sha256"})
    reseal(bundle, "episode.json", value)
    manifest = json.loads((bundle / "manifest.json").read_text())
    manifest["record_sha256"] = value["sha256"]
    manifest["sha256"] = digest({k: v for k, v in manifest.items() if k != "sha256"})
    (bundle / "manifest.json").write_text(canonical_json(manifest))
    with pytest.raises(ValueError, match="replay"):
        workbench.verify_mission(bundle)
