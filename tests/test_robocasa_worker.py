"""Worker admission/ownership tests use real SQLite, locks and child processes."""
from copy import deepcopy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys

import pytest

from local_platform.evaluation_protocols import expand_plan, get_protocol
from local_platform.robocasa_execution import worker
from local_platform.robocasa_execution.artifacts import EpisodeArtifacts
from local_platform.robocasa_execution.contract import PROFILES, execution_contract
from local_platform.robocasa_execution.ledger import RoboCasaLedger
from local_platform.robocasa_execution.policy import binding_identity
from local_platform.robocasa_execution.runner import freeze_runtime


@pytest.fixture
def request_value(tmp_path):
    python = str(Path(sys.executable).resolve())
    roots = {name: tmp_path / name for name in ("artifacts", "native", "robosuite", "source", "model")}
    for path in roots.values():
        path.mkdir()
    run_output = tmp_path / "worker-1"
    run_output.mkdir()
    tokenizer = tmp_path / "tokenizer.model"
    tokenizer.write_bytes(b"fixture")
    model = {"schema": "robocasa-pi05-binding.v1", "profile": "robocasa-pandaomron-pi05.v1",
             "python": python, "python_executable_sha256": hashlib.sha256(Path(python).read_bytes()).hexdigest(),
             "source_root": str(roots["source"]), "model_root": str(roots["model"]), "tokenizer_path": str(tokenizer)}
    binding = tmp_path / "binding.json"
    binding.write_text(json.dumps(model))
    config = get_protocol(PROFILES[0])["configurations"][0]
    plan = expand_plan(PROFILES[0], configuration_ids=[config["id"]], overrides={"episodes": 1})
    contract = execution_contract(plan)
    native = {"task_id": config["task_id"], "profile": "robocasa-pandaomron-pi05.v1", "split": "pretrain",
              "horizon": config["max_steps"], "source": {"path": str(roots["native"])},
              "robosuite_source": {"path": str(roots["robosuite"])}, "python": python}
    runtime = freeze_runtime({config["task_id"]: native})
    ledger = RoboCasaLedger(tmp_path / "ledger.db")
    model_sha = binding_identity(model)
    stream = ledger.bind(execution_id="execution-1", seed=7, contract=contract,
                         model_sha256=model_sha, runtime_sha256=runtime["sha256"])
    return {"schema": worker.SCHEMA, "execution_id": "execution-1", "plan": plan, "seed": 7,
            "stream_id": stream, "ledger_path": str(ledger.path), "artifact_root": str(roots["artifacts"]),
            "runtime_binding": runtime, "model_binding_path": str(binding), "model_sha256": model_sha,
            "model_python": python, "owner_id": "worker-1", "resume": False, "lease_fds": [],
            "max_wall_seconds": 10, "max_actions": 5, "max_new_cases": 1, "capture": False,
            "run_output": str(run_output)}


def runner_stub(monkeypatch, function=None):
    seen = {}

    class Runner:
        def __init__(self, ledger, stream, root, runtime, **kwargs):
            seen.update(ledger=ledger, stream=stream, root=root, runtime=runtime, **kwargs)

        def run(self):
            if function is not None:
                return function(seen)
            return {"status": "completed", "cursor": 0, "new_cases": 0, "replayed_cases": 0, "replayed_actions": 0}

    monkeypatch.setattr(worker, "OrderedRunner", Runner)
    return seen


def next_run(request):
    value = {**request, "owner_id": request["owner_id"] + "-next"}
    output = Path(request["run_output"]).with_name(value["owner_id"])
    output.mkdir()
    value["run_output"] = str(output)
    return value


def test_exact_bound_request_and_durable_nonoverwriting_results(request_value, monkeypatch):
    seen = runner_stub(monkeypatch)
    ledger, context = worker.validate_request(request_value)
    assert context["binding"]["seed"] == 7
    first = worker.execute(request_value)
    with pytest.raises(ValueError, match="fresh run output"):
        worker.execute(request_value)
    next_output = Path(request_value["run_output"]).with_name("worker-2")
    next_output.mkdir()
    second = worker.execute({**request_value, "owner_id": "worker-2", "run_output": str(next_output)})
    assert first["result_reference"]["path"] != second["result_reference"]["path"]
    store = EpisodeArtifacts(request_value["artifact_root"])
    saved = store.read_json(first["result_reference"])
    assert saved["schema"] == worker.RESULT_SCHEMA and saved["official_score_available"] is False
    assert saved["budget_enforcement"].startswith("cooperative")
    assert seen["owner_id"] == "worker-2" and "allow_synthetic" not in seen
    process_registry = json.loads((Path(request_value["run_output"]) / "processes.json").read_text())
    assert process_registry["owner_id"] == "worker-1"
    assert json.loads((Path(request_value["run_output"]) / "result.json").read_text()) == first
    assert ledger.context(context["stream_id"])["cursor"] == 0


