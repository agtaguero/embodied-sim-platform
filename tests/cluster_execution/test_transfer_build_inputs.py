"""Transfer locked build inputs into an empty disposable store, without accessing a daemon or a site."""

from hashlib import sha256
import io
import json
from pathlib import Path
import subprocess
import tarfile
from zipfile import ZipFile

import pytest

from scripts.dev import ingest_image_materials as intake, regression_fixtures as fixtures
from scripts.dev import regression_service_inputs as services, regression_source
from scripts.dev import regression_tools as tools, transfer_build_inputs as transfer
from . import test_check_offline_build as checks, test_regression_materials as regression
from .test_plan_image_updates import commit
from .test_regression_tools import archive


batch, stage = checks.batch, checks.stage
materials = regression.materials


def arguments(batch):
    return ["--commit", "HEAD", "--role", "worker-data", "--python-image", batch.image.ref,
            "--inputs", str(batch.order), batch.pin]


def run(capsys, args):
    assert transfer.main(args) == 0
    return json.loads(capsys.readouterr().out)


def copy(destination, preview, reserve=0):
    return ["--destination", str(destination), "--min-free-bytes", str(reserve),
            "--selection-sha256", preview["selection_sha256"]]


def test_regression_transfer_is_explicit_and_never_uses_a_build_only_catalog(materials, capsys):
    m = materials
    lock = "".join(f"{key}==1 --hash=sha256:{m.path.name}\n" for key in ("foo", "extra", "tests"))
    commit(m.repo, **{"config/requirements/local.lock.txt": lock})
    preview = run(capsys, arguments(m))["selection"]
    assert "regression" not in preview and m.tool.name not in preview["object_bytes"]
    with pytest.raises(SystemExit, match="2"):
        transfer.main([*arguments(m), "--include-regression"])
    assert "locked CPython 3.10 wheel" in capsys.readouterr().err


def add_evaluators(tmp_path, files, add, checkout):
    # Real tiny packs and protocol registrations let the target open the two
    # evaluators with the original fixture reader, without a source checkout.
    twin = tmp_path / "twin"
    twin.mkdir()
    checks.build.git(twin, "init", "--quiet", "--template=")
    path = "scripts/eval_policy_xpolicylab.py"
    revision = commit(twin, **{path: "pinned", "scripts/collect_data.py": "not a regression fixture"})
    pack = subprocess.check_output(["git", "-C", twin, "pack-objects", "--revs", "--stdout"],
                                   input=(revision + "\n").encode(), env=checks.build.local_git_env())
    add(pack, kind="git-pack", name=checkout, version=revision,
        root_tree=checks.build.git(twin, "rev-parse", "HEAD^{tree}"), format="git-pack-v2-sparse")
    twin_source = dict(id="robotwin", revision=revision, files=[dict(path=path, sha256=sha256(b"pinned").hexdigest())])

    fork = fixtures.openpi_sources
    data, inventory = io.BytesIO(), []
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        for name in sorted(fork.PROJECT_FILES | {fork.ENTRY, "packages/openpi-client/src/entry.py"}):
            entry = tarfile.TarInfo(name)
            entry.size = len(name)
            tar.addfile(entry, io.BytesIO(name.encode()))
            inventory.append(dict(path=name, size=len(name), sha256=sha256(name.encode()).hexdigest()))
    pins = dict(revision="a" * 40, archive_sha256="b" * 64,
                content_sha256=sha256(json.dumps(inventory, sort_keys=True, separators=(",", ":")).encode()).hexdigest())
    spec = dict(pins, schema="robocasa-pi05-source.v1", repo="https://github.com/robocasa-benchmark/openpi",
                files=inventory)
    files["config/runtime-specs/policy-pi05-robocasa/source.json"] = json.dumps(spec)
    original = checks.raw(dict(pins, schema="robocasa-pi05-source-installation.v1", status="source_verified",
                               model_ready=False))
    inputs, lock = [], {"schema": "sim-platform-robocasa-fork.v1"}
    for key, filename, body in (("repack", "openpi-robocasa-repack.tar.gz", data.getvalue()),
                                ("receipt", "openpi-robocasa-installation.json", original)):
        lock[key] = dict(sha256=add(body, kind="build-input", filename=filename), bytes=len(body))
        inputs.append(dict(filename=filename, **lock[key]))
    files["config/runtime-specs/" + fork.FORK_LOCK] = json.dumps(lock)
    files["config/runtime-specs/robocasa/evaluation-image-build.json"] = json.dumps(dict(
        build_inputs=inputs, openpi_fork=dict(lock="../" + fork.FORK_LOCK, lock_sha256=sha256(checks.raw(lock)).hexdigest())))
    casa = dict(id="robocasa-openpi", revision=pins["revision"], repository=spec["repo"], files=inventory)
    protocols = []
    for source, names in ((casa, (fork.LOADER_PROTOCOL, fork.SIMULATION_PROTOCOL)),
                          (twin_source, ("robotwin-easy-hard.v2", "robotwin-serial-native.v4"))):
        for name in names:
            raw = json.dumps(dict(id=name, sources=[source]))
            files["config/evaluation-protocols/" + name + ".json"] = raw
            protocols.append(dict(id=name, file=name + ".json", sha256=sha256(raw.encode()).hexdigest()))
    files["config/evaluation-protocols/index.json"] = json.dumps(dict(protocols=protocols))


