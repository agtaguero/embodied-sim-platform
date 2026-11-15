"""Synthetic historical metadata; no simulator, policy, candidate runner or queue."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import queue
import threading
from types import SimpleNamespace
import uuid

from fastapi import HTTPException
import pytest

from local_platform.evaluation_protocols import digest, get_protocol
from local_platform.protocol_plans.service import ProtocolPlanService
from local_platform.robotwin_execution.service import RoboTwinExecutionService
from local_platform.benchmarks.context import benchmark_context
from local_platform.robotwin_execution.model_registry import atomic_json, now
from local_platform.runs.repository import Store


@pytest.fixture
def service(tmp_path):
    store = Store(tmp_path)
    plans = ProtocolPlanService(tmp_path)
    protocol = get_protocol("robotwin-easy-hard.v2")
    plan = plans.create({"name": "Synthetic service plan", "selection": {
        "protocol_id": protocol["id"], "expected_sha256": protocol["sha256"],
        "configuration_ids": ["stack_blocks_two:easy"], "overrides": {"episodes": 2}}})
    binding = {"model_id": "test-model", "model_name": "Synthetic service model",
               "identity_sha256": "c" * 64, "qualification_sha256": "d" * 64,
               "binding": {"synthetic_fixture_only": True}, "binding_path": str(tmp_path / "binding.json"),
               "native_python": "/synthetic/native/python", "model_python": "/synthetic/model/python",
               "native_source": str(tmp_path / "source")}
    model = {"id": "test-model", "name": "Synthetic service model", "status": "READY", "execution_profile": "robotwin-aloha-agilex-joint.v1"}
    def get_model(identifier, require_ready=False):
        if identifier != model["id"]: raise HTTPException(404, "missing model")
        if require_ready and model["status"] != "READY": raise HTTPException(409, "model changed")
        return deepcopy(model)
    registry = SimpleNamespace(catalog=lambda: deepcopy(model), model=get_model,
                               binding=lambda identifier: (get_model(identifier, True), deepcopy(binding))[1])
    manager = SimpleNamespace(directory=tmp_path, store=store, compute_lock=SimpleNamespace(snapshot=lambda: {
        "active_count": 0, "waiting_count": 0, "accepting": True}), proc_lock=threading.RLock(),
        processes={}, policy_processes={}, executing=set(), execution_leases={}, _pending_execution_cleanup={},
        queue=queue.Queue(), stop=threading.Event(), terminate=lambda p: None, execution_fds=lambda _: ())
    manager.cancel = lambda run_id: store.update(run_id, status="cancelled", error="cancelled")
    instance = RoboTwinExecutionService(manager, plans, registry)
    instance.test = SimpleNamespace(plan=plan, binding=binding, model=model,
        payload={"plan_id": plan["id"], "model_id": model["id"]}, budget={"candidate_budget": 4, "wall_seconds": 120, "candidate_wall_seconds": 60})
    instance.create = lambda payload, key=None: make_history(instance, payload)
    yield instance
    store.db.close()


def reference(path):
    raw = Path(path).read_bytes()
    return {"path": str(path), "sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw)}


def make_history(service, payload):
    record = service.plans.get(payload["plan_id"], full=True)
    plan, model = record["plan"], service.test.model
    binding = deepcopy(service.test.binding)
    identifier = "rwe-" + uuid.uuid4().hex
    folder = service.directory / identifier
    folder.mkdir()
    atomic_json(folder / "plan.json", plan)
    atomic_json(folder / "model-binding.json", binding.pop("binding"))
    streams = []
    for config in plan["configurations"]:
        runtime = {"synthetic": True, "task_id": config["task_id"], "difficulty": config["groups"]["difficulty"],
                   "protocol_sha256": plan["protocol"]["sha256"], "step_lim": config["max_steps"], "source_path": str(folder)}
        for seed in config["eval_seeds"]:
            state = service.ledger.bind(execution_id=identifier, configuration_id=config["id"], eval_seed=seed,
                protocol_sha256=plan["protocol"]["sha256"], configuration_sha256=config["sha256"],
                model_sha256=binding["identity_sha256"], runtime_sha256=digest(runtime), max_steps=config["max_steps"])
            path = folder / (state["stream_id"] + ".json")
            atomic_json(path, runtime)
            streams.append({"stream_id": state["stream_id"], "configuration_id": config["id"], "eval_seed": seed,
                "task_id": config["task_id"], "difficulty": config["groups"]["difficulty"],
                "requested_slots": config["episodes"], "configuration_sha256": config["sha256"],
                "max_steps": config["max_steps"], "runtime_sha256": digest(runtime), "runtime_reference": reference(path)})
    request = {"name": None, "capture": True, **payload}
    value = {"id": identifier, "name": request["name"] or record["name"], "created_at": now(),
        "request": request, "capture": request["capture"], "plan_id": record["id"], "plan_name": record["name"],
        "model_id": model["id"], "model_name": model["name"], "protocol_id": plan["protocol"]["id"],
        "classification": plan["classification"], "requested_cases": plan["requested_cases"],
        "official_denominator": 100 * len(streams), "streams": streams, "model_binding": binding,
        "plan_reference": reference(folder / "plan.json"), "model_reference": reference(folder / "model-binding.json"),
        "plan_sha256": plan["sha256"], "protocol_sha256": plan["protocol"]["sha256"],
        "benchmark_context": benchmark_context(plan, binding)}
    with service.store.db:
        service.store.db.execute("INSERT INTO robotwin_executions VALUES(?,?,?,?)",
                                (identifier, value["created_at"], json.dumps(value), digest(value)))
    return service.get(identifier)


def created(service):
    value = make_history(service, service.test.payload)
    return value, value["streams"][0]["stream_id"]


def finish_candidate(service, execution, stream, *, success=False, owner=None, media_factory=None):
    token = service.ledger.begin_candidate(stream, run_id="rwc-" + uuid.uuid4().hex, key=uuid.uuid4().hex,
                                           metadata={"outer_run_id": owner})
    for stage in ("expert_validated", "evaluation_ready", "policy_prepared", "policy_reset", "rollout_started"):
        service.ledger.record_stage(token, stage, key=uuid.uuid4().hex,
            metadata={"plan_success": True, "check_success": True} if stage == "expert_validated" else {})
    folder = service.directory / "streams" / stream / token["run_id"]
    folder.mkdir(parents=True)
    media = media_factory(folder, camera="head_camera", outer_run_id=owner).finish(True) if media_factory else None
    images = {}
    if media:
        # Transport-only PNG bytes; no synthetic image is claimed as native evidence.
        (folder / "before_cam_high.png").write_bytes(b"synthetic-png-transport")
        images["before_cam_high"] = reference(folder / "before_cam_high.png")
    refs = [media["manifest"], *images.values()] if media else []
    value = {"token": token, "outcome": "task_result", "returned_actions": 1,
             "success": success, "references": refs, "images": images, "metadata": {"media": media, "outer_run_id": owner}}
    atomic_json(folder / "result.json", value)
    ref = reference(folder / "result.json")
    service.ledger.finish_candidate(token, "task_result", key=uuid.uuid4().hex, returned_actions=1,
                                   success=success, references=[*refs, ref], metadata={"media": media})
    return {**value, "counted": True, "result_reference": ref}
