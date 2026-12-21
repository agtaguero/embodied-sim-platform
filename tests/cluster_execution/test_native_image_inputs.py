"""Build from committed recipes and local source objects, without a Docker daemon."""

from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

from scripts.dev import build_capability_image as build
from scripts.dev import image_promotion as promotion
from scripts.dev import maniskill_physics as physics
from .test_image_materials import catalog as material_catalog


SPEC = Path("config/runtime-specs/maniskill/image-build.json")
CATALOG = Path("config/kubernetes/images/catalog.json")
NATIVE = CATALOG.parent / "Dockerfile.native"


def commit(root):
    build.git(root, "init", "--quiet", "--template=")
    build.git(root, "add", ".")
    build.git(root, "-c", "user.name=test", "-c", "user.email=test@example.invalid",
              "-c", "commit.gpgSign=false", "commit", "-qm", "offline inputs")
    return build.git(root, "rev-parse", "HEAD")


def test_maniskill_roles_share_locked_inputs_but_select_distinct_entries(tmp_path, monkeypatch, isolated_engine_lock):
    root, sources = tmp_path / "repo", tmp_path / "sources"
    descriptor = json.loads((build.ROOT / SPEC).read_bytes())
    recipe = descriptor["sources"][0]
    upstream = sources / recipe["checkout"]
    files = []
    for name in recipe["paths"]:
        path = upstream / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"# test fixture\n")
        files.append({"path": name, "sha256": sha256(path.read_bytes()).hexdigest()})
    (upstream / "large.h5").write_bytes(b"unselected")
    revision = commit(upstream)
    protocol = root / "config/evaluation-protocols" / (recipe["protocol"] + ".json")
    protocol.parent.mkdir(parents=True)
    protocol.write_text(json.dumps({"sources": [{"id": recipe["family"], "revision": revision,
                                               "repository": "https://example.invalid/fixture", "files": files}]}))
    for name in [SPEC, CATALOG, NATIVE, Path("config/requirements/local.lock.txt"),
                 Path("config/requirements/platform-roles.json"),
                 SPEC.parent / descriptor["runtimes"][0]["lock"], SPEC.parent / descriptor["system_packages"]["lock"]]:
        (root / name.parent).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(build.ROOT / name, root / name)
    for name in build.COMMON:
        (root / name).mkdir(parents=True, exist_ok=True)
        (root / name / "placeholder").touch()
    catalog = json.loads((root / CATALOG).read_bytes())
    # Verify a miniature library through the real sealed catalog and build CLI.
    raw = tmp_path / "physx"
    raw.write_bytes(b"test PhysX")
    library = {"path": physics.LIBRARY, "size_bytes": raw.stat().st_size, "sha256": sha256(raw.read_bytes()).hexdigest()}
    (root / physics.LOCK).write_text(json.dumps({"physx_library": library}))
    item = physics.prepare(raw, tmp_path / "incoming", library)
    descriptor["build_inputs"] = [item]
    (root / SPEC).write_text(json.dumps(descriptor))
    archive = (tmp_path / "incoming" / item["filename"]).read_bytes()
    manifest, pin = material_catalog(tmp_path, (archive, {"kind": "build-input", "filename": physics.ARCHIVE}))
    monkeypatch.setattr(build, "stage_wheels", lambda *args, **kwargs: {})
    monkeypatch.setattr(build, "debian_packages", lambda *args, **kwargs: {})
    monkeypatch.setattr(build, "offline_builder", lambda *_: None)
    source = commit(root)
    expected = {"path": SPEC.as_posix(), "sha256": sha256((root / SPEC).read_bytes()).hexdigest()}
    # Neither the input selector nor promotion can consume a newer uncommitted tree.
    for name in (SPEC, CATALOG, SPEC.parent / descriptor["runtimes"][0]["lock"]):
        (root / name).write_text("different revision")
    monkeypatch.setattr(build, "ROOT", root)
    monkeypatch.setattr(promotion.inventory, "ROOT", root)
    run = subprocess.run
    commands = []

    def dispatch(command, **kwargs):
        if command[0] != "docker":
            return run(command, **kwargs)
        if command[1:3] == ["image", "inspect"]:
            if command[-2] == "--":
                return subprocess.CompletedProcess(command, 1, "", "No such image")
            return subprocess.CompletedProcess(command, 0, "sha256:" + "a" * 64)
        assert command[1:3] == ["buildx", "build"]
        commands.append(command[command.index("--target") + 1])
        directory = Path(command[-1]) / "native-materials"
        dependencies = json.loads((directory / "dependencies.json").read_bytes())
        assert (directory / physics.MEMBER).read_bytes() == raw.read_bytes()
        assert set(dependencies) == {"runtimes", "catalog_bindings"}
        assert "staged_wheels" not in dependencies["runtimes"][0]
        assert revision not in (directory / "dependencies.json").read_text()
        assert revision in (directory / "inventory.json").read_text()
        checkout = directory / "sources" / recipe["destination"]
        assert all((checkout / name).is_file() for name in recipe["paths"])
        assert not (checkout / "large.h5").exists()
        Path(command[command.index("--metadata-file") + 1]).write_text(json.dumps({
            "containerimage.digest": "sha256:" + sha256(commands[-1].encode()).hexdigest()
        }))

    monkeypatch.setattr(subprocess, "run", dispatch)
    results = []
    for role, flags in [("bench-maniskill", []), ("policy-maniskill-torch", ["--role", "policy-maniskill-torch"])]:
        receipt = tmp_path / (role + ".json")
        monkeypatch.setattr(sys, "argv", ["builder", "native", "--commit", source, *flags, "--receipt", str(receipt),
                                         "--material-catalog", str(manifest), "--catalog-sha256", pin,
                                         "--source-directory", str(sources), "--native-build", str(root / SPEC)])
        build.main()
        row = json.loads(receipt.read_bytes())
        results.append(row)
        assert row["role"] == role and row["native_recipe"] == expected
        assert row["platform_lock_sha256"].keys() == {"resource", "runtime"}
        assert row["material_catalog"]["objects"] == [item["sha256"]]
        assert row["native"]["physx_library"] == library
        assert row["native"]["catalog_bindings"] == {}
        assert row["native"]["sources"][0]["commit"] == revision
        assert promotion.check_receipt(row, catalog)[2] == NATIVE.as_posix() + "#" + commands[-1]
        for extra in ({"build_check": {}}, {"build_check": None},
                      {"local_tag": row["local_tag"].replace(":build-", ":check-trial-warm-")},
                      {"local_tag": row["local_tag"].replace(":build-", ":check-legacy-")}):
            check = {**row, **extra}
            for action in (promotion.stage, promotion.qualify):
                with pytest.raises(ValueError, match="cache check"):
                    action({}, check, catalog, **({"job": "test"} if action is promotion.qualify else {}))
            assert promotion.check_receipt(check, catalog, retiring=True)[0] == role
        with pytest.raises(ValueError, match="recipe"):
            promotion.check_receipt({**row, "native_recipe": {**expected, "sha256": "f" * 64}}, catalog)
        with pytest.raises(ValueError, match="locks"):
            promotion.check_receipt({**row, "platform_lock_sha256": {}}, catalog)
    assert commands == ["maniskill-bench", "maniskill-policy"]
    bench, policy = results
    assert bench["native"] == policy["native"] and bench["base_images"] == policy["base_images"]
    with pytest.raises(ValueError, match="Unregistered Dockerfile"):
        promotion.check_receipt({**bench, "target": policy["target"]}, catalog)


