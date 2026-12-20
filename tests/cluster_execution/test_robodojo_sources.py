"""Check actual Git projection and preservation, without simulator packages or real source data."""

from hashlib import sha256
import json

import pytest

from local_platform.robodojo import contracts
from scripts.dev import build_capability_image as build, check_candidate_sources, robodojo_sources as audit
from scripts.dev import ingest_image_materials as ingest, plan_image_updates as plan
from scripts.dev.check_offline_build import extended_catalog
from scripts.dev.image_materials import MaterialCatalog
from .openpi_fixture import openpi_files
from .test_ingest_image_materials import commit_source


def test_registered_projection_preserves_assets_code_but_omits_datasets_and_unrelated_policies():
    def read(path):
        return (build.ROOT / path).read_bytes()

    def includes(source, path):
        return any(path == x or path.startswith(x + "/") for x in source["paths"])

    root, policy, lab, curobo = audit.selection(read, audit.BENCH)
    side = audit.selection(read, audit.POLICY)
    assert len(side) == 2 and side[1] == policy
    assert includes(root, "scripts/eval_policy.sh") and not includes(side[0], "task/stack_bowls.py")
    assert includes(lab, "source/isaaclab/isaaclab/assets/articulation/articulation.py")
    assert includes(lab, "source/isaaclab/test/assets/test_articulation.py")
    assert not includes(lab, "source/isaaclab_tasks/isaaclab_tasks/direct/humanoid_amp/motions/humanoid_run.npz")
    directory = "curobo/content/assets/robot/franka_description/"
    assert includes(curobo, directory + "franka_panda.urdf") and includes(curobo, directory + "LICENSE")
    assert not includes(curobo, directory + "meshes/object.stl")
    assert not includes(policy, "policy/another_policy/weights.bin")
    for filename in json.loads(read(audit.POLICY_SPEC))["files_sha256"]:
        if filename.startswith("XPolicyLab/"):
            assert includes(policy, filename.removeprefix("XPolicyLab/"))
        else:
            assert includes(side[0], filename) and includes(root, filename)


def put(root, path, data):
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(data if isinstance(data, str) else json.dumps(data))


@pytest.fixture
def original(tmp_path, monkeypatch):
    project = tmp_path / "project"
    checkouts = tmp_path / "checkouts"
    parent = checkouts / audit.ROOT
    store = tmp_path / "materials"
    root = "env_cfg/native.yml"
    policy = "client_server/client.py"
    lab = "source/isaaclab/isaaclab/assets/object.py"
    urdf = "curobo/content/assets/robot/robot.urdf"
    files = {"XPolicyLab": policy, "third_party/IsaacLab": lab, "third_party/curobo": urdf}
    inputs, _, _, modules = openpi_files()
    workspace = {audit.WORKSPACE + "/" + name: data for name, data in (inputs | dict.fromkeys(modules, b"")).items()}
    url = "https://example.invalid/XPolicyLab.git"
    for path, data in workspace.items():
        put(parent / "XPolicyLab", path, data.decode())
    components = {}
    for name, path in files.items():
        repo = parent / name
        put(repo, path, path)
        put(repo, "README.md", name)
        extra = [audit.WORKSPACE] if name == "XPolicyLab" else []
        components[name] = {"revision": commit_source(repo, path, "README.md", *extra)}
    components["XPolicyLab"]["repository"] = url
    shell = "scripts/eval_policy.sh"
    for name in (root, shell, ".gitignore", ".gitmodules", "LICENSE"):
        put(parent, name, "" if name.startswith(".") else name)
    put(parent, ".gitmodules", '[submodule "XPolicyLab"]\n\tpath = XPolicyLab\n\turl = ' + url + "\n")
    revision = commit_source(parent, root, shell, ".gitignore", ".gitmodules", "LICENSE", *files)
    spec = project / plan.SPECS / "robodojo"
    put(spec, "source.json", {"revision": revision, "submodules": components})
    put(spec, "tasks.json", {"tasks": [{"source_path": root, "config_path": root,
                                       "source_sha256": sha256(root.encode()).hexdigest(),
                                       "config_sha256": sha256(root.encode()).hexdigest()}]})
    hashes = {"XPolicyLab/" + name: sha256(raw).hexdigest() for name, raw in workspace.items()
              if not name.endswith(("README.md", "LICENSE"))}
    put(project, audit.POLICY_PACKAGES, "numpy==1.26.4\n")
    put(project, audit.POLICY_SPEC,
        {"source_revisions": {".": revision, "XPolicyLab": components["XPolicyLab"]["revision"]},
         "files_sha256": {**hashes, "XPolicyLab/" + policy: sha256(policy.encode()).hexdigest()}})
    lock = json.loads((build.ROOT / plan.ROBODOJO_SOURCES).read_bytes())
    items, objects, staged = {}, {}, {}
    for number, source in enumerate(lock["sources"]):
        name = source["destination"]
        commit = build.git(checkouts / name, "rev-parse", "HEAD")
        comp = source.get("component")
        selection = [files[comp], "README.md"] if comp else [".gitignore", ".gitmodules", "LICENSE", "env_cfg", shell]
        if comp == "XPolicyLab":
            selection.append(audit.WORKSPACE)
        source["paths"] = sorted(selection)
        opened = tmp_path / ("projection" + str(number))
        build.sparse_source(checkouts / name, commit, ["README.md"] if comp in audit.ALIASES else selection, opened)
        ingest.register_source_pack(opened, name, commit, items, objects, staged)
    put(project, plan.ROBODOJO_SOURCES, lock)
    commit_source(project, "config")
    for checksum, source in staged.items():
        ingest.publish(source, store / objects[checksum]["path"], checksum)
    manifest = store / "manifests" / "prior" / "catalog.json"
    put(store, manifest, {"schema": "sim-local.materials-catalog.v1", "batch": "prior",
                          "items": items, "objects": objects})
    monkeypatch.setattr(build, "ROOT", project)
    monkeypatch.setattr(contracts, "SPEC", spec)
    monkeypatch.setattr(contracts, "SOURCE_REVISION", revision)
    return manifest, sha256(manifest.read_bytes()).hexdigest(), checkouts


