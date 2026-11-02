"""Internal native RoboCasa worker; no model qualification or HTTP admission.

The controller supplies an already bound ledger and frozen identities. Native
execution stays in this process; the fixed policy module runs in a separate
session behind a persisted startup gate. Both inherit stream/capacity leases.
Wall/action budgets are cooperative: the outer supervisor must enforce a hard
deadline, terminate/reap its native worker, and then call reap_owned_processes
on the latest processes snapshot before releasing capacity. A SQLite record,
timeout, or orphan result alone never proves that an old process has exited.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import signal
import stat
import uuid

from .artifacts import EpisodeArtifacts, _encode
from .contract import execution_contract
from .ledger import RoboCasaLedger
from .native import NativeRoboCasa
from .policy import binding_identity
from .process import JsonPolicyProcess
from .runner import OrderedRunner, _validate_runtime
from ..evaluation_protocols import digest
from ..robotwin_execution.policy import process_identity, bind_parent_lifetime


SCHEMA = "robocasa-stream-request.v1"
RESULT_SCHEMA = "robocasa-stream-result.v1"
MAX_REQUEST = 64 * 1024**2
MAX_BINDING = 8 * 1024**2
FIELDS = {"schema", "execution_id", "plan", "seed", "stream_id", "ledger_path", "artifact_root",
          "runtime_binding", "model_binding_path", "model_sha256", "model_python", "owner_id",
          "resume", "lease_fds", "max_wall_seconds", "max_actions", "max_new_cases", "capture", "run_output"}


def reap_owned_processes(path, **kwargs):
    """Reuse the PID/start-time/boot/session and pending-gate ownership checks."""
    from ..robotwin_execution.worker import reap_owned_processes as reap
    return reap(path, **kwargs)


def _path(value, *, directory=False):
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError("An explicit canonical local path is required")
    path = Path(value)
    if (not path.is_absolute() or str(path) != value or path.resolve(strict=True) != path
            or any(item.is_symlink() for item in (path, *path.parents))):
        raise ValueError("Paths must be canonical and cannot traverse symlinks")
    mode = path.stat().st_mode
    if not (stat.S_ISDIR(mode) if directory else stat.S_ISREG(mode)):
        raise ValueError("An existing directory is required" if directory else "An existing ordinary file is required")
    return path


def _python(value):
    # Preserve the venv's argv path/sys.prefix. Only the final interpreter
    # component may be a symlink; the resolved binary is frozen by SHA256.
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError("An explicit local Python interpreter is required")
    path = Path(value)
    if (not path.is_absolute() or str(path) != value or path.parent.resolve(strict=True) != path.parent
            or any(parent.is_symlink() for parent in path.parents)):
        raise ValueError("Python interpreter parent must be canonical")
    binary = path.resolve(strict=True)
    if not stat.S_ISREG(binary.stat().st_mode) or not os.access(binary, os.X_OK):
        raise ValueError("Python must resolve to an ordinary executable binary")
    return path


def _object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("Duplicate JSON object key")
        value[key] = item
    return value


def _read(path, limit):
    with _path(str(path)).open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Worker document exceeds its size budget")
    value = json.loads(data, object_pairs_hook=_object,
                       parse_constant=lambda value: (_ for _ in ()).throw(ValueError(f"Nonfinite JSON: {value}")))
    _encode(value, limit)
    return value


def _number(value, name, low, high, *, integer=False):
    if (type(value) not in ((int,) if integer else (int, float)) or
            not low <= value <= high or not math.isfinite(value)):
        raise ValueError(f"{name} must be in [{low},{high}]")


def _sha_file(path):
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024**2), b""):
            value.update(block)
    return value.hexdigest()


def validate_request(request):
    """Validate exact request/plan/ledger/model/code bindings without launching."""
    _encode(request, MAX_REQUEST)
    if type(request) is not dict or set(request) != FIELDS or request.get("schema") != SCHEMA:
        raise ValueError("Unsupported or incomplete frozen RoboCasa request")
    for name in ("execution_id", "owner_id", "stream_id"):
        value = request[name]
        if (not isinstance(value, str) or not 1 <= len(value) <= 240
                or any(ord(char) < 32 or ord(char) == 127 for char in value)):
            raise ValueError("Invalid execution identifier")
    if type(request["resume"]) is not bool:
        raise ValueError("resume must be an explicit boolean")
    if type(request["capture"]) is not bool:
        raise ValueError("capture must be an explicit boolean")
    _number(request["seed"], "seed", 0, 2**31 - 1, integer=True)
    _number(request["max_wall_seconds"], "max_wall_seconds", 1, 86400)
    _number(request["max_actions"], "max_actions", 1, 20_000_000, integer=True)
    _number(request["max_new_cases"], "max_new_cases", 1, 2500, integer=True)
    fds = request["lease_fds"]
    if (not isinstance(fds, list) or len(fds) > 32 or any(type(fd) is not int or fd < 3 for fd in fds)
            or len(set(fds)) != len(fds)):
        raise ValueError("lease_fds must be distinct open descriptors other than stdio")
    for fd in fds:
        os.fstat(fd)
        fcntl.fcntl(fd, fcntl.F_GETFD)
    _path(request["artifact_root"], directory=True)
    run_output = _path(request["run_output"], directory=True)
    if run_output.name != request["owner_id"]:
        raise ValueError("Run output directory must belong to the exact owner/run ID")
    if _path(request["ledger_path"]).stat().st_nlink != 1:
        raise ValueError("Ledger path must not have hardlink aliases that bypass its stable lease")
    model_path = _path(request["model_binding_path"])
    model = _read(model_path, MAX_BINDING)
    python = _python(request["model_python"])
    if (not isinstance(model, dict) or model.get("schema") != "robocasa-pi05-binding.v1"
            or model.get("profile") != "robocasa-pandaomron-pi05.v1"
            or model.get("python") != str(python) or not os.access(python, os.X_OK)
            or model.get("python_executable_sha256") != _sha_file(python)
            or not isinstance(request["model_sha256"], str)
            or re.fullmatch(r"[0-9a-f]{64}", request["model_sha256"]) is None
            or binding_identity(model) != request["model_sha256"]):
        raise ValueError("Frozen model binding or Python executable differs")
    for name in ("source_root", "model_root"):
        _path(model.get(name), directory=True)
    _path(model.get("tokenizer_path"))
    contract = execution_contract(request["plan"])
    cases = [case for case in contract["cases"] if case["eval_seed"] == request["seed"]]
    if not cases:
        raise ValueError("Selected seed is absent from the frozen plan")
    runtime = request["runtime_binding"]
    if not isinstance(runtime, dict):
        raise ValueError("Frozen native runtime binding is required")
    _validate_runtime(runtime, runtime.get("sha256"), cases, contract["split"])
    for identity in runtime["identities"].values():
        for name in ("source", "robosuite_source"):
            if not isinstance(identity.get(name), dict):
                raise ValueError("Frozen native source paths are required")
            _path(identity[name].get("path"), directory=True)
        _python(identity.get("python"))
    expected_stream = "rca-" + digest([request["execution_id"], request["seed"]])
    if request["stream_id"] != expected_stream:
        raise ValueError("Stream ID differs from execution/seed")
    ledger = RoboCasaLedger(request["ledger_path"])
    context = ledger.context(request["stream_id"])
    expected = {"schema": "robocasa-ledger-binding.v1", "execution_id": request["execution_id"],
                "seed": request["seed"], "contract_sha256": contract["sha256"],
                "model_sha256": request["model_sha256"], "runtime_sha256": runtime["sha256"],
                "cases_sha256": digest(cases), "contract": {k: v for k, v in contract.items() if k != "cases"}}
    if context["binding"] != expected or context["cases"] != cases:
        raise ValueError("Ledger binding differs from the exact frozen request/plan/runtime/model")
    return ledger, context


@contextmanager
def _lock(path):
    # Never unlink or explicitly LOCK_UN: a surviving child inherits this open
    # file description and must keep excluding new workers until it exits.
    if path.parent.resolve(strict=True) != path.parent:
        raise ValueError("Worker lock parent must be canonical")
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
            raise ValueError("Worker locks must be private ordinary files")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("Another native worker or policy process still owns this stream") from exc
        yield descriptor
    finally:
        os.close(descriptor)


def _bind_root(descriptor, path, request):
    binding = {"schema": "robocasa-worker-root.v1", "stream_id": request["stream_id"],
               "artifact_root": request["artifact_root"], "ledger_path": request["ledger_path"]}
    raw = _encode(binding, 8192)
    size = os.fstat(descriptor).st_size
    if size:
        if size > 8192 or os.pread(descriptor, size, 0) != raw:
            raise ValueError("Stream artifact root is immutable or its lease binding is damaged")
        return
    offset = 0
    while offset < len(raw):
        offset += os.write(descriptor, raw[offset:])
    os.fsync(descriptor)
    parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)


def _supervisor_registry(root, registry):
    """Replace only this invocation's small ownership journal, before forking.

    Immutable snapshots remain in the stream artifact store. The fixed pointer
    lets a restarted supervisor find the latest pending gate without guessing
    which of the stream's older invocations belongs to its run.
    """
    path = root / "processes.json"
    if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
        raise ValueError("Supervisor process journal must be an ordinary owned file")
    temporary = root / (".processes-" + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(_encode(registry, 64 * 1024))
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
        descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    finally:
        temporary.unlink(missing_ok=True)


def execute(request, *, cancelled=lambda: False):
    ledger, _ = validate_request(request)
    root, stream = Path(request["artifact_root"]), request["stream_id"]
    run_output = Path(request["run_output"])
    anchor = Path(request["ledger_path"]).with_name(f".{Path(request['ledger_path']).name}.{stream}.worker.lock")
    with _lock(anchor) as anchor_fd, _lock(root / ".worker.lock") as root_fd:
        _bind_root(anchor_fd, anchor, request)
        if any((run_output / name).exists() or (run_output / name).is_symlink()
               for name in ("processes.json", "result.json")):
            raise ValueError("A fresh run output is required; prior invocation files cannot be overwritten")
        # Exclusive inherited locks establish that the previous conforming
        # native/policy owners have released their resources or exited. Never
        # kill or adopt an old process/result merely because resume was asked.
        context = ledger.context(stream)
        if context["active_attempt"] is not None:
            if not request["resume"]:
                raise ValueError("An active attempt requires explicit resume after old processes exit")
            old = context["active_attempt"]["attempt_id"]
            ledger.recover(stream, abandoned_attempt_id=old, expected_sequence=context["sequence"],
                           key=f"recover:{uuid.uuid4().hex}",
                           reason="Explicit resume holds both exclusive native/policy inherited stream leases")
        invocation = uuid.uuid4().hex
        prefix = f".worker-invocations/{invocation}"
        store = EpisodeArtifacts(root)
        processes, gates, latest = [], [], None
        worker_identity = process_identity(os.getpid())

        def persist():
            nonlocal latest
            registry = {"schema": "robotwin-owned-processes.v1", "execution_id": request["execution_id"],
                        "stream_id": stream, "owner_id": request["owner_id"], "worker_identity": worker_identity,
                        "processes": processes, "pending_gates": gates}
            reference = store.write_json(f"{prefix}/processes-{len(processes) + len(gates):06d}.json", registry)
            latest = root / reference["path"]
            _supervisor_registry(run_output, registry)

        def starting(gate):
            gates.append(gate)
            persist()

        def started(identity):
            if (identity != process_identity(identity["pid"]) or identity["pid"] == os.getpid()
                    or identity["pid"] != identity["pgrp"] or identity["pid"] != identity["session"]):
                raise RuntimeError("Policy process does not have its own verified session")
            processes.append(identity)
            persist()

        def native_factory(**kwargs):
            source = kwargs["expected_identity"]["source"]["path"]
            return NativeRoboCasa(source, **kwargs)

        def policy_factory():
            log = root / prefix / "policy.log"
            log_fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            os.close(log_fd)
            return JsonPolicyProcess([request["model_python"], "-u", "-m", "local_platform.robocasa_execution.policy",
                                      "worker", "--binding", request["model_binding_path"]], request["model_sha256"],
                                     timeout=min(120, request["max_wall_seconds"]),
                                     startup_timeout=min(300, request["max_wall_seconds"]), stderr_path=log,
                                     pass_fds=tuple(request["lease_fds"]) + (anchor_fd, root_fd),
                                     process_starting=starting, process_started=started, bind_parent=True)

        persist()
        try:
            runner = OrderedRunner(ledger, stream, root, request["runtime_binding"], native_factory=native_factory,
                                   policy_factory=policy_factory, owner_id=request["owner_id"], cancelled=cancelled,
                                   max_wall_seconds=request["max_wall_seconds"], max_actions=request["max_actions"],
                                   max_new_cases=request["max_new_cases"], capture=request["capture"])
            result = runner.run()
        finally:
            # Only this invocation's persisted policy sessions/gates are reaped.
            # The native worker itself is deliberately absent from processes.
            reap_owned_processes(latest)
        result = {"schema": RESULT_SCHEMA, "execution_id": request["execution_id"], "stream_id": stream,
                  "owner_id": request["owner_id"], "seed": request["seed"],
                  "plan_sha256": request["plan"]["sha256"], "model_sha256": request["model_sha256"],
                  "runtime_sha256": request["runtime_binding"]["sha256"], **result,
                  "process_registry": str(latest.relative_to(root)), "reference_pipeline_conformance": "NOT_VERIFIED",
                  "official_score_available": False, "budget_enforcement": "cooperative; hard deadline requires outer supervisor"}
        reference = store.write_json(f"{prefix}/result.json", result)
        result = {**result, "result_reference": reference}
        EpisodeArtifacts(run_output).write_json("result.json", result)
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", required=True, type=Path)
    parser.add_argument("--parent-pid", type=int)
    args = parser.parse_args(argv)
    stopped = False

    def stop(*_):
        nonlocal stopped
        stopped = True

    previous = {sig: signal.signal(sig, stop) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        if args.parent_pid is not None:
            bind_parent_lifetime(args.parent_pid)
        result = execute(_read(args.request, MAX_REQUEST), cancelled=lambda: stopped)
        print(json.dumps({"status": result["status"], "cursor": result["cursor"],
                          "result_reference": result["result_reference"]}), flush=True)
        return 0 if result["status"] == "completed" else 1
    except Exception as exc:
        print(json.dumps({"status": "error", "error": f"{type(exc).__name__}: {exc}"[:2048]}), flush=True)
        return 2
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


if __name__ == "__main__":
    raise SystemExit(main())
