"""Verify registered image inputs without a network or a running Docker daemon."""

from hashlib import sha256
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from types import SimpleNamespace

import pytest

from local_platform.cluster_pod.catalog_worker import image_runtimes
from scripts.dev import build_capability_image, octo_candidate, openpi_candidate

ROOT = Path(__file__).resolve().parents[2]
build = vars(build_capability_image)


@pytest.mark.parametrize("family, targets", [
    ("platform", {"control", "cpu-resource", "cpu-data", "cpu-export"}),
    ("native", {"native", "maniskill-bench", "maniskill-policy", "groot-policy", "libero-bench",
                "robocasa-bench", "oft-candidate", "simpler-bench", "robotwin-bench",
                "robodojo-bench", "robodojo-policy"}),
    ("web", {"${WEB_IMAGE}"}),
])
def test_image_revision_does_not_change_the_environment_of_shared_build_steps(family, targets):
    path = ROOT / "config/kubernetes/images" / f"Dockerfile.{family}"
    assert_revision_boundary(path, targets, web=family == "web")


@pytest.mark.parametrize("candidate, targets", [
    (octo_candidate, {"octo-candidate"}),
    (openpi_candidate, {"openpi-candidate", "openpi-robocasa-candidate"}),
])
def test_generated_targets_keep_revision_out_of_shared_layers(tmp_path, candidate, targets):
    def read(name):
        return (ROOT / name).read_bytes()

    for name in (candidate.DOCKERFILE, candidate.FRAGMENT, candidate.PROBE):
        item = tmp_path / name
        item.parent.mkdir(parents=True, exist_ok=True)
        item.write_bytes(read(name))
    (tmp_path / "native-materials").mkdir()
    candidate.dockerfile(tmp_path, read)
    assert_revision_boundary(tmp_path / candidate.DOCKERFILE, targets)


def assert_revision_boundary(path, targets, *, web=False):
    stages = {}
    for line in path.read_text().splitlines():
        if line.startswith("FROM "):
            parent, key = line.split()[1], line.split()[-1]
            if parent in stages:
                assert parent not in targets, "A labelled parent exposes its revision to child RUN instructions"
            stages[key] = []
        elif stages and line.startswith(("RUN ", "ARG ", "LABEL ", "COPY ", "ADD ")):
            stages[key].append(line)
    label = 'LABEL org.opencontainers.image.revision="${SOURCE_COMMIT}"'
    assert {key for key, steps in stages.items() if "ARG SOURCE_COMMIT" in steps} == targets
    for key in targets:
        instructions = stages[key]
        marker = instructions.index("ARG SOURCE_COMMIT")
        assert instructions.count(label) == 1 and instructions.index(label) > marker
        tail = [line for line in instructions[marker:] if line.startswith(("RUN ", "COPY ", "ADD "))]
        if web:
            check, = tail
            assert check.startswith("RUN --network=none ") and "SOURCE_COMMIT" in check
        else:
            assert not tail


@pytest.mark.parametrize("revision, valid", [
    ("f" * 40, True), ("f" * 39, False), ("g" * 40, False), ("a" * 40 + "\n", False), ("", False),
])
def test_web_revision_still_validates_the_full_value(revision, valid):
    lines = (ROOT / "config/kubernetes/images/Dockerfile.web").read_text().splitlines()
    guard, = [line for line in lines if line.startswith("RUN --network=none ") and "SOURCE_COMMIT" in line]
    result = subprocess.run(["/bin/sh", "-c", guard.removeprefix("RUN --network=none ")],
                            env={"SOURCE_COMMIT": revision, "PATH": os.defpath}, check=False)
    assert (result.returncode == 0) == valid


@pytest.mark.parametrize("store", ["classic", "config-only", "containerd", "two-identities"])
def test_only_a_distinct_build_manifest_can_receive_a_release_identity(store):
    from scripts.dev import image_promotion

    config, manifest = ("sha256:" + c * 64 for c in "ab")
    reported = config if store in {"classic", "config-only"} else manifest
    metadata = {"containerimage.digest": reported}
    if store != "config-only":
        metadata["containerimage.config.digest"] = config
    local = manifest if store == "containerd" else config
    result = build["result_identity"](metadata, local)
    if reported == config:
        assert result == {"schema": "sim-platform-local-image.v1", "local_id": config}
        with pytest.raises(ValueError, match="configuration ID"):
            image_promotion.check_receipt({"role": "web", **result}, {"web": {}})
    else:
        assert result == {"schema": "sim-platform-image-receipt.v1", "manifest_digest": manifest, "local_id": local}


