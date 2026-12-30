"""Versioned bounded projections and lossless reads of CURRENT PUBLIC data."""

import copy
import json
from typing import Literal

from pydantic import Field, model_validator

from space_env.runtime.schema import StrictModel
from space_env.simulation.snapshot import canonical_json, digest

READ_TOOL = "space_env_public_read"


class CompactTransport(StrictModel):
    profile: Literal["compact/1"] = "compact/1"
    observation_bytes: int = Field(default=16384, ge=4096, le=65536, strict=True)
    response_bytes: int = Field(default=24576, ge=6144, le=98304, strict=True)
    argument_bytes: int = Field(default=4096, ge=1024, le=8192, strict=True)
    max_read_calls: int = Field(default=8, ge=0, le=128, strict=True)
    max_read_content_bytes: int = Field(default=65536, ge=0, le=1048576, strict=True)
    read_response_bytes: int = Field(default=8192, ge=1024, le=32768, strict=True)

    @model_validator(mode="after")
    def envelope(self):
        if (
            self.response_bytes < self.observation_bytes + 1024
            or self.read_response_bytes > self.response_bytes
        ):
            raise ValueError("response envelope must cover observation and read limits")
        return self


class PublicRead(StrictModel):
    expected_revision: int = Field(ge=0, strict=True)
    reference_id: str = Field(min_length=1, max_length=128)
    offset: int = Field(default=0, ge=0, strict=True)
    max_chars: int = Field(default=1024, ge=1, le=2048, strict=True)


def size(value):
    return len(canonical_json(value).encode("utf-8"))


def project_public(view, settings):
    """No session/config/report access; all references come from this public view.

    Byte caps are hard. Pruned lists are explicit prefixes, not complete sets.
    The native vector action_mask/relations are omitted from this text transport.
    """
    settings = CompactTransport.model_validate(settings)
    revision = view["revision"]
    source_hash = digest(view)
    public = {k: v for k, v in view.items() if k != "planning_input"}
    if isinstance(public.get("native"), dict):
        public["native"] = {
            k: v
            for k, v in public["native"].items()
            if k not in {"action_mask", "relations", "feature_names", "binding"}
        }
        # Summary order is for text agents, never a vector action-mask index.
        public["native"]["catalogue"] = sorted(
            public["native"].get("catalogue", []), key=lambda a: not a["enabled"]
        )

    def build(array_limit, dict_limit, depth_limit):
        refs = {}
        pages = {}

        def ref(value, path):
            content = canonical_json(value)
            sha = digest(value)
            key = (
                "public-"
                + digest(
                    {
                        "view": source_hash,
                        "revision": revision,
                        "path": path,
                        "sha256": sha,
                    }
                )[:40]
            )
            refs[key] = content
            return {
                "reference_id": key,
                "sha256": sha,
                "json_chars": len(content),
                "json_bytes": len(content.encode()),
                "type": type(value).__name__,
            }

        def walk(value, path, depth):
            if path and path[-1] in {"geometry_m", "remaining_geometry_m", "geometry"}:
                return {
                    "detail": ref(value, path),
                    "coordinate_scope": "unchanged published geometry; local metre coordinates remain local",
                }
            if isinstance(value, str):
                return value if len(value) <= 256 else {"detail": ref(value, path)}
            if not isinstance(value, (dict, list, tuple)):
                return value
            if depth >= depth_limit:
                return {"detail": ref(value, path)}
            if isinstance(value, dict):
                # Canonical JSON round-trips reorder dictionaries. Selecting a
                # bounded prefix must depend on content, never insertion order.
                keys = sorted(value)
                important = {
                    "id",
                    "kind",
                    "enabled",
                    "reason",
                    "actor_id",
                    "request_id",
                    "product_id",
                    "job_id",
                    "target_id",
                    "status_code",
                    "fulfilled",
                    "required_fraction",
                    "fraction",
                    "has_evidence",
                    "deadline_sec",
                    "max_patches",
                }
                selected = (
                    keys
                    if depth <= 1
                    else [k for k in keys if k in important]
                    + [k for k in keys if k not in important][
                        : max(0, dict_limit - sum(k in important for k in keys))
                    ]
                )
                if len(keys) > len(selected):
                    pages["/" + "/".join(map(str, path))] = {
                        **ref(value, path),
                        "total": len(keys),
                        "shown": len(selected),
                        "partial": True,
                    }
                return {k: walk(value[k], (*path, k), depth + 1) for k in selected}
            if len(value) > array_limit:
                pages["/" + "/".join(map(str, path))] = {
                    **ref(value, path),
                    "total": len(value),
                    "shown": array_limit,
                    "partial": True,
                }
            return [
                walk(v, (*path, i), depth + 1)
                for i, v in enumerate(value[:array_limit])
            ]

        body = walk(public, (), 0)
        out = {
            "schema": "space-env.compact-observation/1",
            "source_schema": view["schema"],
            "revision": revision,
            "source_view_sha256": source_hash,
            "view": body,
            "pages": pages,
            "projection": "bounded text summary; lists/dicts may be prefixes, see pages; no vector mask semantics",
            "excluded": [
                "planning_input",
                "native.action_mask",
                "native.relations",
                "native.feature_names",
                "native.binding",
            ],
        }
        return out, refs

    for limits in (
        (24, 32, 8),
        (16, 16, 7),
        (8, 8, 6),
        (4, 4, 5),
        (2, 2, 4),
        (1, 1, 3),
    ):
        out, refs = build(*limits)
        if size(out) <= settings.observation_bytes - 512:
            return out, refs
    # Guaranteed small fallback: named sections, no silent claim of completeness.
    refs = {}
    sections = {}
    values = {
        "catalogue": public.get("native", {}).get("catalogue", []),
        "entities": public.get("native", {}).get("entities", []),
        "coverage": public.get("coverage", {}),
        "adaptive": public.get("adaptive", {}),
    }
    if "revisit" in public:
        values["revisit"] = public["revisit"]
    if "fleet" in public:
        values["fleet"] = public["fleet"]
    if "access_calendar" in public:
        values["access_calendar"] = public["access_calendar"]
    if "thermal" in public:
        values["thermal"] = public["thermal"]
    if "event_wait" in public:
        values["event_wait"] = public["event_wait"]
    for key, value in values.items():
        content = canonical_json(value)
        sha = digest(value)
        rid = (
            "public-"
            + digest({"view": source_hash, "section": key, "sha256": sha})[:40]
        )
        refs[rid] = content
        sections[key] = {
            "reference_id": rid,
            "sha256": sha,
            "json_chars": len(content),
            "json_bytes": len(content.encode()),
        }
    out = {
        "schema": "space-env.compact-observation/1",
        "source_schema": view["schema"],
        "revision": revision,
        "time_sec": public.get("native", {}).get("time_sec"),
        "source_view_sha256": source_hash,
        "projection": "reference-only; no complete entity/action list in this message",
        "sections": sections,
    }
    if size(out) > settings.observation_bytes - 512:
        raise RuntimeError("compact fallback exceeds declared envelope")
    return out, refs


