"""Small real Git packs, an independent task directory and a frozen observation. No runtime installs."""

from hashlib import sha256
import json
import subprocess
from types import SimpleNamespace

import pytest

from scripts.dev import build_capability_image as build, regression_source_fixtures as fixtures
from .test_plan_image_updates import commit


def save(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    return sha256(body).hexdigest()


@pytest.fixture
def inputs(tmp_path, request):
    platform, store, tasks = (tmp_path / name for name in ("platform", "store", "tasks"))
    platform.mkdir()
    build.git(platform, "init", "--quiet", "--template=")
    catalog = dict(schema="sim-local.materials-catalog.v1", batch="tests", items={}, objects={})
    locks = {}

    def pack(name, files, *, gitlink=None):
        repo = tmp_path / f"repo-{len(catalog['items'])}"
        repo.mkdir()
        build.git(repo, "init", "--quiet", "--template=")
        revision = commit(repo, **files, unrelated="excluded")
        if gitlink:
            build.git(repo, "update-index", "--add", "--cacheinfo", "160000," + gitlink + ",ManiSkill2_real2sim")
            build.git(repo, "-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "link")
            revision = build.git(repo, "rev-parse", "HEAD")
        data = subprocess.check_output(["git", "-C", repo, "pack-objects", "--stdout", "--revs"],
                                       input=(revision + "\n").encode(), env=build.local_git_env())
        pin = sha256(data).hexdigest()
        path = "blobs/sha256/" + pin[:2] + "/" + pin
        save(store / path, data)
        catalog["objects"][pin] = dict(path=path, bytes=len(data))
        catalog["items"][name] = dict(kind="git-pack", name=name, format="git-pack-v2-sparse", version=revision,
                                      root_tree=build.git(repo, "rev-parse", "HEAD^{tree}"), state="cached",
                                      blob_sha256=pin)
        return revision

    casa = pack("robocasa-evaluation-source", {"robocasa/utils/dataset_registry.py": "data", "robocasa/__init__.py": ""})
    checkout = getattr(request, "param", "robotwin-evaluation-source")
    twin = pack(checkout, {"env_cfg/eval/all_tasks.yml": "tasks", "envs/pick.py": "pick",
                           "env_cfg/task_config/_eval_step_limit.yml": "steps", "scripts/collect_data.py": "omit"})
    native = pack("simpler-source/ManiSkill2_real2sim", {"mani_skill2_real2sim/envs/custom_scenes/pick.py": "pick"})
    simpler = pack("simpler-source", {"simpler_env/__init__.py": "data"}, gitlink=native)
    example = "examples/libero/main.py"
    openpi = pack("openpi-source", {example: "example"})
    task_map = "libero/libero/benchmark/libero_suite_task_map.py"
    paths = ["libero/libero/" + name for name in ("envs/env_wrapper.py", "envs/bddl_base_domain.py", "benchmark/__init__.py")]
    libero = pack("libero-source", {task_map: "map", **dict.fromkeys(paths, "source")})
    specs = "config/runtime-specs/"
    for name, revision in (("libero", libero), ("robocasa", casa), ("robotwin", twin)):
        locks[specs + name + "/source.json"] = json.dumps(dict(revision=revision))
    locks[specs + "simpler/source.json"] = json.dumps(dict(revision=simpler, native_revision=native))
    locks[specs + "robotwin/tasks.json"] = json.dumps(dict(tasks=[dict(source_file="envs/pick.py")]))
    locks[specs + "policy-pi05/source.json"] = json.dumps(
        dict(revision=openpi, files_sha256={example: sha256(b"example").hexdigest()}))
    protocol = "libero-vla-default.v1"
    files = [dict(path=p, sha256=sha256(b"source").hexdigest()) for p in paths]
    raw = json.dumps(dict(id=protocol, sources=[dict(id="libero", revision=libero, files=files)]))
    locks[f"config/evaluation-protocols/{protocol}.json"] = raw
    locks["config/evaluation-protocols/index.json"] = json.dumps(dict(protocols=[
        dict(id=protocol, file=protocol + ".json", sha256=sha256(raw.encode()).hexdigest())]))
    rows = []
    for i in range(130):
        bddl, init = f"bddl_files/suite/{i}.bddl", f"init_files/suite/{i}.pruned_init"
        rows.append(dict(bddl_file=bddl, bddl_sha256=save(tasks / bddl, str(i).encode()),
                         init_state_file=init, init_state_sha256=save(tasks / init, b"initial")))
    payload = dict(source=dict(revision=libero, task_map=task_map), tasks=rows)
    locks[specs + "libero/tasks.json"] = json.dumps(payload)
    fixture = tmp_path / "observation.npz"
    reference = dict(source_revision=libero, fixture_sha256=save(fixture, b"observation"))
    locks["local_platform/integration/checkpoint_mapping.py"] = f"SOURCE_REFERENCE = {reference!r}\n"
    manifest = store / "manifests/tests/catalog.json"
    pin = save(manifest, json.dumps(catalog).encode())
    return SimpleNamespace(root=platform, commit=commit(platform, **locks), catalog=(manifest, pin), libero=tasks,
                           fixture=fixture, locks=locks, native=native, store=store, twin_checkout=checkout)


def stage(m, path):
    return fixtures.prepare(m.root, m.commit, path, catalog=m.catalog, libero=m.libero, fixture=m.fixture)


@pytest.mark.parametrize("inputs", ["robotwin-evaluation-source", "robotwin-worker-source"], indirect=True)
def test_seven_source_checks_use_portable_locked_inputs(inputs, tmp_path, monkeypatch, capsys):
    m = inputs
    save(m.libero / "unregistered", b"do not copy")
    (m.root / "config/runtime-specs/libero/tasks.json").write_bytes(b"uncommitted")
    output = tmp_path / "stage"
    monkeypatch.setattr(build, "ROOT", m.root)
    assert fixtures.main(["--commit", m.commit, "--material-catalog", str(m.catalog[0]), "--catalog-sha256",
                          m.catalog[1], "--libero", str(m.libero), "--fixture", str(m.fixture),
                          "--output", str(output)]) == 0
    receipt = json.loads(capsys.readouterr().out)
    moved = output.rename(tmp_path / "moved")
    assert receipt["source_commit"] == m.commit and str(tmp_path) not in json.dumps(receipt)
    assert len(receipt["materials"]["objects"]) == len(receipt["materials"]["sources"]) == 6
    assert m.twin_checkout in {row["checkout"] for row in receipt["materials"]["sources"]}
    for name, digest in receipt["files"].items():
        assert not (moved / name).stat().st_mode & 0o222
        assert sha256((moved / name).read_bytes()).hexdigest() == digest
    assert not list(moved.rglob("unrelated")) and not list(moved.rglob("unregistered"))
    assert not any(p.is_symlink() for p in moved.rglob("*"))
    sources = moved / ".runtimes/sources"
    assert (sources / "openpi-source/examples/libero/main.py").read_bytes() == b"example"
    assert (sources / "robotwin-source/envs/pick.py").read_bytes() == b"pick"
    assert (sources / "robotwin-source/env_cfg/eval/all_tasks.yml").read_bytes() == b"tasks"
    assert (sources / "robotwin-source/env_cfg/task_config/_eval_step_limit.yml").read_bytes() == b"steps"
    assert not (sources / "robotwin-source/scripts").exists()
    assert (sources / "robocasa-source/robocasa/utils/dataset_registry.py").read_bytes() == b"data"
    nested = sources / "simpler-source/ManiSkill2_real2sim"
    assert build.git(nested, "rev-parse", "HEAD") == m.native
    assert build.git(nested.parent, "ls-tree", "HEAD", "ManiSkill2_real2sim").startswith("160000 commit " + m.native)
    assert (nested / "mani_skill2_real2sim/envs/custom_scenes/pick.py").read_text() == "pick"
    m.libero.rename(tmp_path / "tasks-offline")
    m.fixture.rename(tmp_path / "npz-offline")
    m.libero = sources / "libero-source/libero/libero"
    m.fixture = moved / ".local-data/vla-fixtures/libero10-task0-init0.npz"
    assert len(list(m.libero.rglob("*.pruned_init"))) == len(list(m.libero.rglob("*.bddl"))) == 130
    assert stage(m, tmp_path / "restaged") == receipt
    m.store.rename(tmp_path / "catalog-offline")
    assert build.git(nested, "show", "HEAD:mani_skill2_real2sim/envs/custom_scenes/pick.py") == "pick"


@pytest.mark.parametrize("fault,reason", [
    ("missing", "Missing"), ("digest", "digest mismatch"), ("link", "indirect"),
    ("observation", "digest mismatch"), ("catalog", "catalog digest"), ("pack", "Git pack differs"),
    ("escape", "canonical source path"), ("gitlink", "gitlink"), ("openpi", "digest mismatch"),
    ("twin-tree", "root tree differs"),
])
def test_invalid_inputs_do_not_publish(inputs, tmp_path, fault, reason):
    m = inputs
    task = m.libero / "bddl_files/suite/129.bddl"
    manifest, _ = m.catalog
    if fault == "missing":
        task.unlink()
    elif fault == "digest":
        task.write_bytes(b"xyz")
    elif fault == "link":
        task.symlink_to(task.rename(tmp_path / "outside"))
    elif fault == "observation":
        m.fixture.write_bytes(b"wrong")
    elif fault == "catalog":
        m.catalog = manifest, "0" * 64
    elif fault == "pack":
        obj = next(iter(json.loads(manifest.read_bytes())["objects"].values()))
        (m.store / obj["path"]).write_bytes(b"x" * obj["bytes"])
    elif fault == "twin-tree":
        catalog = json.loads(manifest.read_bytes())
        original = catalog["items"][m.twin_checkout]
        # A valid worker pack must not hide a damaged, already indexed evaluator pack.
        name = "robotwin-worker-source"
        catalog["items"][name] = dict(original, name=name)
        original["root_tree"] = "0" * 40
        m.catalog = manifest, save(manifest, json.dumps(catalog).encode())
    elif fault == "escape":
        path = "config/runtime-specs/libero/tasks.json"
        data = json.loads(m.locks[path])
        data["tasks"][0]["bddl_file"] = "../observation.npz"
        m.commit = commit(m.root, **{path: json.dumps(data)})
    elif fault == "openpi":
        path = "config/runtime-specs/policy-pi05/source.json"
        data = json.loads(m.locks[path])
        data["files_sha256"]["examples/libero/main.py"] = "0" * 64
        m.commit = commit(m.root, **{path: json.dumps(data)})
    else:
        # Both catalog and component lock agree on a real pack, but the parent tree disagrees.
        catalog = json.loads(manifest.read_bytes())
        name = "simpler-source/ManiSkill2_real2sim"
        catalog["items"][name] = dict(catalog["items"]["openpi-source"], name=name)
        m.catalog = manifest, save(manifest, json.dumps(catalog).encode())
        path = "config/runtime-specs/simpler/source.json"
        data = json.loads(m.locks[path])
        data["native_revision"] = catalog["items"][name]["version"]
        m.commit = commit(m.root, **{path: json.dumps(data)})
    target = tmp_path / "invalid"
    with pytest.raises(ValueError, match=reason):
        stage(m, target)
    assert not target.exists()


def test_outputs_stay_outside_the_sources_and_store(inputs, tmp_path):
    m = inputs
    alias = tmp_path / "link"
    alias.symlink_to(tmp_path)
    for parent in (m.root, m.libero, m.store, alias):
        with pytest.raises(ValueError, match="output"):
            stage(m, parent / "invalid")
        assert not (parent / "invalid").exists()
    with pytest.raises(ValueError, match="output"):
        stage(m, tmp_path)
