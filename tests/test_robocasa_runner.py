"""Real ledger/artifact integration with synthetic engines, never native admission."""
from copy import deepcopy
import hashlib
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.evaluation_protocols import expand_plan, get_protocol
from local_platform.robocasa_execution import io, policy, runner
from local_platform.robocasa_execution.artifacts import EpisodeArtifacts
from local_platform.robocasa_execution.contract import PROFILES, execution_contract
from local_platform.robocasa_execution.ledger import RoboCasaLedger


MODEL_SHA = "a" * 64


def sha(value):
    return policy._digest(policy._json(value))


class SyntheticExecution:
    """A fresh worker's global RNG persists across episodes and native task objects."""

    def __init__(self, controls):
        self.controls = controls
        self.global_rng = np.random.default_rng(111)
        self.action_total = 0.0
        self.natives, self.policies, self.events = [], [], []
        self.step_calls = 0

    def native_factory(self, **kwargs):
        native = SyntheticNative(self, **kwargs)
        self.natives.append(native)
        return native

    def policy_factory(self):
        value = SyntheticPolicy(self)
        self.policies.append(value)
        self.events.append(("policy_open",))
        return value


class SyntheticNative:
    def __init__(self, execution, *, task_id, split, seed, expected_identity, initialize_numpy):
        self.execution, self.task_id, self.seed = execution, task_id, seed
        self.identity = deepcopy(expected_identity)
        self.identity_sha256 = sha(self.identity)
        self.initialize_numpy = initialize_numpy
        self.constructor_rng_before = deepcopy(execution.global_rng.bit_generator.state)
        if initialize_numpy:
            execution.global_rng = np.random.default_rng(seed)
            execution.action_total = 0.0
        self.constructor_rng_after_initialization = deepcopy(execution.global_rng.bit_generator.state)
        self.rng = np.random.default_rng(seed + int(hashlib.sha256(task_id.encode()).hexdigest()[:6], 16))
        self.reset_count, self.steps, self.closed = 0, 0, False
        self.actions, self.initials = [], []
        execution.events.append(("native_open", task_id, initialize_numpy))
        self._reset_scene()  # The official discarded constructor reset.

    def _reset_scene(self):
        self.reset_count += 1
        self.steps = 0
        self.scene = [float(self.execution.global_rng.random()), float(self.rng.random()),
                      self.execution.action_total]

    def raw(self):
        value = {name: np.full(size, self.scene[index % 3] + self.steps / 100, dtype=np.float32)
                 for index, (name, size) in enumerate(io.STATE_FIELDS)}
        value.update({name: np.full((256, 256, 3), (int(self.scene[0] * 100) + self.steps + index) % 256,
                                   dtype=np.uint8) for index, name in enumerate(io.CAMERAS)})
        value[io.INSTRUCTION] = f"Synthetic contract test for {self.task_id}"
        if (self.execution.controls.drift == "observation"
                and self.steps >= self.execution.controls.drift_step):
            value[io.STATE_FIELDS[0][0]][0] += 0.25
        return value

    def snapshot(self):
        rng = {"global": deepcopy(self.execution.global_rng.bit_generator.state),
               "env": deepcopy(self.rng.bit_generator.state)}
        state = self.scene + [self.execution.action_total, float(self.steps)]
        return {"schema": "robocasa-episode-boundary.v1", "identity_sha256": self.identity_sha256,
                "seed": self.seed, "reset_count": self.reset_count, "constructor_reset_count": 1,
                "initialize_numpy": self.initialize_numpy,
                "constructor_rng_before": deepcopy(self.constructor_rng_before),
                "constructor_rng_after_initialization": deepcopy(self.constructor_rng_after_initialization),
                "episode_reset_count": self.reset_count - 1, "steps": self.steps,
                "native_timestep": self.steps, "sim_state": state, "sim_state_sha256": sha(state),
                "rng": rng, "rng_sha256": sha(rng)}

    def reset(self):
        before = self.snapshot()["rng"]
        self._reset_scene()
        raw = self.raw()
        snapshot = self.snapshot()
        snapshot.update(rng_before_reset=before, reset_seed_argument=None,
                        initial_observation=io.summary(io.observation(raw)))
        self.initials.append(deepcopy(snapshot))
        self.execution.events.append(("reset", self.task_id, self.reset_count - 1))
        return raw, snapshot

    def step(self, action):
        controls = self.execution.controls
        self.execution.step_calls += 1
        if controls.step_error:
            raise RuntimeError("synthetic native step failure")
        self.steps += 1
        values = np.asarray(action, dtype=np.float32)
        self.actions.append(values.copy())
        # Both RNG consumption and the next reset's scene depend on actual commands.
        for _ in range(1 + int(abs(float(values[0])) * 10000) % 3):
            self.execution.global_rng.random()
        self.rng.random()
        self.execution.action_total += float(values.sum(dtype=np.float64)) / 100
        evidence = self.snapshot()
        success = controls.success_steps is not None and self.steps == controls.success_steps
        result = {"observation": self.raw(), "reward": float(success), "success": success,
                  "terminated": bool(controls.premature_done and self.steps == 1),
                  "truncated": self.steps >= self.identity["horizon"], "steps": self.steps,
                  "native_timestep": self.steps, "action_dim": 12,
                  "sim_state_sha256": evidence["sim_state_sha256"], "rng_sha256": evidence["rng_sha256"]}
        if controls.drift in {"state", "rng"} and self.steps >= controls.drift_step:
            result["sim_state_sha256" if controls.drift == "state" else "rng_sha256"] = "f" * 64
        return result

    def close(self):
        self.closed = True
        self.execution.events.append(("native_close", self.task_id))
        if self.execution.controls.native_close_error:
            raise RuntimeError("synthetic native close failure")


