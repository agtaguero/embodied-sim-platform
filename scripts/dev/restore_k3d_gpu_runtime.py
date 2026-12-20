"""Restore an enrolled k3d node's NVIDIA userspace from a digest-pinned site bundle."""

import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import select
import subprocess
import time
from uuid import UUID


CDI = "/etc/cdi/nvidia.yaml"
TOOLS = {"/usr/bin/nvidia-container-runtime", "/usr/bin/nvidia-ctk", "/usr/bin/nvidia-cdi-hook"}
METADATA = {CDI, "/etc/vulkan/icd.d/nvidia_icd.json", "/usr/share/glvnd/egl_vendor.d/10_nvidia.json"}
LIB_DIRECTORY = re.compile(r"/(?:usr/)?lib(?:64|/[a-zA-Z0-9_-]+-linux-gnu)")
LIBC = re.compile(r"lib(?:c|dl|m|pthread|resolv|rt)\.so\.[0-9]+")
LOADER = re.compile(r"ld-linux-[a-zA-Z0-9_-]+\.so\.[0-9]+")
GPU_LIBRARY = re.compile(r"lib[A-Za-z0-9_-]+\.so\.[0-9.]+")
SHA256 = re.compile(r"[a-f0-9]{64}")


def digest(path):
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for part in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(part)
    return result.hexdigest()


def target_allowed(target, mounts):
    path = PurePosixPath(target)
    if str(path) != target or not path.is_absolute() or ".." in path.parts:
        return False
    if target in METADATA | TOOLS | {"/sbin/ldconfig"}:
        return True
    return bool(LIB_DIRECTORY.fullmatch(str(path.parent)) and (
        LIBC.fullmatch(path.name) or LOADER.fullmatch(path.name) or
        (target in mounts and GPU_LIBRARY.fullmatch(path.name))))


def read_bundle(index, checksum):
    if not SHA256.fullmatch(checksum) or digest(index) != checksum:
        raise ValueError("GPU runtime bundle index checksum mismatch")
    data = json.loads(index.read_bytes())
    files = data["files"]
    library_files = {PurePosixPath(path).name for path in files}
    if (data["format"] != 1 or not {CDI, "/sbin/ldconfig", *TOOLS} <= files.keys()
            or "libc.so.6" not in library_files or not any(map(LOADER.fullmatch, library_files))):
        raise ValueError("Incomplete GPU runtime bundle")
    if not data["libDirs"] or not all(LIB_DIRECTORY.fullmatch(p) for p in data["libDirs"]):
        raise ValueError("Invalid GPU runtime library directory")
    for path in [*data["mounts"], *data["devices"]]:
        p = PurePosixPath(path)
        if not p.is_absolute() or str(p) != path or ".." in p.parts:
            raise ValueError(f"Invalid enrolled GPU path {path}")
    if not data["devices"] or not all(p.startswith(("/dev/dri/", "/dev/nvidia")) for p in data["devices"]):
        raise ValueError("Invalid GPU device nodes")
    for path, row in files.items():
        if (not target_allowed(path, data["mounts"]) or not SHA256.fullmatch(row["sha256"])
                or row["mode"] not in {"0644", "0755"}):
            raise ValueError(f"Invalid GPU runtime file {path}")
        blob = index.parent / "blobs" / row["sha256"]
        if blob.resolve(strict=True) != blob or blob.stat().st_size != row["bytes"] or digest(blob) != row["sha256"]:
            raise ValueError(f"GPU runtime bundle content mismatch for {path}")
    return data


INSTALL = """
set -eu
p=$1
dir=${p%/*}
mkdir -p "$dir"
test "$(readlink -f "$dir")" = "$dir"
test ! -L "$p"
umask 077
t=$(mktemp "$dir/.sim-gpu-XXXXXXXX")
trap 'rm -f "$t"' EXIT
cat > "$t"
got=$(sha256sum "$t")
test "${got%% *}" = "$2"
chmod "$3" "$t"
if ! ln "$t" "$p"; then
    test -f "$p" && test ! -L "$p"
    got=$(sha256sum "$p")
    test "${got%% *}" = "$2"
    test "$(stat -Lc %a "$p")" = "${3#0}"
fi
"""


def node_path_exists(output, path):
    probe = 'if test -e "$1"; then printf present; else printf absent; fi'
    result = output("sh", "-ec", probe, "inspect", path)
    if result not in {"present", "absent"}:
        raise RuntimeError("Could not inspect target path " + path)
    return result == "present"


