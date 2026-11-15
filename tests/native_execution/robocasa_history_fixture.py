"""Synthetic historical metadata and evidence; no engine, policy or execution loop."""
from copy import deepcopy
import json
from pathlib import Path
import queue
import threading
import uuid
from types import SimpleNamespace

from fastapi import HTTPException
import numpy as np
import pytest

from local_platform.evaluation_protocols import get_protocol, digest
from local_platform.benchmark_context import benchmark_context
from local_platform.model_control import now
from local_platform.robocasa_execution.contract import execution_contract
from local_platform.protocol_plans.service import ProtocolPlanService
from local_platform.robocasa_execution import io, policy, service as module
from local_platform.robocasa_execution.artifacts import EpisodeArtifacts
from local_platform.robocasa_execution.service import RoboCasaExecutionService
from local_platform.runs.repository import Store


@pytest.fixture
def service(tmp_path, monkeypatch):
    store, plans = Store(tmp_path), ProtocolPlanService(tmp_path)
    protocol = get_protocol("robocasa-target50-pretrain.v2")
    plan = plans.create({"name": "Synthetic RoboCasa service plan", "selection": {
        "protocol_id": protocol["id"], "expected_sha256": protocol["sha256"],
        "configuration_ids": ["CloseToasterOvenDoor", "NavigateKitchen"],
        "overrides": {"episodes": 2, "eval_seeds": [7, 8]}}})
    raw_binding = {"schema": "robocasa-pi05-binding.v1", "profile": io.PROFILE, "synthetic_fixture_only": True}
    binding = {"model_id": "synthetic-model", "model_name": "Synthetic PandaOmron",
               "identity_sha256": policy.binding_identity(raw_binding), "qualification_sha256": "d" * 64,
               "binding": raw_binding, "binding_path": str(tmp_path / "binding.json"),
               "native_python": "/synthetic/native/python", "model_python": "/synthetic/model/python",
               "native_source": str(tmp_path / "source")}
    model = {"id": "synthetic-model", "name": "Synthetic PandaOmron", "status": "READY",
             "algorithm": "pi05-libero", "execution_profile": io.PROFILE}

    def get_model(identifier, require_ready=False):
        if identifier != model["id"]:
            raise HTTPException(404, "missing model")
        if require_ready and model["status"] != "READY":
            raise HTTPException(409, "qualification changed")
        return deepcopy(model)

    calls = []
    registry = SimpleNamespace(catalog=lambda: deepcopy(model), model=get_model,
        binding=lambda identifier: (get_model(identifier, True), deepcopy(binding))[1],
        submit=lambda name=None: calls.append(("validate", name)) or deepcopy(model),
        cancel=lambda identifier: calls.append(("cancel-model", identifier)) or deepcopy(model))
    manager = SimpleNamespace(directory=tmp_path, store=store, compute_lock=SimpleNamespace(snapshot=lambda: {
        "active_count": 0, "waiting_count": 0, "accepting": True}), proc_lock=threading.RLock(),
        processes={}, policy_processes={}, executing=set(), execution_leases={}, _pending_execution_cleanup={},
        queue=queue.Queue(), stop=threading.Event(), terminate=lambda p: None, execution_fds=lambda _: ())
    manager.cancel = lambda identifier: store.update(identifier, status="cancelled", error="cancelled")
    value = RoboCasaExecutionService(manager, plans, registry)

    value.test = SimpleNamespace(plan=plan, binding=binding, model=model, calls=calls,
        payload={"plan_id": plan["id"], "model_id": model["id"]},
        budget={"case_budget": 1, "action_budget": 20000, "wall_seconds": 120})
    value.create = lambda payload, key=None: make_history(value, payload)
    yield value
    store.db.close()


def created(service, *, capture=True):
    value = service.create({**service.test.payload, "capture": capture}, "create-test")
    return value, value["streams"][0]["stream_id"]


