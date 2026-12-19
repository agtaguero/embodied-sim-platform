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


SPEC = Path("config/runtime-specs/maniskill/image-build.json")
CATALOG = Path("config/kubernetes/images/catalog.json")
NATIVE = CATALOG.parent / "Dockerfile.native"


def commit(root):
    build.git(root, "init", "--quiet", "--template=")
    build.git(root, "add", ".")
    build.git(root, "-c", "user.name=test", "-c", "user.email=test@example.invalid",
              "-c", "commit.gpgSign=false", "commit", "-qm", "offline inputs")
    return build.git(root, "rev-parse", "HEAD")


def test_maniskill_roles_share_locked_inputs_but_select_distinct_entries(tmp_path, monkeypatch):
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
            return subprocess.CompletedProcess(command, 0, "sha256:" + "a" * 64)
        assert command[1:3] == ["buildx", "build"]
        commands.append(command[command.index("--target") + 1])
        directory = Path(command[-1]) / "native-materials"
        dependencies = json.loads((directory / "dependencies.json").read_bytes())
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
                                         "--source-directory", str(sources), "--native-build", str(root / SPEC)])
        build.main()
        row = json.loads(receipt.read_bytes())
        results.append(row)
        assert row["role"] == role and row["native_recipe"] == expected
        assert row["platform_lock_sha256"].keys() == {"resource", "runtime"}
        assert row["native"]["catalog_bindings"] == {}
        assert row["native"]["sources"][0]["commit"] == revision
        assert promotion.check_receipt(row, catalog)[2] == NATIVE.as_posix() + "#" + commands[-1]
        with pytest.raises(ValueError, match="recipe"):
            promotion.check_receipt({**row, "native_recipe": {**expected, "sha256": "f" * 64}}, catalog)
        with pytest.raises(ValueError, match="locks"):
            promotion.check_receipt({**row, "platform_lock_sha256": {}}, catalog)
    assert commands == ["maniskill-bench", "maniskill-policy"]
    bench, policy = results
    assert bench["native"] == policy["native"] and bench["base_images"] == policy["base_images"]
    with pytest.raises(ValueError, match="Unregistered Dockerfile"):
        promotion.check_receipt({**bench, "target": policy["target"]}, catalog)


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