def test_local_metadata_guards_block_old_config_aliases_and_moved_tags():
    from scripts.dev import image_promotion

    config, manifest, other = ("sha256:" + c * 64 for c in "abc")
    with pytest.raises(ValueError, match="metadata"):
        build["result_identity"]({"containerimage.digest": manifest, "containerimage.config.digest": config}, other)
    with pytest.raises(ValueError, match="configuration ID"):
        image_promotion.check_receipt({"role": "web", "schema": "sim-platform-image-receipt.v1",
                                      "manifest_digest": config, "local_id": config, "local_bases": {}}, {"web": {}})


@pytest.mark.parametrize("wrong_revision", [False, True])
def test_release_layer_reads_its_own_revision_before_tagging(tmp_path, monkeypatch, wrong_revision):
    from scripts.dev import build_release_layer

    commit = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    manifest, config = ("sha256:" + char * 64 for char in ("a", "b"))
    context = tmp_path / "source"
    (context / "layer").mkdir(parents=True)
    receipt = tmp_path / "receipt.json"
    original = subprocess.run
    tagged = []

    def docker(argv, **options):
        if argv[0] != "docker":
            return original(argv, **options)
        if argv[1:3] == ["buildx", "build"]:
            assert argv[argv.index("--label") + 1] == "org.opencontainers.image.revision=" + commit
            Path(argv[argv.index("--metadata-file") + 1]).write_text(json.dumps({
                "containerimage.digest": manifest, "containerimage.config.digest": config}))
            return subprocess.CompletedProcess(argv, 0)
        if argv[1:3] == ["image", "inspect"]:
            assert "org.opencontainers.image.revision" in argv[4]
            if argv[-1] == manifest:
                return subprocess.CompletedProcess(argv, 1, "")
            assert argv[-1] == config
            revision = "0" * 40 if wrong_revision else commit
            return subprocess.CompletedProcess(argv, 0, f"{config} {revision}\n")
        assert argv[1:4] == ["image", "tag", config]
        tagged.append(argv[-1])
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", docker)
    monkeypatch.setattr(sys, "argv", ["build_release_layer", "web", "--commit", commit,
        "--base", "registry.example/web@" + manifest, "--context", str(context), "--receipt", str(receipt)])
    if wrong_revision:
        with pytest.raises(ValueError, match="revision"):
            build_release_layer.main()
        assert tagged == [] and not receipt.exists()
    else:
        build_release_layer.main()
        recorded = json.loads(receipt.read_bytes())
        assert recorded["source_commit"] == commit and recorded["local_id"] == config
        assert tagged == [recorded["local_tag"]]


def test_mimicgen_lock_and_pip_diagnostics_match_only_the_registered_compatibility():
    lock = ROOT / "config/runtime-specs/robocasa/mimicgen-linux-amd64-cp311-cu126.lock.txt"
    hashed = build["locked_wheel_requirements"](lock.read_bytes())
    runtime = {"name": "generation-robocasa-mimicgen", "catalog_id": "generation-robocasa-mimicgen",
               "version": "3.11", "compatibility": "robocasa.OpenFridgeDrawer.mimicgen.v1"}
    contract = build["mimicgen_contract"](ROOT, runtime, hashed)
    assert set(contract["sources"]) == {"mimicgen", "robomimic", "robocasa", "robosuite"}
    assert contract["packages"]["torch"] == "2.7.1" and contract["packages"]["robomimic"] == "0.3.0"
    check = runpy.run_path(str(ROOT / "config/kubernetes/images/install_native.py"))["check_mimicgen_diagnostics"]
    observed = [
        "robomimic 0.3.0 has requirement diffusers==0.11.1, but you have diffusers 0.40.0.",
        "robomimic 0.3.0 has requirement numpy==1.23.2, but you have numpy 2.2.5.",
        "robomimic 0.3.0 has requirement torch==2.0.1, but you have torch 2.7.1.",
        "robomimic 0.3.0 has requirement torchvision==0.15.2, but you have torchvision 0.22.1.",
    ]
    check(1, "\n".join(reversed(observed)) + "\n", contract)
    for changed in (observed[:-1], observed + ["additional missing dependency"],
                    [observed[0].replace("0.40.0", "0.41.0"), *observed[1:]]):
        with pytest.raises(ValueError, match="metadata conflicts"):
            check(1, "\n".join(changed), contract)
    with pytest.raises(ValueError, match="metadata conflicts"):
        check(0, "No broken requirements found.", contract)
    with pytest.raises(ValueError, match="registered package set"):
        build["mimicgen_contract"](ROOT, runtime, [row.replace("torch==2.7.1 ", "torch==2.0.1 ") for row in hashed])
    with pytest.raises(ValueError, match="registered package set"):
        build["mimicgen_contract"](ROOT, runtime, [hashed[0][:-64] + "f" * 64, *hashed[1:]])
    with pytest.raises(ValueError, match="enrolled"):
        build["mimicgen_contract"](ROOT, {**runtime, "catalog_id": "other"}, hashed)


