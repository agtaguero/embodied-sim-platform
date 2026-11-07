#!/usr/bin/env python3
"""Run the pinned, unmodified OpenPI LIBERO evaluator with an observation ledger.

No platform policy clipping, per-episode policy reset, or replacement evaluation
loop is used. A fresh official policy server runs each complete 500-case suite.
Only video publication and passive environment/log observers are wrapped.
"""
import argparse
import hashlib
import importlib.util
import inspect
import json
import logging
import os
from pathlib import Path
import runpy
import shutil
import signal
import socket
import subprocess
import sys
import time
from urllib.request import urlopen

OPENPI_REVISION = "215abfb217dbac7d5f1273282331b9b1866c0479"
LIBERO_REVISION = "f78abd68ee283de9f9be3c8f7e2a9ad60246e95c"
SUITES = {"libero_spatial": (220, 98.8), "libero_object": (280, 98.2),
          "libero_goal": (300, 98.0), "libero_10": (520, 92.4)}
RESULTS_URL = "https://github.com/Physical-Intelligence/openpi/blob/" + OPENPI_REVISION + "/examples/libero/README.md#results"


def sha256(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024**2), b""):
            result.update(block)
    return result.hexdigest()


def atomic_json(path, value):
    path = Path(path)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    temp.replace(path)


def summarize(rows, suite, complete=False):
    expected = {(task, episode) for task in range(10) for episode in range(50)}
    identities = [(row["task_index"], row["episode_index"]) for row in rows]
    if len(set(identities)) != len(rows) or not set(identities).issubset(expected):
        raise ValueError("Duplicate or out-of-range official case")
    if complete and set(identities) != expected:
        raise ValueError("An official suite must contain all 500 cases")
    for row in rows:
        if row["suite"] != suite or type(row["success"]) is not bool:
            raise ValueError("Invalid suite or success value")
        if row["init_state_index"] != row["episode_index"]:
            raise ValueError("Official initial-state ordering differs")
        if row["warmup_steps"] != 10 or row["max_steps"] != SUITES[suite][0]:
            raise ValueError("Official warmup or horizon differs")
    successes = sum(row["success"] for row in rows)
    errors = sum(bool(row["errors"]) for row in rows)
    rate = successes / len(rows) * 100 if rows else None
    return {"suite": suite, "completed": len(rows), "expected": 500,
            "successes": successes, "execution_errors": errors, "success_rate_percent": rate,
            "official_reference_percent": SUITES[suite][1],
            "difference_percentage_points": rate - SUITES[suite][1] if complete else None,
            "complete": complete, "comparable": complete and not errors,
            "tasks": [{"task_index": task,
                       "completed": sum(row["task_index"] == task for row in rows),
                       "successes": sum(row["task_index"] == task and row["success"] for row in rows)}
                      for task in range(10)]}


def verify_sources(root):
    source = root / ".runtimes/sources/openpi-source"
    libero = root / ".runtimes/sources/libero-pi05-official-source"
    for directory, revision in ((source, OPENPI_REVISION), (libero, LIBERO_REVISION)):
        actual = subprocess.check_output(["git", "-C", str(directory), "rev-parse", "HEAD"], text=True).strip()
        if actual != revision:
            raise ValueError("Unexpected source revision: " + str(directory))
        if subprocess.check_output(["git", "-C", str(directory), "diff", "HEAD", "--"], text=True):
            raise ValueError("Modified upstream source: " + str(directory))
    spec = json.loads((root / "config/runtime-specs/policy-pi05/source.json").read_text())
    for name, expected in spec["files_sha256"].items():
        if sha256(source / name) != expected:
            raise ValueError("Frozen OpenPI source differs: " + name)
    return source, libero


