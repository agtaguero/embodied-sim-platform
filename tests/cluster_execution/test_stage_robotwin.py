"""Exercise the ordinary RoboTwin build without a daemon, installer, GPU or host packages."""

from hashlib import sha256
import json
import subprocess
import sys
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from scripts.dev import stage_robotwin as twin


build = twin.inputs.build


def read(path):
    return (build.ROOT / path).read_bytes()


@pytest.mark.parametrize("package", [False, True])
def test_robotwin_builder_is_importable_without_site_packages(package):
    module = "scripts.dev.stage_robotwin" if package else "stage_robotwin"
    cwd = build.ROOT if package else build.ROOT / "scripts/dev"
    subprocess.run([sys.executable, "-E", "-s", "-S", "-B", "-c", "import " + module],
                   cwd=cwd, check=True, timeout=10)


def test_standard_build_reuses_the_reviewed_worker_and_three_checkouts():
    spec = json.loads(read(twin.FAMILY + "evaluation-image-build.json"))
    pins = json.loads(read(twin.INPUTS + "evaluation-products.lock.json"))
    proposal = json.loads(read(twin.INPUTS + "evaluation.json"))
    runtime, = spec["runtimes"]
    lock = read(twin.FAMILY + runtime["lock"])
    assert runtime == proposal["runtime"]
    assert sha256(lock).hexdigest() == runtime["lock_sha256"]
    assert len(build.locked_wheel_requirements(lock)) == 154
    assert proposal["toppra"]["sha256"].encode() in lock
    records = [build.native_source_record(item, read)[0] for item in spec["sources"]]
    assert spec["sources"] == json.loads(read(twin.INPUTS + "sources.lock.json"))["sources"]
    assert sha256(twin._bytes(records)).hexdigest() == pins["sources_sha256"]
    methods = json.loads(read("config/generation-workbench/native-methods.json"))
    upstream, = [item for item in methods["benchmarks"] if item["id"] == "robotwin"]
    expert, = [item for item in upstream["evidence"] if item["path"] == "scripts/collect_data.py"]
    assert upstream["version"] == records[0]["commit"]
    assert expert["path"] in records[0]["paths"] and expert["sha256"] == pins["collector_sha256"]
    assert [r["destination"] for r in records] == [
        "robotwin-source", "robotwin-source/XPolicyLab", "robotwin-curobo-source",
    ]


