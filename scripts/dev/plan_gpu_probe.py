"""Draft one isolated two-container CUDA probe from saved, pinned JSON. Never submit or admit."""

import argparse
from hashlib import sha256
import json

from local_platform.cluster_execution.configuration import ClusterProfile
from local_platform.cluster_execution.executor import _resources
from local_platform.cluster_execution.models import canonical_json
from local_platform.cluster_execution.profile_v2 import container_resources, peer_role, selectors
from scripts.dev import check_gpu_pair as check
from scripts.dev.build_staged_image import pinned


# The pinned images need only their existing bootstrap and CUDA visibility functions.
# Do not depend on a new probe module inside them. No physical UUID is passed to either side.
_PROBE = """\
from contextlib import ExitStack
import ctypes
import json
import os
from pathlib import Path
import signal
import sys
import time


def run(role, other, requirements, physical, profile, pod_uid, ipc, cuda, bootstrap, verify_cuda):
    if not pod_uid:
        raise RuntimeError("Missing Pod identity")
    evidence = bootstrap(requirements, "/tmp")
    device, = evidence["gpu_devices"]
    card = device["uuid"]
    if (evidence["cuda_visible_uuids"] != [card] or device["memory_total_mib"] != physical
            or device["memory_free_mib"] > physical):
        raise RuntimeError("Inconsistent device or physical memory")
    # This checks the actual CUDA driver count and maps its one private ordinal back to a UUID.
    verify_cuda(card)

    def call(fn, *args):
        if fn(*args) != 0:
            raise RuntimeError("CUDA probe failed at " + fn.__name__)

    def meet(stage):
        marker = dict(pod_uid=pod_uid, profile=profile, uuid=card, stage=stage)
        local = ipc / (role + ".tmp")
        local.write_text(json.dumps(dict(marker, role=role)))
        local.replace(ipc / (role + "." + stage))
        peer = ipc / (other + "." + stage)
        deadline = time.monotonic() + 45
        while not peer.is_file():
            if time.monotonic() >= deadline:
                raise RuntimeError("Timed out waiting for the other probe")
            time.sleep(0.1)
        if json.loads(peer.read_bytes()) != dict(marker, role=other):
            raise RuntimeError("Peer Pod, profile or physical GPU differs")

    with ExitStack() as stack:
        ordinal, context = ctypes.c_int(), ctypes.c_void_p()
        call(cuda.cuDeviceGet, ctypes.byref(ordinal), 0)
        call(cuda.cuCtxCreate_v2, ctypes.byref(context), 0, ordinal)
        stack.callback(call, cuda.cuCtxDestroy_v2, context)
        address, size = ctypes.c_uint64(), ctypes.c_size_t(1)
        call(cuda.cuMemAlloc_v2, ctypes.byref(address), size)
        stack.callback(call, cuda.cuMemFree_v2, address)
        value = 37 if role == "worker" else 83
        call(cuda.cuMemsetD8_v2, address, ctypes.c_ubyte(value), size)
        meet("held")
        # Leave an observation and cancellation window with both contexts still open.
        time.sleep(10)
        received = ctypes.c_ubyte()
        call(cuda.cuMemcpyDtoH_v2, ctypes.byref(received), address, size)
        if received.value != value:
            raise RuntimeError("Device byte did not round trip")
        meet("checked")
    return dict(schema="sim-platform-gpu-probe-observation.v1", role=role, pod_uid=pod_uid,
                exclusive_profile_sha256=profile, bootstrap=evidence, peer=other,
                byte_roundtrip=True, admission=False, qualified=False)


def terminate(signum, frame):
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, terminate)
    sys.path.insert(0, "/app")
    from local_platform.cluster_execution.worker import bootstrap
    from local_platform.native.allocated_resources import _verify_cuda
    record = run(*json.loads(sys.argv[1]), os.environ["SIM_PLATFORM_POD_UID"], Path("/run/sim-pair"),
                 ctypes.CDLL("libcuda.so.1"), bootstrap, _verify_cuda)
    Path("/dev/termination-log").write_text(json.dumps(record, separators=(",", ":")))
"""

_INPUTS = ("node", "plugin", "profile", "trial_values", "priority_class", "pod_inventory")


def _container(role, other, image, requirements, projection):
    resources = _resources(requirements, gpu_resource=check.SHARED)
    args = [role, other, requirements, projection["vram_mib"]["physical"], projection["exclusive_profile_sha256"]]
    return dict(
        name=role, image=image, imagePullPolicy="Never", resources=resources,
        command=["/app/.venv/bin/python"], args=["-I", "-B", "-c", _PROBE, canonical_json(args).decode()],
        env=[
            dict(name="SIM_PLATFORM_CONTAINER_GPU_COUNT", value="1"),
            dict(name="NVIDIA_DRIVER_CAPABILITIES", value="compute,utility"),
            dict(name="SIM_PLATFORM_POD_UID", valueFrom={"fieldRef": {"fieldPath": "metadata.uid"}}),
        ],
        terminationMessagePath="/dev/termination-log", terminationMessagePolicy="File",
        securityContext=dict(allowPrivilegeEscalation=False, privileged=False,
                             readOnlyRootFilesystem=True, capabilities={"drop": ["ALL"]}),
        volumeMounts=[dict(name=role, mountPath="/tmp"), dict(name="probe-ipc", mountPath="/run/sim-pair")],
    )


