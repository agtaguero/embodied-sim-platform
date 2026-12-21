"""Check the two registered OpenPI policy builds without starting Docker or installing software."""

from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from scripts.dev import build_capability_image as build, openpi_recipe as policy
from scripts.dev import plan_image_release as release, plan_image_updates as updates


def read(path):
    return (build.ROOT / path).read_bytes()


def recipe(name):
    path = updates.SPECS + name + "/image-build.json"
    return path, json.loads(read(path))


def inventory(spec):
    worker, = spec["runtimes"]
    original = json.loads(read(updates.OPENPI_INPUTS))
    wheels = {name: digest for name, digest in original["shared"].items() if name.endswith(".whl")}
    products = json.loads(read(policy.SPEC + "openpi-products.lock.json"))
    wheels.update({p["filename"]: p["sha256"] for p in products["wheels"].values()})
    if worker["name"] == policy.FORK:
        wheels.update(original["robocasa_extra"])
    tools = json.loads(read(updates.OPENPI_BUILD_TOOLS))
    backend = {item["filename"]: item["sha256"] for item in tools["wheels"]
               if not item["filename"].startswith("poetry_core-")}
    return {"runtimes": [{"staged_wheels": wheels}],
            "backend_wheels": {"lock_sha256": spec["backend_wheels"]["lock_sha256"], "wheels": backend},
            "openpi_declaration_conflicts": policy.FORK_CONFLICTS if worker["name"] == policy.FORK
            else {"openpi": {}, "openpi-client": {}}}


@pytest.mark.parametrize("name,role,packages", [
    ("policy-pi05", "policy-openpi", 203),
    ("policy-pi05-robocasa", "policy-openpi-robocasa", 206),
])
def test_hashed_worker_and_temporary_backend_have_separate_closures(name, role, packages):
    path, spec = recipe(name)
    args = SimpleNamespace(capability="native", role=None)
    assert build.release_role(args, spec) == role
    args.role = next(r for r in policy.ROLES.values() if r != role)
    with pytest.raises(ValueError, match="belongs"):
        build.release_role(args, spec)
    runtime, = spec["runtimes"]
    native = inventory(spec)
    lines = read(updates.native_lock_path(path, runtime))
    assert sha256(lines).hexdigest() == runtime["lock_sha256"]
    wheels = native["runtimes"][0]["staged_wheels"]
    release.verify_wheels(build.locked_wheel_requirements(lines), wheels, runtime["version"])
    assert len(wheels) + len(build.editable_packages(runtime)) == packages
    assert not any(f.startswith(("hatchling-", "editables-", "poetry_core-")) for f in wheels)
    assert len(native["backend_wheels"]["wheels"]) == 6
    assert policy.SPEC + "editable-backend.lock.txt" in updates.native_inputs(read, {"materials": path}, role)
    release.verify_backend(spec, native, role, path, read)


@pytest.mark.parametrize("fault", ["product", "backend", "fork", "declarations", "editable", "late", "role", "lock"])
def test_promotion_refuses_an_inconsistent_inference_selection(fault):
    path, spec = recipe(policy.FORK)
    role = "policy-openpi-robocasa"
    native = inventory(spec)
    if fault == "product":
        wheels = native["runtimes"][0]["staged_wheels"]
        filename, = [key for key in wheels if key.startswith("lerobot-")]
        wheels[filename] = "a" * 64
    elif fault == "backend":
        native["backend_wheels"]["wheels"].popitem()
    elif fault == "fork":
        spec.pop("openpi_fork")
    elif fault == "declarations":
        native["openpi_declaration_conflicts"] = {"openpi": {}, "openpi-client": {}}
    elif fault == "editable":
        spec["runtimes"][0]["editable_sources"].reverse()
    elif fault == "late":
        spec["runtimes"][0].pop("resolve_after_editables")
    elif fault == "role":
        role = "policy-openpi"
    else:
        spec["runtimes"][0]["lock_sha256"] = "0" * 64
    with pytest.raises(ValueError):
        release.verify_backend(spec, native, role, path, read)


@pytest.mark.parametrize("fault", [None, "renamed", "wrong-bytes", "missing", "poetry", "interpreter"])
def test_stage_backend_accepts_only_pinned_editable_tools(tmp_path, fault):
    path, spec = recipe(policy.BASE)
    descriptor = tmp_path / path
    descriptor.parent.mkdir(parents=True)
    (tmp_path / "native-materials").mkdir()
    local = tmp_path / "wheels"
    local.mkdir()
    tools = json.loads(read(updates.OPENPI_BUILD_TOOLS))
    raw = read(updates.native_lock_path(path, spec["backend_wheels"]))
    for item in tools["wheels"]:
        name = item["filename"]
        payload = name.encode()
        checksum = sha256(payload).hexdigest()
        raw = raw.replace(item["sha256"].encode(), checksum.encode())
        item["sha256"] = checksum
        if name.startswith("hatchling-"):
            if fault == "renamed":
                name = name.replace("-py3-", "-py2.py3-")
            elif fault == "wrong-bytes":
                payload += b"extra"
            elif fault == "missing":
                continue
        (local / name).write_bytes(payload)
    if fault == "poetry":
        raw += b"poetry-core==2.1.3 --hash=sha256:" + b"a" * 64 + b"\n"
    if fault == "interpreter":
        spec["runtimes"][0]["version"] = "3.10"
    (tmp_path / updates.OPENPI_BUILD_TOOLS).write_text(json.dumps(tools))
    spec["backend_wheels"]["lock_sha256"] = sha256(raw).hexdigest()
    (descriptor.parent / spec["backend_wheels"]["lock"]).write_bytes(raw)
    if fault:
        with pytest.raises(ValueError):
            build.stage_backend(descriptor, spec, tmp_path, local, None)
    else:
        receipt = build.stage_backend(descriptor, spec, tmp_path, local, None)
        folder = tmp_path / "native-materials/backend"
        assert (folder / "requirements.txt").read_bytes() == raw
        assert {f.name for f in folder.glob("*.whl")} == set(receipt["wheels"])
        assert len(receipt["wheels"]) == 6 and not list(folder.glob("poetry*"))


def test_openpi_stages_keep_the_audited_editable_installation_and_inference_probes():
    dockerfile = read(updates.IMAGES + "Dockerfile.native").decode()
    runtime = dockerfile.split("FROM native-wheels AS openpi-runtime\n")[1].split("\nFROM ", 1)[0]
    install, check = runtime.split("COPY config /app/config")
    assert "--network=none" in install and "--mount=type=tmpfs,target=/tmp" in install
    assert "source=native-materials/backend" in install and "--require-hashes" in install
    assert "PYTHONPATH=/tmp/backend" in install and "--install-sources" in install
    assert "/app/.sim-platform-root" in install and "--verify-sources" in check
    for name, target in ((policy.BASE, "openpi-candidate"), (policy.FORK, "openpi-robocasa-candidate")):
        stage = dockerfile.split("FROM openpi-runtime AS " + target + "\n")[1].split("\nFROM ", 1)[0]
        assert f"/app/.runtimes/envs/{name}/bin/python -I -B config/kubernetes/images/native_openpi.py {name}" in stage
        assert 'ENTRYPOINT ["python","-m","local_platform.cluster_pod"]' in stage