def finish_case(service, value, stream, *, outcome="success", owner="synthetic-worker", capture=False):
    state = service.ledger.context(stream)
    attempt_id = f"synthetic-{state['sequence']}"
    token = service.ledger.begin(stream, attempt_id=attempt_id, owner_id=owner, expected_sequence=state["sequence"])
    case = state["cases"][state["cursor"]]
    steps = case["max_steps"] if outcome == "task_failure" else 1 if outcome == "success" else 0
    files = EpisodeArtifacts(service.directory / "streams" / stream)
    refs, roles = [], {}

    def save(role, document):
        ref = files.write_json(f"{stream}/{attempt_id}/{role}.json", document)
        refs.append(ref)
        roles[role] = ref["path"]

    boundary = {"case_id": case["case_id"], "attempt_id": attempt_id,
                "native": {"seed": case["eval_seed"], "sim_state": list(range(30)), "xml": "private-large-xml",
                           "sim_state_sha256": "a" * 64, "rng_sha256": "b" * 64}}
    save("initial", boundary)
    with files.trajectory(f"{stream}/{attempt_id}/trajectory.jsonl") as writer:
        for step in range(1, steps + 1):
            writer.append({"step": step, "action": [0.] * 12, "after": {"success": outcome == "success"}})
        ref = writer.finish()
    refs.append(ref)
    roles["trajectory"] = ref["path"]
    if outcome in {"success", "task_failure"}:
        save("final", {**boundary, "steps": steps, "success": outcome == "success", "outcome": outcome})
    if capture:
        observed = {"profile": io.PROFILE, "state": np.zeros(16, dtype=np.float32), "instruction": "synthetic observation",
                    "images": {camera: np.full((256, 256, 3), index * 50, dtype=np.uint8)
                               for index, camera in enumerate(io.CAMERAS)}}
        for role in ("initial_observation", "final_observation"):
            save(role, policy.encode_observation(observed))
    return service.ledger.finish(token, outcome=outcome, steps=steps, success=outcome == "success",
        metadata={"roles": roles, "synthetic_test": True, "error": None, **module.DISCLOSURE},
        references=refs, key=attempt_id + ":finish")


def make_history(service, payload):
    record = service.plans.get(payload['plan_id'], full=True)
    plan, model = record['plan'], service.test.model
    contract = execution_contract(plan)
    binding = deepcopy(service.test.binding)
    identifier = 'rce-' + uuid.uuid4().hex
    files = EpisodeArtifacts(service.directory / identifier)
    identities = {case['task_id']: {'task_id': case['task_id'], 'split': contract['split'],
                  'profile': io.PROFILE, 'horizon': case['max_steps'], 'synthetic_test': True}
                  for case in contract['cases']}
    runtime = {'schema': 'robocasa-execution-runtime.v1', 'profile': io.PROFILE,
               'identity_scope': 'preconstruction', 'identities': identities,
               'platform_source_sha256': {'synthetic_fixture_only': '0' * 64}}
    runtime['sha256'] = digest(runtime)
    refs = {'plan_reference': files.write_json('plan.json', plan),
            'model_reference': files.write_json('model-binding.json', binding.pop('binding')),
            'runtime_reference': files.write_json('runtime.json', runtime)}
    seeds = sorted({case['eval_seed'] for case in plan['cases']})
    task_count = len({case['task_id'] for case in plan['cases']})
    streams = []
    for seed in seeds:
        stream_id = service.ledger.bind(execution_id=identifier, seed=seed, contract=contract,
            model_sha256=binding['identity_sha256'], runtime_sha256=runtime['sha256'])
        streams.append({'stream_id': stream_id, 'eval_seed': seed, 'task_count': task_count,
                        'requested_cases': sum(case['eval_seed'] == seed for case in plan['cases']),
                        'official_denominator': task_count * 50})
    value = {'id': identifier, 'name': payload.get('name') or record['name'], 'created_at': now(),
             'plan_id': record['id'], 'plan_name': record['name'], 'model_id': model['id'],
             'model_name': model['name'], 'protocol_id': plan['protocol']['id'],
             'classification': plan['classification'], 'requested_cases': plan['requested_cases'],
             'official_denominator': task_count * 50 * len(seeds), 'streams': streams,
             'model_binding': binding, 'benchmark_context': benchmark_context(plan, binding),
             'plan_sha256': plan['sha256'], 'runtime_sha256': runtime['sha256'],
             'contract_sha256': contract['sha256'], 'capture': payload.get('capture', True), **refs}
    with service.store.lock, service.store.db:
        service.store.db.execute('INSERT INTO robocasa_executions VALUES(?,?,?,?)',
            (identifier, value['created_at'], module.encode(value), digest(value)))
    return service.get(identifier)


def history_run(service, execution, stream):
    run, _ = service.store.create({'benchmark_id': 'robocasa', 'source_kind': 'robocasa_native_stream',
        'robocasa_execution_id': execution['id'], 'robocasa_stream_id': stream, 'task_id': 'fixture-task',
        'episodes': 1, 'max_steps': 450}, {}, None)
    service.store.update(run['id'], status='succeeded')
    with service.store.lock, service.store.db:
        service.store.db.execute('INSERT INTO robocasa_stream_runs(run_id,execution_id,stream_id,created_at,request,status) VALUES(?,?,?,?,?,?)',
            (run['id'], execution['id'], stream, run['created_at'], '{}', 'succeeded'))
    return run['id']