@pytest.mark.parametrize("field,value", [("resume", 1), ("seed", True), ("max_actions", True),
    ("capture", 1), ("run_output", "relative"),
    ("max_wall_seconds", True), ("max_wall_seconds", float("nan")), ("max_wall_seconds", 0),
    ("max_new_cases", 0), ("max_new_cases", 2501), ("lease_fds", [0]), ("lease_fds", [True]),
    ("lease_fds", [987654]), ("stream_id", "changed"), ("model_sha256", "a" * 64),
    ("command", ["arbitrary"]), ("native_factory", "arbitrary"), ("allow_synthetic", True)])
def test_strict_request_rejects_unbound_changes(request_value, field, value):
    request_value[field] = value
    with pytest.raises((ValueError, OSError)):
        worker.validate_request(request_value)


def test_descriptors_must_be_distinct_open_and_non_stdio(request_value):
    read, write = os.pipe()
    try:
        request_value["lease_fds"] = [read, write]
        worker.validate_request(request_value)
        request_value["lease_fds"] = [read, read]
        with pytest.raises(ValueError, match="distinct"):
            worker.validate_request(request_value)
    finally:
        os.close(read)
        os.close(write)


@pytest.mark.parametrize("field", ["artifact_root", "ledger_path", "model_binding_path"])
def test_symlink_paths_are_rejected(request_value, tmp_path, field):
    linked = tmp_path / "linked"
    linked.symlink_to(request_value[field])
    request_value[field] = str(linked)
    with pytest.raises(ValueError, match="canonical|symlink"):
        worker.validate_request(request_value)


def test_interpreter_keeps_venv_symlink_argv_and_checks_resolved_binary(request_value, tmp_path, monkeypatch):
    directory = tmp_path / "venv" / "bin"
    directory.mkdir(parents=True)
    interpreter = directory / "python"
    interpreter.symlink_to(Path(sys.executable).resolve())
    path = Path(request_value["model_binding_path"])
    model = json.loads(path.read_text())
    model["python"] = str(interpreter)
    path.write_text(json.dumps(model))
    request_value.update(model_python=str(interpreter), model_sha256=binding_identity(model), execution_id="venv-execution")
    request_value["stream_id"] = RoboCasaLedger(request_value["ledger_path"]).bind(
        execution_id=request_value["execution_id"], seed=7, contract=execution_contract(request_value["plan"]),
        model_sha256=request_value["model_sha256"], runtime_sha256=request_value["runtime_binding"]["sha256"])
    seen = {}

    def policy(argv, *args, **kwargs):
        seen["argv"] = argv
        return object()

    def run(values):
        values["policy_factory"]()
        return {"status": "completed", "cursor": 0}

    monkeypatch.setattr(worker, "JsonPolicyProcess", policy)
    runner_stub(monkeypatch, run)
    worker.execute(request_value)
    assert seen["argv"][0] == str(interpreter)
    replacement = tmp_path / "changed-python"
    replacement.write_bytes(b"different executable bytes")
    replacement.chmod(0o755)
    interpreter.unlink()
    interpreter.symlink_to(replacement)
    with pytest.raises(ValueError, match="binding or Python"):
        worker.validate_request(request_value)


def test_interpreter_parent_symlinks_and_database_hardlinks_are_rejected(request_value, tmp_path):
    linked = tmp_path / "bin-link"
    linked.symlink_to(Path(request_value["model_python"]).parent, target_is_directory=True)
    original = request_value["model_python"]
    request_value["model_python"] = str(linked / Path(original).name)
    with pytest.raises(ValueError, match="parent must be canonical"):
        worker.validate_request(request_value)
    request_value["model_python"] = original
    os.link(request_value["ledger_path"], tmp_path / "ledger-alias.db")
    with pytest.raises(ValueError, match="hardlink aliases"):
        worker.validate_request(request_value)


def test_contract_runtime_binding_and_model_bytes_cannot_be_replaced(request_value):
    changed = deepcopy(request_value)
    changed["plan"]["cases"][0]["task_id"] = "other"
    with pytest.raises(ValueError):
        worker.validate_request(changed)
    changed = deepcopy(request_value)
    changed["runtime_binding"]["platform_source_sha256"]["runner.py"] = "e" * 64
    with pytest.raises(ValueError, match="runtime/code"):
        worker.validate_request(changed)
    changed = deepcopy(request_value)
    changed["runtime_binding"]["identities"][next(iter(changed["runtime_binding"]["identities"]))]["source"]["path"] += "/other"
    with pytest.raises(ValueError):
        worker.validate_request(changed)
    model = Path(request_value["model_binding_path"])
    binding = json.loads(model.read_text())
    binding["python_executable_sha256"] = "f" * 64
    model.write_text(json.dumps(binding))
    with pytest.raises(ValueError, match="binding or Python"):
        worker.validate_request(request_value)


