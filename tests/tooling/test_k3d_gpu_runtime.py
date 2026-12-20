import hashlib
import json
import subprocess

import pytest

from scripts.dev import restore_k3d_gpu_runtime as gpu


def make_bundle(root):
    paths = [gpu.CDI, *sorted(gpu.TOOLS), "/sbin/ldconfig", "/lib/x86_64-linux-gnu/libc.so.6",
             "/lib64/ld-linux-x86-64.so.2", "/usr/lib64/libEGL_nvidia.so.580.1"]
    (root / "blobs").mkdir()
    files = {}
    for path in paths:
        data = path.encode()
        sha = hashlib.sha256(data).hexdigest()
        (root / "blobs" / sha).write_bytes(data)
        files[path] = {"sha256": sha, "bytes": len(data), "mode": "0644"}
    return {"format": 1, "files": files, "libDirs": ["/usr/lib64", "/lib/x86_64-linux-gnu"],
            "devices": ["/dev/nvidiactl"], "mounts": [paths[-1]], "gpu": ["example, 580.1"]}


def index(root, data):
    path = root / "index.json"
    path.write_text(json.dumps(data))
    return path, gpu.digest(path)


def test_gpu_bundle_requires_the_enrolled_elf_interpreter(tmp_path):
    data = make_bundle(tmp_path)
    assert gpu.read_bundle(*index(tmp_path, data)) == data
    del data["files"]["/lib64/ld-linux-x86-64.so.2"]
    with pytest.raises(ValueError, match="Incomplete"):
        gpu.read_bundle(*index(tmp_path, data))


def test_gpu_bundle_checks_paths_and_all_bytes_before_copy(tmp_path):
    data = make_bundle(tmp_path)
    row = data["files"][gpu.CDI]
    data["files"]["/etc/ld.so.preload"] = row
    with pytest.raises(ValueError, match="Invalid GPU runtime file"):
        gpu.read_bundle(*index(tmp_path, data))
    del data["files"]["/etc/ld.so.preload"]
    (tmp_path / "blobs" / row["sha256"]).write_bytes(b"!" * row["bytes"])
    with pytest.raises(ValueError, match="content mismatch"):
        gpu.read_bundle(*index(tmp_path, data))


def test_repeated_file_install_preserves_existing_content(tmp_path):
    target = tmp_path / "lib" / "driver.so"

    def install(body, expected):
        return subprocess.run(["sh", "-ec", gpu.INSTALL, "restore", str(target),
                               hashlib.sha256(expected).hexdigest(), "0644"],
                              input=body, capture_output=True).returncode

    assert install(b"invalid", b"driver") != 0
    assert not target.exists()
    assert install(b"driver", b"driver") == 0
    inode = target.stat().st_ino
    assert install(b"driver", b"driver") == 0
    assert install(b"changed", b"changed") != 0
    assert target.stat().st_ino == inode and target.read_bytes() == b"driver"
    assert list(target.parent.iterdir()) == [target]
    target.chmod(0o600)
    assert install(b"driver", b"driver") != 0
    assert target.stat().st_mode & 0o777 == 0o600


def test_allocation_mounts_must_resolve_and_bundle_files_must_be_regular(tmp_path):
    def output(*args):
        return subprocess.check_output(args, text=True)

    target = tmp_path / "driver"
    link = tmp_path / "driver-link"
    row = {"sha256": hashlib.sha256(b"driver").hexdigest(), "mode": "0644"}
    assert not gpu.installed_file(output, str(target), row)
    link.symlink_to(target)
    assert not gpu.node_path_exists(output, str(link))
    with pytest.raises(ValueError, match="GPU file type"):
        gpu.installed_file(output, str(link), row)
    target.write_bytes(b"driver")
    target.chmod(0o644)
    assert gpu.node_path_exists(output, str(link))
    assert gpu.installed_file(output, str(target), row)
    with pytest.raises(ValueError, match="GPU file type"):
        gpu.installed_file(output, str(link), row)
    folder_link = tmp_path / "alias"
    folder_link.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="GPU file type"):
        gpu.installed_file(output, str(folder_link / target.name), row)