@pytest.fixture
def portable(materials, tmp_path, monkeypatch, request):
    m = materials
    parent = json.loads(m.catalog.read_bytes())
    index = json.loads(m.order.read_bytes())
    files = {}

    def add(body, **metadata):
        pin = sha256(body).hexdigest()
        path = "blobs/sha256/" + pin[:2] + "/" + pin
        checks.save(m.root / path, body)
        if metadata:
            parent["objects"][pin] = dict(path=path, bytes=len(body))
            if metadata["kind"] != "git-pack":
                metadata["expected_sha256"] = pin
            parent["items"][metadata["kind"] + ":sha256:" + pin] = dict(metadata, state="cached", blob_sha256=pin)
        return pin

    m.panda = tmp_path / "panda"
    m.panda.mkdir()
    checks.build.git(m.panda, "init", "--quiet", "--template=")
    revision = commit(m.panda, **{fixtures.PANDA + "/panda.xml": "xml", "other/model.xml": "omitted",
                                  "other/ignored.xml": "unrelated"})
    monkeypatch.setattr(fixtures, "PANDA_REVISION", revision)
    files["scripts/setup/native_materials.py"] = f"PANDA_REVISION = '{revision}'\n"
    lines = ["foo==1 --hash=sha256:" + m.path.name]
    for name in ("extra", "tests"):
        pin = add(name.encode(), kind="wheel", filename=name + "-1-py3-none-any.whl")
        lines.append(name + "==1 --hash=sha256:" + pin)
    files["config/requirements/local.lock.txt"] = "\n".join(lines)
    wheel = io.BytesIO()
    hashes = {name: sha256(name.encode()).hexdigest() for paths in fixtures.SOURCES.values() for name in paths}
    with ZipFile(wheel, "w") as package:
        for name in hashes:
            package.writestr("mani_skill/" + name, name)
    m.wheel = add(wheel.getvalue(), kind="wheel", filename="mani_skill-1-py3-none-any.whl")
    files[fixtures.LOCK] = "mani-skill==1 --hash=sha256:" + m.wheel
    for name in fixtures.SOURCES:
        files["config/generation/maniskill-ppo-profiles/native_ppo_" + name + ".json"] = json.dumps(
            dict(native_sha256=hashes))
    m.twin_checkout = getattr(request, "param", "robotwin-evaluation-source")
    add_evaluators(tmp_path, files, add, m.twin_checkout)

    helm, entries, _ = archive(["helm"])
    m.helm = add(helm)
    lock = dict(schema="sim-platform-software-tools.v1", platform="linux/amd64",
                helm=dict(entries["helm"], archive=m.helm, size=len(helm), member="bin/helm"))
    for name, wanted in (("node", {"node"}), ("nginx", tools.NGINX)):
        content, members, diff = archive(wanted)
        image = checks.layout(tmp_path / name, streams=[(content, diff[7:])])
        image.folder.rename(m.image.folder.with_name(name))
        add(image.upstream.read_bytes())
        index["known_bases"][image.ref] = dict(image.record, location="images/" + name)
        lock[name] = dict(source=image.ref, manifest=image.record["manifest"], members=members)
    files[tools.LOCK] = json.dumps(lock)
    service_files = {}
    for role in services.MODES["all"]:
        row = service_files[role] = {}
        for field in (["archive"] if role == "distribution" else ["index", "archive"]):
            content = (role + field).encode()
            row[field + "_sha256"], row[field + "_bytes"] = add(content), len(content)
    m.service = service_files["distribution"]["archive_sha256"]
    files[services.LOCK] = json.dumps(dict(schema="sim-platform-regression-services.v1", platform="linux/amd64",
                                           services=service_files))
    dockerfile = "config/kubernetes/images/Dockerfile.archived"
    history = commit(m.repo, **{dockerfile: "historical"})
    files[dockerfile] = "current"
    catalog = json.loads((m.repo / checks.updates.CATALOG).read_bytes())
    catalog["oidc-recovery"] = dict(dockerfile=dockerfile, archive=True, recipeRevision=history,
                                     dockerfileSha256=sha256(b"historical").hexdigest())
    files[checks.updates.CATALOG] = json.dumps(catalog)
    m.commit = commit(m.repo, **files)
    m.pin = checks.save(m.order, checks.raw(index))
    # The build branch alone gained PhysX. Regression gained three other
    # batches from the same base, with no parentage between the two branches.
    base = json.loads(m.catalog.read_bytes())
    physics = b"build-only"
    digest = add(physics)
    item = dict(kind="build-input", state="cached", filename="physx.tar.gz", expected_sha256=digest, blob_sha256=digest)
    blob = dict(path="blobs/sha256/" + digest[:2] + "/" + digest, bytes=len(physics))
    m.build = checks.extend(m.catalog, "physx", items={**base["items"], digest: item},
                            objects={**base["objects"], digest: blob})
    m.extensions = []
    previous = m.catalog
    for name, kind in (("test-wheels", "wheel"), ("test-fork", "build-input"), ("tests", "git-pack")):
        for key, row in parent["items"].items():
            if row["kind"] == kind:
                base["items"][key] = row
                pin = row["blob_sha256"]
                base["objects"][pin] = parent["objects"][pin]
        previous, pin = checks.extend(previous, name, items=base["items"], objects=base["objects"])
        m.extensions.append((previous, pin))
    chain = tmp_path / "test-chain.json"
    m.chain = str(chain), checks.save(chain, transfer.catalog_chain.encode(m.pin, m.extensions))
    m.cli = [*arguments(m), "--extend-catalog", str(m.build[0]), m.build[1], "--include-regression",
             "--test-catalog-chain", *m.chain]
    return m


