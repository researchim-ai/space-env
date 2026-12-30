"""Bounded public data, causal reads and native replay across transports."""

import copy
import hashlib
import json

import pytest

from space_env.api.mission_workbench import WorkbenchRegistry
from space_env.industrial import ProximitySession
from space_env.industrial.agent import (
    IndustrialEpisode,
    prepare_training,
    verify_episode,
)
from space_env.industrial.compact import (
    READ_TOOL,
    CompactTransport,
    project_public,
    project_response,
    read_public,
    size,
)
from space_env.industrial.workbench import (
    MissionWorkbench,
    mission_timeline,
    save_mission,
    verify_mission,
)
from space_env.simulation.snapshot import canonical_json, digest


def public_fixture():
    return {
        "schema": "test-public/1",
        "revision": 0,
        "planning_input": {"bulky": "excluded" * 10000},
        "native": {
            "time_sec": 0.0,
            "action_mask": [0] * 1000,
            "catalogue": [{"id": "a", "enabled": False}, {"id": "b", "enabled": True}],
            "entities": [
                {
                    "id": str(i),
                    "kind": "request",
                    "values": {"description": "🌍Ж" * 1000},
                }
                for i in range(40)
            ],
        },
        "coverage": {
            "geometry_m": {"type": "Polygon", "coordinates": [[[1.0, 2.0]] * 1000]}
        },
    }


def descriptors(value):
    if isinstance(value, dict):
        if "reference_id" in value:
            yield value
        for v in value.values():
            yield from descriptors(v)
    elif isinstance(value, list):
        for v in value:
            yield from descriptors(v)


def test_projection_independent_of_dictionary_insertion_order():
    view = public_fixture()
    view["native"]["extras"] = {f"key-{i:03}": i for i in reversed(range(100))}
    settings = CompactTransport()
    projected, refs = project_public(view, settings)
    reordered = json.loads(canonical_json(view))
    other, other_refs = project_public(reordered, settings)
    assert projected == other and refs == other_refs


def test_reference_only_projection_retains_revisit_ledger_access():
    view = {
        "schema": "public-test/1",
        "revision": 0,
        "native": {"time_sec": 0.0, "catalogue": [], "entities": []},
        "revisit": {
            "current_window_id": "refresh",
            "settled": [{"window_id": "first", "success": True}],
        },
        **{f"large-public-section-{i}": i for i in range(300)},
    }
    settings = CompactTransport(observation_bytes=4096)
    compact, refs = project_public(view, settings)
    assert size(compact) <= 4096
    descriptor = compact["sections"]["revisit"]
    assert json.loads(refs[descriptor["reference_id"]]) == view["revisit"]


@pytest.mark.parametrize("limit", [4096, 8192, 16384, 65536])
def test_projection_bounds_determinism_and_explicit_partial_lists(limit):
    view = public_fixture()
    original = copy.deepcopy(view)
    settings = CompactTransport(
        observation_bytes=limit, response_bytes=max(8192, limit + 1024)
    )
    out, refs = project_public(view, settings)
    assert view == original
    assert (out, refs) == project_public(view, settings)
    assert size(out) <= limit - 512
    assert out["source_view_sha256"] == digest(view)
    assert set(refs) == {d["reference_id"] for d in descriptors(out)}
    assert "excludedexcluded" not in canonical_json(out)
    if "view" in out:
        assert "planning_input" not in out["view"]
        assert "action_mask" not in out["view"]["native"]
        catalogue = out["view"]["native"]["catalogue"]
        if isinstance(catalogue, list):
            assert catalogue[0]["id"] == "b"
        assert any(p["partial"] for p in out["pages"].values())