@pytest.mark.parametrize("fault", ["", "worker", "archive", "retired", "source", "codec", "collector", "target", "tools"])
def test_staging_binds_archived_protocol_releases_and_explicit_cuda_target(tmp_path, monkeypatch, fault):
    spec = json.loads(read(twin.FAMILY + "evaluation-image-build.json"))
    proposal = json.loads(read(twin.INPUTS + "evaluation.json"))
    pins = json.loads(read(twin.INPUTS + "evaluation-products.lock.json"))
    records = [build.native_source_record(item, read)[0] for item in spec["sources"]]
    materials = tmp_path / "native-materials"
    torch = "torch-2.7.1-cp311-cp311-linux_x86_64.whl"
    wheel = materials / "wheels" / torch
    wheel.parent.mkdir(parents=True)
    with ZipFile(wheel, "w") as package:
        package.writestr("torch/version.py", "__version__ = '2.7.1+cu126'\ncuda = '12.6'\n")
        package.writestr("torch/utils/cpp_extension.py", "def _get_cuda_arch_flags():\n"
                         "    supported_arches = ['8.0', '8.9']\n")
    product = proposal["toppra"]
    (wheel.parent / product["filename"]).write_bytes(b"x" * product["bytes"])
    wheels = {torch: sha256(wheel.read_bytes()).hexdigest(), product["filename"]: product["sha256"]}
    pins["staged_wheels_sha256"] = sha256(twin._bytes(wheels)).hexdigest()
    runtime = dict(build.runtime_environment(spec["runtimes"][0]), staged_wheels=wheels)
    inventory = dict(runtimes=[runtime], sources=records)
    lock = materials / "locks/robotwin.txt"
    lock.parent.mkdir()
    lock.write_bytes(read(twin.FAMILY + spec["runtimes"][0]["lock"]))

    def put(name, data):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    for name in ("evaluation.json", "evaluation-sources.lock.json", "sources.lock.json",
                 "evaluation-linux-amd64-cp311.wheels.lock.txt"):
        put(twin.INPUTS + name, read(twin.INPUTS + name))
    for name in (twin.FAMILY + "source.json", "scripts/setup/cuda_build.py",
                 "config/runtime-specs/libero/image-inputs/egl-toolchain.lock.json"):
        put(name, read(name))
    source = json.loads(read(twin.FAMILY + "source.json"))
    item = dict(path="envs/task.py", sha256=sha256(b"task").hexdigest())
    protocol = dict(id=pins["protocol"]["id"], sources=[
        dict(id="robotwin", repository=source["repository"], revision=source["revision"], files=[item])])
    canonical = json.dumps(protocol, sort_keys=True, separators=(",", ":")).encode()
    pins["protocol"].update(matched=1, sha256=sha256(canonical).hexdigest())
    entry = dict(id=protocol["id"], file=protocol["id"] + ".json", sha256=sha256(canonical).hexdigest(),
                 retired=fault == "retired")
    put("config/evaluation-protocols/index.json", twin._bytes(dict(protocols=[entry])))
    put("config/evaluation-protocols/" + entry["file"], canonical)
    root = materials / "sources"
    put(root / "robotwin-source/envs/task.py", b"edited" if fault == "source" else b"task")
    put(root / "robotwin-source/XPolicyLab/client_server/ws/__init__.py", b"")
    put(root / "robotwin-curobo-source/src/curobo/content/configs/robot/ur10e.xrdf", b"")
    put(root / "robotwin-source/data/decode_image_bit.py", b"edited" if fault == "codec" else b"codec")
    pins["codec_sha256"] = sha256(b"codec").hexdigest()
    put(root / "robotwin-source/scripts/__init__.py", b"")
    put(root / "robotwin-source/scripts/collect_data.py", b"edited" if fault == "collector" else b"collect")
    pins["collector_sha256"] = sha256(b"collect").hexdigest()
    monkeypatch.setattr(twin.inputs, "replay_tag", lambda *args: {"expected_version": "0.7.8"})
    monkeypatch.setattr(twin.inputs, "extensions", lambda *args: {"modules": {}})
    monkeypatch.setenv("TORCH_CUDA_ARCH_LIST", "auto")
    pins["torch_cuda_arch_list"] = "8.0;8.9+PTX"
    curobo = dict(source["curobo"], expected_version="0.7.8", modules={}, **pins["curobo_requirements"])
    target = dict(torch="2.7.1+cu126", torch_cuda="12.6", TORCH_CUDA_ARCH_LIST="8.0;8.9+PTX", compiler_checked=False)
    expected = twin._bytes(dict(curobo=curobo, target=target, tools={"compiler_version": "11.4.0"}))
    pins["compiler_inputs_sha256"] = sha256(expected).hexdigest()
    if fault == "worker":
        wheels[torch] = "0" * 64
    if fault == "archive":
        spec["build_inputs"].pop()
    if fault == "target":
        pins["torch_cuda_arch_list"] = "8.0"
    put(twin.INPUTS + "evaluation-products.lock.json", twin._bytes(pins))
    catalog = SimpleNamespace(blob=lambda digest: tmp_path / digest)

    def stage_tools(read, archive, directory, output, reserve, *, store):
        assert store is catalog and directory is None and reserve == 42
        assert archive == tmp_path / next(r["sha256"] for r in spec["build_inputs"] if r["filename"] == twin.GCC)
        return {"compiler_version": "other" if fault == "tools" else "11.4.0"}

    monkeypatch.setattr(twin.tools, "stage", stage_tools)
    result = materials / "robotwin-build.json"
    if fault:
        with pytest.raises(ValueError):
            twin.stage(tmp_path, spec, inventory, catalog, reserve=42)
        assert not result.exists()
    else:
        twin.stage(tmp_path, spec, inventory, catalog, reserve=42)
        assert result.read_bytes() == expected
        assert inventory["robotwin"] == {"compiler_inputs_sha256": sha256(expected).hexdigest(),
                                         "torch_cuda_arch_list": "8.0;8.9+PTX"}
        from scripts.dev import plan_image_release as release

        def read_staged(name):
            return (tmp_path / name).read_bytes()

        role = twin.inputs.ROLE
        release.verify_backend(spec, inventory, role, "", read_staged)
        inventory["robotwin"]["torch_cuda_arch_list"] = "8.9"
        with pytest.raises(ValueError, match="compiler input receipt"):
            release.verify_backend(spec, inventory, role, "", read_staged)