def panda_input(m):
    manifest, pin = m.extensions[-1]
    return ["--commit", m.commit, "--role", "software-regression", "--material-catalog", str(manifest),
            "--catalog-sha256", pin, "--panda-repository", str(m.panda), "--min-free-bytes", "0"]


def remove_blob(m, name):
    oid = checks.build.git(m.panda, "rev-parse", fixtures.PANDA_REVISION + ":" + name)
    (m.panda / ".git/objects" / oid[:2] / oid[2:]).unlink()


def moved_arguments(m, root, selection):
    m.order = root / selection["inputs"]
    return [*arguments(m), "--catalog-chain", str(root / "catalog-chain.json"), selection["chain_file_sha256"],
            "--include-regression", "--test-catalog-chain", str(root / "test-catalog-chain.json"),
            selection["regression"]["chain_file_sha256"]]


def test_sparse_panda_intake_transfer_and_readback_without_the_source(portable, tmp_path, capsys):
    m = portable
    entry = fixtures.PANDA + "/panda.xml"
    (m.panda / ".git/shallow").write_text(fixtures.PANDA_REVISION + "\n")
    (m.panda / entry).write_text("uncommitted")
    remove_blob(m, "other/model.xml")
    with pytest.raises(SystemExit, match="2"):
        transfer.main(m.cli + ["--panda-from-catalog"])
    assert "Panda" in capsys.readouterr().err
    intake.main(panda_input(m))
    report = json.loads(capsys.readouterr().out)
    path = m.root / "manifests" / report["batch"] / "catalog.json"
    doc = json.loads(path.read_bytes())
    assert report["inputs"] == 1 and doc["roles"] == ["software-regression"] and not doc["superseded"]
    pack, = doc["intake"]
    m.extensions.append((path, report["catalog_sha256"]))
    chain = tmp_path / "panda-chain.json"
    args = m.cli[:-2] + [str(chain), checks.save(chain, transfer.catalog_chain.encode(m.pin, m.extensions))]
    m.panda.rename(tmp_path / "source-offline")
    plain = run(capsys, args)["selection"]
    assert pack not in plain["object_bytes"] and plain["regression"]["required_git"]["panda_revision"]
    args += ["--panda-from-catalog"]
    preview = run(capsys, args)
    tests = preview["selection"]["regression"]
    assert tests["required_git"] == {"source_commit": m.commit} and tests["panda_materials"]["sha256"] == pack
    assert preview["selection"]["catalog_chain"] == plain["catalog_chain"]
    dest = tmp_path / "moved"
    assert run(capsys, args + copy(dest, preview))["copied"]
    m.root.rename(tmp_path / "original-offline")
    root = dest / "materials"
    assert run(capsys, moved_arguments(m, root, preview["selection"]) + ["--panda-from-catalog"]) == preview
    moved = root / path.relative_to(m.root), report["catalog_sha256"]
    assets = tmp_path / "assets"
    wheel = root / tests["maniskill_wheel"]
    result = fixtures.prepare(None, wheel, assets, catalog=moved, panda_from_catalog=True)
    assert (assets / "fixtures" / entry).read_text() == "xml"
    assert result["panda_materials"] == tests["panda_materials"] and len(result["evaluator_materials"]["objects"]) == 3
    store = intake.MaterialCatalog(*moved, scratch=tmp_path)
    repo = store.repository(fixtures.PANDA_PACK, fixtures.PANDA_REVISION)
    with pytest.raises(subprocess.CalledProcessError):
        fixtures.updates.git(repo, "cat-file", "blob", "HEAD:other/ignored.xml")
    doc["items"]["git-pack:sha256:" + pack]["root_tree"] = "0" * 40
    bad = checks.extend(moved[0], "invalid-tree", items=doc["items"])
    with pytest.raises(ValueError, match="root tree"):
        fixtures.prepare(None, wheel, tmp_path / "wrong-tree", catalog=bad, panda_from_catalog=True)
    with pytest.raises(ValueError, match="Select one"):
        fixtures.prepare(repo, wheel, tmp_path / "ambiguous", catalog=moved, panda_from_catalog=True)
    blob = root / doc["objects"][pack]["path"]
    blob.write_bytes(b"x" * blob.stat().st_size)
    with pytest.raises(ValueError, match="digest"):
        fixtures.prepare(None, wheel, tmp_path / "bad", catalog=moved, panda_from_catalog=True)
    assert not (tmp_path / "bad/fixtures").exists()


