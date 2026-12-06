"""Controller-side native dispatch, outside native execution source inventories."""
from pathlib import Path
import uuid


QUALIFIED_SOURCES = frozenset({"libero_native", "robotwin_serial_native", "robocasa_serial_native"})


def execution_profile(cluster, service, request):
    # Other native sources have image-owned catalog policy IDs, not entries in
    # ModelControl. Only registered-model sources carry qualification authority.
    from local_platform.robodojo.contract import MODEL_IDS
    model_id = request.get("model_id")
    routed = service.source == "simpler_native" or (service.source == "robodojo_native" and model_id in MODEL_IDS.values())
    routes = cluster.executor.configuration.routes if service.source == "maniskill_native" and request.get("plan_id") else {}
    if any(route.startswith("maniskill_native.") for route in routes):
        plan = service.plans.get(request["plan_id"], full=True)["plan"]
        bindings = {row.get("checkpoint_id") for row in plan["configurations"]}
        checkpoint = next(iter(bindings)) if len(bindings) == 1 and not model_id else None
        adapter = "maniskill-ppo"
        if plan["protocol"]["id"] == "maniskill-visual-default.v1" and model_id:
            checkpoint = model_id
            adapter = "maniskill-rgb-sac"
        route = f"{service.source}.{checkpoint}"
        if checkpoint and route in routes:
            profile = cluster.profile_for("service.native", route=route)
            topology = (profile.policy or {}).get("topology")
            if (not isinstance(topology, dict) or topology.get("adapter") != adapter
                    or topology.get("checkpoint_id") != checkpoint):
                raise ValueError("ManiSkill model route differs from the frozen plan checkpoint")
            return profile
        default = cluster.profile_for_model(None, service.manager.models, "service.native", service.source)
        if isinstance((default.policy or {}).get("topology"), dict):
            raise ValueError("No paired ManiSkill profile matches this plan's checkpoint selection")
        return default
    if service.source == "robodojo_native" and model_id and request.get("plan_id"):
        from local_platform.robodojo.contracts import DEFAULT_PROTOCOL
        if service.plans.get(request["plan_id"], full=True)["plan"]["protocol"]["id"] != DEFAULT_PROTOCOL:
            routed = False
    if routed and model_id:
        route = f"{service.source}.{request['model_id']}"
        if service.source == "robodojo_native":
            component_route = route + "." + request.get("asset_component", "assets")
            if component_route in cluster.executor.configuration.routes:
                route = component_route
        if route in cluster.executor.configuration.routes:
            profile = cluster.profile_for("service.native", route=route)
            if service.source in {"robodojo_native", "simpler_native"}:
                topology = (profile.policy or {}).get("topology")
                adapter = "octo-simpler" if service.source == "simpler_native" else "pi05-robodojo"
                if not isinstance(topology, dict) or topology.get("adapter") != adapter or topology.get("checkpoint_id") != model_id:
                    raise ValueError("Native model route differs from the selected checkpoint")
            return profile
    model_id = request.get("model_id") if service.source in QUALIFIED_SOURCES else None
    if service.source in QUALIFIED_SOURCES and not model_id:
        raise ValueError("Native evaluation requires its registered qualified model")
    profile = cluster.profile_for_model(model_id, service.manager.models, "service.native", service.source)
    topology = (getattr(profile, "policy", None) or {}).get("topology")
    if isinstance(topology, dict) and service.source in {"robodojo_native", "simpler_native"} and request:
        if not routed or not request.get("model_id") or topology.get("checkpoint_id") != request["model_id"]:
            raise ValueError("No matching paired profile is available for the selected protocol and checkpoint")
    return profile


def check_scene_inputs(source, profile, streams, request):
    """Check the selected streams against the image-owned source mount before admission."""
    from .artifact_store import robodojo_inputs, robotwin_inputs

    binding = profile.source_artifact
    if not binding:
        return  # Image-owned installations are checked by the native preflight.
    layout = binding["layout"]
    if source == "robotwin_serial_native" and layout == robotwin_inputs.LAYOUT:
        hard = next((row for row in streams if row["difficulty"] == "hard"), None)
        if hard:
            raise ValueError(f'{hard["configuration_id"]} 需要 assets/background_texture。'
                             '当前执行配置仅挂载 Easy 素材，请使用包含 Hard 纹理的版本。')
    if source == "robodojo_native":
        component = request.get("asset_component", "assets")
        if layout != robodojo_inputs.PREFIX + component:
            raise ValueError(f'所选素材需要 {component}.inventory.json，当前挂载的是 {layout}。')
        if component == "assets-stack-bowls-seed0":
            for row in streams:
                if row["configuration_id"] != "stack_bowls" or row["eval_seed"] != 0:
                    raise ValueError(f'{row["configuration_id"]} / seed {row["eval_seed"]} '
                                     '需要完整官方资产。精简包仅含 stack_bowls / seed 0 的布局。')