def project_response(response, observation):
    feedback = response.get("feedback")
    out = {
        "schema": "space-env.compact-transition/1",
        "source_response_sha256": digest(response),
        **{
            k: copy.deepcopy(response[k])
            for k in ("revision", "reward", "elapsed_sec", "error")
            if k in response
        },
        "observation": observation,
    }
    if feedback is not None:
        out["feedback"] = {
            k: (v[:128] if isinstance(v, str) else v)
            for k, v in feedback.items()
            if k in {"accepted", "code", "role"}
            and (v is None or isinstance(v, (str, bool, int, float)))
        }
        if isinstance(feedback.get("event_wait"), dict):
            wait = feedback["event_wait"]
            out["feedback"]["event_wait"] = {
                k: copy.deepcopy(wait[k])
                for k in ("stop_reason", "polls", "requested_sec", "poll_sec", "changed")
            }
        if out["feedback"] != feedback:
            out["feedback_truncated"] = True
    return out


def read_public(view, settings, query, *, calls_remaining, content_bytes_remaining):
    settings = CompactTransport.model_validate(settings)
    query = PublicRead.model_validate(query)
    if query.expected_revision != view["revision"]:
        raise ValueError("stale public reference revision")
    _, refs = project_public(view, settings)
    if query.reference_id not in refs:
        raise ValueError("reference is not issued by current public projection")
    content = refs[query.reference_id]
    content_hash = digest(json.loads(content))
    if query.offset > len(content):
        raise ValueError("offset beyond public document")
    fragment = content[query.offset : query.offset + query.max_chars]

    def response(piece):
        return {
            "schema": "space-env.public-read/1",
            "revision": view["revision"],
            "reference_id": query.reference_id,
            "sha256": content_hash,
            "offset": query.offset,
            "next_offset": query.offset + len(piece),
            "total_chars": len(content),
            "has_more": query.offset + len(piece) < len(content),
            "content": piece,
            "encoding": "canonical JSON; offsets count Unicode codepoints, concatenate content before parsing",
            "reward": 0.0,
            "elapsed_sec": 0.0,
            "read_budget": {
                "calls_remaining": calls_remaining,
                "content_bytes_remaining": content_bytes_remaining
                - len(piece.encode()),
            },
        }

    # Both wire response and aggregate returned-content limits are enforced.
    lo, hi = 0, len(fragment)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        r = response(fragment[:mid])
        if (
            len(fragment[:mid].encode()) <= content_bytes_remaining
            and size(r) <= settings.read_response_bytes - 256
        ):
            lo = mid
        else:
            hi = mid - 1
    if lo == 0 and query.offset < len(content):
        raise ValueError("public content budget exhausted")
    result = response(fragment[:lo])
    if size(result) > settings.read_response_bytes - 256:
        raise ValueError("read envelope exceeds budget")
    return copy.deepcopy(result)