def installed_file(output, path, row):
    probe = """
p=$1
if [ ! -e "$p" ] && [ ! -L "$p" ]; then printf absent; exit 0; fi
if [ -L "$p" ] || [ ! -f "$p" ] || [ "$(readlink -f "${p%/*}")" != "${p%/*}" ]; then
    printf invalid
    exit 0
fi
got=$(sha256sum "$p")
printf '%s %s' "${got%% *}" "$(stat -c %a "$p")"
"""
    result = output("sh", "-ec", probe, "inspect", path)
    if result == "absent":
        return False
    if result != f"{row['sha256']} {row['mode'].lstrip('0')}":
        raise ValueError("GPU file type, content or mode differs from the bundle at " + path)
    return True


def measured_labels(node, devices, registered):
    """Derive GFD-compatible labels from a homogeneous, unpartitioned physical allocation."""
    cards = list(csv.reader(devices.splitlines(), skipinitialspace=True))
    if not cards or any(len(row) != 4 or row[3] not in {"Disabled", "[N/A]", "N/A"} for row in cards):
        raise ValueError("Expected whole devices with MIG disabled")
    uuids = {row[0] for row in cards}
    models = {row[1] for row in cards}
    memory = {int(row[2]) for row in cards}
    if (len(uuids) != len(cards) or set(registered) != uuids or len(registered) != len(uuids)
            or len(models) != 1 or len(memory) != 1 or min(memory) <= 0):
        raise ValueError("Physical devices and homogeneous kubelet inventory differ")
    size = str(len(uuids))
    for field in ("allocatable", "capacity"):
        resources = node["status"][field]
        if resources.get("nvidia.com/gpu") != size:
            raise ValueError("Kubelet exposes a different number of GPUs")
        # This standalone recovery tool enrolls only the original whole-device pool.
        if any(str(value) != "0" for key, value in resources.items()
               if key == "nvidia.com/gpu.shared" or key.startswith("nvidia.com/mig-")):
            raise ValueError("Exclusive GPU nodes must not advertise shared or partitioned devices")
    labels = node["metadata"]["labels"]
    product = models.pop().replace(" ", "-")
    if (labels.get("execution.sim-platform.io/gpu-sharing") != "exclusive"
            or labels.get("nvidia.com/gpu.product") != product
            or labels.get("nvidia.com/mig.strategy", "none") != "none"
            or labels.get("nvidia.com/gpu.replicas", "1") != "1"):
        raise ValueError("GPU pool enrollment differs from verified physical devices")
    result = {"nvidia.com/gpu.count": size, "nvidia.com/gpu.memory": str(memory.pop()),
              "nvidia.com/gpu.sharing-strategy": "none"}
    if any(key in labels and labels[key] != value for key, value in result.items()):
        raise ValueError("Existing capacity labels conflict with measured device inventory")
    return result


def runtime_handler_ready(output):
    config = json.loads(output("crictl", "info"))["config"]["containerd"]["runtimes"]
    handler = config.get("nvidia", {})
    return (handler.get("runtimeType") == "io.containerd.runc.v2" and
            (handler.get("options") or {}).get("BinaryName") == "/usr/bin/nvidia-container-runtime")


def ready_plugin_pod(output, kube, ds, name, image):
    meta, status = ds["metadata"], ds["status"]
    if (status.get("observedGeneration") != meta["generation"] or
            any(status.get(field) != 1 for field in ("desiredNumberScheduled", "updatedNumberScheduled", "numberReady"))):
        raise ValueError("The enrolled device plugin has not completed its rollout")
    local = [*kube, "-n", "kube-system"]

    def owned(item):
        return (not item["metadata"].get("deletionTimestamp") and any(
            ref.get("controller") and ref["uid"] == meta["uid"] for ref in item["metadata"].get("ownerReferences", [])
        ))

    revisions = json.loads(output(*local, "get", "controllerrevisions.apps", "-o", "json"))["items"]
    latest = max(filter(owned, revisions), key=lambda item: item["revision"], default=None)
    pods = json.loads(output(*local, "get", "pods", "--field-selector", "spec.nodeName=" + name, "-o", "json"))["items"]
    active = [pod for pod in pods if owned(pod)]
    if latest is None or len(active) != 1:
        raise ValueError("Expected one active device plugin Pod owned by the enrolled DaemonSet")
    pod, = active
    revision = latest["metadata"]["labels"]["controller-revision-hash"]
    container, = pod["spec"]["containers"]
    running, = pod["status"]["containerStatuses"]
    template, = ds["spec"]["template"]["spec"]["containers"]
    if (pod["metadata"]["labels"].get("controller-revision-hash") != revision or
            pod["spec"]["nodeName"] != name or pod["spec"].get("runtimeClassName") != "nvidia" or
            any(container.get(key) != template.get(key) for key in ("name", "image", "command", "args", "env", "envFrom")) or
            running["name"] != template["name"] or not running.get("ready") or "running" not in running["state"]):
        raise ValueError("The ready device plugin Pod differs from its current controller revision")
    status_image = running["imageID"].removeprefix("docker-pullable://").removeprefix("containerd://")
    actual = json.loads(output("crictl", "inspecti", image))["status"]
    manifest = image.rsplit("@", 1)[1]
    verified_manifest = any(ref.endswith("@" + manifest) for ref in actual["repoDigests"])
    if not verified_manifest or not (status_image.endswith("@" + manifest) or status_image in {manifest, actual["id"]}):
        raise ValueError("The ready device plugin Pod uses a different image")
    return {"podUID": pod["metadata"]["uid"], "controllerRevision": revision, "imageID": running["imageID"]}


