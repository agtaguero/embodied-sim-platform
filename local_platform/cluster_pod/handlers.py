"""Image-owned execution entry points. A job cannot select a module or shell."""
from contextlib import nullcontext
import importlib
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
import time
from types import MappingProxyType, SimpleNamespace

from local_platform.cluster_execution.artifacts import canonical, digest, ordinary
from local_platform.cluster_execution.pod import child_environment, image_python, read_frozen_document, validate_cluster_identity
from local_platform.cluster_execution.session import CaptureHTTPServer, CaptureSession, reap


# Every module is repository-owned. Arguments are passed after ``-m MODULE``;
# Python flags, shell programs and arbitrary module names are never job fields.
CLI_MODULES = MappingProxyType({
    "cli.evaluation": "local_platform.worker",
    "cli.generation": "local_platform.generation.worker",
    "cli.dataset_import": "local_platform.generation.worker",
    "cli.dataset_export": "local_platform.generation.export_worker",
    "dataset.inspect": "local_platform.data_assets.dataset_inspection",
    "dataset.import_inspected": "local_platform.cluster_pod.dataset_transfer",
    "cli.dataset_transfer": "local_platform.cluster_pod.dataset_transfer",
    "cli.resource_inspection": "local_platform.asset_inspection.worker",
    "cli.resource_execution": "local_platform.resource_execution.entrypoint",
    "cli.resource_evaluation": "local_platform.resource_evaluation.worker",
    "cli.scene_composition": "local_platform.scene_composition.worker",
    "cli.composed_tasks": "local_platform.composed_tasks.worker",
    "cli.data_composition": "local_platform.data_assets.composition_worker",
    "cli.data_acquisition": "local_platform.data_assets.acquisition_worker",
    "cli.rollout_check": "local_platform.data_assets.rollout_dataset",
    "cli.rollout_delivery": "local_platform.data_assets.rollout_delivery",
    "cli.lerobot_export": "local_platform.generation.lerobot_export",
    "cli.vla_validate": "local_platform.vla.validate",
    "cli.robotwin_qualification_capture": "local_platform.robotwin_execution.model_registry",
    "cli.robocasa_qualification_capture": "local_platform.robocasa_execution.model_registry",
    "cli.robotwin_policy_validation": "local_platform.robotwin_execution.policy",
    "cli.robocasa_policy_validation": "local_platform.robocasa_execution.policy",
    "cli.libero_probe": "local_platform.libero_execution.probe",
    "cli.robotwin_probe": "local_platform.robotwin_execution.probe",
    "cli.robocasa_probe": "local_platform.robocasa_serial.probe",
})
NATIVE_SERVICES = MappingProxyType({
    "libero_native": ("local_platform.libero_execution.service", "LiberoExecutionService"),
    "maniskill_native": ("local_platform.maniskill_execution.service", "ManiSkillExecutionService"),
    "simpler_native": ("local_platform.simpler_execution.service", "SimplerExecutionService"),
    "robodojo_native": ("local_platform.robodojo.service", "RoboDojoExecutionService"),
    "robotwin_serial_native": ("local_platform.robotwin_serial.service", "RoboTwinSerialService"),
    "robocasa_serial_native": ("local_platform.robocasa_serial.service", "RoboCasaSerialService"),
})
HANDLERS = frozenset((*CLI_MODULES, "service.native", "service.native_preflight", "service.native_catalog", "service.model_qualification", "service.evaluation", "service.evaluation_preflight", "service.external_validation", "service.resource_evaluation", "service.resource_evaluation_preflight",
                      "generation.freeze", "generation.catalog", "generation.publish", "dataset.preview", "dataset.export_capabilities", "capture.freeze", "capture.catalog", "capture.publish", "capture", "runtime.probe", "runtime.resource_evaluation", "system.resource_probe"))
POSITIONAL_REQUEST = frozenset({"cli.resource_inspection", "cli.resource_execution", "cli.resource_evaluation",
    "cli.scene_composition", "cli.composed_tasks", "cli.data_composition", "cli.data_acquisition", "cli.dataset_export", "cli.dataset_transfer", "dataset.inspect", "dataset.import_inspected"})


