"""One authenticated, fenced Pod attempt; no control-plane database access."""
from dataclasses import dataclass, field
from contextlib import ExitStack
import json
import math
import os
from pathlib import Path
import re
import signal
import ssl
import threading
import time
from urllib.parse import urlsplit
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .artifacts import (OBJECT_SCHEMA, BUNDLE_SCHEMA, PAYLOAD_SCHEMA, bundle_inputs, canonical, file_identity, identifier, localize_inputs, ordinary,
                        prepare_output, relative, resolve_references, seal_outputs)
from .models import MAX_DOCUMENT_BYTES, internal_callbacks, validate_envelope
from .pod import child_environment as handler_environment, reap_descendants


MIB = 1024**2


def _memory_limits(cgroup_file=Path("/proc/self/cgroup"), mount_file=Path("/proc/self/mountinfo")):
    groups = [line.split(":", 2) for line in cgroup_file.read_text().splitlines()]
    limits = []
    decode = lambda value: value.replace("\\040", " ").replace("\\011", "\t").replace("\\134", "\\")
    for line in mount_file.read_text().splitlines():
        parts = line.split(); split = parts.index("-")
        kind, options = parts[split + 1], parts[split + 3].split(",")
        unified = kind == "cgroup2"
        if not unified and not (kind == "cgroup" and "memory" in options):
            continue
        selected = next((name for _, controllers, name in groups
                         if controllers == "" and unified or not unified and "memory" in controllers.split(",")), None)
        if selected is None:
            continue
        root, mount = Path(decode(parts[3])), Path(decode(parts[4]))
        path = Path(selected)
        if path.is_relative_to(root):
            directory = mount / path.relative_to(root)
        elif path == Path("/"):
            directory = mount
        else:
            continue
        while directory.is_relative_to(mount):
            file = directory / ("memory.max" if unified else "memory.limit_in_bytes")
            if file.is_file():
                raw = file.read_text().strip()
                if raw != "max":
                    value = int(raw)
                    if 0 < value < 2**60:
                        limits.append(value)
            if directory == mount:
                break
            directory = directory.parent
    return limits


def bootstrap(requirements, output):
    """Measure this container allocation, never a controller's physical GPU IDs."""
    from local_platform.native.cpu_resources import available_slots, quota_limits
    quotas = quota_limits()
    memory = _memory_limits()
    if not quotas or not memory:
        raise RuntimeError("Pod worker requires finite CPU and memory cgroup limits")
    cpu, quota, memory_mib = available_slots(), min(quotas), min(memory) // MIB
    if (cpu < requirements["cpu_slots"] or quota != requirements["cpu_slots"]
            or not requirements["memory_mib"] <= memory_mib <= requirements["memory_mib"] + 1):
        raise RuntimeError("Actual Pod CPU/memory allocation differs from the frozen profile")
    storage = os.statvfs(output)
    free_mib = storage.f_bavail * storage.f_frsize // MIB
    if free_mib < requirements["ephemeral_storage_mib"]:
        raise RuntimeError("Attempt filesystem has insufficient free bytes")
    devices, visible = [], []
    if requirements["gpu_memory_mib"]:
        from local_platform.execution_capacity.gpu import discover, _cuda_visible_uuids
        devices = discover()
        visible = sorted(_cuda_visible_uuids())
        if (len(devices) != 1 or visible != [devices[0]["uuid"]]
                or not re.fullmatch(r"GPU-[a-fA-F0-9-]+", visible[0])
                or devices[0]["memory_total_mib"] < requirements["gpu_memory_mib"]
                or devices[0]["memory_free_mib"] < requirements["gpu_memory_mib"]):
            raise RuntimeError("Pod must expose exactly its healthy whole GPU with the required VRAM")
        devices = [{key: row[key] for key in ("uuid", "memory_total_mib", "memory_free_mib")} for row in devices]
    elif list(Path("/dev").glob("nvidia[0-9]*")):
        raise RuntimeError("CPU profile unexpectedly exposes NVIDIA compute devices")
    return {"schema": "sim-platform-bootstrap.v1", "cpu_slots": cpu, "cpu_quota_slots": quota,
            "memory_limit_mib": memory_mib, "ephemeral_storage_free_mib": free_mib,
            "ephemeral_storage_evidence": "filesystem_free_bytes_not_cgroup_quota",
            "gpu_devices": devices, "cuda_visible_uuids": visible}


