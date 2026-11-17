"""Run real installed ManiSkill synthesis/evaluation through one local pool.

Requires idle GPUs, a fresh output directory and the pinned LeRobot exporter.
This is bounded workflow acceptance, not a full benchmark score or cloud proof.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import traceback

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def write(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")


def gpu_processes():
    result = subprocess.run(["nvidia-smi", "--query-compute-apps=pid,gpu_uuid,used_memory",
                             "--format=csv,noheader,nounits"], capture_output=True,
                            text=True, check=True, timeout=10)
    rows = []
    for line in result.stdout.splitlines():
        pid, gpu, memory = [part.strip() for part in line.split(",")]
        rows.append({"pid": int(pid), "gpu_uuid": gpu,
                     "memory_mib": int(memory) if memory.isdecimal() else None})
    return rows


def descendants():
    rows = {}
    for path in Path("/proc").iterdir():
        if not path.name.isdecimal():
            continue
        try:
            raw = (path / "stat").read_text()
            fields = raw[raw.rfind(")") + 2:].split()
            rows[int(path.name)] = {"pid": int(path.name), "ppid": int(fields[1]),
                "state": fields[0], "start_ticks": int(fields[19]),
                "rss_mib": int(fields[21]) * os.sysconf("SC_PAGE_SIZE") / 1024**2}
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
    selected = {os.getpid()}
    while True:
        added = {pid for pid, row in rows.items() if row["ppid"] in selected} - selected
        if not added:
            break
        selected.update(added)
    result = [rows[pid] for pid in sorted(selected) if pid in rows and pid != os.getpid()]
    permitted = {"CUDA_VISIBLE_DEVICES", "SIM_PLATFORM_ASSIGNED_GPU", "SIM_PLATFORM_CPU_THREADS",
                 "SIM_PLATFORM_MEMORY_MIB", "SIM_PLATFORM_GPU_MEMORY_MIB",
                 "SIM_PLATFORM_EPHEMERAL_STORAGE_MIB", "OMP_NUM_THREADS"}
    for row in result:
        try:
            entries = Path(f'/proc/{row["pid"]}/environ').read_bytes().split(b"\0")
            row["allocation_environment"] = {os.fsdecode(key): os.fsdecode(value)
                for entry in entries if b"=" in entry
                for key, value in [entry.split(b"=", 1)] if os.fsdecode(key) in permitted}
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            row["allocation_environment"] = {}
    return result


def check_reservations(snapshot):
    leases = snapshot["active"]
    for key, total in (("cpu_slots", "cpu_slots"), ("memory_mib", "memory_mib"),
                       ("ephemeral_storage_mib", "ephemeral_storage_mib")):
        assert all(row[key] > 0 for row in leases), (key, leases)
        assert sum(row[key] for row in leases) <= snapshot[total], (key, snapshot)
    gpu_leases = [row for row in leases if row["mode"] == "gpu"]
    assert len({row["gpu_uuid"] for row in gpu_leases}) == len(gpu_leases), snapshot
    devices = {row["uuid"]: row for row in snapshot["gpu_devices"]}
    for lease in gpu_leases:
        assert lease["gpu_memory_mib"] == devices[lease["gpu_uuid"]]["memory_total_mib"], lease


class Acceptance:
    def __init__(self, args):
        from local_platform.runs.manager import Manager
        from local_platform.protocol_plans import ProtocolPlanService
        from local_platform.maniskill_execution.service import ManiSkillExecutionService
        from local_platform.evaluation.lifecycle import bind_evaluation_lifecycle
        from local_platform.generation import catalog
        from local_platform.generation_control.service import GenerationService
        self.args = args
        self.output = args.output
        self.manager = Manager(self.output / "data")
        plans = ProtocolPlanService(self.manager.directory)
        native = ManiSkillExecutionService(self.manager, plans, project=ROOT)
        _, self.plans, services = bind_evaluation_lifecycle(
            self.manager, plans, maniskill_execution=native)
        self.evaluation = services["maniskill_execution"]
        self.manager.register_run_handler("maniskill_native", self.evaluation)
        self.generation = GenerationService(self.manager,
            lambda: catalog.get_catalog(self.manager.config(), recipe_ids=[args.recipe],
                                        data_root=self.manager.directory),
            recipe_resolver=lambda rid: catalog.resolve_recipe(self.manager.config(), rid,
                                        data_root=self.manager.directory))
        self.capacity = self.manager.compute_lock
        self.samples = []
        self.observed_processes = {}
        self.sampling_stop = threading.Event()
        self.jobs, self.executions = [], []
        self.phase = "starting"
        self.report = {"passed": False, "scope": __doc__, "phases": {},
                       "recipe": args.recipe, "protocol": args.protocol}

    def sample(self):
        with (self.output / "telemetry.jsonl").open("x") as stream:
            while not self.sampling_stop.is_set():
                try:
                    row = {"time": time.time(), "phase": self.phase,
                           "capacity": self.capacity.snapshot(),
                           "processes": descendants(), "gpu_processes": gpu_processes()}
                    check_reservations(row["capacity"])
                    self.observed_processes.update({item["pid"]: item["start_ticks"]
                                                    for item in row["processes"]})
                except Exception:
                    row = {"time": time.time(), "error": traceback.format_exc()}
                self.samples.append(row)
                stream.write(json.dumps(row) + "\n")
                stream.flush()
                self.sampling_stop.wait(.3)

    def wait(self, predicate, reason, seconds=None):
        deadline = time.monotonic() + (seconds or self.args.timeout)
        while time.monotonic() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(.15)
        raise TimeoutError(reason)

    def idle(self):
        def ready():
            snapshot = self.capacity.snapshot()
            return (not snapshot["active_count"] and not snapshot["waiting_count"]
                    and not self.generation.executing and not self.manager.executing)
        self.wait(ready, "Tasks did not release their resource ownership")
        def old_processes_stopped():
            for pid, ticks in self.observed_processes.copy().items():
                try:
                    raw = Path(f"/proc/{pid}/stat").read_text()
                except (FileNotFoundError, ProcessLookupError):
                    continue
                fields = raw[raw.rfind(")") + 2:].split()
                if int(fields[19]) == ticks and fields[0] != "Z":
                    return False
            return True
        self.wait(old_processes_stopped, "An observed worker survived reclamation, possibly reparented", seconds=30)
        owned = set(self.observed_processes)
        assert not [row for row in gpu_processes() if row["pid"] in owned]

    def generation_plan(self, episodes):
        plan = self.generation.create_plan({"recipe_id": self.args.recipe,
            "purpose": "NATIVE_VALIDATION", "target_episodes": episodes,
            "max_candidates": max(episodes, min(1000, episodes * 3)),
            "max_wall_seconds": self.args.timeout, "max_steps": 50,
            "max_bytes": self.args.max_bytes, "seed": 42, "split": "TRAIN"})
        assert plan["status"] == "READY", plan
        return plan

    def evaluation_plan(self, episodes):
        from local_platform.evaluation_protocols import get_protocol
        plan = self.plans.create({"name": "Real GPU resource-pool acceptance",
            "selection": {"protocol_id": self.args.protocol,
                "expected_sha256": get_protocol(self.args.protocol)["sha256"],
                "overrides": {"episodes": episodes, "eval_seeds": [1]}}})
        execution = self.evaluation.create({"plan_id": plan["id"]})
        self.executions.append(execution["id"])
        return execution

    def submit_generation(self, plan):
        job = self.generation.submit(plan["id"])
        self.jobs.append(job["id"])
        return job["id"]

    def submit_evaluation(self, execution):
        value = self.evaluation.enqueue_pending(execution["id"],
            {"wall_seconds": self.args.timeout, "log_bytes": 8 * 1024**2})
        return value["streams"][0]["run_id"]

    def evaluation_result(self, execution):
        value = self.evaluation.get(execution["id"])
        return [self.evaluation.attempt(value["id"], stream["stream_id"], stream["run_id"])
                for stream in value["streams"]]

    def dual_gpu_observed(self, ids):
        for sample in reversed(self.samples):
            if sample.get("phase") != self.phase or "capacity" not in sample:
                continue
            leases = [row for row in sample["capacity"]["active"] if row["run_id"] in ids]
            owned = {row["pid"] for row in sample["processes"]}
            occupied = {row["gpu_uuid"] for row in sample["gpu_processes"] if row["pid"] in owned}
            if len(leases) == len(ids) and len({row["gpu_uuid"] for row in leases}) == len(ids):
                if all(row["gpu_uuid"] in occupied for row in leases):
                    linked = set()
                    for process in sample["processes"]:
                        gpu = next((row for row in sample["gpu_processes"] if row["pid"] == process["pid"]), None)
                        if gpu is None:
                            continue
                        lease = next((row for row in leases if row["gpu_uuid"] == gpu["gpu_uuid"]), None)
                        if lease is None:
                            continue
                        env = process["allocation_environment"]
                        assert env["CUDA_VISIBLE_DEVICES"] == lease["gpu_uuid"], (process, lease)
                        assert env["SIM_PLATFORM_ASSIGNED_GPU"] == lease["gpu_uuid"], (process, lease)
                        for variable, key in (("OMP_NUM_THREADS", "cpu_slots"),
                            ("SIM_PLATFORM_MEMORY_MIB", "memory_mib"),
                            ("SIM_PLATFORM_GPU_MEMORY_MIB", "gpu_memory_mib"),
                            ("SIM_PLATFORM_EPHEMERAL_STORAGE_MIB", "ephemeral_storage_mib")):
                            assert int(env[variable]) == lease[key], (variable, process, lease)
                        linked.add(lease["run_id"])
                    if linked == set(ids):
                        return sample
        return None

    def completed_pair(self):
        self.phase = "completed_pair"
        generation = self.generation_plan(self.args.episodes)
        evaluation = self.evaluation_plan(self.args.episodes)
        with ThreadPoolExecutor(max_workers=2) as workers:
            first = workers.submit(self.submit_generation, generation)
            second = workers.submit(self.submit_evaluation, evaluation)
            ids = [first.result(), second.result()]
        overlap = self.wait(lambda: self.dual_gpu_observed(ids), "No real two-GPU workflow overlap")
        self.idle()
        job = self.generation.job(ids[0])
        result = self.evaluation.get(evaluation["id"])
        assert job["status"] == "succeeded", job
        assert result["results_complete"], result
        self.report["phases"][self.phase] = {"generation": job, "evaluation": result,
            "attempts": self.evaluation_result(evaluation), "overlap": overlap}
        from scripts.validation.readback_robodojo_invocation import (
            _READBACK_RESOURCES, decode_video, file_hash)
        media = []
        with self.capacity.claim("validation", "media-readback", mode="cpu_shared") as lease:
            token = _READBACK_RESOURCES.set((lease, self.output))
            try:
                for attempt in self.evaluation_result(evaluation):
                    for case in attempt["result"]["cases"]:
                        artifact = case["video"]
                        path = Path(artifact["path"])
                        assert file_hash(path) == artifact["sha256"]
                        decoded = decode_video(path, self.args.runtime_root / ".runtimes/tools/bin/ffmpeg")
                        media.append({"case_id": case["case_id"], **artifact, **decoded})
            finally:
                _READBACK_RESOURCES.reset(token)
        self.report["phases"][self.phase]["full_video_readback"] = media
        self.phase = "official_export_readback"
        record = self.generation.finalize_native_validation(ids[0])
        assert record["export"]["verification"]["verified"], record
        self.report["phases"][self.phase] = record
        self.dataset_id = job["dataset_id"]
        self.idle()

    def cancellation(self):
        self.phase = "cancellation_and_cpu_overlap"
        snapshot = self.capacity.snapshot()
        # Deployment policy for this scenario leaves CPU/RAM capacity for an export
        # while two GPU jobs run. It derives quantities from the discovered pool.
        self.capacity.configure(execution_cpu_slots=max(1, snapshot["cpu_slots"] //
                                (len(snapshot["gpu_devices"]) + 1)))
        large = self.generation_plan(1000)
        pending = self.generation_plan(1)
        evaluation = self.evaluation_plan(1000)
        with ThreadPoolExecutor(max_workers=2) as workers:
            first = workers.submit(self.submit_generation, large)
            second = workers.submit(self.submit_evaluation, evaluation)
            ids = [first.result(), second.result()]
        before = self.wait(lambda: self.dual_gpu_observed(ids), "Long tasks did not occupy both GPUs")
        self.wait(lambda: self.generation.job(ids[0])["attempted_candidates"] > 0
                  and self.evaluation.get(evaluation["id"])["streams"][0]["phase"] == "evaluating",
                  "Tasks did not reach real synthesis and native evaluation before cancellation")
        queued = self.submit_generation(pending)
        self.wait(lambda: any(row["run_id"] == queued for row in self.capacity.snapshot()["waiting"]),
                  "Third GPU task did not wait for capacity")
        queued_snapshot = self.capacity.snapshot()
        self.generation.cancel(queued)
        self.wait(lambda: queued not in self.generation.executing, "Queued cancellation did not finish")
        assert self.generation.job(queued)["status"] == "cancelled"
        assert queued not in self.generation.processes
        with ThreadPoolExecutor(max_workers=1) as workers:
            export = workers.submit(self.generation.export_training_dataset, self.dataset_id,
                                    {"format": "lerobot_v3", "max_wall_seconds": self.args.timeout})
            cpu_overlap = self.wait(lambda: next((sample for sample in reversed(self.samples)
                if sample.get("phase") == self.phase and "capacity" in sample
                and any(row["mode"] == "cpu_shared" for row in sample["capacity"]["active"])
                and len([row for row in sample["capacity"]["active"] if row["mode"] == "gpu"]) == 2), None),
                "CPU export did not overlap both GPU workflows")
            exported = export.result(timeout=self.args.timeout)
        started = time.monotonic()
        self.generation.cancel(ids[0])
        self.evaluation.cancel(evaluation["id"])
        self.idle()
        assert self.generation.job(ids[0])["status"] == "cancelled"
        assert all(row["status"] == "cancelled" for row in self.evaluation.get(evaluation["id"])["streams"])
        self.report["phases"][self.phase] = {"before": before, "queued": queued_snapshot,
            "queued_job": self.generation.job(queued), "cpu_overlap": cpu_overlap,
            "export": exported, "generation": self.generation.job(ids[0]),
            "evaluation": self.evaluation_result(evaluation),
            "cancel_to_idle_seconds": time.monotonic() - started,
            "after": self.capacity.snapshot()}

    def memory_admission(self):
        self.phase = "memory_admission_and_reuse"
        snapshot = self.capacity.snapshot()
        total = min(snapshot["memory_free_mib"], snapshot["memory_mib"]) // 2
        per_task = total * 2 // 3
        self.capacity.configure(memory_mib=total, task_memory_mib=per_task)
        first = self.evaluation_plan(1000)
        second = self.evaluation_plan(2)
        a = self.submit_evaluation(first)
        self.wait(lambda: self.dual_gpu_observed([a]), "First memory-budgeted task did not reach GPU")
        b = self.submit_evaluation(second)
        self.wait(lambda: any(row["run_id"] == b for row in self.capacity.snapshot()["waiting"]),
                  "Second task did not wait on the RAM budget")
        pending = self.capacity.snapshot()
        assert pending["memory_available_mib"] < per_task
        assert pending["cpu_available"] >= pending["execution_cpu_slots"]
        assert len(pending["gpu_devices"]) > len(pending["active"])
        self.evaluation.cancel(first["id"])
        self.wait(lambda: self.dual_gpu_observed([b]), "Cancelled task's resources were not reused")
        self.idle()
        cancelled = self.evaluation_result(first)
        assert all(row["status"] == "cancelled" and row["result"]["cleanup_complete"]
                   for row in cancelled), cancelled
        assert self.evaluation.get(second["id"])["results_complete"]
        self.report["phases"][self.phase] = {"memory_mib": total, "task_memory_mib": per_task,
            "waiting_with_cpu_and_gpu_available": pending, "reused_run_id": b,
            "cancelled": cancelled, "completed": self.evaluation_result(second),
            "after": self.capacity.snapshot()}

    def run(self):
        monitor = None
        try:
            self.manager.start()
            self.generation.start()
            self.report["initial_capacity"] = self.capacity.snapshot()
            assert len(self.report["initial_capacity"]["gpu_devices"]) >= 2, "At least two visible GPUs required"
            if len(self.report["initial_capacity"]["gpu_devices"]) > 2:
                # Bound this acceptance scenario, never the platform's pool size.
                selected = [row["uuid"] for row in self.report["initial_capacity"]["gpu_devices"][:2]]
                self.capacity.configure(gpu_devices=selected)
                self.report["scenario_gpu_subset"] = selected
            self.report["timeouts_seconds"] = {"native_and_parallel_export": self.args.timeout,
                                               "official_validation_export": 1800}
            monitor = threading.Thread(target=self.sample, name="real-gpu-telemetry", daemon=True)
            monitor.start()
            for phase in (self.completed_pair, self.cancellation, self.memory_admission):
                print("START", phase.__name__, flush=True)
                phase()
                write(self.output / "report.json", self.report)
                print("PASS", phase.__name__, flush=True)
            assert not any("error" in row for row in self.samples), "Telemetry failed"
            self.report["sampled_peak_descendant_rss_mib"] = max(
                sum(item["rss_mib"] for item in row["processes"]) for row in self.samples)
            self.report["sampled_peak_gpu_mib"] = {
                device["uuid"]: max(sum(item["memory_mib"] or 0 for item in row["gpu_processes"]
                    if item["gpu_uuid"] == device["uuid"]
                    and item["pid"] in {process["pid"] for process in row["processes"]})
                    for row in self.samples)
                for device in self.report["initial_capacity"]["gpu_devices"]}
            self.report["passed"] = True
        except BaseException:
            self.report["error"] = traceback.format_exc()
            print(self.report["error"], flush=True)
        finally:
            cleanup_errors = []
            for identifier in self.jobs:
                try:
                    self.generation.cancel(identifier)
                except Exception as exc:
                    cleanup_errors.append(str(exc))
            for identifier in self.executions:
                try:
                    self.evaluation.cancel(identifier)
                except Exception as exc:
                    cleanup_errors.append(str(exc))
            self.sampling_stop.set()
            if monitor:
                monitor.join(timeout=15)
            try:
                self.generation.close()
            except Exception:
                cleanup_errors.append(traceback.format_exc())
            try:
                self.report["final_capacity"] = self.capacity.snapshot()
                self.manager.close()
            except Exception:
                cleanup_errors.append(traceback.format_exc())
            self.report["cleanup_errors"] = cleanup_errors
            if cleanup_errors:
                self.report["passed"] = False
            write(self.output / "report.json", self.report)
        return 0 if self.report["passed"] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--runtime-root", type=Path, required=True)
    parser.add_argument("--recipe", default="maniskill.PickCube-v1.panda.ppo.pd_ee_delta_pose.v1")
    parser.add_argument("--protocol", default="maniskill-ppo-readme-example.v1")
    parser.add_argument("--episodes", type=int, default=10)
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--max-bytes", type=int, default=2 * 1024**3)
    args = parser.parse_args()
    args.output = args.output.resolve()
    args.runtime_root = args.runtime_root.resolve(strict=True)
    args.output.mkdir(parents=True, exist_ok=False)
    os.environ.update(SIM_PLATFORM_RUNTIME_ROOT=str(args.runtime_root),
                      SIM_PLATFORM_DATA=str(args.output / "data"), PYTHONDONTWRITEBYTECODE="1",
                      SIM_PLATFORM_LEROBOT_PYTHON=str(args.runtime_root / ".runtimes/envs/lerobot-export/bin/python"))
    return Acceptance(args).run()


if __name__ == "__main__":
    raise SystemExit(main())
