#!/usr/bin/env python3
"""Validate one real generator through its frozen service/worker lifecycle.

This CLI never changes HTTP admission and never writes the repository's capability
gate. Evidence is emitted to a separate file for review and deliberate merging.
Formal targets remain at least 10 episodes. Positive audited results below that
target can emit separate partial admission evidence. Smaller explicit targets
remain diagnostics and cannot emit capability admission evidence.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from local_platform.execution_capacity import ExecutionCapacity
from local_platform.generation.acceptance import (MIN_FORMAL_EPISODES,
    admission_evidence_fields, validation_scope)


class ValidationManager:
    def __init__(self, directory, *, capacity=None):
        self.directory = directory
        self.compute_lock = capacity if capacity is not None else ExecutionCapacity(directory)

    def config(self):
        return {}

    @staticmethod
    def terminate(process):
        if process.poll() is not None:
            return
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=10)
        except ProcessLookupError:
            pass


def check_dataset(directory, *, allow_partial=False):
    import numpy as np
    from local_platform.data_assets.dataset import iter_episodes, iter_transitions, read_manifest
    manifest = read_manifest(directory)
    states = {"READY", "PARTIAL"} if allow_partial else {"READY"}
    if (manifest["status"] not in states or manifest.get("native_success_verified") is not True
            or not manifest.get("accepted_episodes")):
        raise ValueError("Validation requires a nonempty admitted-state dataset verified by native execution")
    episodes, command_count, image_samples = [], 0, 0
    for metadata, arrays in iter_episodes(directory, manifest):
        if metadata["quality"].get("accepted") is not True or metadata["quality"].get("native_success") is not True:
            raise ValueError("Validation requires successful accepted native episodes")
        steps = metadata["T"]
        commands = [name for name in arrays if name.startswith("command__")]
        observations = [name for name in arrays if name.startswith("obs__")]
        images = [name for name in observations if arrays[name].dtype == np.uint8 and
                  arrays[name].ndim == 4 and arrays[name].shape[-1] == 3]
        if not images or not commands:
            raise ValueError("Generated episode lacks real RGB observations or controller commands")
        if any(len(arrays[name]) != steps for name in commands) or any(len(arrays[name]) != steps + 1 for name in observations):
            raise ValueError("Training episode T+1/T contract failed")
        if not all(int(np.ptp(arrays[name][0])) > 0 for name in images):
            raise ValueError("Recorded RGB observation is a constant image")
        changed = any(not np.array_equal(arrays[name][0], arrays[name][-1]) for name in images)
        if not changed:
            raise ValueError("RGB observations did not change throughout a completed robot trajectory")
        command_count += steps
        image_samples += sum(len(arrays[name]) for name in images)
        episodes.append({"candidate_id": metadata["candidate_id"], "episode_sha256": metadata["sha256"],
                         "steps": steps, "observation_frames": steps + 1, "command_fields": commands,
                         "rgb_fields": images, "rgb_changed": changed, "source_family_id": metadata["source_family_id"],
                         "native_success": metadata["quality"].get("native_success")})
    reader_steps = sum(1 for _ in iter_transitions(directory))
    if reader_steps != command_count:
        raise ValueError("Training reader does not reproduce the recorded transition count")
    return {"dataset_id": manifest["id"], "dataset_sha256": manifest["sha256"],
            "accepted_episodes": len(episodes), "commands": command_count, "training_reader_transitions": reader_steps,
            "rgb_observation_samples": image_samples, "t_plus_one_contract": "passed", "episodes": episodes}


def _evidence_path(path):
    """Project-relative evidence location, so a reviewed gate does not name one checkout."""
    path = Path(path).resolve()
    return path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else str(path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recipe-id", required=True)
    parser.add_argument("--data-dir", type=Path, required=True, help="Dedicated validation data directory; never the live platform directory")
    parser.add_argument("--runtime-root", type=Path, default=ROOT)
    parser.add_argument("--episodes", type=int, default=MIN_FORMAL_EPISODES,
                        help="Formal target (default 10); smaller explicit targets are diagnostics only")
    parser.add_argument("--max-candidates", type=int, default=10)
    parser.add_argument("--max-wall-seconds", type=int, default=600)
    parser.add_argument("--max-steps", type=int, default=1000)
    parser.add_argument("--max-bytes", type=int, default=512 * 1024**2)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--source-dataset-id")
    parser.add_argument("--split", choices=("TRAIN", "DEV"), default="TRAIN")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--evidence-output", type=Path, help="Optional separate evidence JSON to merge after review")
    args = parser.parse_args(argv)
    if args.evidence_output and args.episodes < MIN_FORMAL_EPISODES:
        parser.error("Admission evidence requires a formal target of at least 10; omit --evidence-output for a diagnostic")
    data_dir, runtime_root = args.data_dir.resolve(), args.runtime_root.resolve()
    if (data_dir / "platform.sqlite3").exists() or data_dir == runtime_root / ".local-data":
        parser.error("Use a dedicated validation directory, not the live platform data directory")
    os.environ["SIM_PLATFORM_RUNTIME_ROOT"] = str(runtime_root)
    from local_platform.generation import catalog
    from local_platform.data_assets.dataset import atomic_json, read_json
    from local_platform.native.content import digest
    from local_platform.generation_control.service import GenerationService, TERMINAL
    protected_gates = {catalog.EVIDENCE_PATH.resolve(),
                       (ROOT / "docs/validation/validation-generation-capabilities.json").resolve()}
    for output in (args.evidence_output, args.report):
        if output is not None and output.resolve() in protected_gates:
            parser.error("Validation outputs must be separate from both the current capability gate "
                         "and the read-only historical gate; review new evidence before merging")
    data_dir.mkdir(parents=True, exist_ok=True)
    report_path = args.report or data_dir / ("validation-" + args.recipe_id.replace("/", "_") + ".json")
    started = datetime.now(timezone.utc).isoformat()
    report = {"schema_version": "generation-capability-validation.v1", "created_at": started,
              "recipe_id": args.recipe_id, "status": "failed", "data_directory": str(data_dir),
              "runtime_root": str(runtime_root), "gate_modified": False,
              "validation_scope": validation_scope(args.episodes)}

    def internal_catalog():
        current = catalog.get_catalog({}, refresh=True, recipe_ids=[args.recipe_id])
        selected = next((item for item in current["items"] if item["id"] == args.recipe_id), None)
        if selected is None:
            raise ValueError("Unknown generation recipe: " + args.recipe_id)
        # Bypass only the evidence gate for this offline validation process.
        # Asset/runtime/source failures remain admission failures.
        if not selected.get("available") and selected.get("reason") != "该任务／方法／后端尚未完成当前版本的完整轨迹生成验收":
            raise ValueError("Runtime/asset admission failed: " + str(selected.get("reason")))
        selected = dict(selected, available=True, reason="")
        return {"items": [selected], "coverage": []}

    manager, service, job_id = None, None, None
    try:
        selected = internal_catalog()["items"][0]
        report.update(identity_sha256=selected["identity_sha256"], execution=selected["execution"], method=selected["method"])
        manager = ValidationManager(data_dir)
        manager.compute_lock.start()
        service = GenerationService(manager, internal_catalog)
        service.start()
        request = {"recipe_id": args.recipe_id, "target_episodes": args.episodes, "max_candidates": args.max_candidates,
                   "max_wall_seconds": args.max_wall_seconds, "max_steps": args.max_steps, "max_bytes": args.max_bytes,
                   "seed": args.seed, "source_dataset_id": args.source_dataset_id, "split": args.split}
        plan = service.create_plan(request)
        report.update(plan_id=plan["id"], plan_sha256=plan["sha256"], worker_code_sha256=plan["worker_code_sha256"])
        job = service.submit(plan["id"])
        job_id = job["id"]
        report["generation_id"] = job_id
        previous, deadline = None, time.monotonic() + args.max_wall_seconds + 120
        while True:
            job = service.job(job_id)
            progress = (job["status"], job["attempted_candidates"], job["accepted_episodes"])
            if progress != previous:
                print(json.dumps({"generation_id": job_id, "status": progress[0], "attempted_candidates": progress[1], "accepted_episodes": progress[2]}), flush=True)
                previous = progress
            if job["status"] in TERMINAL:
                break
            if time.monotonic() > deadline:
                service.cancel(job_id)
                raise TimeoutError("Generation supervisor exceeded its validation deadline")
            time.sleep(.25)
        report.update(job_status=job["status"], job_sha256=digest(job), attempted_candidates=job["attempted_candidates"],
                      accepted_episodes=job["accepted_episodes"],
                      rejected_candidates=job["rejected_candidates"], stopped_reason=job.get("stopped_reason"))
        report["candidate_results"] = service._candidates(job_id)
        formal = args.episodes >= MIN_FORMAL_EPISODES
        partial = formal and job["status"] == "partial" and job["accepted_episodes"] > 0
        if ((job["status"] != "succeeded" and not partial) or not job.get("dataset_id")
                or job.get("error") or any(row.get("reason") == "native_execution_error"
                                          for row in report["candidate_results"])):
            raise ValueError(job.get("error") or "Generation has no admissible completed result: " + job["status"])
        directory = service.dataset_directory(job["dataset_id"])
        report.update(check_dataset(directory, allow_partial=True) if partial else check_dataset(directory))
        if report["accepted_episodes"] != job["accepted_episodes"]:
            raise ValueError("Readback count differs from the native job")
        if not partial and report["accepted_episodes"] != args.episodes:
            raise ValueError("Accepted episode count differs from the requested validation scope")
        report["status"] = "partial" if partial else "passed"
        admission = None
        if formal:
            admission = admission_evidence_fields(report["accepted_episodes"], args.episodes,
                shortfall_reason=job.get("stopped_reason") or "target_not_reached")
            report.update({key: value for key, value in admission.items() if key != "status"})
            report["admission_status"] = admission["status"]
        if args.evidence_output:
            evidence = read_json(args.evidence_output) if args.evidence_output.exists() else {"schema_version": "generation-capability-evidence.v1", "recipes": {}}
            if evidence.get("schema_version") != "generation-capability-evidence.v1":
                raise ValueError("Evidence output has an incompatible schema")
            evidence["recipes"][args.recipe_id] = {**admission, "identity_sha256": report["identity_sha256"],
                "accepted_episodes": report["accepted_episodes"], "report": _evidence_path(report_path),
                "generation_id": job_id, "plan_sha256": report["plan_sha256"], "dataset_sha256": report["dataset_sha256"],
                "commands": report["commands"], "worker_code_sha256": report["worker_code_sha256"]}
            atomic_json(args.evidence_output, evidence)
    except (Exception, KeyboardInterrupt) as exc:
        report.update(status="failed", error=str(exc) or "Validation interrupted")
        if service is not None and job_id and service.job(job_id)["status"] not in TERMINAL:
            service.cancel(job_id)
    finally:
        try:
            if service is not None:
                service.close()
        finally:
            if manager is not None:
                manager.compute_lock.close()
        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        atomic_json(report_path, report)
    print(json.dumps({"status": report["status"], "report": str(report_path.resolve()), "error": report.get("error")}, ensure_ascii=False), flush=True)
    return 0 if report["status"] in {"passed", "partial"} and report.get("error") is None else 1


if __name__ == "__main__":
    raise SystemExit(main())