def test_prepare_partial_wheelhouse_falls_back_and_rechecks_retained_wheels(tmp_path):
    from io import BytesIO
    from urllib.error import URLError
    from scripts.dev import prepare_worker_wheels as materials

    cache, out = tmp_path / "cache", tmp_path / "out"
    cache.mkdir()
    local = cache / "first-1.0-py3-none-any.whl"
    local.write_bytes(b"registered first")
    second = b"registered second"
    lock = tmp_path / "wheels.lock"
    lock.write_text("first==1.0 --hash=sha256:" + sha256(local.read_bytes()).hexdigest()
                    + "\nsecond==2.0 --hash=sha256:" + sha256(second).hexdigest())
    archive = "second-2.0-py3-none-any.whl"
    calls = []

    def fetch(url):
        calls.append(url)
        if url.startswith(materials.MIRROR):
            raise URLError("missing")
        if url == materials.PYPI + "second/":
            response = BytesIO(f'<a href="{archive}">{archive}</a>'.encode())
            response.geturl = lambda: url
            return response
        assert url == materials.PYPI + "second/" + archive
        return BytesIO(second)

    rows = materials.prepare(lock, [cache], out, opener=fetch)
    assert [r["source"] for r in rows] == ["cache", "pypi"]
    assert calls == [materials.MIRROR + "second/", materials.PYPI + "second/", materials.PYPI + "second/" + archive]
    calls.clear()
    assert all(row["source"] == "wheelhouse" for row in materials.prepare(lock, [], out, opener=fetch))
    assert not calls

    (out / archive).write_bytes(b"wrong")
    with pytest.raises(ValueError, match="already contains different bytes"):
        materials.prepare(lock, [cache], out, opener=fetch)
    assert (out / archive).read_bytes() == b"wrong"


def test_prepare_preserves_pytorch_variant_and_rejects_changed_download(tmp_path):
    from io import BytesIO
    from scripts.dev import prepare_worker_wheels as materials

    wheel = "torch-2.7.1+cu126-py3-none-any.whl"
    lock = tmp_path / "wheels.lock"
    lock.write_text("torch==2.7.1+cu126 --hash=sha256:" + sha256(b"registered").hexdigest())
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "torch-2.7.1+cpu-py3-none-any.whl").write_bytes(b"registered")
    indexes = []

    def fetch(url):
        if url.endswith("/"):
            indexes.append(url)
            data = BytesIO(f'<a href="{wheel}">GPU</a>'.encode())
            data.geturl = lambda: url
            return data
        return BytesIO(b"different digest")

    with pytest.raises(ValueError, match="failed its locked SHA-256"):
        materials.prepare(lock, [cache], tmp_path / "output", pytorch_channel="cu126", opener=fetch)
    assert indexes == ["https://download.pytorch.org/whl/cu126/torch/"]
    assert not list((tmp_path / "output").iterdir())


def test_archive_keeps_image_source_readable_under_private_build_umask(tmp_path):
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    context = private / "context"
    mask = os.umask(0o077)
    try:
        build["archive"](ROOT, "HEAD", ["local_platform/__init__.py"], context)
    finally:
        os.umask(mask)
    assert private.stat().st_mode & 0o777 == 0o700
    assert (context / "local_platform").stat().st_mode & 0o777 == 0o755
    assert (context / "local_platform/__init__.py").stat().st_mode & 0o777 == 0o644


