"""CPU control-flow differential against pinned, unmodified official functions.

Development validation only: needs the repository tests and NumPy/pytest. The
script imports no simulator/model/network client. Synthetic boundaries do not
prove physics, preprocessing, inference or lifecycle equivalence. Never grants
READY or changes reference_pipeline_conformance. Temporary ledgers are deleted.
"""
from __future__ import annotations

import argparse
import ast
import collections
from contextlib import redirect_stdout
from datetime import datetime
import hashlib
import importlib.util
import io as textio
import json
import logging
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import traceback

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
RW_FILE = "scripts/eval_policy_xpolicylab.py"
RC_FILE = "examples/robocasa/main.py"
RW_FUNCTIONS = ("eval_remote_policy", "safe_close_env", "is_episode_end", "reset_policy",
                "prepare_policy_case", "notify_trial_end", "normalize_action_chunk",
                "parse_bool", "xpolicylab_action_to_robotwin", "normalize_robotwin_action_type")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def extract(path, names, namespace, *, expected_sha256):
    """Compile complete original function ASTs; reject changed pinned bytes."""
    path = Path(path)
    raw = path.read_bytes()
    if digest(raw) != expected_sha256:
        raise ValueError(f"Pinned official file digest differs: {path}")
    tree = ast.parse(raw, filename=str(path))
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    if {node.name for node in nodes} != set(names):
        raise ValueError("Required original function is absent")
    future = ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0)
    module = ast.fix_missing_locations(ast.Module(body=[future, *nodes], type_ignores=[]))
    exec(compile(module, str(path), "exec"), namespace)
    evidence = {"path": str(path), "sha256": digest(raw), "functions": {
        node.name: {"line": node.lineno, "sha256": digest(ast.get_source_segment(raw.decode(), node).encode())}
        for node in nodes}}
    if "eval_env" in names:
        defaults = [field.value for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Args"
                    for field in node.body if isinstance(field, ast.AnnAssign)
                    and isinstance(field.target, ast.Name) and field.target.id == "num_trials"]
        if len(defaults) != 1:
            raise ValueError("Official trial default is absent or ambiguous")
        evidence["default_trials"] = ast.literal_eval(defaults[0])
    return evidence


def pin(protocol, relative):
    document = json.loads((ROOT / "config/evaluation-protocols" / f"{protocol}.json").read_text())
    for source in document["sources"]:
        for item in source["files"]:
            if item["path"] == relative:
                return item["sha256"], source["revision"]
    raise ValueError(f"Official file not frozen in protocol: {relative}")