def test_exact_unicode_and_geometry_reads_with_utf8_budget():
    view, settings = public_fixture(), CompactTransport(read_response_bytes=1024)
    out, refs = project_public(view, settings)
    for d in descriptors(out):
        rid = d["reference_id"]
        offset, pieces = 0, []
        while True:
            r = read_public(
                view,
                settings,
                {
                    "expected_revision": 0,
                    "reference_id": rid,
                    "offset": offset,
                    "max_chars": 2048,
                },
                calls_remaining=99,
                content_bytes_remaining=100000,
            )
            assert size(r) <= 1024 - 256
            assert r["elapsed_sec"] == r["reward"] == 0
            assert r["next_offset"] > offset or not r["has_more"]
            pieces.append(r["content"])
            offset = r["next_offset"]
            if not r["has_more"]:
                break
        assert "".join(pieces) == refs[rid]
        assert hashlib.sha256("".join(pieces).encode()).hexdigest() == d["sha256"]
        assert digest(json.loads("".join(pieces))) == d["sha256"]
    # Content allowance counts UTF8 bytes, not codepoints.
    rid = next(k for k, v in refs.items() if "🌍" in v)
    r = read_public(
        view,
        settings,
        {"expected_revision": 0, "reference_id": rid, "max_chars": 2048},
        calls_remaining=0,
        content_bytes_remaining=11,
    )
    assert len(r["content"].encode()) <= 11


@pytest.mark.parametrize(
    "change", ["revision", "hash", "offset", "private", "extra", "budget"]
)
def test_read_guards(change):
    view, settings = public_fixture(), CompactTransport()
    _, refs = project_public(view, settings)
    query = {"expected_revision": 0, "reference_id": next(iter(refs))}
    budget = 1000
    if change == "revision":
        query["expected_revision"] = 1
    elif change == "hash":
        view["native"]["time_sec"] = 1.0
    elif change == "offset":
        query["offset"] = 1000000
    elif change == "private":
        query["reference_id"] = "/initial/configuration"
    elif change == "extra":
        query["path"] = "/etc/passwd"
    else:
        budget = 0
    with pytest.raises(ValueError):
        read_public(
            view, settings, query, calls_remaining=0, content_bytes_remaining=budget
        )


@pytest.mark.parametrize(
    "settings",
    [
        {"observation_bytes": True},
        {"observation_bytes": 4095},
        {"response_bytes": 6144},
        {"max_read_calls": -1},
        {"read_response_bytes": 32768},
        {"profile": "unknown"},
        {"arbitrary_path": "/tmp"},
    ],
)
def test_invalid_settings(settings):
    with pytest.raises(ValueError):
        CompactTransport.model_validate(settings)


def test_feedback_projection_bounded_without_false_acceptance():
    r = {
        "revision": 1,
        "reward": -0.1,
        "elapsed_sec": 0.0,
        "feedback": {
            "accepted": False,
            "code": "x" * 10000,
            "role": "y" * 10000,
            "other": "detail",
        },
    }
    out = project_response(r, {})
    assert out["feedback"]["accepted"] is False and out["feedback_truncated"]
    assert out["source_response_sha256"] == digest(r) and size(out) < 1024


def test_unsupported_kind_fails_before_episode():
    with pytest.raises(ValueError, match="supports"):
        IndustrialEpisode(ProximitySession(), transport={})


def test_reads_spend_model_budget_without_advancing_native_and_replay(tmp_path):
    w = MissionWorkbench(
        {"max_calls": 3}, transport={"max_read_calls": 1, "observation_bytes": 4096}
    )
    ep = w.episode
    full = ep._session.checkpoint()
    d = next(descriptors(ep.observe()))
    query = {"expected_revision": 0, "reference_id": d["reference_id"]}
    first = ep.call("read", canonical_json(query), name=READ_TOOL)
    assert "error" not in first and ep._session.checkpoint() == full
    assert (
        ep.call("over-budget", canonical_json(query), name=READ_TOOL)["error"]
        == "invalid_public_read"
    )
    w.baseline_step(0)
    record = w.record()
    assert record["read_usage"]["calls"] == 2
    assert len(record["public_trace"]) == 2
    assert record["public_trace"][1]["event_index"] == 2
    assert verify_episode(record)["valid"]
    assert len(mission_timeline(record)) == 2
    training = prepare_training(record)
    assert set(training["rows"]) == {"rl"}
    row = training["rows"]["rl"]
    assert (
        row["messages"] == record["messages"]
        and row["transport"] == record["transport"]
    )
    assert "public_trace" not in row and "initial" not in row
    save_mission(record, tmp_path / "bundle")
    assert verify_mission(tmp_path / "bundle")["valid"]
    for key in ("public_trace", "read_usage"):
        forged = copy.deepcopy(record)
        if key == "read_usage":
            forged[key]["calls"] = 0
        else:
            forged[key][0]["observation"]["revision"] = 99
        forged["sha256"] = digest({k: v for k, v in forged.items() if k != "sha256"})
        with pytest.raises(ValueError, match="replay"):
            verify_episode(forged)


