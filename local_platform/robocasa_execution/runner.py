"""Ordered official episodes with conservative reconstruction after interruption.

The caller owns the exclusive worker lease and authorizes the frozen identities.
This module never claims that a database token proves process exit, or that a
MuJoCo XML/state snapshot restores controller/contact state midway through a run.
Recovery replays every committed action from the beginning of one seed stream,
checks each returned observation/physical state/RNG, then restores the policy RNG
at the first uncommitted episode. An incomplete episode is attempted again.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
from pathlib import Path
import time
import uuid

from . import io
from ..native_episode_media import EpisodeMedia
from .artifacts import EpisodeArtifacts
from .policy import (EXECUTION_HORIZON, _chunk, _digest, _json, _validate_state, _pack_action_chunk,
                     encode_observation)

SOURCE_FILES = ("runner.py", "artifacts.py", "ledger.py", "contract.py", "native.py",
                "io.py", "process.py", "policy.py", "worker.py", "probe.py",
                "../robotwin_execution/worker.py", "../robotwin_execution/policy.py", "../native_processes.py",
                "../native_episode_media.py", "../media.py")
INITIAL_RNG = {"implementation": "threefry2x32", "key_data": [0, 0]}
MAX_REPLAY_RENDER_DIAGNOSTICS = 32


class ReconstructionError(ValueError):
    """Persisted evidence cannot reproduce the frozen completed prefix."""

    def __init__(self, message, *, diagnostic=None):
        super().__init__(message)
        self.diagnostic = diagnostic


class StreamInterrupted(Exception):
    def __init__(self, outcome, message):
        super().__init__(message)
        self.outcome = outcome


def _hash(value):
    return _digest(_json(value))


_MISSING = object()


def _first_difference(expected, actual, path):
    """Locate one unequal JSON leaf; this never decides replay acceptance."""
    if expected == actual:
        return None
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key in sorted(expected.keys() | actual.keys()):
            token = key.replace("~", "~0").replace("/", "~1")
            found = _first_difference(expected.get(key, _MISSING), actual.get(key, _MISSING),
                                      path + "/" + token)
            if found is not None:
                return found
    elif isinstance(expected, list) and isinstance(actual, list):
        for index in range(max(len(expected), len(actual))):
            found = _first_difference(expected[index] if index < len(expected) else _MISSING,
                                      actual[index] if index < len(actual) else _MISSING,
                                      path + "/" + str(index))
            if found is not None:
                return found
    return path, expected, actual


def _reconstruction_diagnostic(case_id, step, expected, actual):
    """Only bounded paths, types and canonical hashes; no observation payloads."""
    def leaf(value):
        return {"type": "missing" if value is _MISSING else type(value).__name__,
                "canonical_sha256": None if value is _MISSING else _hash(value)}

    try:
        found = _first_difference(expected, actual, "/after")
        if found is None:
            return None
        path, before, after = found
        value = {"case_id": case_id, "step": step, "path": path,
                 "expected": leaf(before), "actual": leaf(after)}
        # Never truncate a field path into a misleading location. If optional
        # diagnostics cannot fit, retain the original strict replay failure.
        return value if len(_json(value)) <= 2048 else None
    except (RecursionError, TypeError, ValueError):
        return None


def _image_hashes(transition):
    images = transition["observation"]["images"]
    if not isinstance(images, dict) or set(images) != set(io.CAMERAS):
        raise ValueError("Replay requires exactly the three frozen cameras")
    hashes = {camera: images[camera]["sha256"] for camera in io.CAMERAS}
    if any(not isinstance(value, str) or len(value) != 64
           or any(c not in "0123456789abcdef" for c in value) for value in hashes.values()):
        raise ValueError("Replay camera SHA256 is invalid")
    return hashes


def _only_image_sha_differences(expected, actual):
    """Permit a reread only when removing known camera SHAs makes all fields equal."""
    try:
        _image_hashes(expected)
        _image_hashes(actual)
        before, after = deepcopy(expected), deepcopy(actual)
        for value in (before, after):
            for camera in io.CAMERAS:
                del value["observation"]["images"][camera]["sha256"]
        return expected != actual and before == after
    except (KeyError, TypeError, ValueError):
        return False


def _sources():
    return {name: hashlib.sha256((Path(__file__).parent / name).read_bytes()).hexdigest()
            for name in SOURCE_FILES}


def freeze_runtime(identities, *, identity_scope="complete"):
    """Freeze already inspected native identities; does not grant admission."""
    if not isinstance(identities, dict) or not identities:
        raise ValueError("Native task identities are required")
    if identity_scope not in {"complete", "preconstruction"}:
        raise ValueError("Unknown native identity scope")
    for task, value in identities.items():
        if (not isinstance(value, dict) or value.get("task_id") != task
                or value.get("profile") != io.PROFILE
                or type(value.get("horizon")) is not int or value["horizon"] < 1):
            raise ValueError("Invalid native task identity")
    value = {"schema": "robocasa-execution-runtime.v1", "profile": io.PROFILE,
             "identity_scope": identity_scope, "identities": deepcopy(identities), "platform_source_sha256": _sources()}
    value["sha256"] = _hash(value)
    return value


def _validate_runtime(binding, expected, cases, split):
    if (not isinstance(binding, dict) or binding.get("schema") != "robocasa-execution-runtime.v1"
            or binding.get("profile") != io.PROFILE or binding.get("sha256") != expected
            or binding.get("identity_scope") not in {"complete", "preconstruction"}
            or _hash({k: v for k, v in binding.items() if k != "sha256"}) != expected
            or binding.get("platform_source_sha256") != _sources()):
        raise ValueError("Frozen RoboCasa execution runtime/code differs")
    identities = binding["identities"]
    if set(identities) != {case["task_id"] for case in cases}:
        raise ValueError("Runtime must freeze exactly the selected native tasks")
    for case in cases:
        identity = identities[case["task_id"]]
        if (identity.get("task_id") != case["task_id"] or identity.get("split") != split
                or identity.get("horizon") != case["max_steps"] or identity.get("profile") != io.PROFILE):
            raise ValueError("Frozen runtime task/split/horizon differs from the case")


def _boundary(value):
    # Before the very first explicit np.seed, ambient interpreter RNG has no
    # effect on the official stream. All later task/episode RNG is compared.
    value = deepcopy(value)
    if value.get("initialize_numpy") is True:
        value.pop("constructor_rng_before", None)
    return value


def _transition(result, step, horizon):
    if (result.get("steps") != step or result.get("native_timestep") != step
            or result.get("action_dim") != 12
            or any(type(result.get(k)) is not bool for k in ("success", "terminated", "truncated"))):
        raise ValueError("Native transition has an invalid control count or result")
    if not result["success"] and (result["terminated"] or result["truncated"]) and step < horizon:
        raise ValueError("Native episode stopped before its official horizon")
    for key in ("sim_state_sha256", "rng_sha256"):
        value = result.get(key)
        if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
            raise ValueError("Native transition lacks physical state/RNG evidence")
    value = {k: deepcopy(v) for k, v in result.items() if k != "observation"}
    value["observation"] = io.summary(io.observation(result["observation"]))
    _json(value)  # Reject non-finite or non-JSON evidence before publishing it.
    return value


def _forward(state, observation, actions, evidence, model, allow_synthetic):
    _validate_state(state, model)
    chunk = _chunk(actions)
    if (not isinstance(evidence, dict) or evidence.get("identity_sha256") != model
            or type(evidence.get("index")) is not int or evidence["index"] != state["forward_count"] + 1
            or evidence.get("rng_before") != state["rng"]
            or evidence.get("observation_sha256") != encode_observation(observation)["observation_sha256"]
            or evidence.get("actions_sha256") != _digest(chunk.astype("<f4").tobytes())
            or (evidence.get("real_model_forward") is not True and not allow_synthetic)):
        raise ValueError("Policy forward evidence differs from the frozen observation/chunk/RNG")
    after = {**state, "forward_count": evidence["index"], "rng": deepcopy(evidence["rng_after"])}
    _validate_state(after, model)
    return chunk, after


class OrderedRunner:
    """One invocation owns fresh native and policy processes for one seed stream.

    Factories are injectable for isolated contract tests. The production worker
    must use NativeRoboCasa and JsonPolicyProcess with admitted frozen bindings.
    Cooperative budgets include reconstruction; its supervisor supplies hard
    process deadlines for blocking constructors, rendering, and inference.
    """

    def __init__(self, ledger, stream_id, artifact_root, runtime_binding, *, native_factory,
                 policy_factory, owner_id, cancelled=lambda: False, max_wall_seconds=3600,
                 max_actions=500_000, max_new_cases=2500, allow_synthetic=False, capture=True):
        if type(max_wall_seconds) not in (int, float) or not 1 <= max_wall_seconds <= 86_400:
            raise ValueError("Stream wall budget must be in [1,86400] seconds")
        if type(max_actions) is not int or not 1 <= max_actions <= 20_000_000:
            raise ValueError("Stream action budget must be in [1,20000000]")
        if type(max_new_cases) is not int or not 1 <= max_new_cases <= 2500:
            raise ValueError("Stream case budget must be in [1,2500]")
        if type(allow_synthetic) is not bool:
            raise ValueError("Synthetic mode must be explicit")
        if type(capture) is not bool:
            raise ValueError("Capture must be an explicit boolean")
        self.ledger, self.stream_id = ledger, stream_id
        self.store = EpisodeArtifacts(artifact_root)
        self.context = ledger.context(stream_id)
        self.binding, self.cases = self.context["binding"], self.context["cases"]
        self.split = self.binding["contract"]["split"]
        _validate_runtime(runtime_binding, self.binding["runtime_sha256"], self.cases, self.split)
        if self.context["active_attempt"]:
            raise ValueError("Active attempt requires verified process exit and explicit ledger recovery")
        self.identities = runtime_binding["identities"]
        self.identity_scope = runtime_binding["identity_scope"]
        self.native_factory, self.policy_factory = native_factory, policy_factory
        self.owner_id, self.cancelled = owner_id, cancelled
        self.max_wall_seconds, self.max_actions, self.max_new_cases = max_wall_seconds, max_actions, max_new_cases
        self.allow_synthetic = allow_synthetic
        self.capture = capture
        self.native = self.policy = None
        self.task = None
        self.actions = self.replayed_actions = self.replayed_cases = self.new_cases = 0
        self.replayed_render_retries = 0
        self.render_retry_diagnostics = []
        self.render_retry_diagnostics_sha256 = None
        self.used = False

    def _check(self, *, action=False):
        if self.cancelled():
            raise StreamInterrupted("cancelled", "Worker cancellation requested")
        if time.monotonic() >= self.deadline or (action and self.actions >= self.max_actions):
            raise StreamInterrupted("budget_exhausted", "Worker wall/action budget exhausted")

    def _open(self, case):
        self._check()
        if self.task != case["task_id"]:
            if self.native is not None:
                self.native.close()
                self.native = None
            first = self.task is None
            expected = self.identities[case["task_id"]]
            options = {"identity_scope": "preconstruction"} if self.identity_scope == "preconstruction" else {}
            self.native = self.native_factory(task_id=case["task_id"], split=self.split,
                                              seed=self.binding["seed"], expected_identity=deepcopy(expected),
                                              initialize_numpy=first, **options)
            actual = self.native.identity
            projected = {k: v for k, v in actual.items() if k != "native_contract"} if options else actual
            if projected != expected or self.native.identity_sha256 != _hash(actual):
                raise ValueError("Constructed native runtime differs from the frozen identity")
            self.task = case["task_id"]
        self._check()
        raw, initial = self.native.reset()  # Never reseed at episode boundaries.
        if (initial.get("identity_sha256") != self.native.identity_sha256
                or initial.get("steps") != 0 or initial.get("native_timestep") != 0
                or initial.get("seed") != self.binding["seed"]
                or initial.get("episode_reset_count") != case["episode_index"] + 1
                or initial.get("constructor_reset_count") != 1
                or initial.get("reset_seed_argument") is not None
                or initial.get("initial_observation") != io.summary(io.observation(raw))):
            raise ValueError("Native initial scene/reset position differs from its ordered case")
        return io.observation(raw), initial

    def _step(self, action, step, horizon):
        action = io.action(action)
        self._check(action=True)
        self.actions += 1  # Attempted work counts even if native step raises.
        result = self.native.step(action)
        return io.observation(result["observation"]), _transition(result, step, horizon)

    def _record_render_retry(self, event):
        self.render_retry_diagnostics_sha256 = _hash({
            "previous": self.render_retry_diagnostics_sha256, "event": event})
        if len(self.render_retry_diagnostics) < MAX_REPLAY_RENDER_DIAGNOSTICS:
            self.render_retry_diagnostics.append(event)

    def _render_retry_metrics(self):
        return {"replayed_render_retries": self.replayed_render_retries,
                "replayed_render_retry_diagnostics": self.render_retry_diagnostics,
                "replayed_render_retry_diagnostics_omitted": (
                    self.replayed_render_retries - len(self.render_retry_diagnostics)),
                "replayed_render_retry_diagnostics_sha256": self.render_retry_diagnostics_sha256}

    def _replay_observation(self, case, step, obs, expected, actual):
        """At most two same-state camera rereads; final transition equality stays exact.

        Only replay uses this path. The native boundary must prove rerendering
        leaves physics, controllers, RNG, counters and context unchanged. Wall
        budget/cancellation are checked on both sides; rereads consume no action.
        """
        diagnostic = _reconstruction_diagnostic(case["case_id"], step, expected, actual)
        if _only_image_sha_differences(expected, actual):
            original = _image_hashes(actual)
            for retry in (1, 2):
                self._check()
                self.replayed_render_retries += 1
                event = {"case_id": case["case_id"], "step": step, "retry": retry,
                         "expected_image_sha256": _image_hashes(expected),
                         "original_image_sha256": original,
                         "before_image_sha256": _image_hashes(actual)}
                try:
                    obs = io.observation(self.native.rerender_observation())
                    actual = {**actual, "observation": io.summary(obs)}
                    event.update(new_image_sha256=_image_hashes(actual),
                                 transition_equal=actual == expected,
                                 remaining_image_only=_only_image_sha_differences(expected, actual))
                    if actual != expected:
                        event["remaining_difference"] = _reconstruction_diagnostic(
                            case["case_id"], step, expected, actual)
                    self._check()
                except Exception as exc:
                    event["error_type"] = type(exc).__name__
                    raise
                finally:
                    self._record_render_retry(event)
                if actual == expected:
                    return obs, actual
                if not event["remaining_image_only"]:
                    break
        raise ReconstructionError("Native observation/state/RNG differs after a replayed action",
                                  diagnostic=diagnostic)

    def _replay(self, attempt, previous):
        case = self.cases[self.replayed_cases]
        if attempt["case_id"] != case["case_id"] or attempt["case_index"] != self.replayed_cases:
            raise ReconstructionError("Completed ledger prefix is not contiguous")
        refs = {item["path"]: item for item in attempt["references"]}
        roles = attempt["metadata"].get("roles", {})
        required = {"initial", "trajectory", "final"}
        captured = {"initial_observation", "final_observation"}
        image_roles = set(roles) - {"media"}
        if image_roles not in (required, required | captured) or set(roles.values()) != set(refs):
            raise ReconstructionError("Completed episode evidence roles are incomplete")
        if "media" in roles:
            if attempt["metadata"].get("media", {}).get("manifest") != refs[roles["media"]]:
                raise ReconstructionError("Episode media reference differs from its ledger metadata")
            self.store.read_json(refs[roles["media"]])
        initial, final = (self.store.read_json(refs[roles[name]]) for name in ("initial", "final"))
        for value in (initial, final):
            if value.get("case_id") != case["case_id"] or value.get("attempt_id") != attempt["attempt_id"]:
                raise ReconstructionError("Episode evidence belongs to another case/attempt")
        state = initial["policy_before"]
        _validate_state(state, self.binding["model_sha256"])
        if previous is None:
            if state["forward_count"] != 0 or state["rng"] != INITIAL_RNG:
                raise ReconstructionError("Completed stream did not start from the official policy RNG")
        elif state != previous:
            raise ReconstructionError("Policy RNG is discontinuous across completed episodes")
        obs, actual = self._open(case)
        if _boundary(actual) != _boundary(initial["native"]):
            raise ReconstructionError("Native reset/RNG/scene differs during prefix reconstruction")
        if "initial_observation" in roles and self.store.read_json(refs[roles["initial_observation"]]) != encode_observation(obs):
            raise ReconstructionError("Captured initial cameras differ from the replayed observation")
        count, ended, success, chunk = 0, False, False, None
        for row in self.store.iterate_jsonl(refs[roles["trajectory"]]):
            self._check(action=True)
            if ended or count >= case["max_steps"] or row.get("step") != count + 1:
                raise ReconstructionError("Trajectory repeats/skips actions or continues after the episode ended")
            offset = count % EXECUTION_HORIZON
            if row.get("chunk_offset") != offset or row.get("before") != io.summary(obs):
                raise ReconstructionError("Trajectory chunk order or input observation differs")
            if offset == 0:
                chunk, state = _forward(state, obs, row["chunk"], row["forward"],
                                        self.binding["model_sha256"], self.allow_synthetic)
            elif "chunk" in row or "forward" in row:
                raise ReconstructionError("Trajectory introduced an extra inference within a chunk")
            if row.get("action") != chunk[offset].tolist() or row.get("forward_index") != state["forward_count"]:
                raise ReconstructionError("Executed action differs from the committed policy chunk")
            obs, result = self._step(chunk[offset], count + 1, case["max_steps"])
            self.replayed_actions += 1
            if result != row["after"]:
                obs, result = self._replay_observation(case, count + 1, obs, row["after"], result)
            count += 1
            success = result["success"]
            ended = success or count == case["max_steps"]
        outcome = "success" if success else "task_failure"
        if "final_observation" in roles and self.store.read_json(refs[roles["final_observation"]]) != encode_observation(obs):
            raise ReconstructionError("Captured final cameras differ from the replayed observation")
        if (not ended or count != attempt["steps"] or success != attempt["success"]
                or attempt["outcome"] != outcome or final.get("steps") != count
                or final.get("success") != success or final.get("outcome") != outcome
                or final.get("policy_after") != state
                or _boundary(final["native"]) != _boundary(self.native.snapshot())):
            raise ReconstructionError("Completed episode final state/result/RNG differs")
        self.replayed_cases += 1
        return state

    def _policy(self, previous):
        self._check(action=True)
        self.policy = self.policy_factory()
        state = self.policy.export_state()
        _validate_state(state, self.binding["model_sha256"])
        if state["forward_count"] != 0 or state["rng"] != INITIAL_RNG:
            raise ValueError("Worker requires a fresh policy process with initial key zero")
        if previous is not None:
            self.policy.restore_state(previous)
            state = self.policy.export_state()
            if state != previous:
                raise ValueError("Policy did not restore the verified episode-boundary RNG")
        return state

    def _episode(self, case, state):
        context = self.ledger.context(self.stream_id)
        attempt_id = uuid.uuid4().hex
        token = self.ledger.begin(self.stream_id, attempt_id=attempt_id, owner_id=self.owner_id,
                                  expected_sequence=context["sequence"])
        if token["case_id"] != case["case_id"]:
            raise ValueError("Case cursor changed before dispatch")
        prefix = f"{self.stream_id}/{attempt_id}"
        refs, roles, writer = [], {}, None
        steps, success, outcome, error, phase = 0, False, "error", None, "reset"
        media = EpisodeMedia(self.store.root / prefix, enabled=self.capture, camera=io.CAMERAS[0],
                             outer_run_id=self.owner_id, width=256, height=256)
        before = deepcopy(state)
        actions_before = self.actions

        def save(role, value):
            ref = self.store.write_json(f"{prefix}/{role}.json", value)
            refs.append(ref)
            roles[role] = ref["path"]

        try:
            obs, initial = self._open(case)
            media.origin = initial.get("simulation_time")
            media.capture(obs["images"][io.CAMERAS[0]], step=0, simulation_time=media.origin)
            save("initial", {"schema": "robocasa-episode-initial.v1", "case_id": case["case_id"],
                             "attempt_id": attempt_id, "native": initial, "policy_before": before})
            if self.capture:
                save("initial_observation", encode_observation(obs))
            phase = "policy_prepare"
            self._check()
            self.policy.prepare_case(task_id=case["task_id"], eval_seed=case["eval_seed"],
                                     episode_index=case["episode_index"], instruction=obs["instruction"])
            self.policy.reset()
            if self.policy.export_state() != before:
                raise ValueError("Policy prepare/reset changed its continuous RNG stream")
            writer = self.store.trajectory(f"{prefix}/trajectory.jsonl")
            phase = "rollout"
            while steps < case["max_steps"] and not success:
                self._check(action=True)
                chunk = self.policy.predict_chunk(obs)
                evidence = deepcopy(self.policy.last_forward)
                chunk, state = _forward(state, obs, chunk, evidence, self.binding["model_sha256"], self.allow_synthetic)
                for offset, action in enumerate(chunk[:EXECUTION_HORIZON]):
                    action = io.action(action)
                    row = {"step": steps + 1, "chunk_offset": offset, "forward_index": state["forward_count"],
                           "before": io.summary(obs), "action": action.tolist()}
                    if offset == 0:
                        row.update(chunk=_pack_action_chunk(chunk), forward=evidence)
                    obs, result = self._step(action, steps + 1, case["max_steps"])
                    steps += 1
                    media.capture(obs["images"][io.CAMERAS[0]], step=steps,
                                  simulation_time=result.get("simulation_time"))
                    row["after"] = result
                    writer.append(row)
                    success = result["success"]
                    if success or steps == case["max_steps"]:
                        break
            phase = "finalize"
            if self.policy.export_state() != state:
                raise ValueError("Final policy RNG differs from acknowledged forward evidence")
            outcome = "success" if success else "task_failure"
            ref = writer.finish()
            refs.append(ref)
            roles["trajectory"] = ref["path"]
            if self.capture:
                save("final_observation", encode_observation(obs))
            save("final", {"schema": "robocasa-episode-final.v1", "case_id": case["case_id"],
                           "attempt_id": attempt_id, "native": self.native.snapshot(), "policy_after": state,
                           "steps": steps, "success": success, "outcome": outcome})
        except Exception as exc:
            outcome = exc.outcome if isinstance(exc, StreamInterrupted) else "error"
            error = f"{type(exc).__name__}: {exc}"[:2048]
            # An interrupted episode may have consumed unreturned actions or RNG.
            # Preserve its reason/evidence; retry only in a fresh reconstructed worker.
            success = False
            if writer is not None and "trajectory" not in roles:
                try:
                    ref = writer.finish()
                    refs.append(ref)
                    roles["trajectory"] = ref["path"]
                except Exception:
                    pass  # Partial file is unreferenced, never silently adopted.
        finally:
            if writer is not None:
                writer.close()
        recorded = media.finish(complete=outcome in {"success", "task_failure"})
        if recorded is not None and recorded.get("manifest"):
            ref = {**recorded["manifest"], "path": f"{prefix}/media.json"}
            recorded["manifest"] = ref
            refs.append(ref)
            roles["media"] = ref["path"]
        attempt = self.ledger.finish(token, outcome=outcome, steps=steps, success=success,
                                     metadata={"schema": "robocasa-episode-result.v1", "roles": roles,
                                               **({"media": recorded} if recorded is not None else {}),
                                               "phase": phase, "error": error,
                                               "attempted_native_actions": self.actions - actions_before,
                                               "reference_pipeline_conformance": "NOT_VERIFIED",
                                               "official_score_available": False,
                                               "synthetic_test": self.allow_synthetic},
                                     references=refs, key=f"{attempt_id}:finish")
        return attempt, state

    def run(self):
        if self.used:
            raise ValueError("A stream runner cannot be reused after native/policy cleanup")
        self.used = True
        self.deadline = time.monotonic() + self.max_wall_seconds
        result = {"status": "completed", "error": None, "last_attempt": None}
        cleanup = []
        try:
            if self.context["cursor"] == len(self.cases):
                return {**result, "cursor": len(self.cases), "new_cases": 0, "replayed_cases": 0,
                        "replayed_actions": 0, **self._render_retry_metrics()}
            previous = None
            while self.replayed_cases < self.context["cursor"]:
                page = self.ledger.completed(self.stream_id, offset=self.replayed_cases, limit=100)
                if not page:
                    raise ReconstructionError("Completed ledger prefix is missing")
                for attempt in page:
                    previous = self._replay(attempt, previous)
            state = self._policy(previous)
            for case in self.cases[self.context["cursor"]:]:
                if self.new_cases >= self.max_new_cases:
                    result["status"] = "case_budget_reached"
                    break
                self._check(action=True)
                attempt, state = self._episode(case, state)
                result["last_attempt"] = attempt
                if attempt["outcome"] not in {"success", "task_failure"}:
                    result.update(status=attempt["outcome"], error=attempt["metadata"]["error"])
                    break
                self.new_cases += 1
        except Exception as exc:
            result.update(status=exc.outcome if isinstance(exc, StreamInterrupted) else "error",
                          error=f"{type(exc).__name__}: {exc}"[:2048])
            if isinstance(exc, ReconstructionError) and exc.diagnostic is not None:
                result["reconstruction_error"] = exc.diagnostic
        finally:
            for name, resource in (("native", self.native), ("policy", self.policy)):
                if resource is not None:
                    try:
                        resource.close()
                    except Exception as exc:
                        cleanup.append(f"{name}: {type(exc).__name__}: {exc}"[:2048])
        if cleanup:
            result.update(status="error", cleanup_errors=cleanup)
        return {**result, "cursor": self.ledger.context(self.stream_id)["cursor"], "new_cases": self.new_cases,
                "replayed_cases": self.replayed_cases, "replayed_actions": self.replayed_actions,
                "attempted_native_actions": self.actions, **self._render_retry_metrics()}