def trial_placement(node, profile):
    meta = node["metadata"]
    name = check.node_name(meta)
    if node["apiVersion"] != "v1" or not isinstance(meta["uid"], str) or not meta["uid"].strip():
        raise ValueError("Expected the identified v1 trial node")
    # Preserve placement constraints. Use the scheduler and the reviewed node name, never spec.nodeName.
    selector = dict(profile.gpu_class.node_selector)
    selector[check.MODE] = meta["labels"][check.MODE]
    for field in ("count", "replicas", "sharing-strategy", "memory"):
        key = check.GPU + "." + field
        selector[key] = meta["labels"][key]
    selectors(selector)
    term = dict(matchFields=[dict(key="metadata.name", operator="In", values=[name])])
    affinity = {"nodeAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": {"nodeSelectorTerms": [term]}}}
    return dict(nodeSelector=selector, affinity=affinity)


def _job(node, profile, report):
    topology = profile.policy["topology"]
    peer = peer_role(topology)
    primary = container_resources(profile.resources.to_dict(), topology)
    companion = topology[peer + "_resources"]
    quota = report["trial_quota"]
    containers = [
        _container("worker", peer, profile.image, primary, report["preflight"]),
        _container(peer, "worker", topology[peer + "_image"], companion, report["preflight"]),
    ]
    scratch = [dict(name=c["name"], emptyDir=dict(sizeLimit=c["resources"]["limits"]["ephemeral-storage"]))
               for c in containers]
    pod = dict(
        restartPolicy="Never", terminationGracePeriodSeconds=min(30, profile.policy["budgets"]["termination_seconds"]),
        automountServiceAccountToken=False, enableServiceLinks=False,
        **trial_placement(node, profile), priorityClassName=quota["priority_class"], preemptionPolicy="Never",
        securityContext=dict(runAsNonRoot=True, runAsUser=profile.run_as_user, runAsGroup=profile.run_as_group,
                             fsGroup=profile.fs_group, seccompProfile=dict(type="RuntimeDefault")),
        containers=containers, volumes=[*scratch, dict(name="probe-ipc", emptyDir=dict(sizeLimit="1Mi"))],
    )
    for field in ("tolerations", "runtimeClassName"):
        if profile.policy["placement"].get(field):
            pod[field] = profile.policy["placement"][field]
    spec = dict(parallelism=1, completions=1, backoffLimit=0, activeDeadlineSeconds=180,
                podReplacementPolicy="Failed", template=dict(spec=pod))
    binding = sha256(canonical_json([report, spec])).hexdigest()
    annotations = {"sim-platform.io/gpu-probe-sha256": binding}
    metadata = dict(name="sim-gpu-probe-" + binding[:16], namespace=quota["namespace"], annotations=annotations)
    spec["template"]["metadata"] = dict(annotations=annotations.copy())
    return dict(apiVersion="batch/v1", kind="Job", metadata=metadata, spec=spec)


def _prepare(*, reserve_vram_mib, protect_namespace, runtime_class=None, for_request=False, **files):
    """Only a complete, uncontested request snapshot can yield a draft. It cannot reserve a device."""
    if files.keys() != set(_INPUTS):
        raise ValueError("Supply all six pinned trial documents")
    node, plugin, profile, values, priority, pods = (pinned(*files[name]) for name in _INPUTS)
    shared = for_request and (profile.get("gpu_class") or {}).get("sharing") == "paired-time-slicing"
    quota, site = check.trial_quota_and_site(profile, values, priority, protect_namespace, shared=shared)
    if quota["namespace"] == "default" or quota["namespace"].startswith("kube-"):
        raise ValueError("The diagnostic requires a dedicated non-system namespace")
    projection = check.inspect_pair(node, plugin, profile, reserve_vram_mib, pod_inventory=pods, trial_quota=quota,
                                    runtime_class=runtime_class, shared=shared)
    if runtime_class is not None:
        files["runtime_class"] = runtime_class
    states = {quota["state"], projection["request_headroom"]["state"]}
    status = ("review-required" if states == {"fits-static-quota", "fits-snapshot-requests"}
              else "blocked" if "blocked" in states else "insufficient-evidence")
    report = dict(
        schema="sim-platform-gpu-probe-draft.v1", status=status,
        input_sha256={name: pair[1] for name, pair in files.items()},
        protected_namespaces=sorted(set(protect_namespace)),
        preflight=projection, trial_quota=quota, admission=False, reuse_authorized=False,
        network_isolation_verified=False, device_verified=False, ownership_verified=False,
        qualified=False, approved=False, submitted=False, deployed=False,
    )
    if shared:
        # This record pins the site and inventory only. The business Job is
        # rendered from its original envelope, never from a probe template.
        report["schema"] = "sim-platform-gpu-shared-snapshot.v1"
    else:
        report["job"] = _job(node, ClusterProfile.from_dict(profile), report) if status == "review-required" else None
    return report, (node, plugin, profile, pods, values, site)


def draft(**options):
    return _prepare(**options)[0]


def add_inputs(parser):
    for key in _INPUTS:
        parser.add_argument("--" + key.replace("_", "-"), required=True, nargs=2, metavar=("FILE", "SHA256"),
                            help="Absolute JSON file and SHA-256 of the exact file bytes")
    parser.add_argument("--runtime-class", nargs=2, metavar=("FILE", "SHA256"),
                        help="Pinned RuntimeClass JSON when the profile explicitly names one")
    parser.add_argument("--reserve-vram-mib", type=int, required=True)
    parser.add_argument("--protect-namespace", action="append", required=True, help="Repeat for all site namespaces")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    add_inputs(parser)
    try:
        result = draft(**vars(parser.parse_args(argv)))
    except (OSError, KeyError, IndexError, TypeError, AttributeError, ValueError):
        parser.error("Cannot verify the pinned documents or isolated pair. Check inputs with check_gpu_pair")
    print(json.dumps(result, indent=2, sort_keys=True, allow_nan=False))
    return int(result["job"] is None)


if __name__ == "__main__":
    raise SystemExit(main())