def test_native_checkout_keeps_commit_and_only_requested_blob_contents(tmp_path, monkeypatch):
    upstream = tmp_path / "upstream"
    upstream.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(upstream), *args], text=True).strip()

    git("init", "--quiet", "--template=")
    (upstream / "sim.py").write_text("ENGINE = 'fixture'\n")
    (upstream / "withheld.bin").write_bytes(b"unselected fixture")
    (upstream / "assets").mkdir()
    (upstream / "assets/demos.hdf5").write_bytes(b"official episodes")
    (upstream / "assets/index.py").write_text("version https://git-lfs.github.com/spec/v1\n")
    git("add", "sim.py", "withheld.bin", "assets")
    git(
        "-c",
        "user.name=Test",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "--quiet",
        "-m",
        "test: native source",
    )
    commit = git("rev-parse", "HEAD")
    packed = tmp_path / "image-source"
    repeat = tmp_path / "repeat-source"
    trace = tmp_path / "trace.jsonl"
    with monkeypatch.context() as scoped:
        scoped.setenv("GIT_TRACE2_EVENT", str(trace))
        build["sparse_source"](upstream, commit, ["sim.py"], packed)
        # A cached source bundle already omits asset blobs.
        build["sparse_source"](packed, commit, ["sim.py"], repeat)
    assert not [line for line in trace.read_text().splitlines() if json.loads(line)["event"] == "error"]

    def files(directory):
        return {
            file.relative_to(directory): sha256(file.read_bytes()).hexdigest()
            for file in directory.rglob("*") if file.is_file()
        }

    assert files(packed) == files(repeat)
    assert not (packed / "assets").exists()
    assert "S assets/demos.hdf5" in build["git"](packed, "ls-files", "-t").splitlines()
    with pytest.raises(ValueError, match="ordinary native code"):
        build["sparse_source"](upstream, commit, ["assets/demos.hdf5"], tmp_path / "dataset")
    with pytest.raises(ValueError, match="Git LFS pointer"):
        build["sparse_source"](upstream, commit, ["assets/index.py"], tmp_path / "pointer")
    (repeat / "sim.py").write_text("ENGINE = 'changed'\n")
    assert build["git"](repeat, "status", "--porcelain", "--untracked-files=no") == "M sim.py"
    assert (packed / "sim.py").read_bytes() == (upstream / "sim.py").read_bytes()
    assert build["git"](packed, "rev-parse", "HEAD") == commit
    assert not build["git"](packed, "status", "--porcelain", "--untracked-files=no")
    assert not build["git"](packed, "remote") and not (packed / "withheld.bin").exists()
    assert (
        subprocess.run(["git", "-C", str(packed), "cat-file", "-e", git("rev-parse", "HEAD:withheld.bin")]).returncode
        != 0
    )
    with pytest.raises(ValueError, match="ordinary native code"):
        build["sparse_source"](upstream, commit, ["withheld.bin"], tmp_path / "wrong")


def test_registered_capture_build_checks_wheel_and_os_locks(tmp_path):
    descriptor = ROOT / "config/runtime-specs/capture-mujoco/image-build.json"
    image, inventory = build["native_materials"](descriptor, tmp_path)
    assert "@sha256:" in image and inventory["catalog_bindings"] == {"generation-mujoco": "capture-mujoco"}
    system = tmp_path / "native-materials/system.json"
    assert sha256(system.read_bytes()).hexdigest() == inventory["system_sha256"]
    assert {"libegl1", "libgl1-mesa-dri"} <= {p["name"] for p in json.loads(system.read_bytes())["packages"]}
    wheel_lock = tmp_path / "native-materials/locks/capture-mujoco.txt"
    assert sha256(wheel_lock.read_bytes()).hexdigest() == inventory["runtimes"][0]["lock_sha256"]


def test_image_catalog_uses_only_the_built_interpreter(tmp_path):
    ctx = SimpleNamespace(runtime_root=tmp_path)
    assert image_runtimes(ctx) == {}
    interpreter = tmp_path / ".runtimes/envs/sim/bin/python"
    interpreter.parent.mkdir(parents=True)
    interpreter.write_text("#!/bin/sh\n")
    interpreter.chmod(0o700)
    bindings = tmp_path / "config/kubernetes/runtime-bindings.json"
    bindings.parent.mkdir(parents=True)
    doc = {"runtimes": {"generation-mujoco": {"python": str(interpreter)}}}
    bindings.write_text(json.dumps(doc))
    assert image_runtimes(ctx) == doc
    bindings.write_text(json.dumps({"runtimes": {"generation-mujoco": {"python": "/outside/python"}}}))
    with pytest.raises(ValueError, match="immutable runtime image"):
        image_runtimes(ctx)