class SyntheticPolicy:
    def __init__(self, execution):
        self.execution = execution
        self.state = {"schema": "robocasa-pi05-rng.v1", "identity_sha256": MODEL_SHA,
                      "policy_sha256": policy.POLICY_SHA256, "forward_count": 0,
                      "rng": deepcopy(runner.INITIAL_RNG)}
        self.chunks, self.prepared, self.restored = [], [], []
        self.closed = False

    def export_state(self):
        return deepcopy(self.state)

    def restore_state(self, state):
        policy._validate_state(state, MODEL_SHA)
        self.restored.append(deepcopy(state))
        self.state = deepcopy(state)

    def prepare_case(self, **values):
        self.prepared.append((values, self.export_state()))

    def reset(self):
        pass  # Policy episode resets intentionally preserve the key stream.

    def predict_chunk(self, observation):
        if self.execution.controls.predict_error:
            raise RuntimeError("synthetic policy inference failure")
        before = deepcopy(self.state["rng"])
        index = self.state["forward_count"] + 1
        chunk = (np.arange(600, dtype=np.float32).reshape(50, 12) / 10000
                 + before["key_data"][0] / 100 + float(observation["state"][0]) / 1000).astype(np.float32)
        if self.execution.controls.bad_action_offset is not None:
            chunk[self.execution.controls.bad_action_offset, 0] = np.nan
        after = {"implementation": "threefry2x32", "key_data": [index, index * 17]}
        self.last_forward = {"identity_sha256": MODEL_SHA, "index": index,
                             "rng_before": before, "rng_after": after, "real_model_forward": False,
                             "observation_sha256": policy.encode_observation(observation)["observation_sha256"],
                             "actions_sha256": policy._digest(chunk.astype("<f4").tobytes())}
        self.state.update(forward_count=index, rng=deepcopy(after))
        self.chunks.append(chunk.copy())
        return chunk

    def close(self):
        self.closed = True
        self.execution.events.append(("policy_close",))
        if self.execution.controls.policy_close_error:
            raise RuntimeError("synthetic policy close failure")


class Scenario:
    def __init__(self, root, *, episodes=2, tasks=1):
        protocol = get_protocol(PROFILES[0])
        ids = [item["id"] for item in protocol["configurations"]
               if item.get("max_steps", protocol["defaults"]["max_steps"]) == 450][:tasks]
        self.contract = execution_contract(expand_plan(PROFILES[0], configuration_ids=ids,
                                                     overrides={"episodes": episodes, "eval_seeds": [7]}))
        identities = {case["task_id"]: {"task_id": case["task_id"], "profile": io.PROFILE,
                                       "split": self.contract["split"], "horizon": case["max_steps"],
                                       "synthetic_test": True} for case in self.contract["cases"]}
        self.binding = runner.freeze_runtime(identities)
        self.ledger_path, self.root = root / "ledger.sqlite3", root / "evidence"
        self.ledger = RoboCasaLedger(self.ledger_path)
        self.stream = self.ledger.bind(execution_id="runner-contract-test", seed=7, contract=self.contract,
                                       model_sha256=MODEL_SHA, runtime_sha256=self.binding["sha256"])
        self.controls = SimpleNamespace(success_steps=6, drift=None, drift_step=1, step_error=False, predict_error=False,
                                       premature_done=False, native_close_error=False, policy_close_error=False,
                                       bad_action_offset=None)
        self.executions = []

    def worker(self, **kwargs):
        execution = SyntheticExecution(self.controls)
        self.executions.append(execution)
        kwargs.setdefault("allow_synthetic", True)
        kwargs.setdefault("capture", False)
        value = runner.OrderedRunner(RoboCasaLedger(self.ledger_path), self.stream, self.root, self.binding,
                                     native_factory=execution.native_factory, policy_factory=execution.policy_factory,
                                     owner_id=f"worker-{len(self.executions)}", **kwargs)
        return value, execution

    def documents(self, attempt):
        store = EpisodeArtifacts(self.root)
        refs = {ref["path"]: ref for ref in attempt["references"]}
        roles = attempt["metadata"]["roles"]
        return {role: list(store.iterate_jsonl(refs[path])) if role == "trajectory" else store.read_json(refs[path])
                for role, path in roles.items()}