def test_node_capacity_requires_physical_uuid_memory_and_exclusive_pool_to_agree():
    labels = {"nvidia.com/gpu.product": "NVIDIA-Test", "execution.sim-platform.io/gpu-sharing": "exclusive"}
    pool = {"nvidia.com/gpu": "2"}
    node = {"metadata": {"labels": labels}, "status": {"capacity": pool, "allocatable": pool}}
    cards = "GPU-A, NVIDIA Test, 8192, [N/A]\nGPU-B, NVIDIA Test, 8192, Disabled"
    verified = gpu.measured_labels(node, cards, ["GPU-B", "GPU-A"])
    assert verified == {"nvidia.com/gpu.count": "2", "nvidia.com/gpu.memory": "8192",
                        "nvidia.com/gpu.sharing-strategy": "none"}
    with pytest.raises(ValueError, match="inventory differ"):
        gpu.measured_labels(node, cards, ["GPU-A", "GPU-C"])
    with pytest.raises(ValueError, match="inventory differ"):
        gpu.measured_labels(node, cards.replace("8192", "4096", 1), ["GPU-A", "GPU-B"])
    with pytest.raises(ValueError, match="MIG disabled"):
        gpu.measured_labels(node, cards.replace("Disabled", "Enabled"), ["GPU-A", "GPU-B"])
    labels["nvidia.com/gpu.memory"] = "16384"
    with pytest.raises(ValueError, match="conflict"):
        gpu.measured_labels(node, cards, ["GPU-A", "GPU-B"])


@pytest.mark.parametrize("field", ["capacity", "allocatable"])
@pytest.mark.parametrize("resource", ["nvidia.com/gpu.shared", "nvidia.com/mig-1g.10gb"])
def test_legacy_exclusive_pool_cannot_advertise_other_allocations(field, resource):
    labels = {"nvidia.com/gpu.product": "Test", "execution.sim-platform.io/gpu-sharing": "exclusive"}
    status = {key: {"nvidia.com/gpu": "1"} for key in ("capacity", "allocatable")}
    node = {"metadata": {"labels": labels}, "status": status}
    status[field][resource] = "0"
    cards = "GPU-A, Test, 8192, Disabled"
    assert gpu.measured_labels(node, cards, ["GPU-A"])["nvidia.com/gpu.count"] == "1"
    for value in ("1", "invalid"):
        status[field][resource] = value
        with pytest.raises(ValueError, match="shared or partitioned"):
            gpu.measured_labels(node, cards, ["GPU-A"])


def test_label_readback_rechecks_exclusive_resources(monkeypatch):
    image = "plugin@sha256:" + "a" * 64
    labels = {"nvidia.com/gpu.product": "Test", "execution.sim-platform.io/gpu-sharing": "exclusive"}
    status = {key: {"nvidia.com/gpu": "1"} for key in ("capacity", "allocatable")}
    node = {"metadata": {"uid": "uid", "labels": labels, "resourceVersion": "9"}, "status": status}
    cards = "GPU-A, Test, 8192, Disabled"
    env = [{"name": "DEVICE_ID_STRATEGY", "value": "uuid"}, {"name": "DEVICE_LIST_STRATEGY", "value": "cdi-cri"}]
    mounts = [{"mountPath": path} for path in ("/var/lib/kubelet/device-plugins", "/var/run/cdi")]
    container = {"image": image, "env": env, "volumeMounts": mounts}
    monkeypatch.setattr(gpu, "ready_plugin_pod", lambda *_: {"plugin_uid": "checked"})

    def output(*args):
        if "ds" in args:
            pod = {"runtimeClassName": "nvidia", "containers": [container]}
            return json.dumps({"spec": {"template": {"spec": pod}}})
        if "runtimeclass" in args:
            return json.dumps({"handler": "nvidia"})
        if args[0] == "cat":
            return json.dumps({"Data": {"RegisteredDevices": {"nvidia.com/gpu": ["GPU-A"]}}})
        if args[0] == "nvidia-smi":
            return cards
        if "patch" in args:
            labels.update(gpu.measured_labels(node, cards, ["GPU-A"]))
            status["capacity"]["nvidia.com/gpu.shared"] = "2"
            return ""
        assert "get" in args and "node" in args
        return json.dumps(node)

    with pytest.raises(ValueError, match="shared or partitioned"):
        gpu.enroll_inventory(output, "node", "uid", image, [cards])
    status["capacity"]["nvidia.com/gpu.shared"] = "0"
    assert gpu.enroll_inventory(output, "node", "uid", image, [cards])["added"] == []


