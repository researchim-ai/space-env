"""Bounded in-memory Mission Workbench API; no caller-selected filesystem paths."""

import copy
import json
from threading import RLock
from uuid import uuid4

from space_env.industrial.workbench import (
    MissionWorkbench,
    mission_presets,
    mission_report,
)
from space_env.simulation.snapshot import digest


class WorkbenchRegistry:
    def __init__(self, capacity=8):
        self._lock = RLock()
        self._sessions = {}
        self._creations = {}
        self.capacity = capacity

    def handle(self, method, path, payload=None):
        """Serialize control operations, including compilation, for one local host."""
        with self._lock:
            return self._handle(method, path, payload)

    def _handle(self, method, path, payload):
        base = "/api/mission-workflows"
        if method == "GET" and path == base:
            return 200, mission_presets()
        if method == "POST" and path in {base, base + "/geographic"}:
            geographic = path.endswith("/geographic")
            allowed = (
                ({"case", "creation_key"}, {"inputs", "creation_key"})
                if geographic
                else ({"specification", "creation_key"},)
            )
            if (
                not isinstance(payload, dict)
                or set(payload) - {"transport"} not in allowed
                or not isinstance(payload["creation_key"], str)
                or not 1 <= len(payload["creation_key"]) <= 128
            ):
                return 400, {"error": "mission input and bounded creation_key required"}
            key = payload["creation_key"]
            fingerprint = digest({"path": path, "payload": payload})
            if key in self._creations:
                old, session_id = self._creations[key]
                if old != fingerprint:
                    return 409, {"error": "creation_key conflict"}
                return 200, self._view(session_id)
            if len(self._sessions) >= self.capacity:
                return 429, {"error": "close a session before creating another"}
            if geographic:
                if "inputs" in payload:
                    from space_env.tasks.geodata_mission import compile_geo_mission

                    inputs = payload["inputs"]
                    if not isinstance(inputs, dict) or set(inputs) != {
                        "geojson",
                        "source",
                        "scene",
                        "specification",
                    }:
                        return 400, {"error": "four geographic input objects required"}
                    try:
                        compile_case = compile_geo_mission
                        if (
                            isinstance(inputs["specification"], dict)
                            and "candidate_edge_m" in inputs["specification"]
                        ):
                            from space_env.tasks.geodata_adaptive import (
                                compile_geo_adaptive,
                            )

                            compile_case = compile_geo_adaptive
                        elif (
                            isinstance(inputs["specification"], dict)
                            and "mission" in inputs["specification"]
                        ):
                            from space_env.tasks.geodata_mosaic import (
                                compile_geo_mosaic,
                            )

                            compile_case = compile_geo_mosaic
                        case = compile_case(
                            inputs["geojson"],
                            inputs["source"],
                            inputs["scene"],
                            inputs["specification"],
                        )
                    except (AttributeError, IndexError) as exc:
                        raise ValueError("malformed geographic input") from exc
                else:
                    case = payload["case"]
                session = MissionWorkbench.from_geographic_case(
                    case, transport=payload.get("transport")
                )
            else:
                session = MissionWorkbench(
                    payload["specification"], transport=payload.get("transport")
                )
            session_id = uuid4().hex
            self._sessions[session_id] = session
            self._creations[key] = (fingerprint, session_id)
            return 201, self._view(session_id)
        parts = path.removeprefix(base + "/").split("/")
        session_id = parts[0]
        session = self._sessions.get(session_id)
        if session is None:
            return 404, {"error": "unknown mission workflow"}
        operation = parts[1] if len(parts) == 2 else None
        if method == "GET" and len(parts) == 1:
            return 200, self._view(session_id)
        if method == "GET" and operation == "agent":
            return 200, {"session_id": session_id, **session.agent_view()}
        if method == "POST" and operation in {"agent-step", "public-read"}:
            if not isinstance(payload, dict) or set(payload) != {
                "call_id",
                "arguments",
            }:
                return 400, {"error": "call_id and arguments required"}
            from space_env.industrial.agent import TOOL
            from space_env.industrial.compact import READ_TOOL

            if operation == "public-read" and session.episode._transport is None:
                return 400, {"error": "public reads require compact transport"}
            response = session.step(
                payload["call_id"],
                payload["arguments"],
                owner="human",
                name=READ_TOOL if operation == "public-read" else TOOL,
            )
            # Deliberately excludes the full operator observation/geography.
            return 200, {
                "session_id": session_id,
                "transition": response,
                "done": session.episode.done,
                "calls": len(session.episode._events),
            }
        if method == "POST" and operation == "close" and payload == {}:
            del self._sessions[session_id]
            self._creations = {
                k: v for k, v in self._creations.items() if v[1] != session_id
            }
            return 200, {"closed": True}
        if method == "GET" and operation == "episode":
            if not session.episode.done:
                return 409, {
                    "error": "trainer record available only after episode ends"
                }
            record = session.record()
            return 200, {"record": record, "report": mission_report(record)}
        if method == "GET" and operation == "training":
            if not session.episode.done:
                return 409, {
                    "error": "training export available only after episode ends"
                }
            return 200, session.training_export()
        if method == "POST" and operation == "baseline-step":
            if not isinstance(payload, dict) or set(payload) != {"expected_revision"}:
                return 400, {"error": "expected_revision required"}
            response = session.baseline_step(payload["expected_revision"])
            action = json.loads(session.episode._events[-1]["arguments"])["action"]
            return 200, {
                **self._view(session_id),
                "transition": response,
                "last_action": action,
            }
        if method == "POST" and operation == "step":
            if not isinstance(payload, dict) or set(payload) != {
                "call_id",
                "arguments",
            }:
                return 400, {"error": "call_id and arguments required"}
            response = session.step(
                payload["call_id"], payload["arguments"], owner="human"
            )
            arguments = payload["arguments"]
            action = arguments.get("action") if isinstance(arguments, dict) else None
            return 200, {
                **self._view(session_id),
                "transition": response,
                "last_action": action,
            }
        return 404, {"error": "unknown mission workflow route"}

    def _view(self, session_id):
        return copy.deepcopy(
            {"session_id": session_id, **self._sessions[session_id].observe()}
        )


REGISTRY = WorkbenchRegistry()


def handle_workbench(method, path, payload=None):
    try:
        return REGISTRY.handle(method, path, payload)
    except (ValueError, TypeError, KeyError):
        # No backend error strings: they can include privileged future setup.
        return 400, {"error": "invalid mission workflow request or state"}