def test_resealed_model_cannot_change_an_already_bound_ledger(request_value):
    path = Path(request_value["model_binding_path"])
    model = json.loads(path.read_text())
    model["extra"] = "modified"
    path.write_text(json.dumps(model))
    request_value["model_sha256"] = binding_identity(model)
    with pytest.raises(ValueError, match="Ledger binding"):
        worker.validate_request(request_value)


def test_resume_requires_explicit_flag_and_never_adopts_orphan_results(request_value, monkeypatch):
    ledger = RoboCasaLedger(request_value["ledger_path"])
    token = ledger.begin(request_value["stream_id"], attempt_id="abandoned", owner_id="old", expected_sequence=0)
    root = Path(request_value["artifact_root"])
    (root / "orphan-result.json").write_text('{"success":true,"steps":1}')
    seen = runner_stub(monkeypatch)
    with pytest.raises(ValueError, match="explicit resume"):
        worker.execute(request_value)
    assert ledger.context(request_value["stream_id"])["active_attempt"]["token"] == token
    request_value["resume"] = True
    worker.execute(request_value)
    state = ledger.context(request_value["stream_id"])
    assert state["cursor"] == 0 and state["active_attempt"] is None
    assert ledger.attempts(request_value["stream_id"])[0]["outcome"] == "interrupted"
    assert ledger.completed(request_value["stream_id"]) == [] and seen["stream"] == request_value["stream_id"]


def test_changed_root_cannot_bypass_the_stable_ledger_lease(request_value, tmp_path, monkeypatch):
    runner_stub(monkeypatch)
    worker.execute(request_value)
    other = tmp_path / "different-artifacts"
    other.mkdir()
    request_value["artifact_root"] = str(other)
    with pytest.raises(ValueError, match="root is immutable"):
        worker.execute(request_value)


def test_real_child_inherits_locks_and_blocks_resume_until_exit(request_value, monkeypatch):
    child = None
    seen = {}
    ledger = RoboCasaLedger(request_value["ledger_path"])
    ledger.begin(request_value["stream_id"], attempt_id="abandoned", owner_id="old", expected_sequence=0)
    request_value["resume"] = True

    def run(values):
        nonlocal child
        policy = values["policy_factory"]()
        assert child is not None
        return {"status": "error", "cursor": 0}

    def policy(argv, identity, **kwargs):
        nonlocal child
        seen.update(argv=argv, identity=identity, **kwargs)
        gate_read, gate_write = os.pipe()
        try:
            metadata = os.fstat(gate_read)
            kwargs["process_starting"]({"device": metadata.st_dev, "inode": metadata.st_ino})
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                     pass_fds=kwargs["pass_fds"], start_new_session=True)
            kwargs["process_started"](worker.process_identity(child.pid))
        finally:
            os.close(gate_read)
            os.close(gate_write)
        return object()

    monkeypatch.setattr(worker, "JsonPolicyProcess", policy)
    runner_stub(monkeypatch, run)
    # Simulate an outer process losing its local handles before the child exits.
    monkeypatch.setattr(worker, "reap_owned_processes", lambda path: None)
    try:
        worker.execute(request_value)
        assert seen["bind_parent"] is True
        assert seen["argv"] == [request_value["model_python"], "-u", "-m", "local_platform.robocasa_execution.policy",
                                "worker", "--binding", request_value["model_binding_path"]]
        with pytest.raises(RuntimeError, match="still owns"):
            worker.execute(request_value)
        assert child.poll() is None
        child.terminate()
        child.wait(timeout=5)
        runner_stub(monkeypatch)
        worker.execute(next_run(request_value))
    finally:
        if child is not None and child.poll() is None:
            child.kill()
            child.wait(timeout=5)


def test_active_old_policy_prevents_recovery_and_is_not_killed(request_value, monkeypatch):
    ledger = RoboCasaLedger(request_value["ledger_path"])
    token = ledger.begin(request_value["stream_id"], attempt_id="still-running", owner_id="old", expected_sequence=0)
    request_value["resume"] = True
    lock_path = Path(request_value["artifact_root"]) / ".worker.lock"
    with lock_path.open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                 pass_fds=[lock.fileno()], start_new_session=True)
    try:
        with pytest.raises(RuntimeError, match="still owns"):
            worker.execute(request_value)
        assert child.poll() is None
        assert ledger.context(request_value["stream_id"])["active_attempt"]["token"] == token
    finally:
        child.terminate()
        child.wait(timeout=5)


