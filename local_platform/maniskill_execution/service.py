"""Fixed ManiSkill checkpoint streams using the original PPO evaluator."""
import json

from local_platform.native.execution_service import NativeExecutionService
from .contract import PROFILE, PROTOCOL_IDS, execution_contract
from .models import ExecutionCreate, RunBudget
from .native import CATALOG, invocation
from .preflight import freeze
from .process import execute


class ManiSkillExecutionService(NativeExecutionService):
    namespace, source, label, id_prefix = "maniskill", "maniskill_native", "ManiSkill", "msk-"
    protocol_ids, profile = PROTOCOL_IDS, PROFILE
    Create, Budget = ExecutionCreate, RunBudget
    contract = staticmethod(execution_contract)
    retry_rule = "restart_binding_from_first_case_with_fresh_native_process"
    starting_phase = "initializing_native"

    def models(self):
        catalog = json.loads((self.project / CATALOG).read_text())
        return [{"id": row["id"], "task_id": row["task_id"], "robot_ids": row["robot_ids"],
                 "control_mode": row["control_mode"], "checkpoint_sha256": row["checkpoint"]["sha256"],
                 "status": "NATIVE_VALIDATION_PENDING", "execution_profile": PROFILE}
                for row in catalog["checkpoints"]]

    def identity(self, plan, preflight):
        return {"model_ids": sorted({row["checkpoint_id"] for row in plan["configurations"]}),
                "protocol_id": plan["protocol"]["id"]}

    def freeze(self, plan, streams, inputs):
        return freeze(self.project, protocol_id=plan["protocol"]["id"],
                      configurations=sorted({row["configuration_id"] for row in streams}))

    def run_fields(self, stream, execution):
        return {"benchmark_id": "maniskill", "backend_id": "sapien", "task_id": stream["task_id"],
                "model_id": stream["checkpoint_id"]}

    def progress(self, result):
        return {"evaluated_cases": result.get("completed_cases", 0), "metrics": result.get("metrics", {}),
                "execution_errors": result.get("execution_errors", 0)}

    def video_artifact(self, case, camera):
        return case.get("video") if camera == "native_render" else None

    def execute_native(self, run, value, stream, output, **supervision):
        spec = invocation(self.project, output, checkpoint_id=stream["checkpoint_id"],
                          episodes=stream["requested_cases"], seed=stream["eval_seed"])
        environment = (self.manager.execution_environment(run["id"])
                       if hasattr(self.manager, "execution_environment") else None)
        return execute(spec, **run["_maniskill_budget"], **supervision, runtime_environment=environment)