# A catalog read is a short file scan once its Pod has started.
CATALOG_READ_SECONDS = 60


def catalog_profile(cluster, service, execution):
    """Use the optional display-only catalog route, which must read the execution image."""
    route = "native_catalog." + service.source
    if route not in cluster.executor.configuration.routes:
        return execution
    profile = cluster.profile_for("service.native_catalog", route=route)
    if profile.image != execution.image:
        raise ValueError("Native catalog and execution must read the same immutable image")
    return profile


def read_native_models(cluster, service, profile):
    from .runner import RemoteWorkerRunner
    timeout = cluster.executor.configuration.startup_seconds + CATALOG_READ_SECONDS
    verified = RemoteWorkerRunner(cluster).run("native_catalog", "catalog-" + uuid.uuid4().hex,
        "service.native_catalog", {"source": service.source}, route=service.source, profile=profile,
        timeout=timeout, cancelled=service.manager.stop.is_set)
    with verified:
        result = verified.result
        if result.get("cluster") != {"image_digest": profile.image, "profile_sha256": profile.sha256}:
            raise ValueError("Native policy catalog differs from the selected execution image")
        return result["items"]


def prepare_native(cluster, service, record, contract, request, *, deferred=False, key=None, check_id=None):
    from fastapi import HTTPException
    from local_platform.cluster_execution.artifacts import canonical
    from local_platform.cluster_execution.runner import RemoteWorkerRunner
    profile = execution_profile(cluster, service, request)
    check_scene_inputs(service.source, profile, contract["streams"], request)
    document = {"schema": "cluster-native-preflight.v1",
        "cluster": {"image_digest": profile.image, "profile_sha256": profile.sha256},
        "source": service.source, "plan": record["plan"], "streams": contract["streams"], "inputs": request}
    invocation = {"document": {"$input": "preflight.json"}}
    inputs = {"preflight.json": canonical(document)}
    if service.source in QUALIFIED_SOURCES:
        qualification = cluster.model_qualifications.binding(request["model_id"], profile)
        inputs["qualification.json"] = canonical(qualification)
        invocation["qualification_file"] = {"$input": "qualification.json"}
    checks = getattr(cluster, "native_checks", None)
    immutable = cluster.executor.configuration.immutable_input_identity(profile) if checks is not None else None
    if immutable is not None:
        if check_id is None:
            previous = checks.completed_with_another_name(service, profile, invocation, inputs, immutable, request, document, key)
            if previous is not None:
                task, completion = previous
                return checks.receipt(task, request) if deferred else completion
        task, completion = checks.select(service, profile, invocation, inputs, immutable, request, key=key, required=check_id)
        if deferred:
            if task["status"] == "SUCCEEDED" and completion is None:
                checks.verified(service, task, profile, request)
            return checks.receipt(task, request)
        if check_id is not None and task["status"] != "SUCCEEDED":
            raise HTTPException(409, "需要当前输入已完成的原生校验")
        result = completion if completion is not None else checks.verified(service, task, profile, request)
        if task["status"] != "SUCCEEDED":
            current = execution_profile(cluster, service, request)
            if current.sha256 != profile.sha256 or current.image != profile.image or (
                service.source in QUALIFIED_SOURCES and
                canonical(cluster.model_qualifications.binding(request["model_id"], current)) != inputs["qualification.json"]
            ):
                raise HTTPException(409, "原生校验期间执行配置或模型资格已变化")
        return result
    if check_id is not None:
        raise HTTPException(409, "原生校验的可信执行配置已变化")
    inspected = RemoteWorkerRunner(cluster).run("native_preflight", "preflight-" + uuid.uuid4().hex,
        "service.native_preflight", invocation, inputs=inputs, route=service.source, profile=profile,
        cancelled=service.manager.stop.is_set)
    with inspected:
        preflight, cloud = inspected.result["preflight"], inspected.result["cluster"]
        if cloud["profile_sha256"] != profile.sha256 or cloud["image_digest"] != profile.image:
            raise ValueError("Remote preflight must use the native execution profile")
        cloud = {**cloud, "preflight_attempt_id": inspected.attempt["attempt_id"],
                 "preflight_request": request, "preflight_result_sha256": inspected.attempt["result_sha256"]}
        inspected.handle.cleanup_inputs()
        return preflight, cloud