def run_suite(args):
    import numpy as np

    root, output = args.platform_root.resolve(), args.output.resolve()
    source, _ = verify_sources(root)
    output.mkdir(parents=True, exist_ok=True)
    ledger = output / "episodes.jsonl"
    if ledger.exists():
        raise ValueError("Refusing to overwrite or skip a partial suite; preserve continuous RNG")
    spec = importlib.util.spec_from_file_location("pinned_openpi_libero_eval", source / "examples/libero/main.py")
    upstream = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = upstream
    spec.loader.exec_module(upstream)
    rows, caught, environments = [], [], []
    actual_get_env, actual_write = upstream._get_libero_env, upstream.imageio.mimwrite
    started = time.time()

    class Errors(logging.Handler):
        def emit(self, record):
            if record.getMessage().startswith("Caught exception:"):
                caught.append(record.getMessage())

    class ObservedEnv:
        def __init__(self, env):
            self.env = env
            self.steps = 0
            self.reference_sha256 = None
            self.action_digest = hashlib.sha256()

        def __getattr__(self, name):
            return getattr(self.env, name)

        def reset(self, *values, **kwargs):
            self.steps = 0
            self.action_digest = hashlib.sha256()
            caught.clear()
            return self.env.reset(*values, **kwargs)

        def set_init_state(self, state):
            self.reference_sha256 = hashlib.sha256(np.asarray(state, dtype="<f8").tobytes()).hexdigest()
            return self.env.set_init_state(state)

        def step(self, action):
            result = self.env.step(action)
            self.action_digest.update(np.asarray(action, dtype="<f8").tobytes())
            self.steps += 1
            return result

    def get_env(task, resolution, seed):
        if resolution != 256 or seed != 7:
            raise ValueError("Official environment parameters differ")
        env, description = actual_get_env(task, resolution, seed)
        observed = ObservedEnv(env)
        environments.append(observed)
        return observed, description

    def publish_video(_path, images, fps):
        state = inspect.currentframe().f_back.f_locals
        if state.get("args") is not official_args:
            raise ValueError("Unexpected video publisher caller")
        total = state["total_successes"]
        previous = sum(row["success"] for row in rows)
        if state["total_episodes"] != len(rows) + 1 or total - previous not in (0, 1):
            raise ValueError("Official counters are inconsistent")
        env = state["env"]
        row = {"suite": args.suite, "task_index": state["task_id"],
               "task_name": state["task"].name, "instruction": state["task_description"],
               "episode_index": state["episode_idx"], "init_state_index": state["episode_idx"],
               "initial_state_sha256": env.reference_sha256, "success": bool(total - previous),
               "native_done": bool(state["done"]), "errors": list(caught),
               "warmup_steps": 10, "max_steps": state["max_steps"],
               "executed_native_steps": env.steps, "actions_sha256": env.action_digest.hexdigest(),
               "elapsed_suite_seconds": round(time.time() - started, 3)}
        same_outcome = sum(item["success"] == row["success"] for item in rows)
        if same_outcome < (1 if row["success"] else 2):
            filename = "task-%02d-state-%02d-%s.mp4" % (row["task_index"], row["episode_index"], "success" if row["success"] else "failure")
            if images:
                actual_write(output / filename, images, fps=fps)
                row["sample_video"] = filename
        rows.append(row)
        summary = summarize(rows, args.suite)
        with ledger.open("a") as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        atomic_json(output / "progress.json", summary)
        if len(rows) % 50 == 0:
            print(json.dumps({"suite": args.suite, "completed": len(rows), "successes": total}), flush=True)
        if caught:
            raise RuntimeError("Official loop caught an execution error; stop rather than waste remaining cases: " + caught[-1])

    official_args = upstream.Args(host="127.0.0.1", port=args.port, task_suite_name=args.suite,
                                  seed=7, num_trials_per_task=50, num_steps_wait=10, replan_steps=5,
                                  resize_size=224, video_out_path=str(output))
    handler = Errors()
    logging.getLogger().addHandler(handler)
    upstream._get_libero_env, upstream.imageio.mimwrite = get_env, publish_video
    try:
        upstream.eval_libero(official_args)
        atomic_json(output / "result.json", summarize(rows, args.suite, complete=True))
    except BaseException as error:
        atomic_json(output / "aborted.json", {"error": str(error), "completed": len(rows), "type": type(error).__name__})
        raise
    finally:
        upstream._get_libero_env, upstream.imageio.mimwrite = actual_get_env, actual_write
        logging.getLogger().removeHandler(handler)
        for env in environments:
            env.close()


def terminate(process):
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        process.wait(timeout=10)
        return
    try:
        process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=10)