def source_files(root=None):
    """Declare every image-owned target of this fixed dynamic registry."""
    from local_platform.native.source_identity import with_execution_dependencies
    root = Path(root or Path(__file__).resolve().parents[2])
    entries = {"local_platform/cluster_pod/__main__.py", "local_platform/cluster_pod/handlers.py",
               "local_platform/composed_capture/worker.py"}
    entries.update(module.replace(".", "/") + ".py" for module in CLI_MODULES.values())
    entries.update(module.replace(".", "/") + ".py" for module, _name in NATIVE_SERVICES.values())
    return with_execution_dependencies(root, sorted(entries))


def _json(path, value):
    with Path(path).open("xb") as stream:
        stream.write(canonical(value))


def _output_path(context, value):
    path = Path(value).absolute()
    if not path.is_relative_to(context.output):
        raise ValueError("A handler may write only inside its attempt output")
    return ordinary(context.output, path.relative_to(context.output).as_posix(), exists=False)


def _request_arguments(handler, invocation, context):
    if set(invocation) - {"request", "arguments", "result_path", "result_required"}:
        raise ValueError("Unknown CLI invocation fields; executable selection belongs to the image")
    if ("request" in invocation) == ("arguments" in invocation):
        raise ValueError("CLI invocation requires exactly one request or argument vector")
    if "arguments" in invocation:
        arguments = invocation["arguments"]
        if (not isinstance(arguments, list) or len(arguments) > 256
                or any(not isinstance(item, str) or "\x00" in item or len(item) > 65536 for item in arguments)):
            raise ValueError("Invalid fixed worker argument vector")
        if any(item.startswith("--lease-fd") or item.startswith("--parent-pid")
               or item.startswith("--startup-gate-fd") for item in arguments):
            raise ValueError("Parent ownership arguments are worker-owned")
        return list(arguments)
    request_path = context.output / "request.json"
    _json(request_path, invocation["request"])
    result_path = _output_path(context, invocation.get("result_path", str(context.output / "result.json")))
    if handler in POSITIONAL_REQUEST:
        return [str(request_path), str(result_path)]
    if handler in {"cli.generation", "cli.evaluation"}:
        return ["--spec", str(request_path), "--output-dir", str(context.output / "result")]
    if handler == "cli.vla_validate":
        return ["--config", str(request_path), "--output", str(result_path)]
    raise ValueError("This fixed worker requires its explicit CLI argument vector")