def test_success_executes_five_then_one_and_preserves_episode_policy_rng(tmp_path):
    scenario = Scenario(tmp_path)
    worker, execution = scenario.worker()
    result = worker.run()
    assert (result["status"], result["cursor"], result["new_cases"]) == ("completed", 2, 2)
    native, model = execution.natives[0], execution.policies[0]
    np.testing.assert_array_equal(native.actions[:6], np.concatenate([model.chunks[0][:5], model.chunks[1][:1]]))
    assert len(native.actions) == 12 and len(model.chunks) == 4
    attempts = scenario.ledger.completed(scenario.stream)
    first, second = map(scenario.documents, attempts)
    assert [row["chunk_offset"] for row in first["trajectory"]] == [0, 1, 2, 3, 4, 0]
    assert [row["forward_index"] for row in first["trajectory"]] == [1, 1, 1, 1, 1, 2]
    assert first["final"]["policy_after"] == second["initial"]["policy_before"]
    assert model.prepared[1][1]["forward_count"] == 2
    assert native.reset_count == 3 and native.closed and model.closed
    assert all(a["steps"] == 6 and a["metadata"]["synthetic_test"] for a in attempts)
    assert all(a["metadata"]["official_score_available"] is False for a in attempts)
    with pytest.raises(ValueError, match="cannot be reused"):
        worker.run()


def test_reconstruction_spending_entire_budget_does_not_load_policy_or_begin_case(tmp_path):
    scenario = Scenario(tmp_path)
    first, _ = scenario.worker(max_new_cases=1)
    assert first.run()["cursor"] == 1
    resumed, execution = scenario.worker(max_actions=6)
    result = resumed.run()
    assert result["status"] == "budget_exhausted"
    assert result["cursor"] == result["replayed_cases"] == 1
    assert result["replayed_actions"] == result["attempted_native_actions"] == 6
    assert not execution.policies
    assert len(scenario.ledger.attempts(scenario.stream)) == 1
    assert execution.natives[0].closed


def test_historical_finite_list_chunk_remains_replayable(tmp_path, monkeypatch):
    scenario = Scenario(tmp_path)
    with monkeypatch.context() as old_writer:
        old_writer.setattr(runner, "_pack_action_chunk", lambda chunk: chunk.tolist())
        first, _ = scenario.worker(max_new_cases=1)
        assert first.run()["cursor"] == 1
    committed = scenario.ledger.completed(scenario.stream)[0]
    assert isinstance(scenario.documents(committed)["trajectory"][0]["chunk"], list)
    resumed, execution = scenario.worker(max_actions=6)
    result = resumed.run()
    assert result["replayed_cases"] == 1 and result["replayed_actions"] == execution.step_calls == 6


def test_preflight_identity_records_full_native_contract_and_replays_it(tmp_path):
    scenario = Scenario(tmp_path)
    scenario.binding = runner.freeze_runtime(scenario.binding["identities"], identity_scope="preconstruction")
    scenario.stream = scenario.ledger.bind(execution_id="preconstruction-test", seed=7, contract=scenario.contract,
                                           model_sha256=MODEL_SHA, runtime_sha256=scenario.binding["sha256"])

    def launch():
        execution = SyntheticExecution(scenario.controls)

        def factory(**kwargs):
            assert kwargs.pop("identity_scope") == "preconstruction"
            native = execution.native_factory(**kwargs)
            native.identity["native_contract"] = {"controller": "actual-test-controller"}
            native.identity_sha256 = sha(native.identity)
            return native

        return runner.OrderedRunner(scenario.ledger, scenario.stream, scenario.root, scenario.binding,
                                    native_factory=factory, policy_factory=execution.policy_factory,
                                    owner_id="explicit-preflight-test", max_new_cases=1, allow_synthetic=True)

    assert launch().run()["status"] == "case_budget_reached"
    first = scenario.documents(scenario.ledger.completed(scenario.stream)[0])
    assert io.summary(policy.decode_observation(first["initial_observation"])) == first["initial"]["native"]["initial_observation"]
    assert io.summary(policy.decode_observation(first["final_observation"])) == first["trajectory"][-1]["after"]["observation"]
    result = launch().run()
    assert result["status"] == "completed" and result["replayed_actions"] == 6


