"""Native subprocess replay plus real-process cancellation/protocol controls."""

import json
import os
import subprocess
import sys
from pathlib import Path
from threading import Event, Thread

import pytest

from space_env.industrial import bundle_worker as worker
from space_env.industrial import workbench


@pytest.fixture(scope="module")
def bundle(tmp_path_factory):
    directory = tmp_path_factory.mktemp("worker-bundle") / "mission"
    workbench.save_mission(workbench.run_mission({"max_calls": 1}), directory)
    return directory


def launch_stub(monkeypatch, body):
    launches = []

    def start(request, result):
        code = (
            "import json,sys,time; from pathlib import Path; "
            "request=json.loads(Path(sys.argv[1]).read_text()); "
            "result=Path(sys.argv[2]); " + body
        )
        process = subprocess.Popen(
            [sys.executable, "-c", code, str(request), str(result)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=(os.name == "posix"),
        )
        launches.append((process, request.parent))
        return process

    monkeypatch.setattr(worker, "_start", start)
    return launches


def cleaned(launches):
    assert len(launches) == 1
    process, temporary = launches[0]
    assert process.poll() is not None
    assert not temporary.exists()


def test_native_worker_matches_synchronous_result_without_modifying_input(bundle):
    original = {p.name: p.read_bytes() for p in bundle.iterdir()}
    expected = workbench.verify_mission(bundle)
    assert worker.verify_mission_isolated(bundle, timeout_sec=60) == expected
    # A failed mission can be a valid replay/RL record; do not mistake it for
    # a worker error or label it a successful mission.
    assert expected["valid"] and not expected["success"]
    assert {p.name: p.read_bytes() for p in bundle.iterdir()} == original


def test_native_worker_applies_read_limits(bundle):
    with pytest.raises(worker.BundleVerificationError, match="limit"):
        worker.verify_mission_isolated(
            bundle, timeout_sec=60, limits=workbench.BundleReadLimits(max_total_bytes=1)
        )


def test_native_missing_bundle_rejected(tmp_path):
    with pytest.raises(worker.BundleVerificationError):
        worker.verify_mission_isolated(tmp_path / "absent", timeout_sec=60)


@pytest.mark.parametrize(
    "timeout", [0, -1, True, "1", None, float("nan"), float("inf")]
)
def test_invalid_timeout_never_spawns(monkeypatch, timeout):
    monkeypatch.setattr(worker, "_start", lambda *a: pytest.fail("spawned"))
    with pytest.raises(ValueError, match="timeout"):
        worker.verify_mission_isolated("unused", timeout_sec=timeout)


def test_precancelled_never_spawns(monkeypatch):
    monkeypatch.setattr(worker, "_start", lambda *a: pytest.fail("spawned"))
    cancelled = Event()
    cancelled.set()
    with pytest.raises(worker.VerificationCancelled):
        worker.verify_mission_isolated("unused", cancel_event=cancelled)


def test_argument_types_never_spawn(monkeypatch):
    monkeypatch.setattr(worker, "_start", lambda *a: pytest.fail("spawned"))
    with pytest.raises(TypeError):
        worker.verify_mission_isolated("unused", limits={})
    with pytest.raises(TypeError):
        worker.verify_mission_isolated("unused", cancel_event=lambda: False)


def test_deadline_kills_and_reaps_even_if_result_already_written(monkeypatch):
    launches = launch_stub(monkeypatch, "result.write_text('{}'); time.sleep(30)")
    with pytest.raises(TimeoutError):
        worker.verify_mission_isolated("unused", timeout_sec=0.3)
    cleaned(launches)


def test_inflight_cancel_kills_and_reaps(monkeypatch):
    launches = launch_stub(monkeypatch, "time.sleep(30)")
    actual = worker._start
    started, cancelled = Event(), Event()

    def start(*args):
        process = actual(*args)
        started.set()
        return process

    monkeypatch.setattr(worker, "_start", start)

    def cancel():
        assert started.wait(5)
        cancelled.set()

    thread = Thread(target=cancel)
    thread.start()
    try:
        with pytest.raises(worker.VerificationCancelled):
            worker.verify_mission_isolated(
                "unused", cancel_event=cancelled, timeout_sec=10
            )
    finally:
        thread.join(timeout=5)
    assert not thread.is_alive()
    cleaned(launches)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux /proc process-state witness")
def test_deadline_stops_descendant_in_owned_process_group(monkeypatch, tmp_path):
    import time

    witness = tmp_path / "descendant.pid"
    launches = launch_stub(
        monkeypatch,
        "import subprocess; "
        "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)']); "
        f"Path({str(witness)!r}).write_text(str(child.pid)); time.sleep(30)",
    )
    with pytest.raises(TimeoutError):
        worker.verify_mission_isolated("unused", timeout_sec=1)
    cleaned(launches)
    pid = int(witness.read_text())
    state = Path(f"/proc/{pid}/stat")
    until = time.monotonic() + 2
    while state.exists():
        try:
            stopped = state.read_text().rsplit(")", 1)[1].split()[0] in {"Z", "X"}
        except FileNotFoundError:
            break
        if stopped:
            break
        assert time.monotonic() < until, "descendant remained alive after timeout"
        time.sleep(0.01)


@pytest.mark.parametrize(
    "body",
    [
        "sys.exit(7)",
        "pass",
        "result.write_text('broken')",
        "result.write_text('[' * 5000 + '0' + ']' * 5000)",
        "result.write_text('x' * 17000)",
        "result.write_text(json.dumps({'schema':'space-env.bundle-worker/1','nonce':'wrong'}))",
        "result.write_text(json.dumps({'schema':'other','nonce':request['nonce']}))",
        "result.write_text(json.dumps({'schema':'space-env.bundle-worker/1','nonce':request['nonce'],'status':'verified','verified':{'valid':True}}))",
    ],
)
def test_worker_failure_is_never_success(monkeypatch, body):
    launches = launch_stub(monkeypatch, body)
    with pytest.raises(worker.VerificationWorkerError):
        worker.verify_mission_isolated("unused", timeout_sec=10)
    cleaned(launches)


def test_optional_task_acceptance_survives_protocol(monkeypatch):
    launches = launch_stub(
        monkeypatch,
        "result.write_text(json.dumps({'schema':'space-env.bundle-worker/1','nonce':request['nonce'],'status':'verified','verified':{'valid':True,'calls':1,'kind':'native_campaign','success':False,'task_accepted':False}}))",
    )
    result = worker.verify_mission_isolated("unused", timeout_sec=10)
    assert result["task_accepted"] is False
    cleaned(launches)


def test_cli_selects_worker(monkeypatch, capsys):
    def verify(path, *, timeout_sec, limits):
        assert path == Path("bundle") and timeout_sec == 12
        assert limits == workbench.BundleReadLimits()
        return {"valid": True}

    monkeypatch.setattr(worker, "verify_mission_isolated", verify)
    monkeypatch.setattr(
        sys, "argv", ["workbench", "verify", "bundle", "--timeout-sec", "12"]
    )
    workbench.main()
    assert json.loads(capsys.readouterr().out) == {"valid": True}