def test_additive_recovery_uses_committed_blobs_and_reopens_both_layouts_without_host_sources(original, tmp_path):
    manifest, pin, checkouts = original
    with pytest.raises(ValueError, match="Missing registered"):
        check_candidate_sources.check(manifest, pin, audit.BENCH, 0, scratch_root=tmp_path)
    policy = check_candidate_sources.check(manifest, pin, audit.POLICY, 0, scratch_root=tmp_path)
    assert set(policy["revisions"]) == {".", "XPolicyLab"}
    workspace = policy["workspace"]
    client, core = workspace["editable_sources"]
    checkout = audit.ROOT + "/XPolicyLab"
    assert client["checkout"] == core["checkout"] == checkout
    assert core["directory"] == checkout + "/" + audit.WORKSPACE
    assert client["directory"] == core["directory"] + "/packages/openpi-client"
    assert workspace["build_tools_outside_inventory"] == ["hatchling"] and workspace["package_pins"] == 1
    assert all(not item["declaration_conflicts"] for item in workspace["projects"].values())
    assert not workspace["installed"] and not workspace["independent_build_ready"]
    (checkouts / audit.ROOT / "XPolicyLab/client_server/client.py").write_text("uncommitted")
    receipt = check_candidate_sources.check(manifest, pin, audit.BENCH, 0, checkouts)
    batch = receipt.pop("extension")
    assert batch["inputs"] == 2 and batch["new_blob_bytes"] > 0 and not receipt["image_built"]
    before = MaterialCatalog(manifest, pin, None)
    path = manifest.parent.parent / batch["batch"] / "catalog.json"
    checksum = batch["catalog_sha256"]
    _, after, _ = extended_catalog(manifest, before, [(path, checksum)])
    assert len(before.packs) == 4 and len(after.packs) == 6
    assert "extension" not in check_candidate_sources.check(path, checksum, audit.BENCH, 0, checkouts)
    checkouts.rename(tmp_path / "absent")
    assert check_candidate_sources.check(path, checksum, audit.BENCH, 0, scratch_root=tmp_path) == {
        **receipt, "catalog_sha256": checksum}
    assert check_candidate_sources.check(path, checksum, audit.POLICY, 0, scratch_root=tmp_path) == {
        **policy, "catalog_sha256": checksum}