def test_fresh_worker_replays_actions_across_tasks_and_restores_frontier_rng(tmp_path):
    baseline = Scenario(tmp_path / "baseline", tasks=2)
    reference_worker, reference = baseline.worker()
    assert reference_worker.run()["status"] == "completed"
    expected = [baseline.documents(a) for a in baseline.ledger.completed(baseline.stream)]
    split = Scenario(tmp_path / "split", tasks=2)
    first, first_execution = split.worker(max_new_cases=1)
    assert first.run()["status"] == "case_budget_reached"
    resumed, replay = split.worker()
    result = resumed.run()
    assert (result["status"], result["replayed_cases"], result["replayed_actions"], result["new_cases"]) == (
        "completed", 1, 6, 3)
    actual = [split.documents(a) for a in split.ledger.completed(split.stream)]
    for old, new in zip(expected, actual):
        assert old["initial"]["native"] == new["initial"]["native"]
        assert old["initial"]["policy_before"] == new["initial"]["policy_before"]
        assert old["final"]["native"] == new["final"]["native"]
    assert replay.policies[0].restored == [actual[0]["final"]["policy_after"]]
    assert len(replay.policies[0].chunks) == 6  # Replayed actions never reinfer policy chunks.
    assert [n.initialize_numpy for n in replay.natives] == [True, False]
    assert all(n.closed for n in first_execution.natives + replay.natives)
    # Resetting directly into slot 1 without committed actions produces a different scene.
    skipped = SyntheticExecution(split.controls)
    task = split.contract["cases"][0]["task_id"]
    shortcut = skipped.native_factory(task_id=task, split=split.contract["split"], seed=7,
                                      expected_identity=split.binding["identities"][task], initialize_numpy=True)
    shortcut.reset()
    _, skipped_initial = shortcut.reset()
    assert skipped_initial["sim_state"] != actual[1]["initial"]["native"]["sim_state"]
    assert skipped_initial["rng"] != actual[1]["initial"]["native"]["rng"]
    shortcut.close()
    # A second restart crosses a completed task boundary using the same global stream.
    task_boundary = Scenario(tmp_path / "task-boundary", tasks=2)
    prefix, _ = task_boundary.worker(max_new_cases=3)
    assert prefix.run()["cursor"] == 3
    tail, reconstructed = task_boundary.worker()
    final = tail.run()
    assert (final["replayed_cases"], final["replayed_actions"], final["new_cases"]) == (3, 18, 1)
    assert reconstructed.policies[0].restored[0]["forward_count"] == 6
    last = task_boundary.documents(task_boundary.ledger.completed(task_boundary.stream)[-1])
    assert last["initial"]["native"] == expected[-1]["initial"]["native"]


def test_action_budget_interruption_retries_same_cursor_from_fresh_reconstruction(tmp_path):
    scenario = Scenario(tmp_path)
    limited, first = scenario.worker(max_actions=8)
    result = limited.run()
    assert (result["status"], result["cursor"], result["new_cases"]) == ("budget_exhausted", 1, 1)
    attempts = scenario.ledger.attempts(scenario.stream)
    assert [a["outcome"] for a in attempts] == ["success", "budget_exhausted"]
    assert attempts[1]["steps"] == 2 and attempts[1]["completed"] is False
    interrupted_initial = scenario.documents(attempts[1])["initial"]
    resumed, fresh = scenario.worker()
    result = resumed.run()
    assert (result["status"], result["cursor"], result["replayed_actions"]) == ("completed", 2, 6)
    retry = scenario.ledger.attempts(scenario.stream)[-1]
    assert retry["case_id"] == attempts[1]["case_id"] and retry["attempt_id"] != attempts[1]["attempt_id"]
    retry_initial = scenario.documents(retry)["initial"]
    assert retry_initial["native"] == interrupted_initial["native"]
    assert retry_initial["policy_before"] == interrupted_initial["policy_before"]
    assert fresh.policies[0].restored == [retry_initial["policy_before"]]
    assert first.natives[0].closed and first.policies[0].closed


def test_normal_task_failure_requires_exact_official_horizon(tmp_path):
    scenario = Scenario(tmp_path, episodes=1)
    scenario.controls.success_steps = None
    worker, execution = scenario.worker()
    result = worker.run()
    attempt = result["last_attempt"]
    assert result["status"] == "completed" and result["cursor"] == 1
    assert attempt["outcome"] == "task_failure" and attempt["steps"] == 450 and attempt["completed"]
    assert execution.step_calls == 450 and len(execution.policies[0].chunks) == 90
    docs = scenario.documents(attempt)
    assert len(docs["trajectory"]) == 450 and docs["trajectory"][-1]["after"]["truncated"]
    assert docs["final"]["success"] is False


