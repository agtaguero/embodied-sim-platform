"""Simpler Visual Matching and Octo Bridge streams on the shared native execution ledger."""
from ..evaluation_protocols import get_protocol
from local_platform.native.execution_service import NativeExecutionService
from fastapi import HTTPException
from . import matching
from .contract import PROTOCOL_ID, execution_contract
from .models import ExecutionCreate, RunBudget
from .preflight import freeze, freeze_matching
from .process import execute

PROFILE = "simpler-octo-bridge-native.v1"


class SimplerExecutionService(NativeExecutionService):
    image_policy_catalog = True
    namespace, source, label, id_prefix = "simpler", "simpler_native", "Simpler", "spl-"
    protocol_ids, profile = {PROTOCOL_ID, matching.PROTOCOL}, matching.PROTOCOL
    Create, Budget = ExecutionCreate, RunBudget
    contract = staticmethod(execution_contract)
    retry_rule = "restart_invocation_from_episode_zero_with_fresh_native_policy"
    starting_phase = "loading_policy"

    def models(self):
        selectable = [{"id": name, "name": policy.get("name", name), "robots": policy["robots"],
                       "status": "INSTALLED", "execution_profile": matching.PROTOCOL}
                      for name, policy in matching.policies(self.project).items()]
        return selectable + [{"id": row["checkpoint_id"], "task_id": row["task_id"],
                 "configuration_id": row["id"], "robot_id": row["robot_id"],
                 "checkpoint_sha256": row["checkpoint_sha256"],
                 "status": "NATIVE_VALIDATION_PENDING", "execution_profile": PROFILE}
                for row in get_protocol(PROTOCOL_ID)["configurations"]]

    def paired_models(self, cluster):
        from .native import CHECKPOINTS
        items = []
        for model_id in CHECKPOINTS:
            route = f"{self.source}.{model_id}"
            if route not in cluster.executor.configuration.routes:
                route = self.source
                if route not in cluster.executor.configuration.routes:
                    continue
                profile = cluster.profile_for("service.native", route=route)
                topology = (profile.policy or {}).get("topology")
                if not isinstance(topology, dict) or topology.get("checkpoint_id") != model_id:
                    continue
            else:
                profile = cluster.profile_for("service.native", route=route)
                topology = (profile.policy or {}).get("topology")
            if not isinstance(topology, dict) or topology.get("adapter") != "octo-simpler" or topology["checkpoint_id"] != model_id:
                raise ValueError("Configured Simpler route differs from its checkpoint")
            items.append({"id": model_id, "name": model_id, "robots": list(matching.ROBOTS),
                          "status": "INSTALLED", "execution_profile": matching.PROTOCOL})
        return items

    def identity(self, plan, preflight):
        if plan["protocol"]["id"] == matching.PROTOCOL:
            return {"model_ids": [preflight["model_id"]], "protocol_id": matching.PROTOCOL}
        return {"model_ids": sorted({row["checkpoint_id"] for row in plan["configurations"]}),
                "protocol_id": plan["protocol"]["id"]}

    def freeze(self, plan, streams, inputs):
        if plan["protocol"]["id"] == matching.PROTOCOL:
            return freeze_matching(self.project, streams, inputs.get("model_id"), getattr(self, "simulator", None))
        if getattr(self, "simulator", None):
            raise HTTPException(422, "Bridge reference plans require a compatible single-worker profile")
        if inputs.get("model_id"):
            raise HTTPException(422, "Bridge reference plans use frozen checkpoint bindings")
        return freeze(self.project, configurations=sorted({row["configuration_id"] for row in streams}))

    def run_fields(self, stream, execution):
        return {"benchmark_id": "simpler", "backend_id": "sapien", "task_id": stream["task_id"],
                "model_id": stream.get("checkpoint_id") or execution["model_ids"][0]}

    def progress(self, result):
        return {"evaluated_cases": result.get("completed_cases", 0), "metrics": result.get("metrics", {}),
                "execution_errors": result.get("execution_errors", 0)}

    def video_artifact(self, case, camera):
        return case.get("video") if camera == case.get("camera", "3rd_view_camera") else None

    def execute_native(self, run, value, stream, output, **supervision):
        config = {"task": stream["task_id"], "init_rng": stream["eval_seed"], "episodes": stream["requested_cases"]}
        spec = {"project": str(self.project), "cwd": str(output), "configuration": config}
        if value["protocol_id"] == matching.PROTOCOL:
            frozen = value["preflight"]
            model = frozen["model_id"]
            policy = frozen["policy"]
            config.update(model_id=model, preset=frozen["bindings"][stream["configuration_id"]])
            spec["ffmpeg"] = frozen["tools"]["ffmpeg"]
            binding = {"root": frozen["runtime_root"], "kind": policy["kind"], "model_id": model,
                       "setup": "google_robot" if stream["robot"] == "Google Robot" else "widowx_bridge",
                       "seed": stream["eval_seed"]}
            if policy["kind"] == "native_policy":
                binding["package_sha256"] = frozen["models"]["package"]["sha256"]
            spec.update(policy=binding, policy_runtime=policy["runtime"], runtime_root=frozen["runtime_root"])
        else:
            config["checkpoint_id"] = stream["checkpoint_id"]
        return {**execute(spec, simulator=getattr(self, "simulator", None), **run["_simpler_budget"], **supervision), "benchmark_id": "simpler"}

    def enqueue(self, identifier, stream_id, budget, **kwargs):
        value = self._load(identifier)
        if (value["protocol_id"] == matching.PROTOCOL and
                self._stream(value, stream_id)["robot"] not in value["preflight"]["policy"]["robots"]):
            raise HTTPException(409, "模型未声明支持该机器人")
        return super().enqueue(identifier, stream_id, budget, **kwargs)

    def _queue_streams(self, value, streams, budget):
        if value["protocol_id"] == matching.PROTOCOL:
            robots = value["preflight"]["policy"]["robots"]
            streams = [row for row in streams if row["robot"] in robots]
        return super()._queue_streams(value, streams, budget)

    def mark_unsupported(self, value, streams):
        if value["protocol_id"] == matching.PROTOCOL:
            robots = value["preflight"]["policy"]["robots"]
            for stream in streams:
                if stream["robot"] not in robots:
                    stream.update(status="unsupported", can_execute=False, can_resume=False)

    def aggregate(self, detail):
        if detail["protocol_id"] == matching.PROTOCOL:
            detail["robot_scores"] = robot_scores(detail)
        return detail


def robot_scores(detail):
    scores = {}
    for robot in matching.ROBOTS:
        streams = [s for s in detail["streams"] if s["robot"] == robot]
        complete = detail["classification"] == "complete" and bool(streams) and all(s["results_complete"] for s in streams)
        groups = {}
        if detail["classification"] == "complete":
            for stream in streams:
                groups.setdefault(stream["task_id"], {}).setdefault(stream["eval_seed"], []).append(stream)
        tasks = {}
        for task, seeds in groups.items():
            rates = {}
            for seed, runs in seeds.items():
                if all(run["results_complete"] for run in runs):
                    wins = sum(round(run["evaluated_cases"] * run["metrics"]["success"]) for run in runs)
                    rates[seed] = wins / sum(run["evaluated_cases"] for run in runs)
            if rates:
                mean = sum(rates.values()) / len(rates) if len(rates) == len(seeds) else None
                tasks[task] = {"seeds": rates, "mean_success": mean}
        scores[robot] = {"complete": complete, "tasks": tasks}
    return scores
