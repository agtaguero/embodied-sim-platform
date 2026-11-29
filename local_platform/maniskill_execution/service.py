"""Native ManiSkill task streams for visual policies and explicit PPO references."""
import json

from local_platform.native.execution_service import NativeExecutionService
from fastapi import HTTPException

from . import visual
from .contract import VISUAL_PROTOCOL, PROFILE, PROTOCOL_IDS, execution_contract
from .models import ExecutionCreate, RunBudget
from .native import CATALOG, invocation
from .preflight import freeze
from .process import execute


class ManiSkillExecutionService(NativeExecutionService):
    image_policy_catalog = True
    namespace, source, label, id_prefix = "maniskill", "maniskill_native", "ManiSkill", "msk-"
    protocol_ids, profile = PROTOCOL_IDS, "maniskill-visual.v1"
    Create, Budget = ExecutionCreate, RunBudget
    contract = staticmethod(execution_contract)
    retry_rule = "restart_binding_from_first_case_with_fresh_native_process"
    starting_phase = "initializing_native"

    def models(self):
        catalog = json.loads((self.project / CATALOG).read_text())
        policies = [{"id": key, "name": model.get("name", key), "status": "INSTALLED", "tasks": model["tasks"],
                     "execution_profile": "maniskill-visual.v1"} for key, model in visual.installed(self.project).items()]
        return policies + [{"id": row["id"], "task_id": row["task_id"], "robot_ids": row["robot_ids"],
                 "control_mode": row["control_mode"], "checkpoint_sha256": row["checkpoint"]["sha256"],
                 "status": "NATIVE_VALIDATION_PENDING", "execution_profile": PROFILE}
                for row in catalog["checkpoints"]]

    def identity(self, plan, preflight):
        if plan["protocol"]["id"] == VISUAL_PROTOCOL:
            return {"model_ids": [preflight["model_id"]], "protocol_id": VISUAL_PROTOCOL}
        return {"model_ids": sorted({row["checkpoint_id"] for row in plan["configurations"]}),
                "protocol_id": plan["protocol"]["id"]}

    def freeze(self, plan, streams, inputs):
        if plan["protocol"]["id"] == VISUAL_PROTOCOL:
            model_id = inputs.get("model_id")
            peer = getattr(self, "simulator", None)
            identity = peer.rpc.call("inspect", model_id) if peer else None
            return visual.freeze(self.project, streams, model_id, **({"policy": identity} if peer else {}))
        if inputs.get("model_id"):
            raise HTTPException(422, "Legacy PPO plans use their own frozen bindings")
        peer = getattr(self, "simulator", None)
        selected = sorted({row["configuration_id"] for row in streams})
        if peer and len(selected) != 1:
            raise ValueError("A paired ManiSkill profile serves one fixed checkpoint per plan")
        policy = peer.rpc.call("inspect", selected[0]) if peer else None
        return freeze(self.project, protocol_id=plan["protocol"]["id"], configurations=selected,
                      **({"policy": policy} if peer else {}))

    def run_fields(self, stream, execution):
        return {"benchmark_id": "maniskill", "backend_id": "sapien", "task_id": stream["task_id"],
                "model_id": execution["model_ids"][0] if execution["protocol_id"] == VISUAL_PROTOCOL else stream["checkpoint_id"]}

    def progress(self, result):
        return {"evaluated_cases": result.get("completed_cases", 0), "metrics": result.get("metrics", {}),
                "execution_errors": result.get("execution_errors", 0)}

    def video_artifact(self, case, camera):
        return case.get("video") if camera == "native_render" else None

    def execute_native(self, run, value, stream, output, **supervision):
        if value["protocol_id"] == VISUAL_PROTOCOL:
            peer = getattr(self, "simulator", None)
            channel = peer.rpc.call("start", value["preflight"]["model_id"]) if peer else None
            spec = visual.invocation(self.project, output, value["preflight"], stream, paired_channel=channel,
                                     wall_seconds=run["_maniskill_budget"].get("wall_seconds", 3600))
        else:
            peer = getattr(self, "simulator", None)
            channel = peer.rpc.call("start", stream["checkpoint_id"]) if peer else None
            spec = invocation(self.project, output, checkpoint_id=stream["checkpoint_id"], paired_channel=channel,
                              wall_seconds=run["_maniskill_budget"].get("wall_seconds", 3600) if peer else None,
                              episodes=stream["requested_cases"], seed=stream["eval_seed"], data_root=self.manager.directory)
        return execute(spec, **run["_maniskill_budget"], **supervision)

    def enqueue(self, identifier, stream_id, budget, **kwargs):
        value = self._load(identifier)
        if (value["protocol_id"] == VISUAL_PROTOCOL
                and self._stream(value, stream_id)["task_id"] not in value["preflight"]["model"]["tasks"]):
            raise HTTPException(409, "所选任务不在模型支持范围内")
        return super().enqueue(identifier, stream_id, budget, **kwargs)

    def _queue_streams(self, value, streams, budget):
        if value["protocol_id"] == VISUAL_PROTOCOL:
            supported = value["preflight"]["model"]["tasks"]
            streams = [s for s in streams if s["task_id"] in supported]
        return super()._queue_streams(value, streams, budget)

    def mark_unsupported(self, value, streams):
        if value["protocol_id"] != VISUAL_PROTOCOL:
            return
        supported = value["preflight"]["model"]["tasks"]
        for stream in streams:
            if stream["task_id"] not in supported:
                stream.update(status="unsupported", can_execute=False, can_resume=False)

    def aggregate(self, detail):
        if detail["protocol_id"] != VISUAL_PROTOCOL:
            return detail
        complete = detail["results_complete"] and detail["classification"] == "complete"
        detail["default_score_complete"] = complete
        detail["metrics"] = {k: sum(s["metrics"][k] for s in detail["streams"]) / len(detail["streams"])
                             for k in ("success_once", "success_at_end", "return")} if complete else {}
        return detail