class ControlClient:
    def __init__(self, envelope, token, pod_uid):
        url = envelope["callback_url"].rstrip("/")
        parsed = urlsplit(url)
        if (
            parsed.scheme not in {"https", "http"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Invalid controller callback URL")
        self.internal = internal_callbacks(url)
        route = "/attempts/" if self.internal else "/api/cluster-execution/attempts/"
        self.url = url + route + envelope["attempt_id"]
        self.bootstrap_wait = int(os.environ["SIM_PLATFORM_BOOTSTRAP_WAIT_SECONDS"]) if self.internal else 0
        if self.internal and not 1 <= self.bootstrap_wait <= 3600:
            raise ValueError("Invalid configured worker startup deadline")
        self.lease_end = None
        self.token, self.pod_uid, self.fencing_token = token, pod_uid, envelope["fencing_token"]
        ca_file = os.environ.get("SIM_PLATFORM_CONTROLLER_CA")
        self.ssl_context = ssl.create_default_context(cafile=ca_file)

    def call(self, operation, **fields):
        object_operation = operation in {"stage-inputs","open-upload","transfer"} and self.internal
        starting = operation in {"start","stage-inputs"}
        if not object_operation and operation not in {"start", "heartbeat", "result"}:
            raise ValueError("Unknown controller operation")
        payload = {"fencing_token": self.fencing_token, "pod_uid": self.pod_uid, **fields}
        endpoint = {"start": "grant", "result": "complete"}.get(operation, operation) if self.internal else operation
        request = Request(
            self.url + "/" + endpoint,
            data=canonical(payload),
            method="POST",
            headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"},
        )
        grant_deadline = time.monotonic() + self.bootstrap_wait
        delay = 0.2
        while True:
            sent = time.monotonic()
            deadline = grant_deadline if starting else self.lease_end
            if self.internal and (deadline is None or sent >= deadline):
                raise TimeoutError("No acknowledged worker lease or startup time remains")
            timeout = min(10, deadline - sent) if self.internal else 10
            try:
                with urlopen(request, timeout=timeout, context=self.ssl_context) as response:
                    body = response.read(MAX_DOCUMENT_BYTES + 1)
                break
            except HTTPError as exc:
                with exc:
                    waiting = (
                        starting
                        and exc.code == 425
                        and json.loads(exc.read(512)) == {"detail": "POD_NOT_VERIFIED"}
                    )
                    if not self.internal or not (waiting or operation != "start" and exc.code in {429, 502, 503, 504}):
                        raise
            except (URLError, ConnectionError, TimeoutError) as exc:
                reason = exc.reason if isinstance(exc, URLError) else exc
                if (
                    not self.internal
                    or operation == "start"
                    or isinstance(reason, ssl.SSLError)
                    or not isinstance(reason, OSError)
                ):
                    raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Acknowledged worker lease or startup deadline expired during callback")
            time.sleep(min(delay, remaining))
            delay = min(2, delay * 2)
        if len(body) > MAX_DOCUMENT_BYTES:
            raise ValueError("Controller response exceeds its budget")
        value = json.loads(body)
        if not isinstance(value, dict) or value.get("accepted") is not True:
            raise RuntimeError("Controller rejected or fenced this Pod attempt")
        if self.internal and operation in {"start", "heartbeat"} and value.get("cancelled") is not True:
            lease = value.get("worker_lease") or {}
            remaining = lease.get("remaining_seconds")
            if (
                lease.get("state") != "ACTIVE"
                or type(remaining) not in (int, float)
                or not math.isfinite(remaining)
                or remaining <= 0
            ):
                raise RuntimeError("The control plane returned no usable active worker lease")
            # Use the request send time. Network delay and a bounded safety margin consume validity.
            acknowledged = sent + remaining - min(1, remaining * 0.1)
            now = time.monotonic()
            if now >= deadline or now >= acknowledged:
                raise TimeoutError("Lease acknowledgement arrived after the local deadline")
            self.lease_end = max(self.lease_end or 0, acknowledged)
        return value

    def remaining(self):
        return None if self.lease_end is None else max(0, self.lease_end - time.monotonic())


@dataclass
class Context:
    envelope: dict
    pod_uid: str
    output: Path
    runtime_root: Path
    environment: dict
    token: str
    control: object
    stop: threading.Event
    deadline: float
    log_bytes: int = 8 * MIB
    model_mount: dict | None = None
    input_root: Path | None = None
    simulator: object | None = None
    generation_stage: dict | None = None
    warmup: object | None = None
    _report: dict = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def cancelled(self):
        remaining = self.control.remaining() if isinstance(self.control, ControlClient) else None
        return self.stop.is_set() or time.monotonic() >= self.deadline or remaining == 0

    def check(self):
        if self.stop.is_set() or (isinstance(self.control, ControlClient) and self.control.remaining() == 0):
            raise InterruptedError("Attempt cancelled or its controller lease was lost")
        if time.monotonic() >= self.deadline:
            raise TimeoutError("Attempt wall deadline exceeded")

    def report(self, value):
        with self._lock:
            self._report.update(value)

    def evidence(self):
        with self._lock:
            value = dict(self._report)
        if self.warmup and not self.warmup.acknowledged:
            value["warmup"] = self.warmup.evidence()
        return value


def _heartbeat(context, done, interval):
    while True:
        remaining = context.control.remaining() if isinstance(context.control, ControlClient) else None
        delay = min(interval, 0.5) if context.warmup and not context.warmup.acknowledged else interval
        if done.wait(min(delay, remaining) if remaining is not None else delay):
            return
        try:
            evidence = context.evidence()
            value = context.control.call("heartbeat", evidence=evidence)
            if context.warmup and value.get("warmup_activation"):
                context.warmup.grant(value["warmup_activation"])
                if evidence.get("warmup", {}).get("first"):
                    context.warmup.acknowledged = True
            if value.get("cancelled") is True:
                context.stop.set()
                return
        except Exception:
            context.stop.set()
            return


def run(envelope, *, handler_names, handler_runner, token, pod_uid, input_root, output_root, runtime_root, simulator_factory=None,
        control=None, bootstrap_probe=bootstrap, reaper=reap_descendants, stop=None, heartbeat_seconds=2):
    """Run one fenced attempt with the image's fixed handler registry."""
    validate_envelope(envelope)
    identifier(pod_uid)
    if not isinstance(token, str) or len(token) < 16 or envelope["handler"] not in handler_names:
        raise ValueError("Authenticated worker and fixed handler are required")
    payload = envelope["payload"]
    allowed = {"schema","inputs","input_subdirectory","invocation"}
    if payload.get("schema") == OBJECT_SCHEMA:
        allowed.update(("artifact_ref","artifact_manifest_sha256","input_manifest_sha256","model_inputs","source_inputs",
                        "prepared_generation"))
    if (set(payload) - allowed
            or payload.get("schema") not in {PAYLOAD_SCHEMA, BUNDLE_SCHEMA, OBJECT_SCHEMA} or not isinstance(payload.get("invocation"), dict)):
        raise ValueError("A new portable payload is required; historical plans cannot be relocated")
    output = prepare_output(output_root, envelope["scope"], envelope["run_id"], envelope["attempt_id"], pod_uid)
    runtime_root = Path(runtime_root).resolve(strict=True)
    from .profile_v2 import container_resources, paired_topology
    topology = paired_topology(envelope)
    primary = container_resources(envelope["requirements"], topology)
    allocated = bootstrap_probe(primary, output)
    allocated["image_digest"] = envelope["image_digest"]
    control = control or ControlClient(envelope, token, pod_uid)
    # Admission is before native imports, input scanning or execution.
    simulator = None
    stop = stop or threading.Event()
    if topology:
        if simulator_factory is None:
            raise ValueError("The paired profile requires a simulator client")
        simulator = simulator_factory(envelope, pod_uid, stop=stop)
    try:
        if simulator:
            from .profile_v2 import peer_role
            allocated[peer_role(topology)] = simulator.rpc.call("attest")
        control.call("start", evidence=allocated)
    except BaseException:
        if simulator:
            simulator.rpc.close()
        raise
    from local_platform.execution_capacity.gpu import child_environment
    gpu = allocated["gpu_devices"][0]["uuid"] if allocated["gpu_devices"] else None
    environment = child_environment(gpu, cpu_slots=primary["cpu_slots"])
    environment.update(SIM_PLATFORM_EXECUTION_IMAGE=envelope["image_digest"],
                       SIM_PLATFORM_EXECUTION_PROFILE_SHA256=envelope["profile_sha256"],
                       SIM_PLATFORM_RESOURCE_PROFILE=envelope["profile_id"],
                       SIM_PLATFORM_RESOURCE_PROFILE_SHA256=envelope["profile_sha256"],
                       SIM_PLATFORM_IMAGE_DIGEST=envelope["image_digest"],
                       SIM_PLATFORM_MEMORY_MIB=str(primary["memory_mib"]),
                       SIM_PLATFORM_GPU_MEMORY_MIB=str(primary["gpu_memory_mib"]),
                       SIM_PLATFORM_EPHEMERAL_STORAGE_MIB=str(primary["ephemeral_storage_mib"]))
    context = Context(envelope, pod_uid, output, runtime_root, environment, token, control, stop,
                      time.monotonic() + envelope["deadline_seconds"])
    context.simulator = simulator
    done = threading.Event()
    heartbeat = threading.Thread(target=_heartbeat, args=(context, done, heartbeat_seconds),
                                 daemon=True, name="cluster-attempt-heartbeat")
    heartbeat.start()
    input_pins = ExitStack()
    value = None
    original_environment = dict(os.environ)
    try:
        if "warmup" in payload["invocation"]:
            from local_platform.native.evaluation_warmup import WorkerWarmup
            context.warmup = WorkerWarmup(envelope, pod_uid)
            environment["SIM_PLATFORM_EVALUATION_WARMUP"] = "1"
        context.check()
        subdirectory = payload.get("input_subdirectory", ".")
        relative(subdirectory, root=True)
        manifest, files = bundle_inputs(payload, ordinary(input_root, subdirectory))
        inputs = localize_inputs(manifest, files)
        if output.resolve().is_relative_to(inputs.root.resolve()) or inputs.root.resolve().is_relative_to(output.resolve()):
            raise ValueError("Input and output mounts must not overlap")
        context.input_root = inputs.root
        if payload.get("model_inputs"):
            model_root = ordinary(input_root,"model")
            if not model_root.is_dir() or not os.statvfs(model_root).f_flag & os.ST_RDONLY:
                raise ValueError("Frozen model assets require a read-only Pod mount")
            context.model_mount = {**payload["model_inputs"],"mount_root":str(model_root),"layout_version":1}
            environment["SIM_PLATFORM_FROZEN_MODEL_ROOT"] = str(model_root)
        invocation = resolve_references(payload["invocation"], inputs, output, runtime_root)
        localization={**inputs.provenance,"image_digest":envelope["image_digest"],"request_sha256":envelope["request_sha256"]}
        if prepared := payload.get("prepared_generation"):
            from .artifact_store.generation_cache import pin
            from .generation_release import CACHE_MOUNT
            from .artifacts import digest
            cached = Path(CACHE_MOUNT)
            if not os.statvfs(cached).f_flag & os.ST_RDONLY:
                raise ValueError("Prepared generation requires a read-only cache mount")
            checked_at = time.monotonic()
            seal = input_pins.enter_context(pin(cached, prepared, verify=True))
            stage = json.loads(ordinary(input_root, "generation-input-stage.json").read_bytes())
            if stage["seal_sha256"] != digest(seal) or stage["key"] != prepared["key"]:
                raise ValueError("Input initialization and native worker have different prepared versions")
            for area in ("model", "source"):
                if payload.get(area + "_inputs") and not ordinary(input_root, area).samefile(ordinary(cached, area)):
                    raise ValueError("The worker received a different prepared input mount")
            context.generation_stage = {**stage, "pin_check_seconds": round(time.monotonic() - checked_at, 6)}
            localization["generation_stage"] = context.generation_stage
        if replica_seals := os.environ.get("SIM_PLATFORM_EVALUATION_INPUT_SEALS"):
            from .artifact_store.evaluation_inputs import verify_replicas
            verify_replicas(Path(input_root), payload, json.loads(replica_seals), context.deadline)
        if payload.get("source_inputs"):
            from .artifact_store.source_layout import layout
            native_source = payload["source_inputs"]
            for area, path in layout(native_source["layout"]).items():
                source_root = ordinary(input_root, "source/" + area)
                mounted = ordinary(runtime_root, path)
                if (not source_root.is_dir() or not mounted.samefile(source_root)
                        or not os.statvfs(mounted).f_flag & os.ST_RDONLY):
                    raise ValueError("Registered native sources require their verified read-only Pod mounts")
            environment["SIM_PLATFORM_FROZEN_SOURCE_LAYOUT"] = native_source["layout"]
            localization["source_inputs"] = native_source
        if context.model_mount is not None:
            localization["model_mount"]=context.model_mount
        with (output / "localization.json").open("xb") as stream:
            stream.write(canonical(localization))
        # Fixed in-process handlers (native probes/qualification) also spawn
        # trusted children. They see the Pod allocation and no callback secret.
        os.environ.clear()
        os.environ.update(handler_environment(environment))
        # Cancellation or lease expiry can occur during input verification.
        context.check()
        value = handler_runner(envelope["handler"], invocation, context)
        if context.warmup and not context.warmup.acknowledged:
            evidence = context.evidence()
            if evidence.get("warmup", {}).get("first"):
                control.call("heartbeat", evidence=evidence)
            elif value.get("status") == "succeeded":
                raise RuntimeError("A prepared native result requires a submitted and applied first action")
        context.check()
        if not isinstance(value, dict) or value.get("cleanup_complete") is not True:
            raise RuntimeError("Handler did not report complete reclamation")
    except Exception as exc:
        value = {**(value if isinstance(value, dict) else {}),
                 "status": "cancelled" if isinstance(exc, InterruptedError) else "failed",
                 "error": str(exc)[:2000], "cleanup_complete": False}
    finally:
        os.environ.clear()
        os.environ.update(original_environment)
        # Never publish until all descendants, including independent model
        # sessions, are gone. A reclamation exception escapes without a result.
        try:
            try:
                if simulator:
                    simulator.finish()
            finally:
                reaper()
            if value is not None:
                result = _sealed_completion(output, value, envelope, pod_uid, allocated)
                if payload.get("schema") == OBJECT_SCHEMA:
                    from .artifact_store.worker_io import upload_outputs
                    manifest = json.loads((output / "artifact-manifest.json").read_bytes())
                    result.update(upload_outputs(control,context,output,manifest,result["artifacts"]))
        finally:
            input_pins.close()
            done.set()
            heartbeat.join(timeout=12)
    if heartbeat.is_alive():
        raise RuntimeError("Heartbeat transport remains active; publication is forbidden")
    control.call("result", result=result)
    return result


def _sealed_completion(output, value, envelope, pod_uid, allocated):
    value["cleanup_complete"] = True
    result_file = output / "attempt-result.json"
    with result_file.open("xb") as stream:
        stream.write(canonical(value))
    identity = {key: envelope[key] for key in ("scope", "run_id", "attempt_id", "fencing_token")}
    identity["pod_uid"] = pod_uid
    manifest = seal_outputs(output, identity, max_bytes=envelope["requirements"]["ephemeral_storage_mib"] * MIB)
    manifest_file = output / "artifact-manifest.json"
    with manifest_file.open("xb") as stream:
        stream.write(canonical(manifest))
    # Large native cases/trajectories never enter the control-plane transaction.
    # The controller resolves both immutable descriptors before domain publication.
    result = {"status": value["status"], "cleanup_complete": True,
              "result_file": {"path": result_file.name, **file_identity(result_file)},
              "artifacts": {"schema": "sim-platform-artifact-reference.v1", "path": manifest_file.name,
                            **file_identity(manifest_file), "file_count": len(manifest["files"]),
                            "manifest_sha256": manifest["sha256"]},
              "output_directory": str(output), "bootstrap": allocated}
    return result


def main(handler_names, handler_runner, *, simulator_factory):
    """Pod entry body; ``local_platform.cluster_pod`` supplies the handler registry."""
    import ctypes
    if ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) != 0:
        raise RuntimeError("Worker could not become the descendant subreaper")
    path = Path(os.environ["SIM_PLATFORM_JOB_ENVELOPE_PATH"])
    raw = path.read_bytes()
    if len(raw) > MAX_DOCUMENT_BYTES:
        raise ValueError("Worker envelope exceeds its byte budget")
    envelope = json.loads(raw)
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    result = run(envelope, handler_names=handler_names, handler_runner=handler_runner, simulator_factory=simulator_factory,
        token=os.environ["SIM_PLATFORM_WORKER_TOKEN"], pod_uid=os.environ["SIM_PLATFORM_POD_UID"],
        input_root=os.environ.get("SIM_PLATFORM_INPUT_ROOT", "/inputs"),
        output_root=os.environ.get("SIM_PLATFORM_OUTPUT_ROOT", "/outputs"),
        runtime_root=os.environ.get("SIM_PLATFORM_RUNTIME_ROOT", str(Path(__file__).resolve().parents[2])), stop=stop)
    return 0 if result.get("status") == "succeeded" else 1