def execute_native(cluster, service, run, value, stream, output, cancelled):
    from local_platform.cluster_execution.artifacts import canonical
    from local_platform.cluster_execution.runner import RemoteHandle, RemoteWorkerRunner
    runner = RemoteWorkerRunner(cluster)
    profile = execution_profile(cluster, service, value["cluster"]["preflight_request"])
    if (value["cluster"].get("profile_id") != profile.id
            or value["cluster"].get("profile_sha256") != profile.sha256
            or value["cluster"].get("image_digest") != profile.image):
        raise ValueError("Frozen native execution differs from the model's current qualified profile")
    attempts = [row for row in cluster.executor.store.list()
                if row["scope"] == "native" and row["run_id"] == run["id"]]
    if attempts:
        attempt = max(attempts, key=lambda row: row["fencing_token"])
        if (attempt["envelope"]["profile_sha256"] != profile.sha256
                or attempt["envelope"]["image_digest"] != profile.image):
            raise ValueError("Existing native attempt belongs to another frozen model profile")
        handle = RemoteHandle(runner, attempt)
    else:
        projected = {key: item for key, item in run.items()
                     if key not in {"_runtime_config", "_command_prefix", "_expected_versions"}}
        document = {"schema": "cluster-native-invocation.v1", "cluster": value["cluster"],
                    "source": service.source, "run": projected, "value": value, "stream": stream}
        invocation, inputs = {"document": {"$input": "invocation.json"}}, {"invocation.json": canonical(document)}
        if run.get("_evaluation_warmup"):
            invocation["warmup"] = run["_evaluation_warmup"]
        if service.source in QUALIFIED_SOURCES:
            qualification = cluster.model_qualifications.binding(value["cluster"]["preflight_request"]["model_id"], profile)
            inputs["qualification.json"] = canonical(qualification)
            invocation["qualification_file"] = {"$input": "qualification.json"}
        handle = runner.begin("native", run["id"], "service.native", invocation, inputs=inputs,
                              route=service.source, profile=profile)
    service.store.update(run["id"], execution_backend="kubernetes", remote_attempt_id=handle.attempt_id)
    verified = handle.wait(cancelled=cancelled, allow_failure=True)
    try:
        if "native_result" not in verified.result:
            raise RuntimeError("Native attempt did not produce a domain result: " + str(verified.result.get("error", "worker failed")))
        worker_root = Path(verified.attempt["result"]["output_directory"])
        output.mkdir(parents=True, exist_ok=True)
        verified.copy_file("execution-preflight.json", output / "execution-preflight.json")
        for row in verified.manifest["files"]:
            name = row["path"]
            if name.startswith("native/") and Path(name).name not in {"processes.json", "policy-processes.json"}:
                verified.copy_file(name, output / name.removeprefix("native/"))
        def project_artifacts(item):
            if isinstance(item, list):
                return [project_artifacts(value) for value in item]
            if not isinstance(item, dict):
                return item
            result = {key: project_artifacts(value) for key, value in item.items()}
            if isinstance(item.get("path"), str) and "size_bytes" in item:
                path = Path(item["path"])
                if path.is_relative_to(worker_root / "native"):
                    relative = path.relative_to(worker_root).as_posix()
                    actual = verified.path(relative)
                    if actual.stat().st_size != item["size_bytes"]:
                        raise ValueError("Native artifact size differs from sealed remote bytes")
                    result["path"] = str(output / path.relative_to(worker_root / "native"))
            return result
        result = project_artifacts(verified.result["native_result"])
        result["remote_execution"] = {"attempt_id": handle.attempt_id, "pod_uid": verified.attempt["pod_uid"],
                                      "profile_sha256": value["cluster"]["profile_sha256"],
                                      "artifact_manifest_sha256": verified.manifest["sha256"]}
        return result, verified
    except BaseException:
        verified.close()
        raise