@pytest.mark.parametrize("mode", ["cancelled", "native_error", "policy_error", "premature_done"])
def test_interruptions_and_premature_native_done_never_count_as_task_failure(tmp_path, mode):
    scenario = Scenario(tmp_path)
    scenario.controls.step_error = mode == "native_error"
    scenario.controls.predict_error = mode == "policy_error"
    scenario.controls.premature_done = mode == "premature_done"
    worker, execution = scenario.worker()
    if mode == "cancelled":
        worker.cancelled = lambda: execution.step_calls >= 2
    result = worker.run()
    assert result["status"] == ("cancelled" if mode == "cancelled" else "error")
    assert result["cursor"] == result["new_cases"] == 0
    assert scenario.ledger.completed(scenario.stream) == []
    attempt = scenario.ledger.attempts(scenario.stream)[0]
    assert not attempt["completed"] and attempt["outcome"] != "task_failure"
    if mode == "premature_done":
        assert "before its official horizon" in result["error"]
    assert execution.natives[0].closed and execution.policies[0].closed


def test_synthetic_forward_is_rejected_unless_explicitly_enabled(tmp_path):
    scenario = Scenario(tmp_path)
    execution = SyntheticExecution(scenario.controls)
    # Intentionally omit allow_synthetic to exercise the production default.
    worker = runner.OrderedRunner(scenario.ledger, scenario.stream, scenario.root, scenario.binding,
                                  native_factory=execution.native_factory, policy_factory=execution.policy_factory,
                                  owner_id="default-production-mode")
    result = worker.run()
    assert result["status"] == "error" and result["cursor"] == 0
    assert "Policy forward evidence" in result["error"] and execution.step_calls == 0
    assert execution.natives[0].closed and execution.policies[0].closed


@pytest.mark.parametrize("role", ["initial", "trajectory", "final"])
def test_corrupt_committed_artifact_blocks_before_policy_or_new_attempt(tmp_path, role):
    scenario = Scenario(tmp_path)
    first, _ = scenario.worker(max_new_cases=1)
    assert first.run()["cursor"] == 1
    attempts = scenario.ledger.attempts(scenario.stream)
    path = scenario.root / attempts[0]["metadata"]["roles"][role]
    raw = path.read_bytes()
    path.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
    resumed, execution = scenario.worker()
    result = resumed.run()
    assert result["status"] == "error" and result["cursor"] == 1
    assert "SHA256" in result["error"]
    assert execution.policies == [] and scenario.ledger.attempts(scenario.stream) == attempts
    assert all(native.closed for native in execution.natives)


@pytest.mark.parametrize("drift", ["observation", "rng", "state"])
def test_replayed_observation_rng_or_physical_state_drift_blocks_dispatch(tmp_path, drift):
    scenario = Scenario(tmp_path)
    first, _ = scenario.worker(max_new_cases=1)
    assert first.run()["cursor"] == 1
    attempts = scenario.ledger.attempts(scenario.stream)
    scenario.controls.drift = drift
    resumed, execution = scenario.worker()
    result = resumed.run()
    assert result["status"] == "error" and result["cursor"] == 1
    assert "ReconstructionError" in result["error"]
    diagnostic = result["reconstruction_error"]
    paths = {"observation": "/after/observation/state/0", "rng": "/after/rng_sha256",
             "state": "/after/sim_state_sha256"}
    committed = scenario.documents(attempts[0])["trajectory"][0]["after"]
    expected = (committed["observation"]["state"][0] if drift == "observation"
                else committed["rng_sha256" if drift == "rng" else "sim_state_sha256"])
    assert diagnostic == {"case_id": attempts[0]["case_id"], "step": 1, "path": paths[drift],
                          "expected": {"type": type(expected).__name__, "canonical_sha256": sha(expected)},
                          "actual": diagnostic["actual"]}
    assert diagnostic["actual"]["type"] == type(expected).__name__
    assert diagnostic["actual"]["canonical_sha256"] != diagnostic["expected"]["canonical_sha256"]
    assert len(policy._json(diagnostic)) <= 2048
    assert execution.policies == [] and scenario.ledger.attempts(scenario.stream) == attempts
    assert execution.step_calls == 1 and execution.natives[0].closed


def test_replay_diagnostic_reports_late_action_without_advancing_or_dispatching(tmp_path):
    scenario = Scenario(tmp_path)
    first, _ = scenario.worker(max_new_cases=1)
    assert first.run()["cursor"] == 1
    attempts = scenario.ledger.attempts(scenario.stream)
    scenario.controls.drift, scenario.controls.drift_step = "state", 6
    resumed, execution = scenario.worker()
    result = resumed.run()
    expected = scenario.documents(attempts[0])["trajectory"][5]["after"]["sim_state_sha256"]
    assert result["reconstruction_error"] == {
        "case_id": attempts[0]["case_id"], "step": 6, "path": "/after/sim_state_sha256",
        "expected": {"type": "str", "canonical_sha256": sha(expected)},
        "actual": {"type": "str", "canonical_sha256": sha("f" * 64)}}
    assert result["status"] == "error" and result["cursor"] == 1 and result["new_cases"] == 0
    assert result["replayed_cases"] == 0 and result["replayed_actions"] == result["attempted_native_actions"] == 6
    assert execution.step_calls == 6 and execution.policies == [] and execution.natives[0].closed
    assert scenario.ledger.attempts(scenario.stream) == attempts


