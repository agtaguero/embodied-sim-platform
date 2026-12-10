"""Native serial RoboTwin configurations on the common invocation ledger."""
import json
from local_platform.native.source_identity import execution_sources
from pathlib import Path
import subprocess
import tempfile

from ..evaluation_protocols import digest, get_protocol
from local_platform.native.execution_service import NativeExecutionService
from local_platform.native.serial_identity import serial_identity
from local_platform.native.input_identity import driver_identity, file_identity
from local_platform.native.environment import process_environment
from ..robotwin_execution.probe import BATCH_TIMEOUT_SECONDS
from .contract import PROTOCOL_ID, PROFILE, RETRY, execution_contract
from .models import ExecutionCreate, RunBudget
from .process import execute, reap_policy


def implementation_sources():
    """Native and policy execution are both bound directly into this serial preflight."""
    names = ["local_platform/robotwin_serial/" + name for name in
             ("contract.py", "models.py", "service.py", "preparation.py", "process.py", "results.py", "worker.py")]
    names += ["local_platform/" + name for name in
              ("robotwin_execution/reference.py", "robotwin_execution/probe.py", "native/execution_service.py",
               "native/processes.py", "native/policy_invocation.py", "native/input_identity.py", "runtime_paths.py")]
    names.append("local_platform/robotwin_execution/policy.py")
    return execution_sources(names)


class RoboTwinSerialService(NativeExecutionService):
    namespace, source, label, id_prefix = "robotwin_serial", "robotwin_serial_native", "RoboTwin", "rws-"
    protocol_ids, profile = {PROTOCOL_ID}, PROFILE
    Create, Budget = ExecutionCreate, RunBudget
    contract = staticmethod(execution_contract)
    retry_rule, starting_phase = RETRY, "loading_policy"

    def __init__(self, manager, plans, registry, **kwargs):
        self.registry = registry
        super().__init__(manager, plans, **kwargs)

    def models(self):
        return [self.registry.catalog()]

    def identity(self, plan, preflight):
        return {**serial_identity(self.namespace, preflight), "protocol_id": plan["protocol"]["id"]}

    def prepare_inputs(self, plan, streams, inputs):
        return self._inspect(plan, inputs, preparation=True)

    def freeze(self, plan, streams, inputs):
        return self._inspect(plan, inputs, preparation=False)

    def _inspect(self, plan, inputs, *, preparation):
        binding = self.registry.binding(inputs["model_id"])
        configurations = [dict(task_id=row["task_id"], difficulty=row["groups"]["difficulty"])
                          for row in plan["configurations"]]
        with tempfile.TemporaryDirectory(prefix="robotwin-serial-probe-") as folder:
            request = Path(folder) / "request.json"
            request.write_text(json.dumps({"source_path": binding["native_source"], "configurations": configurations}))
            if preparation:
                command = ["local_platform.robotwin_serial.preparation", "--batch", str(request), "--directory",
                           str(self.project / ".runtimes/assets/robotwin/serial-preparation")]
            else:
                command = ["local_platform.robotwin_execution.probe", "--batch", str(request),
                           "--protocol", PROTOCOL_ID, "--timeout", str(BATCH_TIMEOUT_SECONDS)]
            try:
                probe = subprocess.run([binding["native_python"], "-m", *command],
                                       cwd=self.project, env=process_environment(binding), capture_output=True,
                                       text=True, timeout=BATCH_TIMEOUT_SECONDS + 5, check=True)
            except subprocess.TimeoutExpired as error:
                raise ValueError("RoboTwin 原生身份预检超时") from error
            except subprocess.CalledProcessError as error:
                raise ValueError("RoboTwin 原生身份预检失败：" + error.stderr[-2000:]) from error
        if len(probe.stdout) > 64 * 1024**2:
            raise ValueError("Native identity probe exceeded its byte budget")
        identities = json.loads(probe.stdout)["items"]
        if len(identities) != len(configurations):
            raise ValueError("Native identity probe coverage differs")
        native = {}
        for config, value in zip(plan["configurations"], identities):
            if value["task_id"] != config["task_id"] or value["difficulty"] != config["groups"]["difficulty"]:
                raise ValueError("Native identity does not match the requested configuration")
            native[config["id"]] = value
        ffmpeg = self.project / ".runtimes/tools/bin/ffmpeg"
        paths = implementation_sources()
        value = {"schema": "robotwin-serial-preflight.v1", "model_id": inputs["model_id"],
                 "binding": binding, "native": native, "protocol_sha256": get_protocol(PROTOCOL_ID)["sha256"],
                 "ffmpeg": {"path": str(ffmpeg), "identity": file_identity(ffmpeg)},
                 "driver": driver_identity(), "implementation": {name: file_identity(self.project / name) for name in paths},
                 "official_score_available": False}
        return {**value, "sha256": digest(value)}

    def run_fields(self, stream, execution):
        return {"benchmark_id": "robotwin", "backend_id": "sapien", "task_id": stream["task_id"],
                **serial_identity(self.namespace, execution["preflight"])}

    def progress(self, result):
        return {"evaluated_cases": result.get("completed_cases", 0), "metrics": result.get("metrics", {}),
                "execution_errors": result.get("execution_errors", 0)}

    def aggregate(self, value):
        if value["protocol_id"] != PROTOCOL_ID:
            return value
        scores = {}
        if value["classification"] != "custom":
            for difficulty in ("easy", "hard"):
                rows = [row for row in value["streams"] if row["difficulty"] == difficulty]
                if len(rows) == 50 and all(row["results_complete"] for row in rows):
                    scores[difficulty] = sum(row["metrics"]["success"] for row in rows) / len(rows)
        if len(scores) == 2:
            scores["success"] = (scores["easy"] + scores["hard"]) / 2
        value["metrics"] = scores
        value["default_score_complete"] = "success" in scores
        return value

    def video_artifact(self, case, camera):
        return case.get("video") if camera == "head_camera" else None

    def execute_native(self, run, value, stream, output, **supervision):
        frozen = value["preflight"]
        binding = frozen["binding"]
        spec = {"project": str(self.project), "cwd": str(output), "model_binding": binding,
                "model_binding_path": binding["binding_path"], "model_identity": binding["identity_sha256"],
                "native_python": binding["native_python"], "source": binding["native_source"],
                "ffmpeg": frozen["ffmpeg"], "native_identity": frozen["native"][stream["configuration_id"]],
                "max_steps": stream["max_steps"], "configuration": {"task": stream["task_id"],
                    "difficulty": stream["difficulty"], "episodes": stream["requested_cases"], "eval_seed": stream["eval_seed"]}}
        if getattr(self, "simulator", None):
            self.simulator.rpc.call("start")
            spec["paired_policy"] = True
        return execute(spec, **run["_robotwin_serial_budget"], **supervision)

    def assert_stopped(self, run_id):
        super().assert_stopped(run_id)
        _, value, stream = self._run(run_id)
        reap_policy(self.manager.directory / "runs" / run_id / "native",
                    {"run_id": run_id, "execution_id": value["id"], "stream_id": stream["stream_id"]})