def test_offline_wheelhouse_stages_only_the_hash_locked_release(tmp_path):
    wheelhouse = tmp_path / "wheelhouse"
    staged = tmp_path / "staged"
    wheelhouse.mkdir()
    staged.mkdir()
    selected = wheelhouse / "native_demo-1.2.3-py3-none-any.whl"
    selected.write_bytes(b"verified installation material")
    (wheelhouse / "other-1.0-py3-none-any.whl").write_bytes(b"unrelated")
    pin = "native-demo==1.2.3 --hash=sha256:" + sha256(selected.read_bytes()).hexdigest()
    build["stage_wheels"](wheelhouse, [pin], staged)
    assert [p.name for p in staged.iterdir()] == [selected.name]
    selected.write_bytes(b"changed installation material")
    with pytest.raises(ValueError, match="Missing hash-verified wheel"):
        build["stage_wheels"](wheelhouse, [pin], staged)


def test_maniskill_recipe_uses_the_registered_evaluator_and_fixed_runtime():
    directory = ROOT / "config/runtime-specs/maniskill"
    recipe = json.loads((directory / "image-build.json").read_bytes())
    [runtime] = recipe["runtimes"]
    [source] = recipe["sources"]
    protocol = ROOT / "config/evaluation-protocols" / (source["protocol"] + ".json")
    upstream = next(row for row in json.loads(protocol.read_bytes())["sources"] if row["id"] == source["family"])
    assert set(source["paths"]) == {row["path"] for row in upstream["files"]}
    assert source["destination"] == "maniskill-ppo-source/v3.0.1"
    assert runtime["python"].startswith("/app/.runtimes/python/")
    assert build["pinned"](recipe["runtime_python_image"])
    for entry in (runtime, recipe["system_packages"]):
        assert sha256((directory / entry["lock"]).read_bytes()).hexdigest() == entry["lock_sha256"]
    requirements = set((directory / runtime["lock"]).read_text().splitlines())
    spec = json.loads((directory / "native-evaluation.json").read_text())
    for package, version in spec["packages"].items():
        assert any(line.startswith(package + "==" + version + " --hash=sha256:") for line in requirements)


def test_maniskill_planner_image_binds_the_registered_generation_abi():
    directory = ROOT / "config/runtime-specs/maniskill"
    evaluator = json.loads((directory / "image-build.json").read_bytes())
    assert all(runtime.get("catalog_id") != "generation-maniskill" for runtime in evaluator["runtimes"])
    planner = json.loads((directory / "generation-image-build.json").read_bytes())
    [runtime] = planner["runtimes"]
    assert runtime["name"] == runtime["catalog_id"] == "generation-maniskill"
    assert planner["runtime_python_image"] == evaluator["runtime_python_image"]
    assert runtime["pytorch_channel"] == evaluator["runtimes"][0]["pytorch_channel"]
    lock = (directory / runtime["lock"]).read_bytes()
    assert sha256(lock).hexdigest() == runtime["lock_sha256"]
    profiles = json.loads((directory.parent / "dependency-profiles.json").read_bytes())
    requirements = {line.split()[0] for line in lock.decode().splitlines() if line and not line.startswith("#")}
    assert set(profiles["profiles"]["generation-maniskill"]["require"]) <= requirements
    assert "torch==2.9.0+cu128" in requirements


def test_libero_demo_image_locks_source_builds_cpu_torch_and_the_native_reader():
    root = ROOT / "config/runtime-specs/libero"
    image = json.loads((root / "generation-image-build.json").read_bytes())
    runtime, = image["runtimes"]
    source, = image["sources"]
    assert runtime["catalog_id"] == runtime["name"] == "generation-libero"
    assert runtime["version"] == "3.10" and runtime["pytorch_channel"] == "cpu"
    assert runtime["editable_source"] == {"directory": source["name"], "distribution": "libero", "version": "0.1.0"}
    assert "setup.py" in source["paths"] and source["family"] == "libero"
    assert all(path.endswith(".py") or path in {"LICENSE", "README.md"} for path in source["paths"])
    lock = (root / runtime["lock"]).read_bytes()
    assert sha256(lock).hexdigest() == runtime["lock_sha256"]
    requirements = set(build["locked_wheel_requirements"](lock))
    assert any(line.startswith("torch==2.2.2+cpu ") for line in requirements)
    materials = json.loads((root / "generation-build-sdists.json").read_bytes())
    assert {row["name"] for row in materials["sdists"]} == {"bddl", "easydict", "future", "gym"}
    assert all(row["name"] + "==" + row["version"] + " --hash=sha256:" + row["wheel_sha256"] in requirements
               for row in materials["sdists"])
    system = image["system_packages"]
    packages = (root / system["lock"]).read_bytes()
    assert sha256(packages).hexdigest() == system["lock_sha256"]
    assert {"git", "libgl1-mesa-dri", "libegl1"} <= {row["name"] for row in json.loads(packages)["packages"]}