def test_limited_copy_exits_on_a_broken_or_stalled_install(tmp_path):
    from sys import executable

    source = tmp_path / "driver"
    source.write_bytes(b"gpu" * 40000)
    output = tmp_path / "copy"
    writer = [executable, "-c", "import sys; open(sys.argv[1], 'wb').write(sys.stdin.buffer.read())", str(output)]
    gpu.transfer(writer, source, "/driver", 100)
    assert output.read_bytes() == source.read_bytes()
    with pytest.raises(RuntimeError, match="/driver"):
        gpu.transfer([executable, "-c", "raise SystemExit(21)"], source, "/driver", 100)
    with pytest.raises(TimeoutError, match="/driver"):
        gpu.transfer([executable, "-c", "import time; time.sleep(10)"], source, "/driver", 100, idle_timeout=0.12)


def test_runtime_handler_checks_the_active_cri_configuration():
    runtimes = {}

    def output(*args):
        assert args == ("crictl", "info")
        return json.dumps({"config": {"containerd": {"runtimes": runtimes}}})

    assert not gpu.runtime_handler_ready(output)
    runtimes["nvidia"] = {"runtimeType": "io.containerd.runc.v2", "options": {"BinaryName": "/usr/bin/nvidia-container-runtime"}}
    assert gpu.runtime_handler_ready(output)
    runtimes["nvidia"]["options"]["BinaryName"] = "/usr/bin/runc"
    assert not gpu.runtime_handler_ready(output)


def test_plugin_readback_requires_current_revision_and_image_on_the_enrolled_node():
    image = "example/plugin@sha256:" + "1" * 64
    node = "recovery"
    container = {"name": "plugin", "image": image}
    owner = {"uid": "controller", "controller": True}
    ds = {"metadata": {"uid": "controller", "generation": 2},
          "status": {"observedGeneration": 2, "desiredNumberScheduled": 1, "updatedNumberScheduled": 1, "numberReady": 1},
          "spec": {"template": {"spec": {"containers": [container]}}}}
    labels = {"controller-revision-hash": "new"}
    revision = {"revision": 2, "metadata": {"ownerReferences": [owner], "labels": dict(labels)}}
    running = {"name": "plugin", "ready": True, "state": {"running": {}}, "imageID": image}
    pod = {"metadata": {"uid": "pod-uid", "ownerReferences": [owner], "labels": labels},
           "spec": {"runtimeClassName": "nvidia", "nodeName": node, "containers": [dict(container)]},
           "status": {"containerStatuses": [running]}}
    repo_digests = ["docker.io/" + image]
    config_id = "sha256:" + "2" * 64

    def output(*args):
        if "controllerrevisions.apps" in args:
            return json.dumps({"items": [revision]})
        if "pods" in args:
            return json.dumps({"items": [pod]})
        assert args == ("crictl", "inspecti", image)
        return json.dumps({"status": {"repoDigests": repo_digests, "id": config_id}})

    assert gpu.ready_plugin_pod(output, [], ds, node, image)["podUID"] == "pod-uid"
    manifest = image.split("@")[1]
    alias = "mirror.example/plugin@" + manifest
    repo_digests.append(alias)
    for reported in ("docker-pullable://" + alias, "docker.io/" + image, manifest, "containerd://" + config_id):
        running["imageID"] = reported
        assert gpu.ready_plugin_pod(output, [], ds, node, image)["imageID"] == reported
    repo_digests[:] = ["docker.io/example/plugin@sha256:" + "4" * 64]
    with pytest.raises(ValueError, match="different image"):
        gpu.ready_plugin_pod(output, [], ds, node, image)
    repo_digests[:] = [image]
    running["imageID"] = image
    labels["controller-revision-hash"] = "previous"
    with pytest.raises(ValueError, match="controller revision"):
        gpu.ready_plugin_pod(output, [], ds, node, image)
    labels["controller-revision-hash"] = "new"
    running["imageID"] = "example/other@sha256:" + "3" * 64
    with pytest.raises(ValueError, match="different image"):
        gpu.ready_plugin_pod(output, [], ds, node, image)
