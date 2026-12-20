"""Check the simulator recipe without downloading a runtime, model or asset."""

from hashlib import sha256
import json
import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest

from local_platform.simpler_execution.preflight import required_packages
from scripts.dev import build_capability_image as build, image_promotion as promote


ROOT = Path(__file__).resolve().parents[2]
DESCRIPTOR = Path("config/runtime-specs/simpler/image-build.json")


def test_registered_simpler_recipe_matches_the_runtime_and_both_commits():
    spec = json.loads((ROOT / DESCRIPTOR).read_bytes())
    args = SimpleNamespace(capability="native", native_build=DESCRIPTOR, role=None)
    descriptor, role, target = build.native_recipe(args, ROOT)
    assert (role, target) == ("bench-simpler", "simpler-bench")
    args.role = "policy-octo"
    with pytest.raises(ValueError, match="bench-simpler"):
        build.native_recipe(args, ROOT)

    [runtime] = spec["runtimes"]
    assert runtime["name"] == "simpler" and runtime["python"].endswith("/worker/bin/python3.10")
    for group in (runtime, spec["system_packages"]):
        assert sha256(build.recipe_lock(descriptor, group["lock"])).hexdigest() == group["lock_sha256"]
    lines = build.locked_wheel_requirements(build.recipe_lock(descriptor, runtime["lock"]))
    versions = {row.split("==")[0].split("[")[0].lower().replace("_", "-"): row.split()[0].split("==")[1] for row in lines}
    assert len(versions) == len(lines)
    assert required_packages(ROOT, "simpler").items() <= versions.items()
    assert "psutil" in versions
    source = json.loads((descriptor.parent / "source.json").read_bytes())
    records = [build.native_source_record(row, lambda name: (ROOT / name).read_bytes())[0]
               for row in spec["sources"]]
    assert [(r["destination"], r["commit"]) for r in records] == [
        ("simpler-source", source["revision"]),
        ("simpler-source/ManiSkill2_real2sim", source["native_revision"]),
    ]
    assert not set(records[1]["paths"]) & {"data", "mani_skill2_real2sim", "mani_skill2_real2sim/assets"}


@pytest.mark.parametrize("path", [".git", ".git/config", ".env", "child/.gitignore", "../.gitmodules"])
def test_selecting_root_repository_metadata_does_not_allow_other_hidden_paths(path):
    source = json.loads((ROOT / DESCRIPTOR).read_bytes())["sources"][0]
    source["paths"].append(path)
    with pytest.raises(ValueError, match="canonical source path"):
        build.native_source_record(source, lambda name: (ROOT / name).read_bytes())


def editable_specs():
    [runtime] = json.loads((ROOT / DESCRIPTOR).read_bytes())["runtimes"]
    return runtime["editable_sources"]


def test_editables_preserve_order_and_reject_ambiguous_sources():
    child, parent = editable_specs()
    assert build.editable_packages({"editable_sources": [child, parent]}) == [child, parent]
    assert build.editable_packages({"editable_source": parent}) == [parent]
    for bad in (
        [], [child, child], [child, dict(parent, distribution=child["distribution"])],
        [dict(parent, version="*")], [dict(child, directory="parent/../escape")],
        [dict(child, directory="/outside")], [dict(parent, directory=".git")], [None],
    ):
        with pytest.raises(ValueError, match="editable"):
            build.editable_packages({"editable_sources": bad})
    for collision in ({"editable_source": parent}, {"compatibility": {}}):
        with pytest.raises(ValueError, match="editable"):
            build.editable_packages({"editable_sources": [child, parent], **collision})