def test_replay_diagnostic_is_deterministic_private_and_bounded():
    secret = "private observation payload " * 1000
    expected = {"z": 1, "camera/left~view": [secret]}
    actual = {"camera/left~view": [secret + "changed"], "z": 2}
    diagnostic = runner._reconstruction_diagnostic("case-test", 306, expected, actual)
    assert diagnostic == {
        "case_id": "case-test", "step": 306, "path": "/after/camera~1left~0view/0",
        "expected": {"type": "str", "canonical_sha256": sha(secret)},
        "actual": {"type": "str", "canonical_sha256": sha(secret + "changed")}}
    assert b"private observation payload" not in policy._json(diagnostic)
    assert len(policy._json(diagnostic)) <= 2048
    assert runner._reconstruction_diagnostic("case-test", 1, {"items": [None]}, {"items": []}) == {
        "case_id": "case-test", "step": 1, "path": "/after/items/0",
        "expected": {"type": "NoneType", "canonical_sha256": sha(None)},
        "actual": {"type": "missing", "canonical_sha256": None}}
    missing = runner._reconstruction_diagnostic("case-test", 1, {}, {"added": False})
    assert missing["path"] == "/after/added" and missing["expected"]["type"] == "missing"
    # Preserve Python equality semantics used by the existing strict guard.
    assert runner._reconstruction_diagnostic("case-test", 1, {"a": 1, "z": 0}, {"a": 1.0, "z": 1})["path"] == "/after/z"
    assert runner._reconstruction_diagnostic("case-test", 1, expected, expected) is None
    assert runner._reconstruction_diagnostic("case-test", 1, {"x" * 2048: 1}, {"x" * 2048: 2}) is None


def test_active_attempt_needs_explicit_recovery_before_fresh_worker_can_retry(tmp_path):
    scenario = Scenario(tmp_path)
    token = scenario.ledger.begin(scenario.stream, attempt_id="dead-worker", owner_id="dead-owner", expected_sequence=0)
    with pytest.raises(ValueError, match="explicit ledger recovery"):
        scenario.worker()
    assert scenario.executions[-1].natives == scenario.executions[-1].policies == []
    scenario.ledger.recover(scenario.stream, abandoned_attempt_id=token["attempt_id"], expected_sequence=1,
                            key="verified-dead-recovery", reason="test owns exclusive lease and dead worker exited")
    fresh, _ = scenario.worker(max_new_cases=1)
    assert fresh.run()["cursor"] == 1
    attempts = scenario.ledger.attempts(scenario.stream)
    assert [a["outcome"] for a in attempts] == ["interrupted", "success"]
    assert attempts[0]["case_id"] == attempts[1]["case_id"]


def test_cleanup_attempts_both_resources_even_when_native_close_fails(tmp_path):
    scenario = Scenario(tmp_path, episodes=1)
    scenario.controls.native_close_error = scenario.controls.policy_close_error = True
    worker, execution = scenario.worker()
    result = worker.run()
    assert result["status"] == "error" and result["cursor"] == 1
    assert len(result["cleanup_errors"]) == 2
    assert execution.natives[0].closed and execution.policies[0].closed
    assert execution.events[-2:] == [("native_close", scenario.contract["cases"][0]["task_id"]), ("policy_close",)]


def test_changed_runtime_or_current_code_identity_rejected_before_dispatch(tmp_path, monkeypatch):
    scenario = Scenario(tmp_path)
    task = scenario.contract["cases"][0]["task_id"]
    frozen = deepcopy(scenario.binding)
    scenario.binding["identities"][task]["horizon"] += 1
    with pytest.raises(ValueError, match="runtime/code differs"):
        scenario.worker()
    scenario.binding = frozen
    sources = runner._sources()
    sources["runner.py"] = "f" * 64
    monkeypatch.setattr(runner, "_sources", lambda: sources)
    with pytest.raises(ValueError, match="runtime/code differs"):
        scenario.worker()
    assert scenario.ledger.attempts(scenario.stream) == []
    assert all(not e.natives and not e.policies for e in scenario.executions)