@pytest.mark.parametrize("fault", ["blob", "commit", "pin", "mixed", "replace", "reserve"])
def test_panda_intake_rejects_unverified_inputs_without_publishing(portable, fault):
    m = portable
    args = panda_input(m)
    if fault == "blob":
        remove_blob(m, fixtures.PANDA + "/panda.xml")
    elif fault == "commit":
        args[args.index("--panda-repository") + 1] = str(m.repo)
    elif fault == "pin":
        args[1] = commit(m.repo, **{"scripts/setup/native_materials.py": "PANDA_REVISION = 'changed'\n"})
    elif fault == "mixed":
        args += ["--role", "worker-data"]
    elif fault == "replace":
        args += ["--supersede-sha256", "a" * 64]
    elif fault == "reserve":
        args[-1] = str(2**62)
    before = sorted(m.root.rglob("*"))
    with pytest.raises(SystemExit, match="2"):
        intake.main(args)
    assert sorted(m.root.rglob("*")) == before


@pytest.mark.parametrize("portable", ["robotwin-evaluation-source", "robotwin-worker-source"], indirect=True)
def test_independent_test_chain_moves_complete_materials_to_a_new_store(portable, tmp_path, monkeypatch, capsys):
    m = portable
    extras = ["--include-tools", "--include-services", "all"]
    preview = run(capsys, m.cli + extras)
    selection = preview["selection"]
    tests = selection["regression"]
    assert selection["catalog_chain"][1:] == [m.build[1]]
    assert tests["catalog_chain"][1:] == [pin for _, pin in m.extensions]
    assert selection["base_count"] == 3 and str(tmp_path) not in json.dumps(preview)
    assert tests["required_git"]["panda_revision"] == fixtures.PANDA_REVISION
    assert tests["required_git"]["panda_subtree"] == fixtures.PANDA
    recipe = tests["archive_recipe"]
    assert recipe["file"] == f"regression/recipes/{recipe['commit']}/{recipe['path']}"
    assert selection["files"][recipe["file"]] == recipe["sha256"] == sha256(b"historical").hexdigest()
    assert selection["object_bytes"][recipe["sha256"]] == len(b"historical")
    assert not (m.root / recipe["file"]).exists()
    dest = tmp_path / "offline"
    assert run(capsys, m.cli + extras + copy(dest, preview)) == dict(preview, copied=True)
    m.root.rename(tmp_path / "original-unavailable")
    checkout = tmp_path / "single-commit"
    regression_source.prepare(m.repo, m.commit, checkout)
    m.repo.rename(tmp_path / "history-unavailable")
    m.repo = checkout
    monkeypatch.setattr(checks.build, "ROOT", checkout)
    root = dest / "materials"
    moved_args = moved_arguments(m, root, selection) + extras
    assert run(capsys, moved_args) == preview
    inputs = str(m.order), m.pin
    moved = [(root / path.relative_to(m.root), pin) for path, pin in m.extensions]
    kit = regression.kit.stage(m.repo, m.commit, tmp_path / "kit", 0, inputs, moved)
    assert kit["debs"] == [m.deb.name, m.tool.name] and len(kit["wheels"]) == 3
    result = fixtures.prepare(m.panda, root / tests["maniskill_wheel"], tmp_path / "assets", catalog=moved[-1])
    assert result["maniskill_wheel"] == m.wheel and len(result["evaluator_materials"]["objects"]) == 3
    source, = result["evaluator_materials"]["sources"]
    assert source["checkout"] == m.twin_checkout
    twin = tmp_path / "assets/fixtures/evaluators/robotwin-source/scripts"
    assert (twin / "eval_policy_xpolicylab.py").read_bytes() == b"pinned"
    assert not (twin / "collect_data.py").exists()
    commands = tools.stage(m.repo, m.commit, inputs, tmp_path / "tools", 0)
    assert commands["lock_sha256"] == tests["tools_lock_sha256"]
    staged = services.stage(m.repo, root, tmp_path / "services", "all")
    assert staged["lock_sha256"] == tests["services_lock_sha256"] and len(staged["files"]) == 5
    assert (tmp_path / "services" / staged["archive_recipe"]["file"]).read_bytes() == b"historical"
    assert staged["archive_recipe"] == dict(recipe, file="oidc-recovery.Dockerfile")
    assert checks.build.git(checkout, "rev-list", "--all", "HEAD") == m.commit
    with pytest.raises(subprocess.CalledProcessError):
        checks.build.git(checkout, "cat-file", "-e", recipe["commit"])
    assert (checkout / recipe["path"]).read_bytes() == b"current"
    (root / recipe["file"]).write_bytes(b"corruption")
    with pytest.raises(ValueError, match="registered Dockerfile"):
        services.stage(checkout, root, tmp_path / "damaged", "registry")
    dest = tmp_path / "unpublished"
    with pytest.raises(SystemExit, match="2"):
        transfer.main(moved_args + copy(dest, preview))
    assert "registered Dockerfile" in capsys.readouterr().err and not dest.exists()


