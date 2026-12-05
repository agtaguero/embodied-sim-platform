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
