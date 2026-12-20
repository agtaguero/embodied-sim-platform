"""Exercise candidate assembly without installing the runtime or enrolling it for deployment."""

from hashlib import sha256
import json
from pathlib import Path
import runpy
import subprocess
from types import SimpleNamespace

import pytest

from local_platform.vla.oft import SOURCE_REVISION, TRANSFORMERS_REVISION
from scripts.dev import build_capability_image as build, plan_image_updates as updates


SPEC = Path("config/runtime-specs/policy-oft/candidate-image-build.json")
INSTALLER = build.ROOT / "config/kubernetes/images/install_native.py"


def recipe():
    return json.loads((build.ROOT / SPEC).read_bytes())


def test_candidate_matches_the_runtime_sources_and_cannot_be_promoted_as_the_registered_role():
    args = SimpleNamespace(capability="native", native_build=SPEC, role=None)
    desc, role, target = build.native_recipe(args, build.ROOT)
    assert desc == build.ROOT / SPEC and (role, target) == ("policy-oft", "native")
    args.role = "policy-openvla-oft"
    with pytest.raises(ValueError, match="do not match"):
        build.native_recipe(args, build.ROOT)
    doc = recipe()
    records = [build.native_source_record(item, lambda n: (build.ROOT / n).read_bytes())[0] for item in doc["sources"]]
    assert [r["commit"] for r in records] == [SOURCE_REVISION, TRANSFORMERS_REVISION]
    assert records[0]["repository"] == "https://github.com/moojink/openvla-oft.git"
    assert records[1]["repository"] == "https://github.com/moojink/transformers-openvla-oft.git"
    runtime, = doc["runtimes"]
    assert runtime["resolve_after_editables"] is True
    provider, = build.editable_packages(runtime)
    assert provider["distribution"] == "transformers" and provider["directory"] == records[1]["destination"]
    assert "setup.py" in records[1]["paths"] and "src" in records[1]["paths"]
    assert "prismatic" in records[0]["paths"]
    lock = build.recipe_lock(desc, runtime["lock"])
    assert sha256(lock).hexdigest() == runtime["lock_sha256"]
    assert str(SPEC.parent / runtime["lock"]) == updates.WHEEL_INPUTS[args.role][0]
    lines = build.locked_wheel_requirements(lock)
    packages = dict(line.split()[0].split("==") for line in lines)
    assert len(packages) == len(lines) == 103 and "transformers" not in packages
    packages["transformers"] = provider["version"]
    report = json.loads(desc.with_name("runtime-validation.json").read_bytes())
    assert report["versions"].items() <= packages.items()
    assert packages["peft"] == "0.11.1" and {"peft", "transformers"} <= set(runtime["imports"])
    libs = doc["system_packages"]
    assert sha256(build.recipe_lock(desc, libs["lock"])).hexdigest() == libs["lock_sha256"]


def test_candidate_catalog_stays_outside_existing_policy_qualification():
    from local_platform.vla.source_identity import implementation_sources

    inputs = set(implementation_sources("oft-libero10"))
    assert SPEC.as_posix() not in inputs
    assert (SPEC.parent / "image-inputs/source.json").as_posix() not in inputs
    assert {r["family"] for r in recipe()["sources"]} == {"policy-oft/image-inputs"}


@pytest.mark.parametrize("family", ["../policy-oft", "other/subfolder", "other/image-inputs/..", "/image-inputs"])
def test_source_catalog_does_not_accept_arbitrary_subdirectories(family):
    item = dict(recipe()["sources"][0], family=family)
    with pytest.raises(ValueError, match="source description"):
        build.native_source_record(item, lambda name: pytest.fail("must reject before reading"))


@pytest.mark.parametrize("change", ["no-source", "boolean", "malformed", "duplicate"])
def test_resolving_without_an_unambiguous_editable_is_forbidden(change, tmp_path):
    doc = recipe()
    item = doc["runtimes"][0]
    if change == "duplicate":
        item["editable_source"]["distribution"] = "peft"
        doc.pop("system_packages")
        root = tmp_path / SPEC
        root.parent.mkdir(parents=True)
        root.write_text(json.dumps(doc))
        lock = root.parent / item["lock"]
        lock.parent.mkdir()
        lock.write_bytes((build.ROOT / SPEC.parent / item["lock"]).read_bytes())
        with pytest.raises(ValueError, match="also be selected"):
            build.native_materials(root, tmp_path)
    else:
        if change == "no-source":
            del item["editable_source"]
        elif change == "boolean":
            item["resolve_after_editables"] = False
        else:
            item["resolve_after_editables"] = 1
        with pytest.raises(ValueError, match="requires a pinned editable"):
            build.runtime_environment(item)