def test_fixed_native_factory_and_failure_reaps_only_registered_policy(request_value, monkeypatch):
    captured, spawned = {}, []
    expected = next(iter(request_value["runtime_binding"]["identities"].values()))

    def native(source, **kwargs):
        captured.update(source=source, **kwargs)
        return object()

    def policy(argv, identity, **kwargs):
        read, write = os.pipe()
        try:
            metadata = os.fstat(read)
            kwargs["process_starting"]({"device": metadata.st_dev, "inode": metadata.st_ino})
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                     pass_fds=kwargs["pass_fds"], start_new_session=True)
            spawned.append(child)
            kwargs["process_started"](worker.process_identity(child.pid))
        finally:
            os.close(read)
            os.close(write)
        return object()

    def run(seen):
        seen["native_factory"](task_id=expected["task_id"], split="pretrain", seed=7,
                               expected_identity=expected, initialize_numpy=True)
        seen["policy_factory"]()
        raise RuntimeError("runner failed after child registration")

    monkeypatch.setattr(worker, "NativeRoboCasa", native)
    monkeypatch.setattr(worker, "JsonPolicyProcess", policy)
    runner_stub(monkeypatch, run)
    try:
        with pytest.raises(RuntimeError, match="runner failed"):
            worker.execute(request_value)
        assert captured["source"] == expected["source"]["path"] and captured["expected_identity"] == expected
        assert spawned[0].wait(timeout=5) < 0
        runner_stub(monkeypatch)
        worker.execute(next_run(request_value))
    finally:
        for child in spawned:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)


def test_constructor_crash_gap_reaps_pending_gate_child_but_not_unrelated_process(request_value, monkeypatch):
    spawned = []
    unrelated = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)

    def policy(argv, identity, **kwargs):
        read, write = os.pipe()
        try:
            metadata = os.fstat(read)
            kwargs["process_starting"]({"device": metadata.st_dev, "inode": metadata.st_ino})
            spawned.append(subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                           pass_fds=(*kwargs["pass_fds"], read), start_new_session=True))
            raise RuntimeError("crash before process registration")
        finally:
            os.close(read)
            os.close(write)

    def run(seen):
        seen["policy_factory"]()

    monkeypatch.setattr(worker, "JsonPolicyProcess", policy)
    runner_stub(monkeypatch, run)
    try:
        with pytest.raises(RuntimeError, match="before process registration"):
            worker.execute(request_value)
        assert spawned[0].wait(timeout=5) < 0
        assert unrelated.poll() is None
        runner_stub(monkeypatch)
        worker.execute(next_run(request_value))
    finally:
        for child in [*spawned, unrelated]:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)


def test_strict_bounded_cli_json_and_no_unknown_factory(request_value, tmp_path):
    path = tmp_path / "request.json"
    path.write_text('{"schema":"one","schema":"two"}')
    with pytest.raises(ValueError, match="Duplicate"):
        worker._read(path, worker.MAX_REQUEST)
    path.write_text('{"x":NaN}')
    with pytest.raises(ValueError, match="Nonfinite"):
        worker._read(path, worker.MAX_REQUEST)
    path.write_text('{"x":"long"}')
    with pytest.raises(ValueError, match="size budget"):
        worker._read(path, 2)
    request_value["factory"] = "arbitrary"
    path.write_text(json.dumps(request_value))
    result = subprocess.run([sys.executable, "-m", "local_platform.robocasa_execution.worker", "--request", str(path)],
                            text=True, capture_output=True, timeout=15)
    assert result.returncode == 2 and json.loads(result.stdout)["status"] == "error"


def test_cli_signals_become_cooperative_cancellation(request_value, tmp_path, monkeypatch, capsys):
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request_value))
    original = signal.getsignal(signal.SIGTERM)

    def execute(request, *, cancelled):
        assert not cancelled()
        os.kill(os.getpid(), signal.SIGTERM)
        assert cancelled()
        return {"status": "cancelled", "cursor": 0, "result_reference": {}}

    monkeypatch.setattr(worker, "execute", execute)
    assert worker.main(["--request", str(path)]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "cancelled"
    assert signal.getsignal(signal.SIGTERM) == original


def test_imports_leave_native_and_ml_engines_unloaded():
    subprocess.run([sys.executable, "-c", "import sys; import local_platform.robocasa_execution.worker; "
                    "assert not {'torch','jax','robocasa','robosuite','sapien','mujoco','gymnasium'} & set(sys.modules)"],
                   check=True, timeout=15)