def _prepare_rgb_replay(tmp_path, monkeypatch, *, step=1, recover_after=1,
                        extra_drift=None, on_step=None, on_render=None):
    """Introduce only an after-step image glitch, never a reset/policy change."""
    scenario = Scenario(tmp_path)
    first, _ = scenario.worker(max_new_cases=1, capture=True)
    assert first.run()["cursor"] == 1
    attempts = scenario.ledger.attempts(scenario.stream)
    original_step = SyntheticNative.step

    def glitch(raw):
        raw[io.CAMERAS[2]][0, 0, 0] ^= np.uint8(1)
        return raw

    def native_step(native, action):
        result = original_step(native, action)
        if native.steps == step and native.reset_count == 2:
            glitch(result["observation"])
            if extra_drift in {"state", "rng"}:
                result["sim_state_sha256" if extra_drift == "state" else "rng_sha256"] = "f" * 64
            elif extra_drift == "shape":
                result["observation"][io.CAMERAS[0]] = np.zeros((255, 256, 3), dtype=np.uint8)
            elif extra_drift == "dtype":
                result["observation"][io.CAMERAS[0]] = result["observation"][io.CAMERAS[0]].astype(np.float32)
            if on_step:
                on_step(native)
        return result

    def rerender(native):
        native.render_calls = getattr(native, "render_calls", 0) + 1
        native.execution.events.append(("rerender", native.steps, native.render_calls))
        raw = native.raw()
        if recover_after is None or native.render_calls < recover_after:
            glitch(raw)
        if on_render:
            on_render(native, raw)
        return raw

    monkeypatch.setattr(SyntheticNative, "step", native_step)
    monkeypatch.setattr(SyntheticNative, "rerender_observation", rerender, raising=False)
    return scenario, attempts


@pytest.mark.parametrize("recover_after", [1, 2])
@pytest.mark.parametrize("step", [1, 6])
def test_replay_image_reread_is_exact_and_can_verify_last_budgeted_action(
        tmp_path, monkeypatch, recover_after, step):
    scenario, attempts = _prepare_rgb_replay(tmp_path, monkeypatch, step=step,
                                            recover_after=recover_after)
    resumed, execution = scenario.worker(max_actions=6)
    result = resumed.run()
    assert result["status"] == "budget_exhausted"
    assert result["cursor"] == result["replayed_cases"] == 1
    assert result["replayed_actions"] == result["attempted_native_actions"] == execution.step_calls == 6
    assert result["replayed_render_retries"] == recover_after
    assert not execution.policies and scenario.ledger.attempts(scenario.stream) == attempts
    native = execution.natives[0]
    assert native.closed and native.reset_count == 2 and len(native.actions) == 6
    events = result["replayed_render_retry_diagnostics"]
    assert [v["retry"] for v in events] == list(range(1, recover_after + 1))
    assert all(v["step"] == step and v["case_id"] == attempts[0]["case_id"] for v in events)
    assert [v["transition_equal"] for v in events] == [False] * (recover_after - 1) + [True]
    assert events[-1]["new_image_sha256"] == events[-1]["expected_image_sha256"]
    assert events[0]["original_image_sha256"][io.CAMERAS[2]] != events[0]["expected_image_sha256"][io.CAMERAS[2]]
    assert result["replayed_render_retry_diagnostics_omitted"] == 0
    assert len(result["replayed_render_retry_diagnostics_sha256"]) == 64


def test_two_failed_replay_rereads_preserve_original_first_difference(tmp_path, monkeypatch):
    scenario, attempts = _prepare_rgb_replay(tmp_path, monkeypatch, recover_after=None)
    resumed, execution = scenario.worker()
    result = resumed.run()
    assert result["status"] == "error" and "ReconstructionError" in result["error"]
    assert result["cursor"] == 1 and result["new_cases"] == result["replayed_cases"] == 0
    assert result["replayed_render_retries"] == 2 and execution.step_calls == 1
    events = result["replayed_render_retry_diagnostics"]
    assert all(not v["transition_equal"] for v in events)
    diagnostic = result["reconstruction_error"]
    assert diagnostic["path"] == "/after/observation/images/video.robot0_eye_in_hand/sha256"
    assert diagnostic["actual"]["canonical_sha256"] == sha(events[0]["original_image_sha256"][io.CAMERAS[2]])
    assert not execution.policies and scenario.ledger.attempts(scenario.stream) == attempts
    assert execution.natives[0].closed


