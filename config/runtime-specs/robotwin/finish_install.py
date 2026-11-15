"""Continue an existing asset installation into bounded native acceptance runs.

This is an ordinary local process. It creates no scheduler entry and downloads
nothing. Completion markers are written only by the verified asset installer.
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

ROOT = next(parent for parent in Path(__file__).resolve().parents if (parent / ".sim-platform-root").is_file())
REVISION = "3dc3b798668feb99ac61cc9086d84cbcc3d79186"
sys.path.insert(0, str(ROOT))
from local_platform.benchmarks.catalog import manifest_digest


def identity(pid):
    try:
        # Everything after the final ')' starts with state, then ppid.
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return None if fields[0] == "Z" else fields[19]
    except (FileNotFoundError, PermissionError):
        return None


def completed_assets(source, names):
    return all((source / "assets" / f"{name}.zip.revision").is_file()
               and (source / "assets" / f"{name}.zip.revision").read_text().strip() == REVISION
               and (source / "assets" / name).is_dir() for name in names)


def resume_state(output):
    state = json.loads((output / "state.json").read_text())
    if (state.get("benchmark_id") != "robotwin"
            or state.get("manifest_sha256") != manifest_digest("robotwin")
            or set(state.get("configs", {})) != {"clean", "randomized"}):
        raise ValueError("Existing acceptance state does not match the pinned RoboTwin catalog")
    for kind, config in state["configs"].items():
        if config.get("status") == "running":
            raise ValueError("A running native validation cannot be resumed as completed")
        if config.get("status") in {"passed", "failed"}:
            report = json.loads((output / kind / "report.json").read_text())
            if (report.get("completed") is not True or report.get("planned_tasks") != 50
                    or report.get("task_config") != kind
                    or report.get("manifest_sha256") != state["manifest_sha256"]
                    or report.get("passed") != config.get("passed")
                    or report.get("failed") != config.get("failed")
                    or report.get("passed", 0) + report.get("failed", 0) != 50):
                raise ValueError(f"Cannot preserve inconsistent {kind} acceptance results")
    return state


def stop_descendants(pid):
    """Stop only this validation process and its children on an overall timeout."""
    children = set()
    for path in Path(f"/proc/{pid}/task").glob("*/children"):
        try:
            children.update(map(int, path.read_text().split()))
        except FileNotFoundError:
            pass
    for child in children:
        stop_descendants(child)
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installer-pid", required=True, type=int)
    parser.add_argument("--asset-timeout", type=int, default=43200)
    parser.add_argument("--task-timeout", type=int, default=300)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--resume", action="store_true", help="Preserve completed checks and resume asset waiting with a new installer")
    args = parser.parse_args()
    if args.asset_timeout < 60 or not 10 <= args.task_timeout <= 7200:
        parser.error("Invalid asset or task timeout")
    output = args.output_root.absolute()
    output.mkdir(parents=True, exist_ok=args.resume)
    source = ROOT / ".runtimes/sources/robotwin-source"
    interpreter = ROOT / ".runtimes/envs/robotwin/bin/python"
    started = time.monotonic()
    installer_identity = identity(args.installer_pid)
    state = {"benchmark_id": "robotwin", "phase": "pending", "completed": False,
             "started_at": datetime.now(timezone.utc).isoformat(),
             "installer_pid": args.installer_pid, "installer_start_ticks": installer_identity,
             "manifest_sha256": manifest_digest("robotwin"),
             "asset_timeout_seconds": args.asset_timeout, "task_timeout_seconds": args.task_timeout,
             "eligible_for_comparison": False,
             "configs": {kind: {"status": "pending", "planned_tasks": 50}
                         for kind in ("clean", "randomized")}}
    if args.resume:
        previous = resume_state(output)
        previous.setdefault("restart_history", []).append({
            "installer_pid": previous["installer_pid"], "phase": previous["phase"],
            "replaced_at": state["started_at"], "error": previous.get("error")})
        state["configs"] = previous["configs"]
        state["restart_history"] = previous["restart_history"]
        state["original_started_at"] = previous.get("original_started_at", previous["started_at"])

    def save(phase):
        state["phase"] = phase
        state["updated_at"] = datetime.now(timezone.utc).isoformat()
        state["elapsed_seconds"] = round(time.monotonic() - started, 2)
        temp = output / "state.json.tmp"
        temp.write_text(json.dumps(state, indent=2) + "\n")
        temp.replace(output / "state.json")
        print(json.dumps({"phase": phase, "elapsed_seconds": state["elapsed_seconds"]}), flush=True)

    def wait_for_assets(kind):
        names = ["embodiments", "objects"] + (["background_texture"] if kind == "randomized" else [])
        save(f"waiting_for_{kind}_assets")
        while not completed_assets(source, names):
            if time.monotonic() - started > args.asset_timeout:
                raise TimeoutError(f"Official {kind} assets did not complete within the asset timeout")
            if installer_identity is None or identity(args.installer_pid) != installer_identity:
                raise RuntimeError(f"Asset installer exited before required {kind} archives were verified and extracted")
            time.sleep(10)

    try:
        for kind in ("clean", "randomized"):
            if state["configs"][kind]["status"] in {"passed", "failed"}:
                continue
            wait_for_assets(kind)
            if manifest_digest("robotwin") != state["manifest_sha256"]:
                raise RuntimeError("Pinned task manifest changed while installation was pending")
            state["configs"][kind]["status"] = "running"
            save(f"validating_{kind}")
            command = [str(interpreter), "-u", str(ROOT / "scripts/validation/validate_benchmark_tasks.py"),
                       "--benchmark", "robotwin", "--python", str(interpreter), "--source", str(source),
                       "--robotwin-task-config", kind, "--steps", "2", "--workers", "1",
                       "--timeout", str(args.task_timeout), "--output", str(output / kind)]
            with (output / f"{kind}.log").open("w") as log:
                process = subprocess.Popen(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                                           stdin=subprocess.DEVNULL, start_new_session=True)
                try:
                    code = process.wait(timeout=50 * (args.task_timeout + 20) + 60)
                except subprocess.TimeoutExpired:
                    stop_descendants(process.pid)
                    process.wait(timeout=10)
                    raise TimeoutError(f"Overall {kind} native validation exceeded its bounded process budget")
            report_path = output / kind / "report.json"
            report = json.loads(report_path.read_text())
            physics_verified = all(task["status"] != "passed"
                                   or all(episode.get("physics_steps", 0) > 0 for episode in task["episodes"])
                                   for task in report["tasks"])
            passed = (code == 0 and report["completed"] and report["planned_tasks"] == 50
                      and report["passed"] == 50 and report["failed"] == 0 and physics_verified)
            state["configs"][kind].update(status="passed" if passed else "failed", exit_code=code,
                passed=report["passed"], failed=report["failed"], physics_steps_verified=physics_verified,
                report=str(report_path))
            save(f"{kind}_finished")
        state["completed"] = True
        state["all_passed"] = all(value["status"] == "passed" for value in state["configs"].values())
        save("passed" if state["all_passed"] else "failed")
        return 0 if state["all_passed"] else 1
    except Exception as exc:
        state["error"] = f"{type(exc).__name__}: {exc}"
        save("failed")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
