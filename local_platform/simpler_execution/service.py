"""Fixed Octo Bridge streams on the shared native execution ledger."""
from ..evaluation_protocols import get_protocol
from local_platform.native.execution_service import NativeExecutionService
from .contract import PROTOCOL_ID, execution_contract
from .models import ExecutionCreate, RunBudget
from .preflight import freeze
from .process import execute

PROFILE = "simpler-octo-bridge-native.v1"


class SimplerExecutionService(NativeExecutionService):
    namespace, source, label, id_prefix = "simpler", "simpler_native", "Simpler", "spl-"
    protocol_ids, profile = {PROTOCOL_ID}, PROFILE
    Create, Budget = ExecutionCreate, RunBudget
    contract = staticmethod(execution_contract)
    retry_rule = "restart_invocation_from_episode_zero_with_fresh_native_policy"
    starting_phase = "loading_policy"

    def models(self):
        return [{"id": row["checkpoint_id"], "task_id": row["task_id"],
                 "configuration_id": row["id"], "robot_id": row["robot_id"],
                 "checkpoint_sha256": row["checkpoint_sha256"],
                 "status": "NATIVE_VALIDATION_PENDING", "execution_profile": PROFILE}
                for row in get_protocol(PROTOCOL_ID)["configurations"]]

    def identity(self, plan, preflight):
        return {"model_ids": sorted({row["checkpoint_id"] for row in plan["configurations"]}),
                "protocol_id": plan["protocol"]["id"]}

    def freeze(self, plan, streams, inputs):
        return freeze(self.project, configurations=sorted({row["configuration_id"] for row in streams}))

    def run_fields(self, stream, execution):
        return {"benchmark_id": "simpler", "backend_id": "sapien", "task_id": stream["task_id"],
                "model_id": stream["checkpoint_id"]}

    def progress(self, result):
        return {"evaluated_cases": result.get("completed_cases", 0), "metrics": result.get("metrics", {}),
                "execution_errors": result.get("execution_errors", 0)}

    def video_artifact(self, case, camera):
        return case.get("video") if camera == "3rd_view_camera" else None

    def execute_native(self, run, value, stream, output, **supervision):
        spec = {"project": str(self.project), "cwd": str(output), "configuration": {
            "task": stream["task_id"], "checkpoint_id": stream["checkpoint_id"],
            "init_rng": stream["eval_seed"], "episodes": stream["requested_cases"]}}
        return {**execute(spec, **run["_simpler_budget"], **supervision), "benchmark_id": "simpler"}