def run_cli(handler, invocation, context):
    import subprocess
    module = CLI_MODULES[handler]
    release = None
    if handler == "cli.generation" and "generation_release" in invocation:
        invocation = dict(invocation)
        release = invocation.pop("generation_release")
    arguments = _request_arguments(handler, invocation, context)
    executable = sys.executable
    if handler == "cli.generation":
        try:
            spec_path = arguments[arguments.index("--spec") + 1]
        except (ValueError, IndexError) as exc:
            raise ValueError("Generation requires a newly frozen image spec") from exc
        spec = json.loads(Path(spec_path).read_bytes())
        validate_cluster_identity(spec.get("cluster"), context)
        if release is not None:
            if (not context.generation_stage or release != spec["cluster"].get("generation_release")
                    or release["seal_sha256"] != context.generation_stage["seal_sha256"]
                    or release["execution_sha256"] != digest(spec["execution"])
                    or spec["recipe"]["id"] != release["recipe_id"]):
                raise ValueError("The native generation plan differs from the verified release")
        executable = image_python(spec["execution"]["python"], context)
    if handler in {"cli.robotwin_qualification_capture", "cli.robocasa_qualification_capture",
                   "cli.robotwin_policy_validation", "cli.robocasa_policy_validation"}:
        if not arguments or arguments[0] not in {"capture", "validate-binding", "forward"}:
            raise ValueError("Qualification workers expose only capture, validation and forward modes")
        arguments += ["--parent-pid", str(os.getpid())]
    log_path = context.output / "worker.log"
    environment = child_environment(context.environment)
    if handler == "cli.generation":
        # The image is read-only. Plotting libraries must use the Pod's private scratch.
        environment.setdefault("MPLCONFIGDIR", "/tmp/matplotlib")
        environment["PYTHONFAULTHANDLER"] = "1"
        if release is not None:
            environment["SIM_PLATFORM_VERIFIED_GENERATION_RELEASE"] = release["target"]
    if handler in {"cli.resource_inspection", "cli.scene_composition", "cli.composed_tasks"}:
        if context.input_root is None:
            raise ValueError("Native inspection requires a verified input directory")
        environment["SIM_PLATFORM_ASSET_STAGING_ROOT"] = str(context.input_root)
        environment["SIM_PLATFORM_ASSET_PARENT_PID"] = str(os.getpid())
    if handler == "cli.resource_execution":
        environment["SIM_PLATFORM_RESOURCE_PARENT_PID"] = str(os.getpid())
    if handler == "cli.data_composition":
        environment["SIM_PLATFORM_COMPOSITION_PARENT_PID"] = str(os.getpid())
    if handler == "cli.resource_execution" or handler == "cli.composed_tasks" and invocation.get("request", {}).get("render"):
        from local_platform.native.software_egl_driver import software_environment
        environment.update(software_environment())
    cache = nullcontext()
    if handler == "cli.lerobot_export":
        from local_platform.runtime_paths import runtime_python
        executable = image_python(str(runtime_python(context.runtime_root, "lerobot-export")), context)
        cache = TemporaryDirectory(prefix="lerobot-cache-", dir=context.output)
    process = None
    with cache as scratch, log_path.open("xb") as log:
        if scratch is not None:
            environment.pop("PYTHONPATH", None)
            environment.update(HF_HUB_OFFLINE="1", HF_DATASETS_OFFLINE="1", HF_HOME=scratch,
                               HF_LEROBOT_HOME=scratch, TOKENIZERS_PARALLELISM="false")
        try:
            context.check()
            process = subprocess.Popen([executable, "-u", "-m", module, *arguments],
                cwd=context.runtime_root, env=environment,
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            while process.poll() is None:
                context.check()
                if log_path.stat().st_size > context.log_bytes:
                    raise RuntimeError("Worker log budget exceeded")
                time.sleep(.05)
            context.check()
            if process.returncode:
                raise RuntimeError(f"Trusted worker {handler} exited ({process.returncode})")
        finally:
            reap(process)
    result_path = invocation.get("result_path")
    result = {"status": "succeeded", "returncode": process.returncode, "cleanup_complete": True}
    if result_path:
        path = _output_path(context, result_path)
        if not path.is_file() or path.stat().st_size > 16 * 1024**2:
            raise ValueError("Worker result is missing or exceeds its budget")
        result["value"] = json.loads(path.read_bytes())
        if isinstance(result["value"], dict) and result["value"].get("ok") is False:
            raise RuntimeError("Trusted worker reported failure: " + str(result["value"].get("error", "unknown")))
    return result


def run_native(invocation, context):
    warmup = invocation.get("warmup")
    if warmup is not None:
        invocation = {k: v for k, v in invocation.items() if k != "warmup"}
    qualification_file = invocation.get("qualification_file")
    frozen_cluster = None
    if set(invocation) in ({"document"}, {"document", "qualification_file"}):
        invocation = read_frozen_document(invocation["document"], context, "cluster-native-invocation.v1")
        frozen_cluster = invocation["cluster"]
        invocation = {key: value for key, value in invocation.items() if key not in {"schema", "cluster"}}
        # These are worker-owned locations, never historical plan replacements.
        invocation.update(project=str(context.runtime_root), data_root=str(context.output))
    if set(invocation) != {"source", "run", "value", "stream", "project", "data_root"}:
        raise ValueError("Native invocation must use the fixed service contract")
    source = invocation["source"]
    if source not in NATIVE_SERVICES:
        raise ValueError("Unregistered native service")
    project = Path(invocation["project"])
    if project.resolve() != context.runtime_root.resolve():
        raise ValueError("Native project must be this immutable image's runtime root")
    data_root = _output_path(context, invocation["data_root"])
    data_root.mkdir(parents=True, exist_ok=True)
    run = invocation["run"]
    if run.get("_evaluation_warmup") != warmup:
        raise ValueError("Frozen native run differs from its evaluation warmup reservation")
    if run.get("id") != context.envelope["run_id"]:
        raise ValueError("Native run identity differs from its attempt")
    budget = run.get("_" + source.removesuffix("_native") + "_budget", {})
    if budget.get("wall_seconds", context.envelope["deadline_seconds"]) > context.envelope["deadline_seconds"]:
        raise ValueError("Native wall budget exceeds its trusted profile")
    module, name = NATIVE_SERVICES[source]
    service = getattr(importlib.import_module(module), name)
    instance = SimpleNamespace(project=project, manager=SimpleNamespace(directory=data_root),
                               simulator=getattr(context, "simulator", None))
    if qualification_file:
        from local_platform.models.cluster_qualification import frozen_registry
        proof = json.loads(Path(qualification_file).read_bytes())
        registry = frozen_registry(proof, context)
        instance.manager.models = registry
        instance.registry = registry
    if frozen_cluster is None:
        raise ValueError("Native execution requires a new, authenticated image preflight document")
    refreshed = service.freeze(instance, invocation["value"]["plan"], invocation["value"]["streams"],
                               frozen_cluster["preflight_request"])
    if digest(portable_native_preflight(source, refreshed)) != frozen_cluster["portable_preflight_sha256"]:
        raise ValueError("Native input or runtime content differs from its target-image preflight; freeze a new plan")
    _json(context.output / "execution-preflight.json", {"preflight": refreshed,
          "original_preflight_sha256": invocation["value"]["preflight"]["sha256"],
          "portable_preflight_sha256": frozen_cluster["portable_preflight_sha256"]})
    # Keep the saved plan unchanged. The separately recorded execution identity
    # has a fresh, private qualified manifest path for this Pod.
    invocation = {**invocation, "value": {**invocation["value"], "preflight": refreshed}}
    ownership = {key: context.envelope[key] for key in ("run_id", "attempt_id", "fencing_token")}
    ownership["pod_uid"] = context.pod_uid
    context.check()
    # No constructor: the execution primitive needs no store, SQLite or locks.
    result = service.execute_native(instance, run, invocation["value"], invocation["stream"], data_root / "native",
        cancelled=context.cancelled, phase=lambda value: context.report({"phase": value}),
        lease_fds=(), ownership=ownership, runtime_environment=child_environment(context.environment))
    if result.get("cleanup_complete") is not True:
        raise RuntimeError("Native worker did not prove child reclamation")
    if instance.simulator and result.get("status") != "completed":
        return {"status": "failed", "error": result.get("stop_reason"), "cleanup_complete": True, "native_result": result}
    return {"status": "succeeded", "cleanup_complete": True, "native_result": result}


def run_capture(invocation, context):
    request_path = context.output / "capture-request.json"
    if set(invocation) == {"composed_instance", "asset_package"}:
        frozen = read_frozen_document(invocation["composed_instance"], context, "composed-initial-state-session.v1")
        package = Path(invocation["asset_package"])
        if (set(frozen) != {"schema", "cluster", "payload"} or not package.is_dir()
                or package != Path(invocation["composed_instance"]).parent / "assets"):
            raise ValueError("Composed capture requires its bound instance and asset package")
        _json(request_path, frozen["payload"])
        command = [sys.executable, "-u", "-m", "local_platform.composed_capture.worker",
                   "--spec", str(request_path), "--package", str(package),
                   "--output-dir", str(context.output / "capture")]
    else:
        if set(invocation) == {"spec_file"}:
            request = read_frozen_document(invocation["spec_file"], context, "cluster-capture-spec.v1")
        elif set(invocation) == {"request"}:
            request = invocation["request"]
            validate_cluster_identity(request.get("cluster"), context)
        else:
            raise ValueError("Capture accepts only its newly frozen image request")
        _json(request_path, request)
        executable = image_python(request["execution"]["python"], context)
        command = [executable, "-u", "-m", "local_platform.generation.capture_worker",
                   "--spec", str(request_path), "--output-dir", str(context.output / "capture")]
    with (context.output / "capture.log").open("xb") as log:
        from local_platform.cluster_execution.artifacts import OBJECT_SCHEMA
        from local_platform.cluster_execution.session import COMMAND_PROTOCOL
        receipts = context.envelope.get("payload", {}).get("schema") == OBJECT_SCHEMA
        session = CaptureSession(command, cwd=context.runtime_root, environment=child_environment(context.environment),
            session_id=context.envelope["attempt_id"], token=context.token, max_seconds=context.envelope["deadline_seconds"],
            log=log, command_receipts=receipts, supervision_receipt=context.output / ".capture-cleanup.json")
        port = int(os.environ.get("SIM_PLATFORM_CAPTURE_PORT", "8081"))
        server = CaptureHTTPServer(("0.0.0.0", port), session)
        thread = threading.Thread(target=server.serve_forever, daemon=True, name="cluster-capture-http")
        thread.start()
        try:
            context.report({"session": {"id": session.session_id, "port": server.server_port,
                                       "path": "/commands", "sequence": 0, "initial": session.initial,
                                       **({"protocol": COMMAND_PROTOCOL} if receipts else {})}})
            while not session.terminal:
                context.check()
                session.check_lifetime()
                time.sleep(.05)
            if receipts:
                with session.lock:
                    if session.last_receipt and session.failure is None:
                        req, reply = session.last_receipt
                        _json(context.output / "capture-command-result.json", {"request": req, "reply": reply})
            return {"status": "succeeded" if session.failure is None else "failed", "cleanup_complete": True,
                    "session_id": session.session_id, "sequence": session.sequence, "stop_reason": session.failure}
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
            session.close()


def run_handler(handler, invocation, context):
    if handler not in HANDLERS or not isinstance(invocation, dict):
        raise ValueError("Unknown trusted worker handler")
    if handler in CLI_MODULES:
        return run_cli(handler, invocation, context)
    if handler == "service.native":
        return run_native(invocation, context)
    if handler == "service.native_catalog":
        source = invocation.get("source")
        if set(invocation) != {"source"} or source not in NATIVE_SERVICES:
            raise ValueError("Unknown native policy catalog")
        module, name = NATIVE_SERVICES[source]
        service = getattr(importlib.import_module(module), name)
        if not service.image_policy_catalog:
            raise ValueError("This native service does not have an image-owned policy catalog")
        context.check()
        items = service.models(SimpleNamespace(project=context.runtime_root))
        return {"status": "succeeded", "cleanup_complete": True, "items": items,
                "cluster": {k: context.envelope[k] for k in ("image_digest", "profile_sha256")}}
    if handler == "service.native_preflight":
        return native_preflight(invocation, context)
    if handler in {"service.evaluation", "service.evaluation_preflight"}:
        from local_platform.runs.cluster import run_evaluation, freeze_evaluation
        return (run_evaluation if handler == "service.evaluation" else freeze_evaluation)(invocation, context)
    if handler in {"service.resource_evaluation", "service.resource_evaluation_preflight"}:
        from local_platform.resource_evaluation.cluster import run_resource, freeze_resource
        return (run_resource if handler == "service.resource_evaluation" else freeze_resource)(invocation, context)
    if handler == "generation.freeze":
        return generation_freeze(invocation, context)
    if handler == "generation.catalog":
        from .catalog_worker import generation_catalog
        return generation_catalog(invocation, context)
    if handler == "generation.publish":
        return generation_publish(invocation, context)
    if handler == "dataset.preview":
        from .preview import run_preview
        return run_preview(invocation, context)
    if handler == "dataset.export_capabilities":
        from local_platform.generation.exports import reader_capabilities
        if invocation:
            raise ValueError("Export capabilities are fixed by the image")
        context.check()
        capabilities = reader_capabilities(context)
        context.check()
        return {"status": "succeeded", "cleanup_complete": True, "lerobot_v3": capabilities,
                "cluster": {k: context.envelope[k] for k in ("image_digest", "profile_sha256")}}
    if handler == "capture.freeze":
        return capture_freeze(invocation, context)
    if handler == "capture.catalog":
        return capture_catalog(invocation, context)
    if handler == "capture.publish":
        from .capture_publication import run_publication
        return run_publication(invocation, context)
    if handler == "service.model_qualification":
        from local_platform.models.cluster_qualification import run_qualification
        topology = context.envelope.get("profile_snapshot", {}).get("topology")
        if isinstance(topology, dict) and topology.get("adapter") == "pi05-robotwin":
            from local_platform.robotwin_execution.paired_qualification import qualify
            return run_qualification(invocation, context, paired_qualifier=qualify)
        if isinstance(topology, dict) and topology.get("adapter") == "pi05-robocasa":
            from local_platform.robocasa_execution.paired_qualification import qualify
            return run_qualification(invocation, context, paired_qualifier=qualify)
        return run_qualification(invocation, context)
    if handler == "service.external_validation":
        from local_platform.model_entry.cluster import run_validation
        return run_validation(invocation, context)
    if handler == "capture":
        return run_capture(invocation, context)
    if handler == "system.resource_probe":
        return resource_probe(invocation, context)
    if handler == "runtime.resource_evaluation":
        if invocation:
            raise ValueError("Resource evaluation identity takes no request fields")
        from local_platform.resource_evaluation.worker import runtime_identity
        context.check()
        return {"status": "succeeded", "cleanup_complete": True, "identity": runtime_identity()}
    if set(invocation) != {"config"}:
        raise ValueError("Runtime probe requires its deployment config")
    from local_platform.runtimes import get_catalog, probe_system
    context.check()
    return {"status": "succeeded", "cleanup_complete": True,
            "system": probe_system(invocation["config"]), "catalog": get_catalog(invocation["config"])}


def portable_native_preflight(source, value):
    value = json.loads(canonical(value))
    value.pop("sha256", None)
    if source == "libero_native":
        value["model"]["manifest_path"] = {"$qualified_manifest": value["model_id"]}
    return value


def native_preflight(invocation, context):
    if set(invocation) in ({"document"}, {"document", "qualification_file"}):
        external = invocation.get("qualification_file")
        document = read_frozen_document(invocation["document"], context, "cluster-native-preflight.v1")
        invocation = {key: value for key, value in document.items() if key not in {"schema", "cluster"}}
        if external is not None:
            invocation["qualification_file"] = external
    if (set(invocation) - {"source", "plan", "streams", "inputs", "qualification_file"}
            or not {"source", "plan", "streams", "inputs"}.issubset(invocation)
            or invocation["source"] not in NATIVE_SERVICES):
        raise ValueError("Unknown remote native preflight contract")
    needs_qualification = invocation["source"] in {"libero_native", "robotwin_serial_native", "robocasa_serial_native"}
    if needs_qualification and "qualification_file" not in invocation:
        # A target-image real-forward qualification adapter must supply these
        # model registries. Historical inode-based READY records cannot do so.
        raise ValueError("Target-image model qualification is required; historical local READY proofs cannot be reused")
    module, name = NATIVE_SERVICES[invocation["source"]]
    service = getattr(importlib.import_module(module), name)
    instance = SimpleNamespace(project=context.runtime_root, simulator=getattr(context, "simulator", None))
    if needs_qualification:
        from local_platform.models.cluster_qualification import frozen_registry
        proof = json.loads(Path(invocation["qualification_file"]).read_bytes())
        registry = frozen_registry(proof, context)
        instance.manager = SimpleNamespace(models=registry, directory=context.output)
        instance.registry = registry
    context.check()
    preflight = service.freeze(instance, invocation["plan"], invocation["streams"], invocation["inputs"])
    context.check()
    return {"status": "succeeded", "cleanup_complete": True, "preflight": preflight,
            "cluster": {"image_digest": context.envelope["image_digest"], "profile_sha256": context.envelope["profile_sha256"],
                        "profile_id": context.envelope["profile_id"], "runtime_root": str(context.runtime_root),
                        "portable_preflight_sha256": digest(portable_native_preflight(invocation["source"], preflight)),
                        "native_qualification": False}}


def generation_freeze(invocation, context):
    from .catalog_worker import image_runtimes
    release = invocation.get("generation_release")
    if set(invocation) != ({"recipe_id", "generation_release"} if release else {"recipe_id"}):
        raise ValueError("Generation image inspection accepts only a fixed recipe identity")
    if release and (not context.generation_stage or release["key"] != context.generation_stage["key"]):
        raise ValueError("Preparation must inspect the published read-only input tree")
    from local_platform.generation.catalog import resolve_recipe
    from local_platform.generation.worker import code_identity
    context.check()
    started = time.monotonic()
    recipe = resolve_recipe(image_runtimes(context), invocation["recipe_id"], data_root=context.output)
    if recipe is None:
        raise ValueError("Recipe is not registered in this image")
    context.check()
    preparation = ({"generation_release": {**release, "seal_sha256": context.generation_stage["seal_sha256"],
                                           "execution_sha256": digest(recipe["execution"])},
                    "stage": context.generation_stage, "native_check_seconds": round(time.monotonic() - started, 6)}
                   if release else {})
    return {"status": "succeeded", "cleanup_complete": True, "recipe": recipe, "worker_code_sha256": code_identity(),
            **preparation,
            "cluster": {"image_digest": context.envelope["image_digest"], "profile_sha256": context.envelope["profile_sha256"],
                        "profile_id": context.envelope["profile_id"], "runtime_root": str(context.runtime_root),
                        "native_qualification": False}}


def capture_freeze(invocation, context):
    from .catalog_worker import image_runtimes
    if set(invocation) != {"recipe_id"}:
        raise ValueError("Capture image inspection accepts only a fixed recipe identity")
    from local_platform.generation.catalog import get_catalog
    from local_platform.generation.capture_admission import get_catalog as capture_catalog
    from local_platform.generation.capture_identity import code_identity as capture_identity
    from local_platform.generation.worker import code_identity
    identifier = invocation["recipe_id"]
    generation_ids = [] if identifier.startswith("portable.") else [identifier.replace(".capture.", ".script.")]
    settings = image_runtimes(context)
    generation = get_catalog(settings, recipe_ids=generation_ids, data_root=context.output)
    recipe = next((row for row in capture_catalog(generation, settings)["items"] if row["id"] == identifier), None)
    if not recipe or recipe.get("available") is not True:
        raise ValueError("Target image capture qualification is unavailable: " + str((recipe or {}).get("reason", identifier)))
    context.check()
    return {"status": "succeeded", "cleanup_complete": True, "recipe": recipe,
            "worker_code_sha256": code_identity(), "capture_code_sha256": capture_identity(recipe.get("capture_backend", "portable")),
            "cluster": {"image_digest": context.envelope["image_digest"], "profile_sha256": context.envelope["profile_sha256"],
                        "profile_id": context.envelope["profile_id"], "runtime_root": str(context.runtime_root),
                        "native_qualification": False}}


def capture_catalog(invocation, context):
    from .catalog_worker import image_runtimes
    if (set(invocation) != {"recipe_ids"} or not isinstance(invocation["recipe_ids"], list)
            or not 1 <= len(invocation["recipe_ids"]) <= 16
            or any(not isinstance(value, str) for value in invocation["recipe_ids"])):
        raise ValueError("Capture catalog requires bounded fixed recipe identities")
    from local_platform.generation.catalog import get_catalog
    from local_platform.generation.capture_admission import get_catalog as admitted_catalog
    identifiers = invocation["recipe_ids"]
    generation_ids = [value.replace(".capture.", ".script.") for value in identifiers if not value.startswith("portable.")]
    context.check()
    settings = image_runtimes(context)
    generation = get_catalog(settings, recipe_ids=generation_ids, data_root=context.output)
    items = [row for row in admitted_catalog(generation, settings)["items"] if row["id"] in identifiers]
    context.check()
    return {"status": "succeeded", "cleanup_complete": True, "items": items,
            "cluster": {"image_digest": context.envelope["image_digest"], "profile_sha256": context.envelope["profile_sha256"]}}


def generation_publish(invocation, context):
    """Run array normalization/copy checks privately; final lineage stays on the controller."""
    import shutil
    from local_platform.generation_control.records import GenerationRecords
    from local_platform.generation_control.service import GenerationService
    from local_platform.data_assets.dataset import read_json
    if set(invocation) != {"document", "job_directory"}:
        raise ValueError("Generation publication requires frozen metadata and episode files")
    value = read_frozen_document(invocation["document"], context, "cluster-generation-publication.v1")
    work = context.output / "job"
    shutil.copytree(invocation["job_directory"], work, symlinks=False)
    root = context.output / "lineage"; root.mkdir()
    proxy = SimpleNamespace(root=root, records=GenerationRecords(root), datasets=context.output / "datasets", lock=threading.RLock(), dataset_assets=None,
        _candidates=lambda _: value["candidates"], _job_dir=lambda _: work,
        _families=lambda: dict(value["families"]), _family_aliases=lambda: dict(value["aliases"]),
        _assert_capacity=lambda _: context.check(), job=lambda identifier: value["jobs"][identifier],
        _counts=GenerationService._counts, _link_dataset=lambda manifest: {})
    proxy._merge_families = lambda additions: GenerationService._merge_families(proxy, additions)
    proxy._merge_aliases = lambda additions: GenerationService._merge_aliases(proxy, additions)
    context.check()
    manifest = GenerationService._publish_job(proxy, value["job_id"], value["plan"])
    context.check()
    return {"status": "succeeded", "cleanup_complete": True, "manifest": manifest,
            "families": read_json(root / "source-families.json"),
            "aliases": read_json(root / "source-family-aliases.json"),
            "dataset_prefix": "datasets/" + manifest["id"]}


def resource_probe(invocation, context):
    """Bounded deployment evidence, explicitly not native execution qualification."""
    import hashlib
    import socket
    if set(invocation) - {"seconds", "memory_mib"}:
        raise ValueError("Resource probe accepts only its bounded duration and memory")
    seconds, memory = invocation.get("seconds", 1), invocation.get("memory_mib", 1)
    if type(seconds) is not int or not 1 <= seconds <= 60:
        raise ValueError("Probe duration must be 1..60 seconds")
    if (type(memory) is not int or not 1 <= memory <= min(64, context.envelope["requirements"]["memory_mib"])
            or seconds > context.envelope["deadline_seconds"]):
        raise ValueError("Probe memory or duration exceeds its allocation")
    context.check()
    pages = bytearray(memory * 1024**2)
    for offset in range(0, len(pages), 4096):
        pages[offset] = 1
    until, count, sha = time.monotonic() + seconds, 0, hashlib.sha256()
    while time.monotonic() < until:
        context.check()
        sha.update(pages)
        count += 1
    value = {"schema": "sim-platform-resource-probe.v1", "hostname": socket.gethostname(),
             "pod_uid": context.pod_uid, "cpu_slots": context.envelope["requirements"]["cpu_slots"],
             "memory_touched_mib": memory, "hash_iterations": count, "checksum": sha.hexdigest(),
             "native_qualification": False}
    _json(context.output / "resource-probe.json", value)
    return {"status": "succeeded", "cleanup_complete": True, "probe": value}