def run_server(args):
    """Use official CLI and policy, restricting only the transport bind address."""
    root = args.platform_root.resolve()
    source, _ = verify_sources(root)
    from openpi.serving import websocket_policy_server
    original = websocket_policy_server.WebsocketPolicyServer.__init__

    def localhost(self, *values, **kwargs):
        kwargs["host"] = "127.0.0.1"
        original(self, *values, **kwargs)

    websocket_policy_server.WebsocketPolicyServer.__init__ = localhost
    sys.argv = [str(source / "scripts/serve_policy.py"), "--port", str(args.port),
                "policy:checkpoint", "--policy.config", "pi05_libero",
                "--policy.dir", str(root / ".models/pi05-libero")]
    runpy.run_path(sys.argv[0], run_name="__main__")


def campaign(args):
    root, output = args.platform_root.resolve(), args.output.resolve()
    source, libero = verify_sources(root)
    if output.exists() and (output / "campaign.json").exists():
        raise ValueError("Use a new campaign directory; never overwrite an official evaluation")
    output.mkdir(parents=True, exist_ok=True)
    weights_path = args.weights_report or output.parent / "weights-verified.json"
    weights = json.loads(weights_path.read_text())
    if (weights.get("status") != "passed" or not weights.get("checkpoint_match")
            or Path(weights["model_root"]).resolve() != root / ".models/pi05-libero"
            or weights.get("source_revision_actual") != OPENPI_REVISION):
        raise ValueError("A matching, successful whole-checkpoint verification is required")
    environment_path = root / ".local-data/validation/libero-full-regression-20261105/environment/environment.json"
    environment = json.loads(environment_path.read_text())
    if environment["status"] != "dependencies_prepared" or environment["libero_revision"] != LIBERO_REVISION:
        raise ValueError("The isolated official environment is not ready")
    shutil.copyfile(weights_path, output / "weights-verified.json")
    shutil.copyfile(environment_path, output / "environment.json")
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", XLA_PYTHON_CLIENT_PREALLOCATE="false",
               PYTHONNOUSERSITE="1", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
               MUJOCO_GL="egl", PYOPENGL_PLATFORM="egl",
               XDG_CACHE_HOME=str(root / ".cache"), MPLCONFIGDIR=str(root / ".cache/matplotlib"),
               CUDA_CACHE_PATH=str(root / ".cache/nvidia/ComputeCache"),
               JAX_COMPILATION_CACHE_DIR=str(root / ".cache/jax/pi05-official"))
    for name in ("PYTHONHOME", "PYTHONSTARTUP", "PYTHONUSERBASE", "VIRTUAL_ENV", "CONDA_PREFIX", "LD_PRELOAD"):
        env.pop(name, None)
    cache = output / "openpi-cache/big_vision"
    cache.mkdir(parents=True)
    shutil.copyfile(root / ".models/pi05-libero/tokenizer/paligemma_tokenizer.model", cache / "paligemma_tokenizer.model")
    env["OPENPI_DATA_HOME"] = str(cache.parent)
    env["PYTHONPATH"] = os.pathsep.join(map(str, [source / "src", source / "packages/openpi-client/src", libero]))
    config = output / "libero-config"
    config.mkdir()
    base = libero / "libero/libero"
    (config / "config.yaml").write_text("\n".join(key + ": " + str(value) for key, value in {
        "benchmark_root": base, "bddl_files": base / "bddl_files", "init_states": base / "init_files",
        "datasets": libero / "libero/datasets", "assets": base / "assets"}.items()) + "\n")
    env["LIBERO_CONFIG_PATH"] = str(config)
    frozen_runner = output / "runner-frozen.py"
    shutil.copyfile(__file__, frozen_runner)
    manifest = {"status": "running", "pid": os.getpid(), "started_at_unix": time.time(),
                "openpi_revision": OPENPI_REVISION, "libero_revision": LIBERO_REVISION,
                "runner_sha256": sha256(__file__), "official_loop_sha256": sha256(source / "examples/libero/main.py"),
                "weights_verification_sha256": sha256(weights_path),
                "environment_manifest_sha256": sha256(environment_path),
                "registered_model": weights.get("registered_model"),
                "official_reference": RESULTS_URL, "suite_order": list(SUITES), "expected_episodes": 2000,
                "policy_rng": "fresh official server RNG 0 per suite; continuous within all 500 episodes",
                "environment_seed": 7, "policy_reset_per_episode": False, "platform_action_clip": False,
                "media_policy": "up to first success and two failures per suite; video publication only",
                "suite_results": []}
    atomic_json(output / "campaign.json", manifest)
    server = client = None
    try:
        for suite in SUITES:
            folder = output / suite
            folder.mkdir()
            with socket.socket() as check:
                if check.connect_ex(("127.0.0.1", args.port)) == 0:
                    raise RuntimeError("Policy port already occupied")
            with (folder / "server.log").open("wb") as log:
                server = subprocess.Popen([str(root / ".runtimes/envs/policy-pi05/bin/python"),
                    str(frozen_runner), "--mode", "server", "--port", str(args.port),
                    "--platform-root", str(root), "--output", str(folder)],
                    cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            deadline = time.monotonic() + 600
            while time.monotonic() < deadline:
                if server.poll() is not None:
                    raise RuntimeError("Official policy server exited; see " + str(folder / "server.log"))
                try:
                    with urlopen("http://127.0.0.1:%d/healthz" % args.port, timeout=2) as health:
                        if health.status != 200:
                            raise RuntimeError("Unexpected policy health response")
                        break
                except OSError:
                    pass
                time.sleep(1)
            else:
                raise RuntimeError("Official policy server startup timed out")
            print(json.dumps({"suite": suite, "status": "started", "server_pid": server.pid}), flush=True)
            manifest["current_suite"] = suite
            manifest["server_pid"] = server.pid
            atomic_json(output / "campaign.json", manifest)
            with (folder / "client.log").open("wb") as log:
                client = subprocess.Popen([str(root / ".runtimes/envs/libero-pi05-official/bin/python"), str(frozen_runner),
                    "--mode", "suite", "--suite", suite, "--platform-root", str(root), "--output", str(folder),
                    "--port", str(args.port)], cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            code = client.wait()
            if code:
                raise RuntimeError("Official client failed; see " + str(folder / "client.log"))
            result = json.loads((folder / "result.json").read_text())
            manifest["suite_results"].append(result)
            atomic_json(output / "campaign.json", manifest)
            print(json.dumps(result), flush=True)
            terminate(server)
            server = client = None
        manifest["status"] = "complete"
        manifest["overall_success_rate_percent"] = sum(x["successes"] for x in manifest["suite_results"]) / 20
        manifest["official_macro_average_percent"] = 96.85
    except BaseException as error:
        manifest.update(status="aborted", error=str(error))
        raise
    finally:
        cleanup_errors = []
        for process in (client, server):
            if process is not None:
                try:
                    terminate(process)
                except Exception as error:
                    cleanup_errors.append({"pid": process.pid, "error": str(error)})
        if cleanup_errors:
            manifest["cleanup_errors"] = cleanup_errors
            manifest["status"] = "cleanup_failed"
        manifest["finished_at_unix"] = time.time()
        atomic_json(output / "campaign.json", manifest)
        if cleanup_errors:
            raise RuntimeError("A child process could not be cleaned up; inspect campaign.json")


def launch_detached(args):
    """Keep a long campaign alive across terminal/tool-session restarts."""
    output = args.output.resolve()
    if (output / "campaign.json").exists():
        raise ValueError("Use a new campaign directory")
    output.mkdir(parents=True, exist_ok=True)
    log_path = output / "launcher.log"
    command = [sys.executable, "-u", str(Path(__file__).resolve())]
    command += [value for value in sys.argv[1:] if value != "--detach"]
    with log_path.open("xb") as log:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log,
                                   stderr=subprocess.STDOUT, start_new_session=True)
    print(json.dumps({"pid": process.pid, "output": str(output), "log": str(log_path)}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("campaign", "suite", "server"), default="campaign")
    parser.add_argument("--platform-root", type=Path, default=Path("/home/byd/Projects/sim-platform"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--port", type=int, default=18081)
    parser.add_argument("--suite", choices=tuple(SUITES))
    parser.add_argument("--weights-report", type=Path)
    parser.add_argument("--detach", action="store_true", help="Launch a durable campaign and return its PID/log path")
    args = parser.parse_args()
    if args.mode == "suite" and args.suite is None:
        parser.error("suite mode requires --suite")
    if args.detach:
        if args.mode != "campaign":
            parser.error("--detach only applies to campaign mode")
        launch_detached(args)
        return
    def interrupted(signum, _frame):
        raise KeyboardInterrupt("Received signal %d" % signum)
    signal.signal(signal.SIGTERM, interrupted)
    {"suite": run_suite, "campaign": campaign, "server": run_server}[args.mode](args)


if __name__ == "__main__":
    main()