@pytest.mark.parametrize("role,groups", [
    ("control", {"runtime", "control"}),
    ("cpu-resource", {"runtime", "resource"}),
    ("cpu-data", {"runtime"}),
    ("cpu-export", {"runtime", "export"}),
    ("native", {"runtime", "resource"}),
])
def test_standard_role_stages_only_applicable_locked_wheels(tmp_path, role, groups):
    wheelhouse = tmp_path / "wheels"
    wheelhouse.mkdir()
    requirements = tmp_path / "config/requirements"
    requirements.mkdir(parents=True)
    retained = wheelhouse / "common-1.0-py3-none-any.whl"
    retained.write_bytes(b"local pinned release")
    checksum = sha256(retained.read_bytes()).hexdigest()
    for lock, name in (("local", "common"), ("postgres", "postgres"), ("artifacts", "objects"),
                       ("lerobot-export", "reader")):
        (requirements / (lock + ".lock.txt")).write_text(name + "==1.0 --hash=sha256:" + checksum + "\n")
    with (requirements / "local.lock.txt").open("a") as stream:
        for name in ("simulator", "test-dep"):
            stream.write(name + "==1.0 --hash=sha256:" + checksum + "\n")
    (requirements / "platform-roles.json").write_text(json.dumps({
        "runtime": ["common"], "resource": ["simulator"], "development": ["test-dep"],
    }))
    simulation = wheelhouse / "simulator-1.0-py3-none-any.whl"
    simulation.write_bytes(retained.read_bytes())
    reader = wheelhouse / "reader-1.0-py3-none-any.whl"
    reader.write_bytes(retained.read_bytes())
    (wheelhouse / "reader-1.0-cp311-cp311-linux_x86_64.whl").write_bytes(b"different bytes")
    (wheelhouse / "extra-3.0-py3-none-any.whl").write_bytes(b"unrelated")
    result = build["platform_wheels"](tmp_path, role, wheelhouse)
    assert result.keys() == groups and result["runtime"][retained.name] == checksum
    material = tmp_path / "platform-materials"
    assert (material / "runtime" / retained.name).read_bytes() == retained.read_bytes()
    expected = {material / "runtime" / retained.name}
    assert build["locked_wheel_requirements"]((material / "runtime.lock.txt").read_bytes()) == [
        "common==1.0 --hash=sha256:" + checksum
    ]
    assert {path.name for path in material.glob("*.lock.txt")} == {group + ".lock.txt" for group in groups}
    if role in {"cpu-resource", "native"}:
        assert result["resource"] == {simulation.name: checksum}
        expected.add(material / "resource" / simulation.name)
    if role == "cpu-export":
        assert result["export"] == {reader.name: checksum}
        expected.add(material / "export" / reader.name)
    assert set(material.rglob("*.whl")) == expected
    assert all((material / group).is_dir() for group in groups)


def test_standard_roles_share_runtime_locks_and_isolate_simulation_and_development():
    locks = ROOT / "config/requirements"
    groups = {role: build["platform_requirements"](locks, role)
              for role in ("control", "cpu-data", "cpu-export", "cpu-resource", "native")}

    def names(lines):
        return {line.split("==")[0] for line in lines}

    runtime = groups["cpu-data"]["runtime"]
    for layers in groups.values():
        assert layers["runtime"] == runtime
        assert {"pytest", "grpcio-tools", "ruff"}.isdisjoint(names([line for part in layers.values() for line in part]))
    simulation = {"mujoco", "gymnasium", "glfw", "pyopengl", "pygame"}
    for role in ("control", "cpu-data", "cpu-export"):
        assert simulation.isdisjoint(names([line for part in groups[role].values() for line in part]))
    assert simulation <= names(groups["cpu-resource"]["resource"])
    assert {"fastapi", "h5py", "pyarrow", "numpy", "grpcio"} <= names(runtime)
    assert {"psycopg", "boto3"} <= names(groups["control"]["control"])
    assert names(groups["control"]["control"]).isdisjoint(names(runtime))
    assert "lerobot" in names(groups["cpu-export"]["export"])
    assert groups["native"] == groups["cpu-resource"]