def fixture(filename):
    path = ROOT / "tests" / filename
    spec = importlib.util.spec_from_file_location("reference_fixture_" + path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def robotwin(namespace, helper, directory, scenario):
    failures = {"expert_rejection": ["expert"], "zero_action_error": ["first_action"],
                "post_action_error": ["after_return"], "five_zero_action_errors": ["first_action"] * 5}
    pattern = failures.get(scenario, [])
    success = scenario not in {"horizon", "post_action_error", "five_zero_action_errors"}
    tail = scenario == "unconsumed_nan_tail"

    class OfficialEnv:
        eval_video_path = None
        render_freq = 0

        def __init__(self):
            self.seeds, self.actions, self.closed = [], [], False

        def setup_demo(self, *, seed, **_):
            self.seed = seed
            offset = seed - 100000
            self.fail = pattern[offset] if offset < len(pattern) else None
            self.plan_success, self.eval_success, self.take_action_cnt, self.step_lim = self.fail != "expert", False, 0, 2

        def play_once(self):
            return {"info": {}}

        def check_success(self):
            return self.plan_success

        def close_env(self, **_):
            self.closed = True

        def set_instruction(self, **_):
            self.seeds.append(self.seed)

        def get_instruction(self):
            return "stack both blocks"

        def get_obs(self):
            if self.fail == "after_return" and self.take_action_cnt:
                raise RuntimeError("scripted observation error after native return")
            return {}

        def take_action(self, action, **_):
            if self.fail == "first_action":
                raise RuntimeError("scripted first native call error")
            self.take_action_cnt += 1
            self.actions.append(self.seed)
            self.eval_success = success

    class Client:
        def call(self, *, func_name, **_):
            if func_name == "get_action":
                chunk = np.zeros((50, 14), dtype=np.float32)
                if tail:
                    chunk[1, 0] = np.nan
                return chunk

    env, raised = OfficialEnv(), None
    try:
        with redirect_stdout(textio.StringIO()):
            namespace["eval_remote_policy"]("stack_blocks_two", env,
                {"task_name": "stack_blocks_two", "policy_name": "scripted", "task_config": "easy",
                 "ckpt_setting": "cpu-only", "clear_cache_freq": 100, "render_freq": 0},
                Client(), 100000, usr_args={"action_type": "joint"}, test_num=1)
    except RuntimeError as error:
        raised = str(error)
    official = {"scored": env.test_num, "success": env.suc, "returned_actions": len(env.actions),
                "requested_trials": 1, "reference_denominator": namespace["eval_remote_policy"].__kwdefaults__["test_num"],
                "rollout_seeds": env.seeds, "raised": raised}

    ledger = helper.RoboTwinAdmissionLedger(directory / "ledger.sqlite3")
    binding = ledger.bind(execution_id=scenario, configuration_id="stack_blocks_two:easy", eval_seed=0,
        protocol_sha256="a" * 64, configuration_sha256="b" * 64, model_sha256="c" * 64,
        runtime_sha256=digest(helper.runner._json(helper.Native.identity)), max_steps=2)
    attempts, results = [], []
    for index in range(6):
        native = helper.Native(fail=pattern[index] if index < len(pattern) else None, success=success)
        policy = helper.Policy()
        if tail:
            predict = policy.predict_chunk
            def corrupt(observation):
                value = predict(observation)
                value[1, 0] = np.nan
                return value
            policy.predict_chunk = corrupt
        value = helper.runner.run_candidate(ledger, binding["stream_id"], native, policy,
                                            directory / "evidence", capture=False)
        results.append(value)
        if value["outcome"] != "expert_invalid":
            attempts.append(value["token"]["candidate_seed"])
        if value["counted"] or value["state"]["status"] != "ready":
            break
    state, slots = ledger.state(binding["stream_id"]), ledger.slots(binding["stream_id"])
    platform = {"scored": len(slots), "success": sum(row["success"] for row in slots),
                "returned_actions": sum(row["returned_actions"] for row in results),
                "rollout_seeds": attempts, "status": state["status"],
                "reference_denominator": state["binding"]["slots"], "unexecuted": state["missing_slots"]}
    keys = ("scored", "success", "returned_actions", "rollout_seeds", "reference_denominator")
    return {"benchmark": "robotwin", "scenario": scenario, "official": official, "platform": platform,
            "comparison_fields": keys, "equal": all(official[key] == platform[key] for key in keys),
            "expected_equal": True}


def robocasa(namespace, helper, directory, scenario):
    fixture_case = helper.Scenario(directory / "platform", episodes=1)
    controls = fixture_case.controls
    controls.success_steps = None if scenario in {"horizon", "premature_done_guard"} else 6
    controls.step_error = scenario == "native_exception"
    controls.predict_error = scenario == "policy_exception"
    controls.premature_done = scenario == "premature_done_guard"
    controls.bad_action_offset = 5 if scenario == "unconsumed_nan_tail" else None
    task = fixture_case.contract["cases"][0]["task_id"]
    identity = fixture_case.binding["identities"][task]
    scripted = helper.SyntheticExecution(controls)
    holder = {}

    class GymBoundary:
        def __init__(self, **_):
            self.env = scripted.native_factory(task_id=task, split="pretrain", seed=7,
                expected_identity=identity, initialize_numpy=True)
            holder["native"] = self.env

        def reset(self):
            return self.env.reset()

        def step(self, action):
            row = self.env.step(action)
            return row["observation"], row["reward"], row["terminated"], row["truncated"], {"success": row["success"]}

        def render(self):
            return np.zeros((2, 2, 3), dtype=np.uint8)

    class Client:
        def __init__(self, *_):
            self.policy = scripted.policy_factory()

        def infer(self, _):
            return {"actions": self.policy.predict_chunk(helper.io.observation(holder["native"].raw()))}

    namespace.update(gym=SimpleNamespace(make=lambda *_, **kwargs: GymBoundary(**kwargs)),
        _websocket_client_policy=SimpleNamespace(WebsocketClientPolicy=Client),
        get_task_horizon=lambda _: identity["horizon"])
    raised = None
    try:
        with redirect_stdout(textio.StringIO()):
            namespace["eval_env"](task, "pretrain", str(directory / "official"), 1, 224, 5, "unused", 0, 7)
    except RuntimeError as error:
        raised = str(error)
    stats_files = list((directory / "official").rglob("stats.json"))
    stats = json.loads(stats_files[0].read_text()) if stats_files else {"num_episodes": 0, "success_rate": 0}
    official = {"scored": stats["num_episodes"], "success": round(stats["num_episodes"] * stats["success_rate"]),
                "requested_trials": 1, "reference_denominator": namespace["official_default_trials"],
                "returned_actions": sum(native.steps for native in scripted.natives), "raised": raised,
                "native_closed": all(native.closed for native in scripted.natives)}
    worker, execution = fixture_case.worker()
    outcome = worker.run()
    completed = fixture_case.ledger.completed(fixture_case.stream)
    platform = {"scored": len(completed), "success": sum(row["success"] for row in completed),
                "returned_actions": sum(native.steps for native in execution.natives), "status": outcome["status"],
                "error": outcome.get("error"),
                "native_closed": all(native.closed for native in execution.natives),
                "reference_denominator": fixture_case.contract["official_cases_per_task"] * len(fixture_case.contract["task_order"])}
    keys = ("scored", "success", "returned_actions", "reference_denominator")
    return {"benchmark": "robocasa", "scenario": scenario, "official": official, "platform": platform,
            "comparison_fields": keys, "equal": all(official[key] == platform[key] for key in keys),
            "expected_equal": scenario != "premature_done_guard"}


def audit(runtime_root):
    import sys
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    runtime_root = Path(runtime_root)
    rw = {"np": np, "traceback": traceback, "Mapping": collections.abc.Mapping,
          "UnStableError": type("ScriptedUnstable", (RuntimeError,), {}),
          "robotwin_obs_to_xpolicylab": lambda value, **_: value,
          "build_instruction": lambda *_: "stack both blocks"}
    rc = {"np": np, "collections": collections, "datetime": datetime, "os": os,
          "pathlib": __import__("pathlib"), "json": json, "logging": logging,
          "tqdm": SimpleNamespace(tqdm=lambda sequence: sequence), "convert_action": lambda action: action,
          "imageio": SimpleNamespace(mimwrite=lambda *_, **kwargs: None),
          "image_tools": SimpleNamespace(convert_to_uint8=lambda value: value, resize_with_pad=lambda value, *_: value)}
    sources = {}
    for name, protocol, relative, folder, names, namespace in (
        ("robotwin", "robotwin-easy-hard.v2", RW_FILE, "robotwin-source", RW_FUNCTIONS, rw),
        ("robocasa", "robocasa-target50-pretrain.v2", RC_FILE, "openpi-robocasa-source", ("eval_env",), rc)):
        sha, revision = pin(protocol, relative)
        sources[name] = {**extract(runtime_root / "sources" / folder / relative, names, namespace, expected_sha256=sha),
                         "revision": revision}
    rc["official_default_trials"] = sources["robocasa"]["default_trials"]
    platform_paths = [ROOT / "local_platform" / f"{benchmark}_execution" / name
                      for benchmark in ("robotwin", "robocasa")
                      for name in ("runner.py", "io.py", "policy.py", "native.py", "ledger.py")]
    platform_sha256 = {str(path.relative_to(ROOT)): digest(path.read_bytes()) for path in platform_paths}
    helpers = {"robotwin": fixture("test_robotwin_candidate_runner.py"), "robocasa": fixture("test_robocasa_runner.py")}
    rows = []
    with tempfile.TemporaryDirectory(prefix="native-reference-cpu-") as temporary:
        root = Path(temporary)
        for scenario in ("success", "horizon", "expert_rejection", "zero_action_error", "post_action_error",
                         "five_zero_action_errors", "unconsumed_nan_tail"):
            directory = root / "robotwin" / scenario
            directory.mkdir(parents=True)
            rows.append(robotwin(rw, helpers["robotwin"], directory, scenario))
        for scenario in ("success", "horizon", "native_exception", "policy_exception",
                         "premature_done_guard", "unconsumed_nan_tail"):
            directory = root / "robocasa" / scenario
            directory.mkdir(parents=True)
            rows.append(robocasa(rc, helpers["robocasa"], directory, scenario))
    passed = all(row["equal"] == row["expected_equal"] for row in rows)
    if any(digest((ROOT / name).read_bytes()) != sha for name, sha in platform_sha256.items()):
        raise RuntimeError("Platform implementation changed during audit; repeat on frozen source")
    return {"schema": "native-reference-control-audit.v1", "passed": passed,
        "reference_pipeline_conformance": "NOT_VERIFIED", "official_score_available": False,
        "real_native_or_model_execution": False, "sources": sources, "scenarios": rows,
        "platform_sha256": platform_sha256,
        "fixture_sha256": {name: digest(Path(module.__file__).read_bytes()) for name, module in helpers.items()},
        "boundaries": [
            "Original function bodies are compiled without edits after checking protocol-pinned file SHA256.",
            "Synthetic engines/policies, image preprocessing, video output, prompt generation and action conversion are shims; only control flow and accounting are compared.",
            "Development-only tool requires tests directory; isolated temporary ledgers and evidence are deleted after execution.",
            "One requested trial compares completed numerator/count; platform keeps full 100/50 reference denominators separately.",
            "RoboTwin official evaluator reuses its task object; platform native boundary recreates it. Synthetic comparison does not prove lifecycle equivalence.",
            "RoboCasa premature done/truncation is contract-breaking fault injection: fixed native contract requires ignore_done=True, and the pinned GymWrapper forwards done with truncated=False. Official loop ignores the injected signal while the platform rejects it; this protective difference is outside normal fixed runtime conditions, not evidence of normal score divergence.",
            "Official RoboCasa exception escapes before env.close; platform finally closes resources. Preserve cleanup/EGL protections; no lifecycle change follows from this CPU report."]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-root", type=Path, required=True, help="Existing pinned .runtimes directory; never downloads")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = audit(args.runtime_root)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(json.dumps({"passed": report["passed"], "scenarios": len(report["scenarios"]), "output": str(args.output)}))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
