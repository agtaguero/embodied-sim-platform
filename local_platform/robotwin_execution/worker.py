"""One frozen RoboTwin configuration/seed stream in a dedicated native process.

The supervisor owns capacity and reaps every process before releasing it. This
worker never changes frozen plans, grants model admission, or retries a scored
failure. Simulation and model inference use different Python processes.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import signal
import sqlite3
import time

from .ledger import RoboTwinAdmissionLedger
from .native import NativeRoboTwin
from .policy import JsonPolicyProcess, binding_identity, process_identity, bind_parent_lifetime
from .probe import runtime_identity
from .runner import run_candidate, recover_finished_candidate

SCHEMA = "robotwin-configuration-request.v1"
RESULT_SCHEMA = "robotwin-configuration-result.v1"
MAX_DOCUMENT = 8 * 1024**2


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _digest(value):
    return hashlib.sha256(_json(value)).hexdigest()


def _path(value, *, directory=False):
    if not isinstance(value, str) or not value:
        raise ValueError("Explicit canonical absolute path required")
    path = Path(value)
    if not path.is_absolute() or path.resolve() != path or path.is_symlink():
        raise ValueError("Path must be canonical and may not traverse symlinks")
    if directory and not path.is_dir():
        raise ValueError("Private output directory must already exist")
    return path


def _read(path, limit=MAX_DOCUMENT):
    path = _path(str(path))
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Private document exceeds its size budget")
    return json.loads(raw, parse_constant=lambda x: (_ for _ in ()).throw(ValueError(x)))


def _atomic(path, value):
    raw = _json(value)
    if len(raw) > MAX_DOCUMENT:
        raise ValueError("Worker result exceeds its size budget")
    temp = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        with temp.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        with contextlib.suppress(FileNotFoundError):
            temp.unlink()


def _number(value, label, low, high, *, integer=False):
    if (type(value) not in ((int,) if integer else (int, float)) or
            not math.isfinite(value) or not low <= value <= high):
        raise ValueError(f"{label} must be in [{low},{high}]")
    return value


def validate_request(request):
    required = {"schema", "run_id", "plan_path", "plan_sha256", "configuration_id", "eval_seed",
                "requested_slots", "ledger_path", "stream_id", "runtime_identity", "model_binding_path",
                "model_sha256", "model_python", "output_root", "run_output", "max_candidates",
                "max_wall_seconds", "candidate_wall_seconds", "capture", "resume", "lease_fds"}
    if (not isinstance(request, dict) or not required.issubset(request) or
            set(request) - required - {"invocation_wall_seconds"} or request["schema"] != SCHEMA):
        raise ValueError("Unsupported or incomplete frozen configuration request")
    for key in ("run_id", "stream_id", "configuration_id"):
        if not isinstance(request[key], str) or not 1 <= len(request[key]) <= 240:
            raise ValueError("Invalid frozen execution identifier")
    for key in ("capture", "resume"):
        if type(request[key]) is not bool:
            raise ValueError(f"{key} must be explicit boolean")
    _number(request["requested_slots"], "requested_slots", 1, 100, integer=True)
    _number(request["max_candidates"], "max_candidates", 1, 100000, integer=True)
    _number(request["max_wall_seconds"], "max_wall_seconds", 1, 30 * 86400)
    _number(request["candidate_wall_seconds"], "candidate_wall_seconds", 1, 7200)
    _number(request.get("invocation_wall_seconds", 7200), "invocation_wall_seconds", 1, 7200)
    root = _path(request["output_root"], directory=True)
    run_output = _path(request["run_output"], directory=True)
    if root == run_output or root.name != request["stream_id"] or run_output.name != request["run_id"]:
        raise ValueError("Stable stream artifacts and private run output require separate bound directories")
    database = _path(request["ledger_path"])
    if not database.is_file():
        raise ValueError("An already bound admission ledger is required")
    from ..evaluation_protocols.planning import verify_plan
    plan = _read(request["plan_path"], 64 * 1024**2)
    verify_plan(plan)
    if plan["sha256"] != request["plan_sha256"] or plan["protocol"]["id"] != "robotwin-easy-hard.v2":
        raise ValueError("Frozen RoboTwin v2 plan identity differs")
    config = next((item for item in plan["configurations"] if item["id"] == request["configuration_id"]), None)
    if config is None or request["eval_seed"] not in config["eval_seeds"]:
        raise ValueError("Configuration/eval seed is absent from the frozen plan")
    cases = [item for item in plan["cases"] if item["configuration_id"] == config["id"]
             and item["eval_seed"] == request["eval_seed"]]
    if ([item["scenario"]["slot_index"] for item in cases] != list(range(request["requested_slots"])) or
            config["episodes"] != request["requested_slots"]):
        raise ValueError("Requested slots must exactly match the frozen selected prefix")
    identity = request["runtime_identity"]
    if (identity.get("task_id") != config["task_id"] or
            identity.get("difficulty") != config["groups"]["difficulty"] or
            identity.get("protocol_sha256") != plan["protocol"]["sha256"] or
            identity.get("step_lim") != config["max_steps"]):
        raise ValueError("Native task, split or horizon differs from the frozen plan")
    binding = _read(request["model_binding_path"])
    python = Path(request["model_python"])
    if (not python.is_absolute() or python.parent.resolve() / python.name != python or
            binding.get("python") != str(python) or not python.is_file() or
            binding.get("python_executable_sha256") != hashlib.sha256(python.read_bytes()).hexdigest() or
            binding_identity(binding) != request["model_sha256"]):
        raise ValueError("Model binding or frozen Python executable differs")
    fds = request["lease_fds"]
    if not isinstance(fds, list) or any(type(fd) is not int or fd < 3 for fd in fds):
        raise ValueError("Execution capacity descriptors must be explicit")
    for fd in fds:
        os.fstat(fd)
    return plan, config, binding


class ConfigurationBudget:
    """Reserve each attempt durably; a crash charges its full wall reservation.

    Normal completion refunds unused wall time. Interrupted reservations never
    get refunded on restart, so a killed worker cannot reset either budget.
    """
    def __init__(self, request):
        self.path, self.stream = request["ledger_path"], request["stream_id"]
        self.limit = {key: request[key] for key in
                      ("plan_sha256", "requested_slots", "max_candidates", "max_wall_seconds", "candidate_wall_seconds")}
        with sqlite3.connect(self.path, timeout=30) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS robotwin_configuration_budgets "
                       "(stream_id TEXT PRIMARY KEY,binding TEXT NOT NULL,attempts INTEGER NOT NULL,seconds REAL NOT NULL)")
            db.execute("INSERT OR IGNORE INTO robotwin_configuration_budgets VALUES(?,?,0,0)",
                       (self.stream, _json(self.limit).decode()))
            old = json.loads(db.execute("SELECT binding FROM robotwin_configuration_budgets WHERE stream_id=?", (self.stream,)).fetchone()[0])
            ceilings = {"max_candidates", "max_wall_seconds"}
            if (any(old[key] != value for key, value in self.limit.items() if key not in ceilings) or
                    any(self.limit[key] < old[key] for key in ceilings) or
                    (old != self.limit and not request["resume"])):
                raise ValueError("Plan is immutable; only explicit resume may increase cumulative budget ceilings")
            db.execute("UPDATE robotwin_configuration_budgets SET binding=? WHERE stream_id=?",
                       (_json(self.limit).decode(), self.stream))

    def state(self):
        with sqlite3.connect(self.path, timeout=30) as db:
            attempts, seconds = db.execute("SELECT attempts,seconds FROM robotwin_configuration_budgets WHERE stream_id=?",
                                          (self.stream,)).fetchone()
        return {**self.limit, "used_candidates": attempts, "charged_wall_seconds": seconds,
                "crashed_attempt_wall_accounting": "full_reserved_candidate_budget"}

    def reserve(self, cap=7200):
        with sqlite3.connect(self.path, timeout=30) as db:
            db.execute("BEGIN IMMEDIATE")
            attempts, seconds = db.execute("SELECT attempts,seconds FROM robotwin_configuration_budgets WHERE stream_id=?", (self.stream,)).fetchone()
            remaining = self.limit["max_wall_seconds"] - seconds
            if attempts >= self.limit["max_candidates"] or remaining < 1:
                return None
            if cap < 1:
                return None
            reservation = min(remaining, self.limit["candidate_wall_seconds"], cap)
            db.execute("UPDATE robotwin_configuration_budgets SET attempts=attempts+1,seconds=seconds+? WHERE stream_id=?", (reservation, self.stream))
            return reservation

    def settle(self, reserved, elapsed):
        with sqlite3.connect(self.path, timeout=30) as db:
            db.execute("UPDATE robotwin_configuration_budgets SET seconds=MAX(0,seconds+?) WHERE stream_id=?",
                       (elapsed - reserved, self.stream))


def _live_group(identity):
    if identity["boot_id"] != Path("/proc/sys/kernel/random/boot_id").read_text().strip():
        return []
    try:
        current = process_identity(identity["pid"])
    except FileNotFoundError:
        current = None
    if current is not None and current != identity:
        raise RuntimeError("Recorded worker PID has been reused; refusing to signal it")
    members = []
    for path in Path("/proc").iterdir():
        if not path.name.isdigit():
            continue
        try:
            raw = (path / "stat").read_text()
            fields = raw[raw.rfind(")") + 2:].split()
            if int(fields[2]) == identity["pgrp"] and fields[0] != "Z":
                if int(fields[3]) != identity["session"] or int(fields[19]) < identity["start_ticks"]:
                    raise RuntimeError("Worker group no longer matches its recorded process identity")
                members.append(int(path.name))
        except (FileNotFoundError, ProcessLookupError):
            pass
    return members


def reap_owned_processes(path, *, timeout=5):
    """After outer termination, reap recorded worker and model groups.

    A pending gate is persisted before fork, closing the Popen-to-registration
    crash gap. Its unique pipe inode identifies an unregistered child. The
    supervisor must first stop/reap its Popen outer process/group.
    """
    path = Path(path)
    if not path.exists():
        return {"reaped": True, "registered": False}
    registry = _read(path, 64 * 1024)
    if registry.get("schema") != "robotwin-owned-processes.v1":
        raise ValueError("Invalid owned process registry")
    groups = registry["processes"]
    gates = {(item["device"], item["inode"]) for item in registry.get("pending_gates", [])}
    if gates:
        for process in Path("/proc").iterdir():
            if not process.name.isdigit():
                continue
            try:
                identity = process_identity(int(process.name))
                if identity in groups:
                    continue
                for fd in (process / "fd").iterdir():
                    try:
                        stat = fd.stat()
                    except FileNotFoundError:
                        continue
                    if (stat.st_dev, stat.st_ino) in gates:
                        if identity["pid"] == identity["pgrp"] == identity["session"]:
                            groups.append(identity)
                        else:
                            # A fork caught before setsid still belongs to the
                            # already-owned outer group and will be reaped there.
                            if not any(item["pgrp"] == identity["pgrp"] for item in groups):
                                raise RuntimeError("Pending child left its owned supervisor group")
                        break
            except (FileNotFoundError, ProcessLookupError, PermissionError):
                continue
    if any(item["pid"] != item["pgrp"] or item["pgrp"] != item["session"] for item in groups):
        raise ValueError("Every registered worker must own a separate process session")
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for identity in groups:
            if _live_group(identity):
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(identity["pgrp"], sig)
        deadline = time.monotonic() + min(timeout, 1 if sig == signal.SIGTERM else timeout)
        while any(_live_group(item) for item in groups) and time.monotonic() < deadline:
            time.sleep(.02)
    if any(_live_group(item) for item in groups):
        raise RuntimeError("Owned RoboTwin process group still lives; capacity cannot be released")
    return {"reaped": True, "registered": True}


def execute(request, *, cancelled=lambda: False):
    invocation_started = time.monotonic()
    plan, config, binding = validate_request(request)
    deadline = invocation_started + request.get("invocation_wall_seconds", min(7200, request["max_wall_seconds"]))
    root, run_output = Path(request["output_root"]), Path(request["run_output"])
    with (root / ".worker.lock").open("a+b") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("Another worker/model still owns this configuration stream") from exc
        ledger = RoboTwinAdmissionLedger(request["ledger_path"])
        stream = request["stream_id"]
        state = ledger.state(stream)
        expected = {"configuration_id": config["id"], "eval_seed": request["eval_seed"],
                    "protocol_sha256": plan["protocol"]["sha256"], "configuration_sha256": config["sha256"],
                    "model_sha256": request["model_sha256"], "runtime_sha256": _digest(request["runtime_identity"]),
                    "max_steps": config["max_steps"], "slots": 100}
        if any(state["binding"].get(key) != value for key, value in expected.items()):
            raise ValueError("Admission stream differs from frozen request/plan/runtime/model")
        budget = ConfigurationBudget(request)
        # The exclusive inherited stream lock proves old model/native owners
        # exited. Recovery precedes any administrative interruption or replay.
        recovered = recover_finished_candidate(ledger, stream, root)
        state = ledger.state(stream)
        if state["status"] == "running" and request["resume"]:
            state = ledger.interrupt(stream, key=request["run_id"] + ":interrupt")
        if state["status"] in {"halted", "cancelled"} and request["resume"]:
            state = ledger.resume(stream, key=request["run_id"] + ":resume")
        processes, gates = [process_identity(os.getpid())], []
        registry = run_output / "processes.json"

        def persist_processes():
            _atomic(registry, {"schema": "robotwin-owned-processes.v1", "run_id": request["run_id"],
                               "stream_id": stream, "processes": processes, "pending_gates": gates})

        def record_gate(gate):
            gates.append(gate)
            persist_processes()

        def record_process(identity):
            processes.append(identity)
            persist_processes()

        persist_processes()
        policy = None
        status = "halted"
        try:
            while state["completed_slots"] < request["requested_slots"] and state["status"] == "ready":
                if cancelled():
                    status = "cancelled"
                    break
                reserved = budget.reserve(deadline - time.monotonic())
                if reserved is None:
                    status = "budget_exhausted"
                    break
                started = time.monotonic()
                try:
                    if policy is None:
                        actual = runtime_identity(request["runtime_identity"]["source_path"], config["task_id"], config["groups"]["difficulty"])
                        if actual != request["runtime_identity"]:
                            raise ValueError("Runtime installation changed since plan binding")
                        command = [request["model_python"], "-u", "-m", "local_platform.robotwin_execution.policy",
                                   "worker", "--binding", request["model_binding_path"]]
                        policy = JsonPolicyProcess(command, request["model_sha256"], stderr_path=run_output / "policy.log",
                            timeout=min(120, reserved), startup_timeout=min(300, reserved),
                            pass_fds=tuple(request["lease_fds"]) + (lock.fileno(),), process_started=record_process,
                            process_starting=record_gate, bind_parent=True)
                    native = NativeRoboTwin(request["runtime_identity"]["source_path"], config["task_id"], config["groups"]["difficulty"])
                    remaining = reserved - (time.monotonic() - started)
                    if remaining < 1:
                        native.close()
                        status = "budget_exhausted"
                        break
                    result = run_candidate(ledger, stream, native, policy, root,
                                           cancelled=lambda: cancelled() or time.monotonic() >= deadline,
                                           max_wall_seconds=min(7200, remaining), capture=request["capture"],
                                           outer_run_id=request["run_id"])
                    state = result["state"]
                finally:
                    budget.settle(reserved, time.monotonic() - started)
            if state["completed_slots"] >= request["requested_slots"] and state["status"] in {"ready", "complete"}:
                status = "completed"
            elif state["status"] == "cancelled":
                status = "budget_exhausted" if time.monotonic() >= deadline else "cancelled"
        finally:
            if policy is not None:
                policy.close()
        slots = ledger.slots(stream)
        return {"schema": RESULT_SCHEMA, **{key: request[key] for key in
                ("run_id", "plan_sha256", "stream_id", "configuration_id", "eval_seed", "requested_slots", "model_sha256")},
                "runtime_sha256": expected["runtime_sha256"], "execution_status": status,
                "official_denominator": 100, "official_score_available": False,
                "state": ledger.state(stream), "slots": slots, "budget": budget.state(),
                "recovered_candidate": recovered is not None,
                "summary": {"completed_slots": len(slots), "successes": sum(row["success"] for row in slots),
                            "missing_official_slots": 100 - len(slots)},
                "reference_pipeline_conformance": "NOT_VERIFIED"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--parent-pid", type=int)
    args = parser.parse_args(argv)
    if args.parent_pid is not None:
        bind_parent_lifetime(args.parent_pid)
    request = _read(args.request)
    stopped = False

    def stop(*_):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    result = execute(request, cancelled=lambda: stopped)
    _atomic(Path(request["run_output"]) / "result.json", result)
    print(json.dumps({"execution_status": result["execution_status"], "completed_slots": len(result["slots"])}), flush=True)
    return 0 if result["execution_status"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