@pytest.mark.parametrize("drift", ["state", "rng", "shape", "dtype", "orientation", "unknown_camera"])
def test_image_glitch_with_other_drift_is_never_rerendered(tmp_path, monkeypatch, drift):
    scenario, attempts = _prepare_rgb_replay(tmp_path, monkeypatch, extra_drift=drift)
    if drift in {"orientation", "unknown_camera"}:
        original = runner._transition

        def transition(*args):
            value = original(*args)
            if drift == "orientation":
                value["observation"]["images"][io.CAMERAS[0]]["orientation"] = "changed"
            else:
                value["observation"]["images"]["unknown-camera"] = deepcopy(value["observation"]["images"][io.CAMERAS[0]])
            return value

        monkeypatch.setattr(runner, "_transition", transition)
    resumed, execution = scenario.worker()
    result = resumed.run()
    assert result["status"] == "error" and result["cursor"] == 1
    assert result["replayed_render_retries"] == 0
    assert result["replayed_render_retry_diagnostics"] == []
    assert not any(e[0] == "rerender" for e in execution.events)
    assert not execution.policies and execution.step_calls == 1
    assert scenario.ledger.attempts(scenario.stream) == attempts


@pytest.mark.parametrize("interruption", ["cancelled", "wall_budget"])
@pytest.mark.parametrize("phase", ["before", "after"])
def test_reread_checks_cancellation_and_wall_budget_on_both_sides(
        tmp_path, monkeypatch, interruption, phase):
    active = {}

    def interrupt():
        if interruption == "cancelled":
            active["worker"].cancelled = lambda: True
        else:
            active["worker"].deadline = 0

    scenario, attempts = _prepare_rgb_replay(
        tmp_path, monkeypatch, on_step=(lambda native: interrupt()) if phase == "before" else None,
        on_render=(lambda native, raw: interrupt()) if phase == "after" else None)
    resumed, execution = scenario.worker()
    active["worker"] = resumed
    result = resumed.run()
    assert result["status"] == ("cancelled" if interruption == "cancelled" else "budget_exhausted")
    assert result["replayed_render_retries"] == (0 if phase == "before" else 1)
    assert result["replayed_actions"] == result["attempted_native_actions"] == execution.step_calls == 1
    assert result["cursor"] == 1 and result["replayed_cases"] == result["new_cases"] == 0
    assert not execution.policies and scenario.ledger.attempts(scenario.stream) == attempts
    if phase == "after":
        event = result["replayed_render_retry_diagnostics"][0]
        assert event["transition_equal"] is True and event["error_type"] == "StreamInterrupted"
    assert execution.natives[0].closed


@pytest.mark.parametrize("change", ["state", "exception"])
def test_reread_boundary_errors_or_new_state_drift_stop_without_a_second_call(tmp_path, monkeypatch, change):
    def invalid(native, raw):
        if change == "exception":
            raise RuntimeError("native same-state proof failed")
        raw[io.STATE_FIELDS[0][0]][0] += 0.25

    scenario, attempts = _prepare_rgb_replay(tmp_path, monkeypatch, on_render=invalid)
    resumed, execution = scenario.worker()
    result = resumed.run()
    assert result["status"] == "error" and result["replayed_render_retries"] == 1
    event = result["replayed_render_retry_diagnostics"][0]
    if change == "exception":
        assert event["error_type"] == "RuntimeError" and "same-state proof failed" in result["error"]
    else:
        assert event["remaining_image_only"] is False
        assert event["remaining_difference"]["path"] == "/after/observation/state/0"
        assert result["reconstruction_error"]["path"].endswith("eye_in_hand/sha256")
    assert not execution.policies and scenario.ledger.attempts(scenario.stream) == attempts
    assert execution.step_calls == 1 and execution.natives[0].closed


def test_reread_diagnostics_have_bounded_samples_and_a_chain_for_all_events(tmp_path):
    scenario = Scenario(tmp_path)
    worker, _ = scenario.worker()
    chain = None
    for index in range(40):
        event = {"case_id": "case-test", "step": index + 1, "retry": 1,
                 "new_image_sha256": {camera: "b" * 64 for camera in io.CAMERAS}}
        worker.replayed_render_retries += 1
        worker._record_render_retry(event)
        chain = sha({"previous": chain, "event": event})
    metrics = worker._render_retry_metrics()
    assert metrics["replayed_render_retries"] == 40
    assert len(metrics["replayed_render_retry_diagnostics"]) == 32
    assert metrics["replayed_render_retry_diagnostics_omitted"] == 8
    assert metrics["replayed_render_retry_diagnostics_sha256"] == chain


def test_normal_rollout_never_uses_replay_image_rereads(tmp_path, monkeypatch):
    scenario = Scenario(tmp_path, episodes=1)

    def forbidden(native):
        pytest.fail("Normal rollout must not reread a policy input")

    monkeypatch.setattr(SyntheticNative, "rerender_observation", forbidden, raising=False)
    worker, _ = scenario.worker()
    result = worker.run()
    assert result["status"] == "completed" and result["replayed_render_retries"] == 0
    already_done, execution = scenario.worker()
    completed = already_done.run()
    assert completed["status"] == "completed" and completed["replayed_render_retries"] == 0
    assert execution.natives == execution.policies == []
