"""RoboDojo contracts and execution on the shared native attempt ledger."""
import os
from pathlib import Path
import socket
import statistics

from local_platform.native.execution_service import NativeExecutionService
from .contract import MODEL_IDS, PROFILE, execution_contract
from .contracts import DEFAULT_PROTOCOL, PROTOCOL_ID
from .models import ExecutionCreate, RunBudget
from .native import invocation, policy_invocation
from .preflight import freeze
from .process import execute


class RoboDojoExecutionService(NativeExecutionService):
    namespace, source, label, id_prefix = "robodojo", "robodojo_native", "RoboDojo", "rdj-"
    protocol_ids, profile = {PROTOCOL_ID, DEFAULT_PROTOCOL}, PROFILE
    Create, Budget = ExecutionCreate, RunBudget
    contract = staticmethod(execution_contract)
    retry_rule = "restart_configuration_from_first_case_with_fresh_policy"
    starting_phase = "loading_policy"

    def models(self):
        return [{"id": model_id, "name": f"RoboDojo Pi05 / arx_x5 / seed {seed}",
                 "training_seed": seed, "eval_seed": seed, "status": "NATIVE_VALIDATION_PENDING", "execution_profile": PROFILE}
                for seed, model_id in MODEL_IDS.items()]

    def identity(self, plan, preflight):
        if plan["protocol"]["id"] == DEFAULT_PROTOCOL:
            return {"model_ids": [preflight["model_id"]], "model_id": preflight["model_id"], "protocol_id": DEFAULT_PROTOCOL}
        model_ids = [MODEL_IDS[seed] for seed in sorted({case["eval_seed"] for case in plan["cases"]})]
        return {"model_id": model_ids[0] if len(model_ids) == 1 else "robodojo-pi05-matched-seeds",
                "model_ids": model_ids, "protocol_id": PROTOCOL_ID}

    def prepare_inputs(self, plan, streams, request):
        return self.freeze(plan, streams, request, verify_bytes=False)

    def freeze(self, plan, streams, inputs, *, verify_bytes=True):
        selected = inputs.get("model_id")
        if plan["protocol"]["id"] == DEFAULT_PROTOCOL:
            if selected not in MODEL_IDS.values():
                raise ValueError("Select one compatible checkpoint for all evaluation seeds")
            root = Path(os.environ.get("SIM_PLATFORM_RUNTIME_ROOT", self.project)).resolve(strict=True)
            return freeze(root, configurations=sorted({s["configuration_id"] for s in streams}),
                          seeds=sorted({s["eval_seed"] for s in streams}), asset_component=inputs["asset_component"],
                          model_id=selected, code_root=self.project, verify_bytes=verify_bytes, **({"peer": self.simulator} if getattr(self, "simulator", None) else {}))
        if selected is not None and any(stream["model_id"] != selected for stream in streams):
            raise ValueError("Selected checkpoint must match every evaluation seed in the plan")
        return freeze(self.project, configurations=sorted({row["configuration_id"] for row in streams}),
                      seeds=sorted({row["eval_seed"] for row in streams}),
                      asset_component=inputs["asset_component"], verify_bytes=verify_bytes)

    def run_fields(self, stream, execution):
        return {"benchmark_id": "robodojo", "backend_id": "isaacsim", "task_id": stream["configuration_id"],
                "model_id": stream.get("model_id") or execution["model_id"]}

    def progress(self, result):
        fields = {key: result.get(key, 0) for key in ("evaluated_cases", "successes", "task_failures")}
        if result.get("status") == "completed" and result.get("native_result"):
            fields["progress_score"] = result["native_result"]["score"]
        return fields

    def video_artifact(self, case, camera):
        return case["videos"].get(camera)

    def execute_native(self, run, value, stream, output, **supervision):
        # Native server binds its own socket. Readiness also checks PID ownership.
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        matching = value.get("protocol_id") == DEFAULT_PROTOCOL
        root = Path(value["preflight"]["project_root"]) if matching else self.project
        options = {"code_root": self.project} if matching else {}
        spec = invocation(root, output, task=stream["configuration_id"], seed=stream["eval_seed"],
                          run_id=run["id"], policy_port=port, data_root=self.manager.directory, **({"serial": True} if matching else {}), **options,
                          episodes=stream["requested_cases"] if stream["budget_kind"] == "custom" else None)
        seed = str(stream["eval_seed"])
        checkpoint = value["preflight"]["checkpoints"][seed]
        layouts = value["preflight"]["layouts"][seed][stream["configuration_id"]]
        if matching:
            options["policy_seed"] = stream["policy_seed"]
        peer = getattr(self, "simulator", None)
        if peer is not None:
            spec["paired"] = True
            remote = {"task": stream["configuration_id"], "model_id": checkpoint["model_id"],
                      "policy_seed": stream["policy_seed"], "port": port}
            return execute(spec, None, layouts, policy_port=port, peer=peer, remote=remote,
                           **run["_robodojo_budget"], **supervision)
        policy = policy_invocation(root, checkpoint["path"], task=stream["configuration_id"],
                                   seed=int(checkpoint["model_id"][-1]) if matching else stream["eval_seed"], policy_port=port, **options)
        return execute(spec, policy, layouts, policy_port=port,
                       **run["_robodojo_budget"], **supervision)

    def aggregate(self, detail):
        if detail["protocol_id"] == DEFAULT_PROTOCOL:
            detail["scores"] = default_scores(detail)
        return detail


def default_scores(detail):
    if detail["classification"] != "complete" or not detail["results_complete"]:
        return None
    grouped = {}
    for row in detail["streams"]:
        cells = grouped.setdefault(row["eval_seed"], {}).setdefault(row["dimension"], {})
        totals = cells.setdefault(row["task_id"], [0, 0, 0.0])
        n = row["evaluated_cases"]
        totals[0] += n
        totals[1] += row["successes"]
        totals[2] += row["progress_score"] * n
    seeds = {}
    for seed, dimensions in grouped.items():
        scores = {}
        for dimension, cells in dimensions.items():
            scores[dimension] = {"success_rate": statistics.mean(w / n for n, w, p in cells.values()),
                                 "progress_score": statistics.mean(p / n for n, w, p in cells.values())}
        seeds[seed] = {"dimensions": scores, **{k: statistics.mean(v[k] for v in scores.values())
                                                for k in ("success_rate", "progress_score")}}
    def across_seeds(rows):
        rows = list(rows)
        return {metric: {"mean": statistics.mean(row[metric] for row in rows),
                         "std": statistics.pstdev(row[metric] for row in rows)}
                for metric in ("success_rate", "progress_score")}

    dimensions = {name: across_seeds(row["dimensions"][name] for row in seeds.values())
                  for name in next(iter(seeds.values()))["dimensions"]}
    return {"seeds": seeds, "dimensions": dimensions, **across_seeds(seeds.values())}