@pytest.mark.parametrize("mode", [None, "persistence", "registry"])
def test_regression_uses_the_build_chain_by_default_and_limits_optional_files(portable, capsys, mode):
    m = portable
    args = [*arguments(m), "--catalog-chain", *m.chain, "--include-regression"]
    if mode:
        args.extend(["--include-services", mode])
    selection = run(capsys, args)["selection"]
    test = selection["regression"]
    assert test["catalog_chain"] == selection["catalog_chain"]
    assert test["chain_file_sha256"] == selection["chain_file_sha256"] == m.chain[1]
    assert selection["base_count"] == 1 and m.helm not in selection["object_bytes"]
    assert "archive_recipe" not in test["required_git"]
    assert ("archive_recipe" in test) == (mode == "registry")
    assert (sha256(b"historical").hexdigest() in selection["object_bytes"]) == (mode == "registry")
    assert (m.service in selection["object_bytes"]) == (mode == "registry")
    pg = json.loads((m.repo / services.LOCK).read_bytes())["services"]["postgres"]
    assert (pg["archive_sha256"] in selection["object_bytes"]) == (mode == "persistence")
    assert m.wheel in selection["object_bytes"] and m.tool.name in selection["object_bytes"]


@pytest.mark.parametrize("input_name", ["wheel", "helm", "service", "tool"])
@pytest.mark.parametrize("missing", [True, False])
def test_bad_regression_material_is_never_published(portable, tmp_path, capsys, monkeypatch, input_name, missing):
    m = portable
    args = m.cli + ["--include-tools", "--include-services", "all"]
    pin = m.tool.name if input_name == "tool" else getattr(m, input_name)
    source = m.root / "blobs/sha256" / pin[:2] / pin
    original = Path.open

    def metadata_only(file, *a, **kw):
        assert file != source
        return original(file, *a, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", metadata_only)
        preview = run(capsys, args)
    if missing:
        source.unlink()
    else:
        source.write_bytes(b"x" * source.stat().st_size)
    dest = tmp_path / "offline"
    with pytest.raises(SystemExit, match="2"):
        transfer.main(args + copy(dest, preview))
    assert not (dest / "materials").exists()
    if not missing:
        assert "digest mismatch" in capsys.readouterr().err


@pytest.mark.parametrize("fault", ["no-selector", "bad-pin", "repeat", "wrong-chain", "changed-scope"])
def test_invalid_regression_selection_cannot_create_a_destination(portable, tmp_path, capsys, fault):
    m = portable
    preview = run(capsys, m.cli)
    args = m.cli[:]
    if fault == "no-selector":
        args.remove("--include-regression")
    elif fault == "bad-pin":
        args[-1] = "0" * 64
    elif fault == "repeat":
        args.extend(["--test-catalog-chain", *m.chain])
    elif fault == "wrong-chain":
        # The build catalog cannot supply the test-only fixtures.
        args = args[:-3]
    else:
        args.append("--include-tools")
    target = tmp_path / "offline"
    with pytest.raises(SystemExit, match="2"):
        transfer.main(args + copy(target, preview))
    assert not target.exists()


def test_restage_without_source_or_unselected_blobs(stage, tmp_path, monkeypatch, capsys):
    first, one = checks.extend(stage.catalog, "third")
    extra = b"not needed by this role"
    digest = sha256(extra).hexdigest()
    path = "blobs/sha256/" + digest[:2] + "/" + digest
    checks.save(stage.root / path, extra)
    objects = json.loads(first.read_bytes())["objects"]
    objects[digest] = {"path": path, "bytes": len(extra)}
    last, two = checks.extend(first, "fourth", objects=objects)
    checks.extend(last, "fifth")
    manual = ["--extend-catalog", str(first), one, "--extend-catalog", str(last), two]
    old = checks.cli(stage, monkeypatch, capsys, "--role", "worker-data", *stage.args, *manual, "--verify-layers")
    args = arguments(stage) + manual
    with monkeypatch.context() as guard:
        original = Path.open

        def metadata_only(file, *a, **kw):
            assert file not in {stage.image.layer, stage.path}
            return original(file, *a, **kw)

        guard.setattr(Path, "open", metadata_only)
        preview = run(capsys, args)
    selection = preview["selection"]
    assert not preview["copied"] and selection["source_commit"] == stage.head
    assert selection["material_objects"] == selection["base_count"] == 1
    assert selection["catalog_chain"][1:] == [one, two]
    assert path not in selection["files"] and str(tmp_path) not in json.dumps(selection)
    destination = tmp_path / "new disk"
    result = run(capsys, args + copy(destination, preview))
    assert result == dict(preview, copied=True)
    moved = destination / "materials"
    manifest = moved / "transfer.json"
    assert sha256(manifest.read_bytes()).hexdigest() == preview["selection_sha256"]
    assert json.loads(manifest.read_bytes()) == selection
    assert not (moved / path).exists() and not (moved / "manifests/fifth").exists()
    for name, pin in selection["files"].items():
        assert sha256((moved / name).read_bytes()).hexdigest() == pin
        assert not (moved / name).samefile(stage.root / name)
    stage.root.rename(tmp_path / "unavailable")
    stage.order = moved / selection["inputs"]
    chain = ["--catalog-chain", str(moved / "catalog-chain.json"), selection["chain_file_sha256"]]
    assert run(capsys, arguments(stage) + chain) == preview
    new = checks.cli(stage, monkeypatch, capsys, "--role", "worker-data", "--python-image", stage.image.ref,
                     "--stage-directory", str(tmp_path / "restaged"), "--min-free-bytes", "0", *chain, "--verify-layers")
    assert new == old


def test_direct_manifest_copied_once_without_reusing_source_inode(batch, tmp_path, capsys):
    image = batch.image = checks.layout(batch.root, direct=True)
    order = json.loads(batch.order.read_bytes())
    batch.pin = checks.save(batch.order, checks.raw(dict(order, known_bases={image.ref: image.record})))
    args = arguments(batch)
    preview = run(capsys, args)
    destination = tmp_path / "copy"
    result = run(capsys, args + copy(destination, preview))["selection"]
    assert result["logical_bytes"] - result["unique_bytes"] == image.manifest.stat().st_size
    moved = destination / "materials"
    assert (moved / image.upstream.relative_to(batch.root)).samefile(moved / image.manifest.relative_to(batch.root))
    assert not (moved / image.upstream.relative_to(batch.root)).samefile(image.upstream)
    assert not (moved / "catalog-chain.json").exists() and result["chain_file_sha256"] is None


@pytest.mark.parametrize("fault,reason", [
    ("wheel", "digest mismatch"), ("layer", "digest mismatch"), ("missing", "invalid catalog blob"),
    ("symlink", "invalid catalog blob"), ("metadata", "Selection changed"), ("commit", "Selection changed"),
    ("insufficient", "Insufficient space"), ("mixed", "together"), ("source", "outside"),
    ("repository", "outside"), ("existing", "new absolute"), ("indirect", "new absolute"),
    ("unknown-base", "repository@sha256"), ("missing-lock", "Missing locked"), ("role", "independent build"),
])
def test_reject_incomplete_or_changed_inputs(batch, tmp_path, capsys, fault, reason):
    args = arguments(batch)
    preview = run(capsys, args)
    destination = tmp_path / "destination"
    reserve = 0
    if fault in ("wheel", "layer"):
        source = batch.path if fault == "wheel" else batch.image.layer
        source.write_bytes(b"x" * source.stat().st_size)
    elif fault == "missing":
        batch.path.unlink()
    elif fault == "symlink":
        batch.path.symlink_to(batch.path.rename(tmp_path / "outside"))
    elif fault == "metadata":
        index = batch.image.folder / "index.json"
        index.write_bytes(index.read_bytes() + b"\n")
    elif fault == "commit":
        checks.change(batch.repo, "docs/new.md")
    elif fault == "insufficient":
        reserve = 2**60
    elif fault == "source":
        destination = batch.root / "new"
    elif fault == "repository":
        destination = batch.repo / "new"
    elif fault == "existing":
        destination.mkdir()
        (destination / "keep").write_bytes(b"original")
    elif fault == "indirect":
        link = tmp_path / "indirect"
        link.symlink_to(tmp_path, target_is_directory=True)
        destination = link / "new"
    elif fault == "unknown-base":
        args.remove(batch.image.ref)
        args.remove("--python-image")
    elif fault == "missing-lock":
        doc = json.loads(batch.catalog.read_bytes())
        order = json.loads(batch.order.read_bytes())
        order["catalog_sha256"] = checks.save(batch.catalog, checks.raw(dict(doc, items={})))
        args[-1] = checks.save(batch.order, checks.raw(order))
    elif fault == "role":
        args.extend(["--role", "bench-libero"])
    options = copy(destination, preview, reserve)
    with pytest.raises(SystemExit, match="2"):
        transfer.main(args + (options[:2] if fault == "mixed" else options))
    assert reason in capsys.readouterr().err
    if fault == "existing":
        assert (destination / "keep").read_bytes() == b"original"
    elif fault in ("wheel", "layer"):
        assert not list(destination.iterdir())
    else:
        assert not destination.exists()


def test_drain_during_transfer_never_publishes_a_partial_store(batch, tmp_path, monkeypatch, capsys):
    args = arguments(batch)
    preview = run(capsys, args)
    destination = tmp_path / "partial"
    usage = transfer.shutil.disk_usage
    calls = []

    def changed_space(path):
        calls.append(path)
        info = usage(path)
        return info if len(calls) < 3 else info._replace(free=0)

    with monkeypatch.context() as patch:
        patch.setattr(transfer.shutil, "disk_usage", changed_space)
        with pytest.raises(SystemExit, match="2"):
            transfer.main(args + copy(destination, preview))
    assert "Insufficient space during transfer" in capsys.readouterr().err
    assert not list(destination.iterdir())
    assert run(capsys, args) == preview