def enroll_inventory(output, name, uid, plugin_image, enrolled):
    if not re.fullmatch(r"[^\s@]+@sha256:[a-f0-9]{64}", plugin_image):
        raise ValueError("Supply the enrolled device plugin image digest")
    kube = ["kubectl", "--kubeconfig", "/etc/rancher/k3s/k3s.yaml"]
    ds = json.loads(output(*kube, "-n", "kube-system", "get", "ds", "nvidia-device-plugin-daemonset", "-o", "json"))
    if json.loads(output(*kube, "get", "runtimeclass", "nvidia", "-o", "json"))["handler"] != "nvidia":
        raise ValueError("RuntimeClass nvidia does not select the NVIDIA handler")
    pod = ds["spec"]["template"]["spec"]
    container, = pod["containers"]
    env = {row["name"]: row.get("value") for row in container.get("env", [])}
    # Config files, command overrides and sharing/MIG options require their own validation.
    if (pod.get("runtimeClassName") != "nvidia"
            or container["image"] != plugin_image or container.get("args") or container.get("command")
            or container.get("envFrom") or env.get("DEVICE_ID_STRATEGY") != "uuid"
            or env.get("DEVICE_LIST_STRATEGY") != "cdi-cri" or any(v is None for v in env.values())
            or env.keys() - {"DEVICE_ID_STRATEGY", "DEVICE_LIST_STRATEGY", "NVIDIA_VISIBLE_DEVICES",
                             "FAIL_ON_INIT_ERROR", "DRIVER_ROOT_CTR_PATH", "NVIDIA_CDI_HOOK_PATH"}
            or {v["mountPath"] for v in container.get("volumeMounts", [])} != {
                "/var/lib/kubelet/device-plugins", "/var/run/cdi"}):
        raise ValueError("Expected the enrolled whole-device CDI plugin configuration")
    running = ready_plugin_pod(output, kube, ds, name, plugin_image)
    raw = json.loads(output("cat", "/var/lib/kubelet/device-plugins/kubelet_internal_checkpoint"))
    checkpoint = raw.get("Data", raw.get("data"))
    if isinstance(checkpoint, str):
        checkpoint = json.loads(checkpoint)
    registered = checkpoint["RegisteredDevices"]["nvidia.com/gpu"]
    if set(registered) != {row.split(",")[0] for row in enrolled}:
        raise ValueError("Registered GPU UUIDs differ from the enrolled runtime bundle")
    devices = output("nvidia-smi", "--query-gpu=uuid,name,memory.total,mig.mode.current", "--format=csv,noheader,nounits")
    node = json.loads(output(*kube, "get", "node", name, "-o", "json"))
    meta = node["metadata"]
    if meta["uid"] != uid:
        raise ValueError("Kubernetes target identity changed")
    verified = measured_labels(node, devices, registered)
    missing = {k: v for k, v in verified.items() if k not in meta["labels"]}
    if missing:
        edits = [{"op": "test", "path": "/metadata/uid", "value": uid},
                 {"op": "test", "path": "/metadata/resourceVersion", "value": meta["resourceVersion"]}]
        edits.extend({"op": "add", "path": "/metadata/labels/" + key.replace("/", "~1"), "value": val}
                     for key, val in missing.items())
        output(*kube, "patch", "node", name, "--type=json", "-p", json.dumps(edits))
    actual = json.loads(output(*kube, "get", "node", name, "-o", "json"))
    if actual["metadata"]["uid"] != uid or any(actual["metadata"]["labels"].get(k) != v for k, v in verified.items()):
        raise ValueError("GPU capacity labels failed readback")
    measured_labels(actual, devices, registered)
    return {"labels": verified, "added": list(missing), "plugin": plugin_image, **running}