def test_mimicgen_receipt_binds_four_sparse_checkouts_and_compatibility(monkeypatch):
    from copy import deepcopy

    catalog = json.loads((build.ROOT / CATALOG).read_bytes())
    role = "gen-robocasa-mimicgen"
    recipe = catalog[role]
    path = recipe["materials"]
    raw = (build.ROOT / path).read_bytes()
    spec = json.loads(raw)
    runtime, = spec["runtimes"]
    lines = build.locked_wheel_requirements(build.recipe_lock(build.ROOT / path, runtime["lock"]))
    compatibility = "config/runtime-specs/robocasa/mimicgen-image-compatibility.json"
    policy = json.loads((build.ROOT / compatibility).read_bytes())
    task = json.loads((build.ROOT / "config/generation/robocasa-mimicgen-tasks/OpenFridgeDrawer.json").read_bytes())
    # The synthetic repository has only a module entry point, config and installer in each tree.
    trees = [{"component": module, "name": src["directory"], "destination": src["directory"],
              "commit": src["revision"], "catalog": "robocasa",
              "paths": [module + "/__init__.py", module + "/configs/test.json", "setup.py"]}
             for module, src in sorted(task["runtime"]["sources"].items())]
    policy["source_inventory_sha256"] = sha256(json.dumps(trees, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def committed(sha, name):
        assert sha == "a" * 40
        return json.dumps(policy).encode() if name == compatibility else (build.ROOT / name).read_bytes()

    monkeypatch.setattr(promotion, "committed_file", committed)
    binding = build.mimicgen_inputs(lambda name: committed("a" * 40, name), runtime, lines)
    run = {k: runtime[k] for k in ("name", "python", "version", "lock_sha256", "imports")}
    run.update(compatibility=binding, staged_wheels={})
    receipt = {
        "role": role, "source_commit": "a" * 40, "native_recipe": {"path": path, "sha256": sha256(raw).hexdigest()},
        "base_images": {"PYTHON_IMAGE": spec["base_image"], "NATIVE_PYTHON_IMAGE": spec["runtime_python_image"]},
        "platform_lock_sha256": {
            group: sha256(build.group_lock(pins)).hexdigest()
            for group, pins in build.platform_requirements(build.ROOT / "config/requirements", "native").items()
        },
        "native": {"runtimes": [run], "sources": trees, "runtime_python_image": spec["runtime_python_image"],
                   "system_sha256": spec["system_packages"]["lock_sha256"],
                   "catalog_bindings": {runtime["catalog_id"]: runtime["name"]}},
    }
    promotion.check_native_inputs(receipt, recipe)
    for change in (
        lambda n: n["sources"].pop(),
        lambda n: n["sources"].append(n["sources"][0]),
        lambda n: n["sources"][0].update(commit="b" * 40),
        lambda n: n["sources"][1]["paths"].pop(1),
        lambda n: n["sources"][2]["paths"].append("robomimic/assets/extra.py"),
        lambda n: n["sources"][3].update(destination="unregistered"),
        lambda n: n["runtimes"][0].pop("compatibility"),
        lambda n: n["runtimes"][0]["compatibility"]["packages"].update(torch="0.0"),
        lambda n: n["runtimes"][0]["compatibility"]["pip_check"].clear(),
        lambda n: n["runtimes"][0].update(python="/usr/bin/python"),
        lambda n: n["runtimes"][0]["imports"].clear(),
        lambda n: n["catalog_bindings"].clear(),
        lambda n: n.pop("runtime_python_image"),
    ):
        forged = deepcopy(receipt)
        change(forged["native"])
        with pytest.raises(ValueError, match="Native|MimicGen"):
            promotion.check_native_inputs(forged, recipe)


def test_native_role_cannot_be_substituted_by_an_external_or_unrelated_recipe(tmp_path):
    args = SimpleNamespace(native_build=tmp_path / "recipe.json", role=None, capability="native")
    with pytest.raises(ValueError, match="inside the repository"):
        build.native_recipe(args, build.ROOT)
    args.native_build = SPEC
    args.role = "gen-maniskill"
    with pytest.raises(ValueError, match="belongs"):
        build.native_recipe(args, build.ROOT)
    args.role = "arbitrary"
    with pytest.raises(ValueError, match="belongs"):
        build.native_recipe(args, build.ROOT)
    args.native_build = SPEC.parent / "generation-image-build.json"
    args.role = "policy-maniskill-torch"
    with pytest.raises(ValueError, match="belongs"):
        build.native_recipe(args, build.ROOT)


@pytest.mark.parametrize("name, expected", [
    ("capture-mujoco", {"egl"}),
    ("robocasa", {"egl"}),
    ("libero", {"egl"}),
    ("maniskill", {"egl", "vulkan"}),
    ("generation-maniskill", {"egl", "vulkan"}),
    ("simpler", {"egl", "vulkan"}),
    ("robotwin", {"egl", "vulkan"}),
    ("robodojo", {"egl", "vulkan"}),
    ("policy-robodojo-pi05", set()),
    ("generation-libero", set()),
    ("policy-groot17", set()),
    ("generation-robocasa-mimicgen", set()),
])
def test_headless_driver_discovery_uses_image_metadata_only(tmp_path, name, expected):
    from config.kubernetes.images.native_graphics import write_manifests

    root = tmp_path / "usr/share"
    egl = root / "glvnd/egl_vendor.d/10_nvidia.json"
    vk = root / "vulkan/icd.d/nvidia_icd.json"
    mesa = egl.with_name("50_mesa.json")
    mesa.parent.mkdir(parents=True)
    mesa.write_text("retain")
    inventory = {"runtimes": [{"name": name}]}
    write_manifests(inventory, root)
    write_manifests(inventory, root)
    assert mesa.read_text() == "retain"
    assert {p for p in root.rglob("*") if p.is_file()} == {mesa} | {
        path for key, path in (("egl", egl), ("vulkan", vk)) if key in expected
    }
    if "egl" in expected:
        assert json.loads(egl.read_bytes()) == {
            "file_format_version": "1.0.0", "ICD": {"library_path": "libEGL_nvidia.so.0"}}
    if "vulkan" in expected:
        assert json.loads(vk.read_bytes()) == {
            "file_format_version": "1.0.0", "ICD": {"library_path": "libGLX_nvidia.so.0", "api_version": "1.2.140"}}


def test_conflicting_base_vendor_registration_is_preserved_and_stops_build(tmp_path):
    from config.kubernetes.images.native_graphics import write_manifests

    original = tmp_path / "glvnd/egl_vendor.d/10_nvidia.json"
    original.parent.mkdir(parents=True)
    original.write_text('{"ICD":{"library_path":"different.so"}}')
    with pytest.raises(ValueError, match="conflicting graphics"):
        write_manifests({"runtimes": [{"name": "simpler"}]}, tmp_path)
    assert original.read_text() == '{"ICD":{"library_path":"different.so"}}'
    assert not (tmp_path / "vulkan").exists()


def test_all_registered_native_targets_use_committed_locks():
    catalog = json.loads((build.ROOT / CATALOG).read_bytes())
    for role, entry in catalog.items():
        if "materials" not in entry:
            continue
        args = SimpleNamespace(native_build=Path(entry["materials"]), role=role, capability="native")
        recipe, selected, target = build.native_recipe(args, build.ROOT)
        assert (selected, target) == (role, entry["target"])
        spec = json.loads(recipe.read_bytes())
        locks = spec["runtimes"] + ([spec["system_packages"]] if "system_packages" in spec else [])
        for lock in locks:
            assert sha256(build.recipe_lock(recipe, lock["lock"])).hexdigest() == lock["lock_sha256"]


def test_lock_selection_allows_registered_sibling_but_never_host_files(tmp_path):
    root = tmp_path / "runtime-specs"
    descriptor = root / "one/image-build.json"
    descriptor.parent.mkdir(parents=True)
    sibling = root / "two/lock.txt"
    sibling.parent.mkdir()
    sibling.write_bytes(b"from Git")
    external = tmp_path / "outside"
    external.write_bytes(b"from the host")
    (descriptor.parent / "link").symlink_to(external)
    assert build.recipe_lock(descriptor, "../two/lock.txt") == b"from Git"
    for path in ("link", "../../outside", str(external), str(sibling)):
        with pytest.raises(ValueError, match="ordinary lock"):
            build.recipe_lock(descriptor, path)
