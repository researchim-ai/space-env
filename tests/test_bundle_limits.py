"""Bound input admission without bypassing native replay or changing bundle v1."""

import io
import json
import shutil
from pathlib import Path

import pytest
from pydantic import ValidationError

from space_env.industrial import workbench
from space_env.industrial.workbench import BundleReadLimits
from space_env.simulation.snapshot import canonical_json, digest


@pytest.fixture(scope="module")
def original(tmp_path_factory):
    directory = tmp_path_factory.mktemp("limited-bundle") / "original"
    workbench.save_mission(workbench.run_mission({"max_calls": 1}), directory)
    return directory


@pytest.fixture
def bundle(original, tmp_path):
    directory = tmp_path / "bundle"
    shutil.copytree(original, directory)
    return directory


def forbid_replay(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("over-budget input reached native replay")

    monkeypatch.setattr(workbench, "prepare_training", forbidden)


@pytest.mark.parametrize("field", list(BundleReadLimits.model_fields))
@pytest.mark.parametrize("value", [True, 0, -1, 1.5, "128", None])
def test_strict_positive_limits(field, value):
    with pytest.raises(ValidationError):
        BundleReadLimits(**{field: value})


def test_limits_frozen_and_depth_bounded():
    with pytest.raises(ValidationError):
        BundleReadLimits(max_json_depth=257)
    with pytest.raises(ValidationError):
        BundleReadLimits().max_file_bytes = 12


@pytest.mark.parametrize("kind", ["manifest", "file", "total", "depth"])
def test_budget_rejects_before_replay(bundle, monkeypatch, kind):
    sizes = {p.name: p.stat().st_size for p in bundle.iterdir()}
    kwargs = {
        "manifest": {"max_manifest_bytes": sizes["manifest.json"] - 1},
        "file": {"max_file_bytes": max(sizes.values()) - 1},
        "total": {"max_total_bytes": sum(sizes.values()) - 1},
        "depth": {"max_json_depth": 1},
    }[kind]
    forbid_replay(monkeypatch)
    with pytest.raises(ValueError, match="limit"):
        workbench.verify_mission(bundle, limits=BundleReadLimits(**kwargs))


def test_inventory_size_admitted_before_large_document_read(bundle, monkeypatch):
    # Sparse oversize member: reject using metadata, without parsing this file.
    path = bundle / "timeline.json"
    with path.open("wb") as stream:
        stream.truncate(16 * 1024**2)
    actual = workbench._bundle_json
    reads = []

    def counted(path, **kwargs):
        reads.append(path.name)
        return actual(path, **kwargs)

    monkeypatch.setattr(workbench, "_bundle_json", counted)
    forbid_replay(monkeypatch)
    with pytest.raises(ValueError, match="limit"):
        workbench.verify_mission(
            bundle, limits=BundleReadLimits(max_file_bytes=8 * 1024**2)
        )
    assert reads == ["manifest.json"]


def test_exact_byte_boundaries_still_replay_once(bundle, monkeypatch):
    sizes = {p.name: p.stat().st_size for p in bundle.iterdir()}
    limits = BundleReadLimits(
        max_file_bytes=max(sizes.values()),
        max_manifest_bytes=sizes["manifest.json"],
        max_total_bytes=sum(sizes.values()),
    )
    actual = workbench.prepare_training
    calls = []

    def counted(record):
        calls.append(True)
        return actual(record)

    monkeypatch.setattr(workbench, "prepare_training", counted)
    assert workbench.verify_mission(bundle, limits=limits)["valid"]
    assert calls == [True]


def test_actual_total_bytes_enforced_when_stat_underestimates(bundle, monkeypatch):
    total = sum(path.stat().st_size for path in bundle.iterdir())
    monkeypatch.setattr(workbench, "_bundle_member_size", lambda path: 0)
    forbid_replay(monkeypatch)
    with pytest.raises(ValueError, match="byte limit"):
        workbench.verify_mission(
            bundle, limits=BundleReadLimits(max_total_bytes=total - 1)
        )


@pytest.mark.parametrize("remaining", [None, 3])
def test_growth_after_stat_uses_bounded_read(tmp_path, monkeypatch, remaining):
    path = tmp_path / "member.json"
    path.write_text("{}")
    requested = []

    class GrowingStream(io.BytesIO):
        def read(self, size):
            requested.append(size)
            return super().read(size)

    stream = GrowingStream(b" " * 100)
    monkeypatch.setattr(Path, "open", lambda *a, **k: stream)
    with pytest.raises(ValueError, match="byte limit"):
        workbench._bundle_json(
            path, limits=BundleReadLimits(max_file_bytes=8), remaining_bytes=remaining
        )
    # BytesIO is closed by context manager; the production read itself requests
    # only cap + 1 bytes, including when stat underestimated the member size.
    assert stream.closed
    assert requested == [9 if remaining is None else 4]


@pytest.mark.parametrize("value", ["[" * 1000, '[\\"{]}]', 'é🛰\\"[]{}'])
def test_depth_ignores_json_string_contents(tmp_path, value):
    path = tmp_path / "member.json"
    path.write_text(json.dumps({"label": value}, ensure_ascii=False), encoding="utf-8")
    document, _, size = workbench._bundle_json(
        path, limits=BundleReadLimits(max_json_depth=1)
    )
    assert document == {"label": value}
    assert size == len(path.read_bytes())


def test_depth_rejects_before_decoder(tmp_path, monkeypatch):
    path = tmp_path / "member.json"
    path.write_text("[" * 1000 + "0" + "]" * 1000)
    monkeypatch.setattr(json, "loads", lambda *a, **k: pytest.fail("decoder reached"))
    with pytest.raises(ValueError, match="depth"):
        workbench._bundle_json(path)


def test_postflight_reapplies_limits(bundle, monkeypatch):
    largest = max(p.stat().st_size for p in bundle.iterdir())
    actual = workbench.prepare_training

    def changed(record):
        result = actual(record)
        path = bundle / "report.json"
        with path.open("ab") as stream:
            stream.write(b" " * (largest + 1))
        return result

    monkeypatch.setattr(workbench, "prepare_training", changed)
    with pytest.raises(ValueError, match="limit"):
        workbench.verify_mission(
            bundle, limits=BundleReadLimits(max_file_bytes=largest)
        )


def test_postflight_discards_documents_but_validates_seals(bundle):
    manifest, documents, hashes = workbench._bundle_preflight(bundle)
    _, discarded, repeated = workbench._bundle_preflight(bundle, retain_documents=False)
    assert not {"rl.jsonl", "sft.jsonl"} & documents.keys()
    assert discarded == {}
    assert repeated == hashes
    # Even postflight must validate a resealed inventory's internal episode seal.
    path = bundle / "episode.json"
    record = json.loads(path.read_text())
    record["sha256"] = "0" * 64
    path.write_text(canonical_json(record))
    manifest["files"][path.name] = digest(record)
    manifest["sha256"] = digest({k: v for k, v in manifest.items() if k != "sha256"})
    (bundle / "manifest.json").write_text(canonical_json(manifest))
    with pytest.raises(ValueError, match="episode seal"):
        workbench._bundle_preflight(bundle, retain_documents=False)


def test_invalid_limit_argument_cannot_silently_use_defaults(bundle):
    with pytest.raises(TypeError, match="BundleReadLimits"):
        workbench.verify_mission(bundle, limits={"max_file_bytes": 1})


def test_large_inventory_stops_early(monkeypatch):
    from contextlib import nullcontext

    def entries():
        for index in range(8):
            yield Path(str(index))
        pytest.fail("inventory traversal was not bounded")

    monkeypatch.setattr(workbench.os, "scandir", lambda path: nullcontext(entries()))

    with pytest.raises(ValueError, match="coverage"):
        workbench._bundle_inventory(Path("bundle"))


def test_cli_passes_explicit_budgets(monkeypatch, capsys):
    import sys

    def checked(directory, *, limits):
        assert directory == Path("bundle")
        assert limits == BundleReadLimits(
            max_file_bytes=101,
            max_total_bytes=202,
            max_manifest_bytes=33,
            max_json_depth=4,
        )
        return {"valid": True}

    monkeypatch.setattr(workbench, "verify_mission", checked)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "workbench",
            "verify",
            "bundle",
            "--max-file-bytes",
            "101",
            "--max-total-bytes",
            "202",
            "--max-manifest-bytes",
            "33",
            "--max-json-depth",
            "4",
        ],
    )
    workbench.main()
    assert json.loads(capsys.readouterr().out) == {"valid": True}
