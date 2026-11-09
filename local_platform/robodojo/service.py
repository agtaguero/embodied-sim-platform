"""RoboDojo contracts and execution on the shared native attempt ledger."""
import socket

from ..native_execution_service import NativeExecutionService
from .contract import MODEL_ID, PROFILE, execution_contract
from .contracts import PROTOCOL_ID
from .models import ExecutionCreate, RunBudget
from .native import invocation, policy_invocation
from .preflight import freeze
from .process import execute


class RoboDojoExecutionService(NativeExecutionService):
    namespace, source, label, id_prefix = "robodojo", "robodojo_native", "RoboDojo", "rdj-"
    protocol_ids, profile = {PROTOCOL_ID}, PROFILE
    Create, Budget = ExecutionCreate, RunBudget
    contract = staticmethod(execution_contract)
    retry_rule = "restart_configuration_from_first_case_with_fresh_policy"
    starting_phase = "loading_policy"

    def models(self):
        return [{"id": MODEL_ID, "name": "RoboDojo Pi05 / arx_x5 / seed 0",
                 "status": "NATIVE_VALIDATION_PENDING", "execution_profile": PROFILE}]

    def identity(self, plan, preflight):
        return {"model_id": MODEL_ID, "protocol_id": PROTOCOL_ID}

    def freeze(self, plan, streams, inputs):
        return freeze(self.project, configurations=sorted({row["configuration_id"] for row in streams}),
                      asset_component=inputs["asset_component"])

    def run_fields(self, stream, execution):
        return {"benchmark_id": "robodojo", "backend_id": "isaacsim", "task_id": stream["configuration_id"],
                "model_id": MODEL_ID}

    def progress(self, result):
        return {key: result.get(key, 0) for key in ("evaluated_cases", "successes", "task_failures")}

    def video_artifact(self, case, camera):
        return case["videos"].get(camera)

    def execute_native(self, run, value, stream, output, **supervision):
        # Native server binds its own socket. Readiness also checks PID ownership.
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        spec = invocation(self.project, output, task=stream["configuration_id"], seed=stream["eval_seed"],
                          run_id=run["id"], policy_port=port,
                          episodes=stream["requested_cases"] if stream["budget_kind"] == "custom" else None)
        policy = policy_invocation(self.project, value["preflight"]["checkpoint_path"],
                                   task=stream["configuration_id"], policy_port=port)
        return execute(spec, policy, value["preflight"]["layouts"][stream["configuration_id"]], policy_port=port,
                       **run["_robodojo_budget"], **supervision)
