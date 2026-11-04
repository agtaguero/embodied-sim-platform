"""One serial candidate with durable admission, native IO and a separate policy.

This worker boundary deliberately does not grant model or environment admission.
Its caller must freeze and validate those identities, own the worker lease, and
explicitly resume an interrupted ledger only after the old process has exited.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import time
import uuid

from . import io
from .policy import PolicyError, PolicyRemoteError
from ..native_episode_media import EpisodeMedia

MAX_ARTIFACT_BYTES = 8 * 1024**2


class CandidateCancelled(Exception):
    pass


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode()


def _artifact(path, value):
    raw = _json(value)
    if len(raw) > MAX_ARTIFACT_BYTES:
        raise ValueError("Candidate metadata exceeds its bounded artifact limit")
    with path.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        # Ledger references must never precede durable evidence.
        import os
        os.fsync(stream.fileno())
    return {"path": str(path), "sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw)}


def run_candidate(ledger, stream_id, native, policy, output_root, *, cancelled=lambda: False,
                  max_wall_seconds=1800, capture=True, outer_run_id=None):
    """Close the native worker even if pre-dispatch identity/RNG checks fail."""
    try:
        return _run_candidate(ledger, stream_id, native, policy, output_root, cancelled=cancelled,
                              max_wall_seconds=max_wall_seconds, capture=capture, outer_run_id=outer_run_id)
    except BaseException as original:
        try:
            native.close()
        except Exception as cleanup:
            raise RuntimeError(f"Candidate failed ({original}); native cleanup also failed ({cleanup})") from original
        raise


def _save_images(output, value, prefix):
    from PIL import Image
    images = {}
    for name, pixels in value["images"].items():
        path = output / f"{prefix}-{name}.png"
        with path.open("xb") as stream:
            Image.fromarray(pixels).save(stream, format="PNG")
            stream.flush()
            import os
            os.fsync(stream.fileno())
        raw = path.read_bytes()
        images[f"{prefix}_{name}"] = {"path": str(path), "sha256": hashlib.sha256(raw).hexdigest(),
                                     "size_bytes": len(raw), "shape": list(pixels.shape), "orientation": "upright"}
    return images


def _run_candidate(ledger, stream_id, native, policy, output_root, *, cancelled, max_wall_seconds, capture, outer_run_id):
    """Attempt only the cursor seed; preserve physical failures as final slots.

    native and policy are injected to keep simulators/model imports in their own
    worker processes. Production must use NativeRoboTwin/JsonPolicyProcess.
    No model RNG reseed, retry-until-success, or one-arm fallback occurs here.
    """
    if type(capture) is not bool:
        raise ValueError("Capture must be an explicit boolean")
    if outer_run_id is not None and (not isinstance(outer_run_id, str) or not 1 <= len(outer_run_id) <= 240):
        raise ValueError("Invalid outer run identifier")
    ownership = {"outer_run_id": outer_run_id} if outer_run_id is not None else {}
    if type(max_wall_seconds) not in (int, float) or not 1 <= max_wall_seconds <= 7200:
        raise ValueError("Candidate wall budget must be in [1,7200] seconds")
    output_root = Path(output_root)
    if not output_root.is_absolute() or output_root.is_symlink():
        raise ValueError("Candidate output root must be a private absolute directory")
    output_root.mkdir(parents=True, exist_ok=True)
    run_id = "rwc-" + uuid.uuid4().hex
    output = output_root / run_id
    output.mkdir()
    # Determine the policy cursor before opening a new candidate. A retry uses
    # its original start state; an advanced candidate inherits the previous end.
    context = ledger.cursor_context(stream_id)
    if context["state"]["status"] != "ready":
        raise ValueError("Explicit stopped-worker recovery is required before dispatch")
    if hashlib.sha256(_json(native.identity)).hexdigest() != context["state"]["binding"]["runtime_sha256"]:
        raise ValueError("Native worker identity differs from the frozen configuration")
    previous = context["current_attempt"]
    prior_document = previous["begin_document"] if previous else context["previous_finish"]
    expected = None
    if prior_document:
        wanted = "policy-before.json" if previous else "policy-after.json"
        matches = [item for item in prior_document.get("references", []) if Path(item["path"]).name == wanted]
        if len(matches) != 1:
            raise ValueError("Recorded policy RNG cursor is missing; unsafe automatic recovery refused")
        reference = matches[0]
        path = Path(reference["path"])
        if (path.is_symlink() or not path.resolve().is_relative_to(output_root.resolve())
                or reference["size_bytes"] > 8192):
            raise ValueError("Policy recovery reference leaves this execution's evidence root")
        content = path.read_bytes()
        if len(content) != reference["size_bytes"] or hashlib.sha256(content).hexdigest() != reference["sha256"]:
            raise ValueError("Persisted policy recovery state differs from its digest")
        expected = json.loads(content)
    current = policy.export_state()
    if current.get("identity_sha256") != context["state"]["binding"]["model_sha256"]:
        raise ValueError("Policy process identity differs from the frozen model binding")
    if expected is None and (current.get("forward_count") != 0 or current.get("rng") !=
                             {"implementation": "threefry2x32", "key_data": [0, 0]}):
        raise ValueError("A new configuration requires its frozen initial policy RNG")
    if expected is not None and current != expected:
        policy.restore_state(expected)  # Driver permits restoration only in a fresh process.
        current = policy.export_state()
        if current != expected:
            raise ValueError("Policy process did not restore the exact recorded RNG cursor")
    before_ref = _artifact(output / "policy-before.json", current)
    token = ledger.begin_candidate(stream_id, run_id=run_id, key=run_id + ":begin",
                                   references=[before_ref], metadata=ownership,
                                   expected_sequence=context["state"]["sequence"])
    deadline = time.monotonic() + max_wall_seconds
    phase, outcome, error, success, cleanup_error = "expert", None, None, False, None
    references, metadata, returned_actions, images = [before_ref], {}, 0, {}
    media = EpisodeMedia(output, enabled=capture, camera="cam_high", outer_run_id=outer_run_id,
                         width=320, height=240)
    media_time = None
    trace_path = output / "actions.jsonl"
    trace = trace_path.open("xb")
    trace_digest, trace_bytes = hashlib.sha256(), 0

    def check():
        if cancelled():
            raise CandidateCancelled("Candidate cancelled; preserve the unfinished seed")
        if time.monotonic() >= deadline:
            raise TimeoutError("Candidate wall budget exhausted; preserve the unfinished seed")

    def stage(name, data=None, refs=None):
        return ledger.record_stage(token, name, key=run_id + ":" + name,
                                   metadata=data, references=refs)

    def write_action(row):
        nonlocal trace_bytes
        content = _json(row) + b"\n"
        if trace_bytes + len(content) > MAX_ARTIFACT_BYTES:
            raise ValueError("Candidate trace exceeds its bounded artifact limit")
        trace.write(content)
        trace.flush()
        trace_digest.update(content)
        trace_bytes += len(content)

    try:
        check()
        expert = native.expert(token["candidate_seed"], token["slot_index"])
        references.append(_artifact(output / "expert.json", expert))
        check()
        if expert.get("cleanup_error"):
            raise RuntimeError("Expert environment cleanup failed: " + str(expert["cleanup_error"]))
        if expert.get("error"):
            outcome = "expert_unstable" if expert.get("unstable") else "expert_error"
            error = str(expert["error"])
        elif not (expert["plan_success"] and expert["check_success"]):
            outcome = "expert_invalid"
        else:
            stage("expert_validated", {"plan_success": True, "check_success": True}, references[-1:])
            phase = "setup"
            reset = native.reset(token["candidate_seed"], token["slot_index"], expert["episode_info"])
            media.origin = media_time = reset.get("simulation_time")
            references.append(_artifact(output / "initialization.json", reset))
            check()
            if reset["step_lim"] != ledger.state(stream_id)["binding"]["max_steps"]:
                raise RuntimeError("Native step limit differs from the frozen configuration")
            stage("evaluation_ready", {"native_step_limit": reset["step_lim"]}, references[-1:])
            phase = "prepare"
            policy.prepare_case(task_name=native.task_id, seed=token["candidate_seed"],
                                instruction=reset["instruction"], action_type="joint")
            stage("policy_prepared")
            phase = "reset"
            policy.reset()
            stage("policy_reset")
            stage("rollout_started")
            phase = "rollout"
            native_done = bool(reset.get("eval_success", False)) or reset.get("take_action_cnt", 0) >= reset["step_lim"]
            forwards = 0
            while not native_done:
                check()
                obs = io.observation(native.observation(), reset["instruction"])
                media.capture(obs["images"]["cam_high"], step=returned_actions, simulation_time=media_time)
                if capture and not images:
                    phase = "evidence"
                    images.update(_save_images(output, obs, "before"))
                    phase = "rollout"
                chunk = io.action_chunk(policy.predict_chunk(obs), max_actions=50)
                forwards += 1
                for offset, command in enumerate(chunk):
                    check()
                    command = io.action(command)
                    phase = "evidence"
                    before = io.summary(obs)
                    phase = "rollout"
                    transition = native.step(command)
                    media_time = transition.get("simulation_time")
                    returned_actions = native.returned_actions
                    success = bool(transition["eval_success"])
                    native_done = success or transition["take_action_cnt"] >= reset["step_lim"]
                    phase = "evidence"
                    write_action({"step": returned_actions, "chunk": forwards, "chunk_offset": offset,
                                  "action": command.tolist(), "observation": before, "transition": transition,
                                  "forward": getattr(policy, "last_forward", None)})
                    phase = "rollout"
                    if native_done:
                        break
                    # Native evaluator refreshes observations between chunk actions.
                    if offset + 1 < len(chunk):
                        obs = io.observation(native.observation(), reset["instruction"])
                        media.capture(obs["images"]["cam_high"], step=returned_actions, simulation_time=media_time)
            phase = "evidence"
            if capture:
                final_obs = io.observation(native.observation(), reset["instruction"])
                media.capture(final_obs["images"]["cam_high"], step=returned_actions, simulation_time=media_time)
                images.update(_save_images(output, final_obs, "after"))
            metadata["returned_policy_chunks"] = forwards
            phase = "rollout"
            outcome = "task_result"
    except PolicyError as exc:
        error, success = f"{type(exc).__name__}: {exc}", False
        cleanup_error = getattr(exc, "cleanup_error", None) or cleanup_error
        returned_actions = int(getattr(native, "returned_actions", 0)) if phase == "rollout" else 0
        if isinstance(exc, PolicyRemoteError) and phase == "rollout":
            outcome = "rollout_error" if returned_actions else "zero_action_error"
        elif phase in {"prepare", "reset"} and isinstance(exc, PolicyRemoteError):
            outcome = "prepare_error" if phase == "prepare" else "reset_error"
        else:
            outcome = "worker_error"
    except CandidateCancelled as exc:
        outcome, error, success = "cancelled", str(exc), False
    except TimeoutError as exc:
        # Transport timeout is an uncertain process boundary, not an official
        # returned policy error: do not turn it into a fresh candidate seed.
        outcome, error, success = "worker_error", str(exc), False
    except Exception as exc:
        error, success = f"{type(exc).__name__}: {exc}", False
        cleanup_error = getattr(exc, "cleanup_error", None) or cleanup_error
        returned_actions = int(getattr(native, "returned_actions", 0)) if phase == "rollout" else 0
        if phase == "rollout" and getattr(exc, "stage", None) not in {"evidence", "qualification"}:
            outcome = "rollout_error" if returned_actions else "zero_action_error"
        elif phase == "setup" and getattr(exc, "stage", None) == "instruction":
            stage("evaluation_ready", {"instruction_failed_after_setup": True})
            outcome = "instruction_error"
        elif (phase == "setup" and getattr(exc, "stage", None) in {"setup", "reset"}
              and not getattr(exc, "cleanup_error", None)):
            outcome = "setup_unstable" if getattr(exc, "unstable", False) else "setup_error"
        elif phase in {"prepare", "reset"}:
            outcome = "prepare_error" if phase == "prepare" else "reset_error"
        else:
            outcome = "worker_error"
    finally:
        import os
        try:
            trace.flush()
            os.fsync(trace.fileno())
            trace.close()
        except Exception as exc:
            outcome, success, error = "worker_error", False, f"Trace persistence failed: {type(exc).__name__}: {exc}"
        finally:
            try:
                trace.close()
            finally:
                try:
                    native.close()
                except Exception as exc:
                    cleanup_error = f"{type(exc).__name__}: {exc}"
    returned_actions = int(getattr(native, "returned_actions", returned_actions)) if phase in {"rollout", "evidence"} else 0
    # A verified remote infer exception still advances the official RNG stream.
    # An uncertain transport failure cannot advance the candidate cursor.
    if outcome != "worker_error":
        try:
            references.append(_artifact(output / "policy-after.json", policy.export_state()))
        except Exception as exc:
            outcome, success, error = "worker_error", False, f"Policy cursor persistence failed: {type(exc).__name__}: {exc}"
    references.append({"path": str(trace_path), "sha256": trace_digest.hexdigest(), "size_bytes": trace_bytes})
    recorded = media.finish(complete=outcome == "task_result")
    if recorded is not None:
        metadata["media"] = recorded
        if recorded.get("manifest"):
            references.append(recorded["manifest"])
    metadata.update(ownership)
    metadata.update(error=error[:2000] if error else None, phase=phase, cleanup_error=cleanup_error[:2000] if cleanup_error else None,
                    reference_pipeline_conformance="NOT_VERIFIED")
    result = {"token": token, "outcome": outcome, "success": success, "returned_actions": returned_actions,
              "metadata": metadata, "references": references, "images": images}
    result_ref = _artifact(output / "result.json", result)
    final = ledger.finish_candidate(token, outcome, key=run_id + ":finish", returned_actions=returned_actions,
                                    success=success, metadata=metadata, references=[result_ref, *references],
                                    post_candidate_halt="cleanup_error" if cleanup_error else None)
    return {**result, **final, "result_reference": result_ref}


def recover_finished_candidate(ledger, stream_id, output_root):
    """Reconcile a stopped worker's durable result before any interrupt/resume.

    The owner must confirm the old process exited first. A complete result is
    replayed through the same idempotent finish key, never as a new model rollout.
    Missing/torn evidence is an uncertain interruption, not a scored failure.
    """
    context = ledger.cursor_context(stream_id)
    if context["state"]["status"] != "running":
        return None
    attempt = context["current_attempt"]
    token = attempt["begin_document"]["token"]
    import re
    if not re.fullmatch(r"rwc-[0-9a-f]{32}", token["run_id"]):
        raise ValueError("Unregistered candidate artifact directory")
    root = Path(output_root).resolve()
    directory = root / token["run_id"]
    path = directory / "result.json"
    if not path.exists():
        return None
    if directory.is_symlink() or path.is_symlink() or path.stat().st_size > MAX_ARTIFACT_BYTES:
        raise ValueError("Invalid durable candidate result path or size")
    raw = path.read_bytes()
    result = json.loads(raw)
    if (set(result) != {"token", "outcome", "success", "returned_actions", "metadata", "references", "images"}
            or result["token"] != token):
        raise ValueError("Durable result does not match the active candidate")
    if result["metadata"].get("outer_run_id") != attempt["begin_document"].get("metadata", {}).get("outer_run_id"):
        raise ValueError("Durable candidate changed its outer run ownership")
    for reference in result["references"] + list(result["images"].values()):
        file = Path(reference["path"])
        if (file.is_symlink() or file.resolve().parent != directory or reference["size_bytes"] > MAX_ARTIFACT_BYTES):
            raise ValueError("Durable evidence leaves its candidate directory")
        content = file.read_bytes()
        if len(content) != reference["size_bytes"] or hashlib.sha256(content).hexdigest() != reference["sha256"]:
            raise ValueError("Durable candidate evidence digest differs")
    names = {Path(item["path"]).name for item in result["references"]}
    if "policy-before.json" not in names or "actions.jsonl" not in names:
        raise ValueError("Durable candidate evidence is incomplete")
    if result["outcome"] != "worker_error" and "policy-after.json" not in names:
        raise ValueError("Durable candidate has no terminal policy cursor")
    result_ref = {"path": str(path), "sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw)}
    final = ledger.finish_candidate(token, result["outcome"], key=token["run_id"] + ":finish",
                                    returned_actions=result["returned_actions"], success=result["success"],
                                    metadata=result["metadata"], references=[result_ref, *result["references"]],
                                    post_candidate_halt="cleanup_error" if result["metadata"].get("cleanup_error") else None)
    return {**result, **final, "result_reference": result_ref, "recovered_without_model_replay": True}