def test_gitlink_url_is_from_the_parent_checkout(tmp_path):
    child, parent = editable_specs()
    root = tmp_path / parent["directory"]
    nested = tmp_path / child["directory"]
    nested.mkdir(parents=True)
    build.git(root, "init", "-q", "--template=")
    build.git(nested, "init", "-q", "--template=")
    name = nested.name
    spec = root / ".gitmodules"
    remote = "https://example.invalid/child"
    spec.write_text(f'[submodule "{name}"]\n\tpath = {name}\n\turl = {remote}\n')
    build.git(root, "add", ".gitmodules")
    (nested / "setup.py").write_bytes(b"")
    build.git(nested, "add", "setup.py")
    build.git(nested, "-c", "user.name=test", "-c", "user.email=test@example.invalid",
              "-c", "commit.gpgSign=false", "commit", "-qm", "child")
    commit = build.git(nested, "rev-parse", "HEAD")
    build.git(root, "update-index", "--add", "--cacheinfo", f"160000,{commit},{name}")
    build.git(root, "-c", "user.name=test", "-c", "user.email=test@example.invalid",
              "-c", "commit.gpgSign=false", "commit", "-qm", "parent")
    record = {"destination": child["directory"], "commit": commit, "repository": None, "paths": ["setup.py"]}
    records = [{"destination": parent["directory"], "paths": [".gitmodules"],
                "commit": build.git(root, "rev-parse", "HEAD")}, record]
    build.bind_editable(tmp_path, records, child)
    assert build.git(nested, "config", "remote.origin.url") == remote
    for change in ({"commit": "b" * 40}, {"repository": remote + "-other"}, {"paths": []}):
        with pytest.raises(ValueError):
            build.bind_editable(tmp_path, [records[0], dict(record, **change)], child)
    spec.write_text(spec.read_text().replace(remote, "file:///unknown"))
    with pytest.raises(ValueError, match="registered tree"):
        build.bind_editable(tmp_path, records, child)
    build.git(root, "-c", "user.name=test", "-c", "user.email=test@example.invalid",
              "-c", "commit.gpgSign=false", "commit", "-qm", "untrusted URL", "--", ".gitmodules")
    records[0]["commit"] = build.git(root, "rev-parse", "HEAD")
    with pytest.raises(ValueError, match="HTTPS"):
        build.bind_editable(tmp_path, records, child)
    assert build.git(nested, "config", "remote.origin.url") == remote


def test_both_editable_runtime_records_must_match_installed_sources(tmp_path, monkeypatch):
    verify = runpy.run_path(str(ROOT / "config/kubernetes/images/install_native.py"))["verify_editables"]
    packages = editable_specs()
    monkeypatch.syspath_prepend(str(tmp_path))
    records = []
    for package in packages:
        name, version = package["distribution"], package["version"]
        path = tmp_path / (name.replace("-", "_") + "-" + version + ".dist-info")
        path.mkdir()
        metadata = path / "METADATA"
        metadata.write_text(f"Name: {name}\nVersion: {version}\n")
        url = path / "direct_url.json"
        url.write_text(json.dumps({"url": "file:///app/.runtimes/sources/" + package["directory"],
                                   "dir_info": {"editable": True}}))
        records.append((metadata, url))
    verify(packages)
    for metadata, url in records:
        for target, corrupt in ((metadata, "Name: other\nVersion: 99\n"), (url, "{}"),
                                (url, url.read_text().replace("true", "false")),
                                (url, url.read_text().replace("/app/", "/other/"))):
            original = target.read_bytes()
            target.write_text(corrupt)
            with pytest.raises(ValueError, match="differs"):
                verify(packages)
            target.write_bytes(original)
    verify(packages)


def test_promotion_binds_ordered_installations_and_registered_gitlinks(monkeypatch):
    def read(commit, name):
        assert commit == "a" * 40
        return (ROOT / name).read_bytes()

    monkeypatch.setattr(promote, "committed_file", read)
    data = (ROOT / DESCRIPTOR).read_bytes()
    spec = json.loads(data)
    role = "bench-simpler"
    recipe = json.loads((ROOT / "config/kubernetes/images/catalog.json").read_bytes())[role]
    [runtime] = spec["runtimes"]
    groups = build.platform_requirements(ROOT / "config/requirements", "native")
    sources = [build.native_source_record(s, lambda path: (ROOT / path).read_bytes())[0] for s in spec["sources"]]
    native = {
        "runtime_python_image": spec["runtime_python_image"], "system_sha256": spec["system_packages"]["lock_sha256"],
        "sources": sources, "catalog_bindings": {},
        "runtimes": [{**build.runtime_environment(runtime), "staged_wheels": {},
                      "editable_sources": runtime["editable_sources"]}],
    }
    receipt = {
        "role": role, "source_commit": "a" * 40, "native": native,
        "native_recipe": {"path": DESCRIPTOR.as_posix(), "sha256": sha256(data).hexdigest()},
        "base_images": {"PYTHON_IMAGE": spec["base_image"], "NATIVE_PYTHON_IMAGE": spec["runtime_python_image"]},
        "platform_lock_sha256": {key: sha256(build.group_lock(values)).hexdigest() for key, values in groups.items()},
    }
    promote.check_native_inputs(receipt, recipe)
    child, parent = runtime["editable_sources"]
    for selected in ([parent], [parent, child], [dict(child, version="0.6.0"), parent]):
        native["runtimes"][0]["editable_sources"] = selected
        with pytest.raises(ValueError, match="runtime settings"):
            promote.check_native_inputs(receipt, recipe)
    native["runtimes"][0]["editable_sources"] = [child, parent]
    native["sources"][1]["commit"] = "0" * 40
    with pytest.raises(ValueError, match="source receipts"):
        promote.check_native_inputs(receipt, recipe)