@pytest.mark.parametrize("fault", ["conflict", "shadow", "metadata", "module"])
def test_workspace_checks_committed_inventory_and_both_projects(original, tmp_path, fault):
    manifest, pin, _ = original
    if fault in {"conflict", "shadow"}:
        put(build.ROOT, audit.POLICY_PACKAGES, "numpy==2.1.0\n" if fault == "conflict" else "openpi==0.1.0\n")
    else:
        source = json.loads((build.ROOT / audit.POLICY_SPEC).read_bytes())
        suffix = "pyproject.toml" if fault == "metadata" else "src/openpi/__init__.py"
        del source["files_sha256"]["XPolicyLab/" + audit.WORKSPACE + "/" + suffix]
        put(build.ROOT, audit.POLICY_SPEC, source)
    commit_source(build.ROOT, "config")

    def check():
        return check_candidate_sources.check(manifest, pin, audit.POLICY, 0, scratch_root=tmp_path)

    if fault == "conflict":
        report = check()["workspace"]
        conflict = report["projects"]["openpi-client"]["declaration_conflicts"]["numpy"]
        assert conflict["installed_reference"] == "2.1.0" and not report["independent_build_ready"]
    else:
        with pytest.raises(ValueError, match={"shadow": "Conflicting", "metadata": "Unregistered",
                                              "module": "OpenPI editable"}[fault]):
            check()


@pytest.mark.parametrize(("fault", "error"), [
    ("reserve", "capacity"), ("checksum", "digest mismatch"), ("payload", "catalog digest"),
    ("policy", "Policy file"), ("revision", "Policy registration"), ("uncommitted", "current commit"),
    ("destination", "checkout"), ("alias", "checkout"), ("pointer", "ordinary"),
    ("policy-only", "ordinary"), ("gitlink", "gitlink"), ("legacy", "additive"),
])
def test_bad_source_never_publishes_a_new_batch(original, tmp_path, fault, error):
    manifest, pin, checkouts = original
    role = audit.BENCH
    if fault == "payload":
        store = MaterialCatalog(manifest, pin, None)
        checksum = next(v[0] for k, v in store.packs.items() if k[0].endswith("IsaacLab"))
        file = store.blob(checksum)
        size = file.stat().st_size
        file.unlink()
        file.write_bytes(b"x" * size)
    elif fault in {"policy", "revision", "uncommitted"}:
        data = json.loads((build.ROOT / audit.POLICY_SPEC).read_bytes())
        if fault == "revision":
            data["source_revisions"]["."] = "e" * 40
        else:
            data["files_sha256"]["XPolicyLab/client_server/client.py"] = "a" * 64
        put(build.ROOT, audit.POLICY_SPEC, data)
        if fault != "uncommitted":
            commit_source(build.ROOT, "config")
    elif fault in {"alias", "destination"}:
        data = json.loads((build.ROOT / plan.ROBODOJO_SOURCES).read_bytes())
        data["sources"][2]["checkout" if fault == "alias" else "destination"] = "other-source"
        put(build.ROOT, plan.ROBODOJO_SOURCES, data)
        commit_source(build.ROOT, "config")
    elif fault == "pointer":
        (tmp_path / "alias").symlink_to(checkouts, target_is_directory=True)
        checkouts = tmp_path / "alias"
    elif fault == "policy-only":
        role = audit.POLICY
    elif fault in {"gitlink", "legacy"}:
        data = json.loads(manifest.read_bytes())
        if fault == "gitlink":
            row, = [r for r in data["items"].values() if r["name"].endswith("IsaacLab")]
            sub = checkouts / row["name"]
            put(sub, "other.py", "other")
            revision = commit_source(sub, "other.py")
            updated = tmp_path / "different"
            build.sparse_source(sub, revision, ["README.md"], updated)
            items, objects, staged = {}, {}, {}
            ingest.register_source_pack(updated, row["name"], revision, items, objects, staged)
            data["items"].update(items)
            data["objects"].update(objects)
            for digest, source in staged.items():
                ingest.publish(source, manifest.parents[2] / objects[digest]["path"], digest)
            config = contracts.SPEC / "source.json"
            spec = json.loads(config.read_bytes())
            spec["submodules"]["third_party/IsaacLab"]["revision"] = revision
            put(contracts.SPEC, config.name, spec)
            commit_source(build.ROOT, "config")
        else:
            data["items"]["legacy"] = {"state": "held"}
        manifest.write_text(json.dumps(data))
        pin = sha256(manifest.read_bytes()).hexdigest()
    elif fault == "checksum":
        pin = "1" * 64
    with pytest.raises(ValueError, match=error):
        check_candidate_sources.check(manifest, pin, role, 2**64 if fault == "reserve" else 0, checkouts)
    assert list(manifest.parent.parent.iterdir()) == [manifest.parent]