def test_compact_api_isolated_operator_full_and_retries_owned():
    registry = WorkbenchRegistry()
    base = "/api/mission-workflows"
    payload = {
        "creation_key": "compact",
        "specification": {"max_calls": 4},
        "transport": {"observation_bytes": 4096},
    }
    status, operator = registry.handle("POST", base, payload)
    assert status == 201
    assert "native" in operator["observation"]
    sid = operator["session_id"]
    route = base + "/" + sid
    agent = registry.handle("GET", route + "/agent")[1]
    assert "agent_transport" not in agent and "geography" not in agent
    assert agent["observation"]["schema"] == "space-env.compact-observation/1"
    d = next(descriptors(agent["observation"]))
    read = {
        "call_id": "read",
        "arguments": {"expected_revision": 0, "reference_id": d["reference_id"]},
    }
    result = registry.handle("POST", route + "/public-read", read)
    assert result[0] == 200 and "observation" not in result[1]
    assert result == registry.handle("POST", route + "/public-read", read)
    with pytest.raises(ValueError, match="conflict"):
        registry.handle("POST", route + "/agent-step", read)
    with pytest.raises(ValueError, match="provenance"):
        registry.handle("POST", route + "/baseline-step", {"expected_revision": 0})
    args = {
        "expected_revision": 0,
        "idempotency_key": "wait",
        "action": {"choices": {"@central": ["wait"]}, "advance_sec": 1.0},
    }
    response = registry.handle(
        "POST", route + "/agent-step", {"call_id": "wait", "arguments": args}
    )[1]
    assert "native" not in response["transition"]["observation"]
    assert "error" not in response["transition"]
    stale = registry.handle(
        "POST", route + "/public-read", {**read, "call_id": "stale"}
    )[1]
    assert stale["transition"]["error"] == "invalid_public_read"
    assert registry.handle("GET", route)[1]["observation"]["revision"] == 1


def test_full_default_record_has_no_transport_extensions():
    w = MissionWorkbench({"max_calls": 1})
    assert w.episode.read_tool_schema() is None
    w.baseline_step(0)
    record = w.record()
    assert not {"transport", "public_trace", "read_usage"} & record.keys()
    assert verify_episode(record)["valid"]


def test_adaptive_geometry_stays_public_and_native_prefix_replays():
    from examples.modeling.geographic_adaptive_study import inputs
    from space_env.tasks.geodata_adaptive import compile_geo_adaptive

    w = MissionWorkbench.from_geographic_case(
        compile_geo_adaptive(*inputs()), transport={}
    )
    initial = w.episode.observe()
    assert size(initial) <= 16384
    assert "adaptive" in initial["view"]
    descriptor = next(descriptors(initial))
    before = w.episode._session.checkpoint()
    read = w.step(
        "geometry",
        {"expected_revision": 0, "reference_id": descriptor["reference_id"]},
        owner="scripted_public",
        name=READ_TOOL,
    )
    assert "error" not in read and w.episode._session.checkpoint() == before
    for revision in range(3):
        result = w.baseline_step(revision)
        assert "error" not in result and size(result) <= 24576
    record = w.episode.record()
    assert len(record["public_trace"]) == 4
    assert verify_episode(record)["valid"]
    assert "native" in w.observe()["observation"]
    assert w.observe()["geography"]["regions"]
    assert "public_trace" not in prepare_training(record)["rows"]["rl"]


def test_invalid_envelope_and_zero_read_budget_cannot_mutate_native():
    ep = MissionWorkbench(
        {"max_calls": 2}, transport={"max_read_calls": 0, "observation_bytes": 4096}
    ).episode
    before = ep._session.checkpoint()
    with pytest.raises(ValueError, match="envelope"):
        ep.call("oversized", " " * 4097)
    assert not ep._events and not ep._ids
    d = next(descriptors(ep.observe()))
    result = ep.call(
        "read",
        canonical_json({"expected_revision": 0, "reference_id": d["reference_id"]}),
        name=READ_TOOL,
    )
    assert result["error"] == "invalid_public_read"
    assert ep._session.checkpoint() == before
    assert len(ep._events) == 1 and verify_episode(ep.record())["valid"]