@pytest.mark.parametrize("fault", ["provider", "inventory", "layers", "boolean", "duplicates", "imports"])
def test_source_stage_cannot_lose_a_deferred_check(fault):
    installer = runpy.run_path(str(INSTALLER))
    entry = recipe()["runtimes"][0]
    dep = build.runtime_environment(entry)
    rows = [entry]
    if fault == "provider":
        del entry["editable_source"]
    elif fault == "inventory":
        del entry["resolve_after_editables"]
    elif fault == "layers":
        del dep["resolve_after_editables"]
    elif fault == "boolean":
        entry["resolve_after_editables"] = 1
    elif fault == "duplicates":
        rows.append(entry)
    elif fault == "imports":
        entry["imports"] = ["sys"]
    with pytest.raises(ValueError, match="Delayed native checks"):
        installer["late_resolutions"]([dep], rows)


def stage(tmp_path, monkeypatch, *, ordinary=False):
    functions = runpy.run_path(str(INSTALLER))
    entry = recipe()["runtimes"][0]
    if ordinary:
        del entry["resolve_after_editables"]
    paths = {"/opt/native-build": tmp_path, "/app/.runtimes/envs": tmp_path / "envs",
             "/app/.runtimes/sources": tmp_path / "src",
             "/app/config/kubernetes/runtime-bindings.json": tmp_path / "bindings.json"}
    lock = tmp_path / "locks" / "policy-oft.txt"
    lock.parent.mkdir()
    lock.write_bytes((build.ROOT / SPEC.parent / entry["lock"]).read_bytes())
    (tmp_path / "inventory.json").write_text(json.dumps({"runtimes": [entry]}))
    dep = {"runtimes": [build.runtime_environment(entry)], "catalog_bindings": {}}
    (tmp_path / "dependencies.json").write_text(json.dumps(dep))
    monkeypatch.setitem(functions["runtimes"].__globals__, "Path", lambda x: paths.get(x, Path(x)))
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: "3.10")
    return functions, lock


@pytest.mark.parametrize("ordinary", [True, False])
def test_order_of_hash_install_resolution_and_imports(tmp_path, monkeypatch, ordinary):
    installer, lock = stage(tmp_path, monkeypatch, ordinary=ordinary)
    commands = []

    def run(args, *, check):
        assert check is True
        commands.append(list(map(str, args)))

    monkeypatch.setattr(subprocess, "run", run)
    installer["runtimes"]()
    assert "--install" in commands[1] and str(lock) in commands[1]
    assert ("--no-deps" in commands[1]) is not ordinary
    assert len(commands) == (4 if ordinary else 2)
    if ordinary:
        assert commands[2][-2:] == ["pip", "check"] and "peft" in commands[3]
    commands.clear()
    installer["install_registered_sources"]()
    assert "--no-index" in commands[0] and "--editable" in commands[0]
    assert "--verify-editables" in commands[1]
    if ordinary:
        assert len(commands) == 3 and commands[2][-2:] == ["pip", "check"]
    else:
        assert len(commands) == 5
        assert {"--no-index", "--require-hashes", "--dry-run", str(lock)} <= set(commands[2])
        assert "--no-deps" not in commands[2]
        assert commands[3][-2:] == ["pip", "check"]
        assert {"peft", "transformers", "torchvision"} <= set(commands[4])


@pytest.mark.parametrize("fault", ["digest", "--dry-run", "--verify-editables", "check", "peft"])
def test_broken_final_checks_are_fatal(tmp_path, monkeypatch, fault):
    installer, lock = stage(tmp_path, monkeypatch)
    if fault == "digest":
        lock.write_bytes(b"altered")

    def run(args, *, check):
        if fault in args:
            raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(ValueError if fault == "digest" else subprocess.CalledProcessError):
        installer["install_registered_sources"]()