def transfer(command, blob, path, rate_mib, *, idle_timeout=120):
    with blob.open("rb") as source, subprocess.Popen(command, stdin=subprocess.PIPE, bufsize=0) as proc:
        try:
            fd = proc.stdin.fileno()
            os.set_blocking(fd, False)
            begin = time.monotonic()
            copied = 0
            for block in iter(lambda: source.read(512 * 1024), b""):
                remaining = memoryview(block)
                while remaining:
                    if not select.select([], [fd], [], idle_timeout)[1]:
                        raise TimeoutError("GPU file transfer stalled at " + path)
                    written = os.write(fd, remaining)
                    remaining = remaining[written:]
                copied += len(block)
                delay = copied / (rate_mib * 1024**2) - (time.monotonic() - begin)
                if delay > 0:
                    time.sleep(delay)
            proc.stdin.close()
            if proc.wait(timeout=idle_timeout):
                raise RuntimeError("Node failed to install GPU file " + path)
        except BrokenPipeError as exc:
            raise RuntimeError("Node stopped accepting GPU file " + path) from exc
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError("Node did not finish installing GPU file " + path) from exc
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def restore(index, checksum, container, node_uid, *, rate_mib, plugin_image=None):
    data = read_bundle(index, checksum)
    if (not SHA256.fullmatch(container) or str(UUID(node_uid)) != node_uid
            or not math.isfinite(rate_mib) or rate_mib <= 0):
        raise ValueError("Expected a complete Docker container ID, Kubernetes node UID and positive transfer rate")
    label = "{{.Id}} {{index .Config.Labels \"k3d.role\"}} {{.Config.Hostname}} {{.State.Status}}"
    actual = subprocess.check_output(["docker", "inspect", "--format", label, container], text=True, timeout=30).split()
    if len(actual) != 4 or actual[:2] != [container, "server"] or actual[3] != "running":
        raise ValueError("Target must be the enrolled running k3d server")
    remote = ["docker", "exec", container]

    def output(*args):
        return subprocess.check_output([*remote, *args], text=True, timeout=120)

    nodes = json.loads(output("kubectl", "--kubeconfig", "/etc/rancher/k3s/k3s.yaml", "get", "nodes", "-o", "json"))["items"]
    if [(n["metadata"]["name"], n["metadata"]["uid"]) for n in nodes] != [(actual[2], node_uid)]:
        raise ValueError("Kubernetes target identity mismatch")
    query = ["nvidia-smi", "--query-gpu=uuid,driver_version", "--format=csv,noheader"]
    host = set(subprocess.check_output(query, text=True, timeout=15).splitlines())
    enrolled = set(data["gpu"])
    if not enrolled or not enrolled <= host:
        raise ValueError("The host GPUs or driver differ from the enrolled bundle")
    for device in data["devices"]:
        subprocess.run([*remote, "test", "-c", device], check=True, timeout=20)
    for source in set(data["mounts"]) - data["files"].keys():
        if not node_path_exists(output, source):
            raise ValueError("The node GPU allocation is missing " + source)
    missing = [path for path, row in data["files"].items() if not installed_file(output, path, row)]

    def install(path):
        row = data["files"][path]
        blob = index.parent / "blobs" / row["sha256"]
        command = ["docker", "exec", "-i", container, "sh", "-ec", INSTALL, "restore", path, row["sha256"], row["mode"]]
        transfer(command, blob, path, rate_mib)
        if not installed_file(output, path, row):
            raise RuntimeError("Installed GPU file disappeared at " + path)

    for path in missing:
        if path != CDI:
            install(path)
    if missing or not node_path_exists(output, "/etc/ld.so.cache"):
        output("/sbin/ldconfig", "-X", *data["libDirs"])
    if set(output(*query).splitlines()) != enrolled:
        raise ValueError("The GPUs visible in the node differ from its enrollment")
    if CDI in missing:
        install(CDI)
    devices = set(output("nvidia-ctk", "cdi", "list", "--spec-dir=/etc/cdi").splitlines())
    required = {"nvidia.com/gpu=all", *("nvidia.com/gpu=" + row.split(",")[0] for row in enrolled)}
    if not required <= devices:
        raise ValueError("The enrolled devices are missing from CDI discovery")
    receipt = {"bundle": checksum, "nodeUID": node_uid, "installed": missing, "files": len(data["files"]),
               "devices": len(enrolled), "runtime": output("nvidia-container-runtime", "--version").splitlines()[0]}
    receipt["runtimeHandlerReady"] = runtime_handler_ready(output)
    if plugin_image:
        if not receipt["runtimeHandlerReady"]:
            raise ValueError("Restart the recovering k3d server so containerd discovers its NVIDIA runtime handler")
        receipt["inventory"] = enroll_inventory(output, actual[2], node_uid, plugin_image, enrolled)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("index", type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--container-id", required=True)
    parser.add_argument("--node-uid", required=True)
    parser.add_argument("--rate-mib", type=float, default=12)
    parser.add_argument("--plugin-image", help="After the enrolled CDI plugin is ready, attest physical capacity labels")
    args = parser.parse_args()
    print(json.dumps(restore(args.index.resolve(strict=True), args.sha256, args.container_id, args.node_uid,
                             rate_mib=args.rate_mib, plugin_image=args.plugin_image), sort_keys=True))


if __name__ == "__main__":
    main()