@pytest.mark.parametrize("change", ["missing", "duplicate", "collision", "new", "bad-hash", "conflict"])
def test_platform_locks_reject_incomplete_partition_or_control_drift(tmp_path, change):
    import shutil

    locks = tmp_path / "locks"
    shutil.copytree(ROOT / "config/requirements", locks)
    roles = locks / "platform-roles.json"
    partition = json.loads(roles.read_bytes())
    local = locks / "local.lock.txt"
    if change == "missing":
        partition["runtime"].remove("numpy")
    elif change == "duplicate":
        partition["resource"].append("numpy")
    elif change == "collision":
        with local.open("a") as stream:
            stream.write("\nTyping_Extensions==1 --hash=sha256:" + "a" * 64 + "\n")
    elif change == "new":
        with local.open("a") as stream:
            stream.write("\nnew-package==1 --hash=sha256:" + "b" * 64 + "\n")
    elif change == "bad-hash":
        local.write_text(local.read_text().replace("--hash=sha256:", "--hash=sha512:", 1))
    else:
        extra = locks / "postgres.lock.txt"
        extra.write_text(extra.read_text().replace("typing-extensions==", "typing-extensions==9."))
    roles.write_text(json.dumps(partition))
    with pytest.raises(ValueError, match="platform group|platform requirement|SHA-256 locked|Conflicting control"):
        build["platform_requirements"](locks, "control")


@pytest.mark.parametrize("profile_id,pattern", [
    ("generation-robocasa-mimicgen", "robocasa_mimicgen*.json"),
    ("generation-libero-replay", "libero*replay.json"),
    ("generation-robocasa-replay", "robocasa*replay.json"),
    ("generation-maniskill", "maniskill*.json"),
    ("generation-robotwin", "robotwin*.json"),
])
def test_generation_profiles_match_provider_modes_and_pod_requests(profile_id, pattern):
    from local_platform.cluster_execution.configuration import ClusterProfile
    from local_platform.cluster_execution.executor import _resources
    from local_platform.cluster_execution.protocol import AttemptProtocol
    from local_platform.generation.provider_registry import resource_mode

    example = json.loads((ROOT / "config/kubernetes/cluster.example.json").read_bytes())
    row = next(p for p in example["profiles"] if p["id"] == profile_id)
    providers = ROOT / "local_platform/generation/providers"
    routes = {name for name, target in example["routes"].items() if target == profile_id}
    expected_names = {path.stem for path in providers.glob(pattern)}
    assert {r.removeprefix("generation.") for r in routes if r.startswith("generation.")} == expected_names
    modes = {resource_mode(name) for name in expected_names}
    assert modes in ({"cpu_shared"}, {"gpu"})
    digest = sha256(row["image"].encode()).hexdigest()
    profile = ClusterProfile.from_dict({**row, "image": "repo/worker@sha256:" + digest})
    protocol = AttemptProtocol(None, SimpleNamespace(profiles={profile_id: profile}, routes=example["routes"]))
    for route in routes:
        for handler in ("generation.freeze", "generation.catalog", "cli.generation",
                        "capture.freeze", "capture.catalog", "capture"):
            assert protocol.resolve_profile(route, handler) == profile
    needs_gpu = modes == {"gpu"}
    assert (profile.gpu_class is not None) == needs_gpu
    assert profile.resources.gpu_count == int(needs_gpu)
    expected = {"cpu": "8", "memory": "32768Mi", "ephemeral-storage": "32768Mi"}
    if needs_gpu:
        expected["nvidia.com/gpu"] = "1"
    assert _resources(row["resources"]) == {"requests": expected, "limits": expected}


def test_export_probe_and_writer_share_a_dedicated_cpu_profile():
    from local_platform.cluster_execution.configuration import ClusterProfile
    from local_platform.cluster_execution.protocol import AttemptProtocol

    example = json.loads((ROOT / "config/kubernetes/cluster.example.json").read_bytes())
    profiles = {}
    for row in example["profiles"]:
        if row["id"] in {"cpu-data", "cpu-export"}:
            digest = sha256(row["image"].encode()).hexdigest()
            profiles[row["id"]] = ClusterProfile.from_dict({**row, "image": "repo/worker@sha256:" + digest})
    protocol = AttemptProtocol(None, SimpleNamespace(profiles=profiles, routes=example["routes"]))
    writer = protocol.resolve_profile("dataset_export", "cli.dataset_export")
    reader = protocol.resolve_profile("dataset_export", "dataset.export_capabilities")
    assert reader.sha256 == writer.sha256 and writer.gpu_class is None
    assert reader.image != profiles["cpu-data"].image
    for handler in ("cli.dataset_export", "cli.lerobot_export", "dataset.export_capabilities"):
        assert protocol.resolve_profile(handler, handler) == writer
        with pytest.raises(ValueError, match="authorize"):
            protocol.resolve_profile("dataset_import", handler)
    assert protocol.resolve_profile("dataset_import", "cli.dataset_transfer") == profiles["cpu-data"]
    with pytest.raises(ValueError, match="authorize"):
        protocol.resolve_profile("dataset_export", "cli.dataset_transfer")


