"""Cancellable local bundle verification in a fresh interpreter, not a sandbox."""

from __future__ import annotations

import json
import math
import os
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from threading import Event

MAX_RESULT_BYTES = 16 * 1024


class VerificationCancelled(RuntimeError):
    """The caller cancelled; no verification result was accepted."""


class VerificationWorkerError(RuntimeError):
    """Worker failed or returned an incomplete/invalid response."""


class BundleVerificationError(ValueError):
    """Native bundle validation rejected the input in the child process."""


def _start(request, result):
    flags = ["-I"] if sys.flags.isolated else (["-s"] if sys.flags.no_user_site else [])
    return subprocess.Popen(
        [sys.executable, *flags, "-m", __name__, str(request), str(result)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=(os.name == "posix"),
    )


def _stop(process):
    # This process owns a fresh POSIX session: kill only its process group.
    # Windows fallback stops/reaps the direct child; not a job-object guarantee.
    if os.name == "posix":
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    elif process.poll() is None:
        process.kill()
    process.wait()


def verify_mission_isolated(
    output, *, limits=None, timeout_sec=300.0, cancel_event=None
):
    """Return the same native result as verify_mission, or raise without success.

    Deadline includes interpreter startup, parsing and replay. Cancellation is
    observed at most every 50 ms of parent polling (not a hard realtime bound).
    No files are written in the input bundle. Calls block; callers may run them
    in a thread and set their threading.Event from another thread.
    """
    from space_env.industrial.workbench import BundleReadLimits

    if (
        isinstance(timeout_sec, bool)
        or not isinstance(timeout_sec, (int, float))
        or not math.isfinite(timeout_sec)
        or timeout_sec <= 0
    ):
        raise ValueError("timeout_sec must be finite and positive")
    if limits is not None and not isinstance(limits, BundleReadLimits):
        raise TypeError("limits must be BundleReadLimits")
    if cancel_event is not None and not isinstance(cancel_event, Event):
        raise TypeError("cancel_event must be threading.Event")
    limits = limits or BundleReadLimits()
    started = time.monotonic()

    def check():
        if cancel_event is not None and cancel_event.is_set():
            raise VerificationCancelled("bundle verification cancelled")
        if time.monotonic() - started >= timeout_sec:
            raise TimeoutError("bundle verification deadline exceeded")

    check()
    with tempfile.TemporaryDirectory(prefix="space-env-bundle-worker-") as temporary:
        request, result = (
            Path(temporary) / "request.json",
            Path(temporary) / "result.json",
        )
        nonce = uuid.uuid4().hex
        request.write_text(
            json.dumps(
                {
                    "directory": str(Path(output).resolve()),
                    "limits": limits.model_dump(),
                    "nonce": nonce,
                }
            ),
            encoding="utf-8",
        )
        check()
        process = _start(request, result)
        try:
            while True:
                check()
                code = process.poll()
                if code is not None:
                    break
                remaining = timeout_sec - (time.monotonic() - started)
                if cancel_event is None:
                    time.sleep(max(0, min(0.05, remaining)))
                else:
                    cancel_event.wait(max(0, min(0.05, remaining)))
            if code != 0:
                raise VerificationWorkerError(f"bundle worker exited with code {code}")
            try:
                with result.open("rb") as stream:
                    raw = stream.read(MAX_RESULT_BYTES + 1)
                if len(raw) > MAX_RESULT_BYTES:
                    raise ValueError("oversized response")
                response = json.loads(raw)
                if not isinstance(response, dict) or response.get("nonce") != nonce:
                    raise ValueError("response binding mismatch")
                if response.get("schema") != "space-env.bundle-worker/1":
                    raise ValueError("response schema mismatch")
                if (
                    response.get("status") == "rejected"
                    and set(response) == {"schema", "nonce", "status", "error"}
                    and isinstance(response["error"], str)
                ):
                    check()
                    raise BundleVerificationError(response["error"])
                if set(response) != {"schema", "nonce", "status", "verified"}:
                    raise ValueError("response fields mismatch")
                verified = response["verified"]
                if response["status"] != "verified" or not isinstance(verified, dict):
                    raise ValueError("response status mismatch")
                if (
                    not {"valid", "calls", "kind", "success"} <= verified.keys()
                    or not verified.keys()
                    <= {"valid", "calls", "kind", "success", "task_accepted"}
                    or verified["valid"] is not True
                    or type(verified["success"]) is not bool
                    or type(verified["calls"]) is not int
                    or verified["calls"] < 0
                    or not isinstance(verified["kind"], str)
                    or (
                        "task_accepted" in verified
                        and type(verified["task_accepted"]) is not bool
                    )
                ):
                    raise ValueError("invalid verification result")
            except (BundleVerificationError, TimeoutError):
                raise
            except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
                raise VerificationWorkerError("bundle worker response invalid") from exc
            check()
            return verified
        finally:
            _stop(process)


def _main():
    from space_env.industrial.workbench import BundleReadLimits, verify_mission
    from space_env.simulation.snapshot import atomic_write, canonical_json

    request_path, result_path = map(Path, sys.argv[1:])
    request = json.loads(request_path.read_text(encoding="utf-8"))
    body = {"schema": "space-env.bundle-worker/1", "nonce": request["nonce"]}
    try:
        verified = verify_mission(
            request["directory"],
            limits=BundleReadLimits.model_validate(request["limits"]),
        )
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        body.update(status="rejected", error=f"{type(exc).__name__}: {exc}"[:2000])
    else:
        body.update(status="verified", verified=verified)
    atomic_write(result_path, canonical_json(body))


if __name__ == "__main__":
    _main()
