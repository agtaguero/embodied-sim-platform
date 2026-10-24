#!/usr/bin/env python3
"""Exercise existing local weights through short, real native evaluation runs.

This is integration evidence, not a task-quality or full-benchmark score. Missing
assets are reported, never installed. The registered model must already be READY.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time
import urllib.parse
import urllib.request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-id", required=True)
    parser.add_argument("--benchmark", action="append", choices=["libero", "maniskill", "simpler", "robocasa", "robotwin"])
    parser.add_argument("--task-id", help="Explicit task; requires exactly one --benchmark")
    parser.add_argument("--robotwin-task-config", choices=["clean", "randomized"], default="clean")
    parser.add_argument("--controlled-arm", choices=["left", "right"], default="right", help="Controlled RoboTwin arm")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--steps", type=int, default=2)
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    parsed = urllib.parse.urlparse(args.url)
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost"} or parsed.username or parsed.password:
        parser.error("Only the local loopback workbench is supported")
    if not 1 <= args.steps <= 20:
        parser.error("A short integration check accepts 1–20 steps")
    if args.task_id and (not args.benchmark or len(args.benchmark) != 1):
        parser.error("--task-id requires exactly one --benchmark")
    if not 0 <= args.seed <= 2**31 - 1:
        parser.error("--seed must be in [0, 2147483647]")
    args.output_dir.mkdir(parents=True, exist_ok=False)
    url = args.url.rstrip("/")

    def api(path, payload=None):
        request = urllib.request.Request(url + "/api" + path, data=None if payload is None else json.dumps(payload).encode(),
                                         headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=120) as response:
            return json.load(response)

    report = {"created_at": datetime.now(timezone.utc).isoformat(), "model_id": args.model_id,
              "purpose": "short_native_integration_check", "new_weights_downloaded": False,
              "full_benchmark_score": False, "robotwin_task_config": args.robotwin_task_config,
              "controlled_arm": args.controlled_arm, "seed": args.seed, "items": []}

    def save():
        path = args.output_dir / "report.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2))
        temporary.replace(path)

    preferred = {"maniskill": "PickCube-v1", "simpler": "google_robot_pick_coke_can",
                 "robocasa": "CloseCabinet", "robotwin": "blocks_ranking_rgb"}
    for benchmark in args.benchmark or ["libero", "maniskill", "simpler", "robocasa", "robotwin"]:
        item = {"benchmark_id": benchmark, "status": "preparing"}
        report["items"].append(item)
        try:
            arm_options = {"controlled_arm": args.controlled_arm} if benchmark == "robotwin" else {}
            query = urllib.parse.urlencode({"benchmark_id": benchmark,
                "robotwin_task_config": args.robotwin_task_config, **arm_options})
            options = api(f"/models/{args.model_id}/compatibility?{query}")
            if args.task_id:
                selected = [entry for entry in options["items"] if entry["task_id"] == args.task_id]
                if not selected:
                    raise ValueError("Requested task is not in the selected benchmark")
                options["items"] = selected
            candidates = [entry for entry in options["items"] if entry["runnable"]]
            if not candidates:
                item.update(status="blocked", exclusions=options["items"])
                save()
                continue
            task = next((entry for entry in candidates if entry["task_id"] == preferred.get(benchmark)), candidates[0])
            plan = api("/evaluation-plans", {"model_id": args.model_id, "benchmark_id": benchmark,
                "task_ids": [task["task_id"]], "episodes": 1, "seed": args.seed, "max_steps": args.steps,
                "robotwin_task_config": args.robotwin_task_config, **arm_options,
                "capture_mode": "video", "max_wall_seconds": 900})
            item.update(task_id=task["task_id"], plan_id=plan["id"], compatibility=task["level"])
            if not plan["runnable_tasks"]:
                item.update(status="blocked", exclusions=plan["excluded"])
                save()
                continue
            batch = api(f"/evaluation-plans/{plan['id']}/runs", {})
            item.update(batch_id=batch["id"], run_id=batch["run_ids"][0], status="running")
            save()
            print(benchmark, item["run_id"], "started", flush=True)
            deadline = time.monotonic() + 2000
            while time.monotonic() < deadline:
                run = api("/runs/" + item["run_id"])
                if run["status"] in {"succeeded", "failed", "cancelled"}:
                    break
                time.sleep(2)
            else:
                api("/runs/" + item["run_id"] + "/cancel", {})
                raise RuntimeError("Integration validation exceeded its wall-clock budget")
            item.update(status=run["status"], error=run.get("error"))
            if run["status"] == "succeeded":
                result = run["result"]
                trace = result["provenance"]["action_trace"]
                with urllib.request.urlopen(url + f"/api/runs/{run['id']}/artifacts/policy-actions.jsonl", timeout=30) as response:
                    content = response.read(64 * 1024**2 + 1)
                if (len(content) != trace["size_bytes"] or hashlib.sha256(content).hexdigest() != trace["sha256"]
                        or len(content.splitlines()) != sum(e["steps"] for e in result["episodes"])):
                    raise RuntimeError("Downloaded native command evidence differs from completed run")
                (args.output_dir / f"{benchmark}-policy-actions.jsonl").write_bytes(content)
                (args.output_dir / f"{benchmark}-result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
                media = api(f"/runs/{run['id']}/media")
                if media.get("status") != "complete" or not media.get("clips"):
                    raise RuntimeError("Native evaluation video was not finalized")
                item.update(episodes=result["episodes"], trace=trace, video_clips=media["clips"],
                            integration_plan_sha256=result["provenance"]["integration_plan_sha256"])
            print(benchmark, item["status"], item.get("error"), flush=True)
        except Exception as exc:
            item.update(status="failed", error=str(exc))
            print(benchmark, "failed", str(exc), flush=True)
        save()
    report["status"] = "passed" if all(item["status"] == "succeeded" for item in report["items"]) else "incomplete"
    save()
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