@pytest.mark.parametrize("target,extra", [
    ("cpu-data", ["--export-python-image", "repo/reader@sha256:" + "a" * 64]),
    ("cpu-export", []),
])
def test_only_export_requires_the_second_python_image(tmp_path, monkeypatch, capsys, target, extra):
    from scripts.dev import build_capability_image

    monkeypatch.setattr(sys, "argv", ["build", target, "--receipt", str(tmp_path / "receipt"), *extra])
    with pytest.raises(SystemExit) as exc:
        build_capability_image.main()
    assert exc.value.code == 2 and "--export-python-image" in capsys.readouterr().err


def test_build_cache_selects_only_locked_npm_release_bytes(tmp_path):
    import base64
    from hashlib import sha512

    cache = tmp_path / "private-cache"
    raw = b"verified tar archive fixture"
    identity = sha512(raw)
    checksum = identity.hexdigest()
    part = Path("sha512", checksum[:2], checksum[2:4], checksum[4:])
    file = cache / "_cacache/content-v2" / part
    file.parent.mkdir(parents=True)
    file.write_bytes(raw)
    (cache / "unrelated-config").write_bytes(b"unrelated")
    for prefix, corrupt in [("valid", False), ("changed", True)]:
        ctx = tmp_path / prefix
        lock = ctx / "apps/web/package-lock.json"
        lock.parent.mkdir(parents=True)
        row = {"resolved": "https://registry.npmjs.org/example/-/example-1.0.tgz",
               "integrity": "sha512-" + base64.b64encode(identity.digest()).decode()}
        lock.write_text(json.dumps({"packages": {"": {}, "node_modules/example": row,
                                                 "node_modules/parent/node_modules/example": row}}))
        if corrupt:
            file.write_bytes(b"changed")
            with pytest.raises(ValueError, match="locked digest"):
                build["web_packages"](ctx, cache)
        else:
            assert build["web_packages"](ctx, cache) == [checksum]
            selection = ctx / "config/kubernetes/images/locked-npm"
            assert [v for v in selection.rglob("*") if v.is_file()] == [selection / part]
            assert (selection / part).read_bytes() == raw


def test_debian_materials_only_stage_packages_in_signed_inventory(tmp_path):
    location = tmp_path / "archives"
    location.mkdir()
    archive = location / "libtest_1.0+abc_amd64.deb"
    archive.write_bytes(b"signed Debian release fixture")
    checksum = sha256(archive.read_bytes()).hexdigest()
    (location / "unrelated.deb").write_bytes(b"irrelevant")
    materials = tmp_path / "materials"
    materials.mkdir()
    row = {"url":"https://deb.debian.org/debian/pool/main/l/libtest/libtest_1.0%2babc_amd64.deb",
           "sha256":checksum,"size":archive.stat().st_size}
    (materials / "system.json").write_text(json.dumps({"packages":[row]}))
    assert build["debian_packages"](materials, location) == [checksum]
    staged = materials / "debs" / (checksum + ".deb")
    assert list(staged.parent.iterdir()) == [staged] and staged.read_bytes() == archive.read_bytes()


def test_cpu_resource_build_rejects_changed_cached_graphics_library_before_docker(tmp_path, monkeypatch):
    import sys

    definition = ROOT / "config/runtime-specs/capture-mujoco/image-build.json"
    recipe = json.loads(definition.read_bytes())
    inventory = json.loads((definition.parent / recipe["system_packages"]["lock"]).read_bytes())
    cache = tmp_path / "packages"
    cache.mkdir()
    (cache / (inventory["packages"][0]["sha256"] + ".deb")).write_bytes(b"truncated archive")
    receipt = tmp_path / "receipt.json"
    monkeypatch.setattr(sys, "argv", ["builder", "cpu-resource", "--python-image", recipe["base_image"],
                                     "--deb-cache", str(cache), "--receipt", str(receipt)])
    real_run = subprocess.run

    def check_command(command, **kwargs):
        assert command[0] != "docker", "invalid local archive reached the build engine"
        return real_run(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", check_command)
    with pytest.raises(ValueError, match="Invalid local release file"):
        build["main"]()
    assert not receipt.exists()
