"""RoboDojo contracts and execution on the shared native attempt ledger."""
import socket

from local_platform.native.execution_service import NativeExecutionService
from .contract import MODEL_IDS, PROFILE, execution_contract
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
        return [{"id": model_id, "name": f"RoboDojo Pi05 / arx_x5 / seed {seed}",
                 "eval_seed": seed, "status": "NATIVE_VALIDATION_PENDING", "execution_profile": PROFILE}
                for seed, model_id in MODEL_IDS.items()]

    def identity(self, plan, preflight):
        model_ids = [MODEL_IDS[seed] for seed in sorted({case["eval_seed"] for case in plan["cases"]})]
        return {"model_id": model_ids[0] if len(model_ids) == 1 else "robodojo-pi05-matched-seeds",
                "model_ids": model_ids, "protocol_id": PROTOCOL_ID}

    def freeze(self, plan, streams, inputs):
        selected = inputs.get("model_id")
        if selected is not None and any(stream["model_id"] != selected for stream in streams):
            raise ValueError("Selected checkpoint must match every evaluation seed in the plan")
        return freeze(self.project, configurations=sorted({row["configuration_id"] for row in streams}),
                      seeds=sorted({row["eval_seed"] for row in streams}),
                      asset_component=inputs["asset_component"])

    def run_fields(self, stream, execution):
        return {"benchmark_id": "robodojo", "backend_id": "isaacsim", "task_id": stream["configuration_id"],
                "model_id": stream["model_id"]}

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
                          run_id=run["id"], policy_port=port, data_root=self.manager.directory,
                          episodes=stream["requested_cases"] if stream["budget_kind"] == "custom" else None)
        seed = str(stream["eval_seed"])
        checkpoint = value["preflight"]["checkpoints"][seed]
        layouts = value["preflight"]["layouts"][seed][stream["configuration_id"]]
        policy = policy_invocation(self.project, checkpoint["path"], task=stream["configuration_id"],
                                   seed=stream["eval_seed"], policy_port=port)
        return execute(spec, policy, layouts, policy_port=port,
                       **run["_robodojo_budget"], **supervision)
