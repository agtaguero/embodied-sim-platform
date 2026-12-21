"""Build straight from the pinned material store, without a host checkout or Docker."""

import base64
from hashlib import sha256, sha512
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from scripts.dev import build_capability_image as build
from scripts.dev.image_materials import MaterialCatalog
from scripts.dev import plan_image_updates as updates

BASE = "test.invalid/python@sha256:" + "b" * 64


def catalog(tmp_path, *records):
    root = tmp_path / "materials"
    output = root / "manifests/offline/catalog.json"
    output.parent.mkdir(parents=True)
    doc = {"schema": "sim-local.materials-catalog.v1", "batch": "offline", "objects": {}, "items": {}}
    for index, (data, fields) in enumerate(records):
        digest = sha256(data).hexdigest()
        path = root / "blobs/sha256" / digest[:2] / digest
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(data)
        doc["objects"][digest] = {"bytes": len(data), "path": str(path.relative_to(root))}
        doc["items"][str(index)] = {"state": "cached", "blob_sha256": digest, "expected_sha256": digest, **fields}
    output.write_text(json.dumps(doc))
    return output, sha256(output.read_bytes()).hexdigest()


def wheel(name, body, state="cached"):
    return body, {"kind": "wheel", "filename": name + "-1.0-py3-none-any.whl", "state": state}


def pin(name, raw):
    return name + "==1.0 --hash=sha256:" + sha256(raw).hexdigest()


def test_catalog_cli_reads_only_needed_releases_and_emits_no_host_paths(tmp_path, monkeypatch):
    manifest, digest = catalog(tmp_path, wheel("selected", b"local"), wheel("unused", b"other"))
    receipt = tmp_path / "receipt.json"

    scratch = tmp_path / "scratch"

    def archive(root, commit, paths, context):
        assert context.parent.parent == scratch
        locks = context / "config/requirements"
        locks.mkdir(parents=True)
        (locks / "platform-roles.json").write_text(json.dumps({
            "runtime": ["selected"], "resource": ["extra"], "development": ["tools"],
        }))
        (locks / "local.lock.txt").write_text("\n".join(pin(k, b"local") for k in ("selected", "extra", "tools")))
        recipe = Path("config/kubernetes/images/Dockerfile.platform")
        (context / recipe.parent).mkdir(parents=True)
        shutil.copyfile(root / recipe, context / recipe)

    monkeypatch.setattr(build, "offline_builder", lambda *args: pytest.fail("unexpected Docker call"))
    monkeypatch.setattr(build, "archive", archive)
    args = ["builder", "cpu-data", "--python-image", BASE, "--receipt", str(receipt), "--check-materials",
            "--material-catalog", str(manifest)]
    monkeypatch.setattr(sys, "argv", args)
    with pytest.raises(SystemExit):
        build.main()
    assert not receipt.exists()
    args.extend(["--catalog-sha256", digest, "--scratch-directory", str(scratch)])
    with pytest.raises(SystemExit):
        build.main()
    assert not receipt.exists()
    scratch.mkdir()
    build.main()
    assert not list(scratch.iterdir())
    row = json.loads(receipt.read_bytes())
    sha = sha256(b"local").hexdigest()
    assert row["material_catalog"] == {"sha256": digest, "objects": [sha]}
    assert row["local_wheels"] == {"runtime": {"selected-1.0-py3-none-any.whl": sha}}
    assert not row["base_images_checked"] and row["offline_materials"]["run_network"] == "none"
    assert str(tmp_path) not in receipt.read_text()


def test_only_approved_wheels_are_eligible_and_present_corruption_is_fatal(tmp_path):
    manifest, digest = catalog(tmp_path, wheel("sample", b"release"), wheel("maybe", b"other", "candidate"))
    store = MaterialCatalog(manifest, digest, tmp_path)
    with pytest.raises(ValueError, match="Missing hash-verified wheel"):
        build.stage_wheels(None, [pin("maybe", b"other")], tmp_path, store=store)
    assert not store.receipt()["objects"]
    local, target = tmp_path / "external", tmp_path / "target"
    local.mkdir()
    target.mkdir()
    name = "sample-1.0-py3-none-any.whl"
    extra = "extra-1.0-py3-none-any.whl"
    (local / extra).write_bytes(b"operator")
    pins = [pin("sample", b"release"), pin("extra", b"operator")]
    assert set(build.stage_wheels(local, pins, target, store=store)) == {name, extra}
    blob = store.blob(sha256(b"release").hexdigest())
    assert blob.stat().st_ino != (target / name).stat().st_ino
    blob.write_bytes(b"corrupt")
    (local / name).write_bytes(b"release")
    with pytest.raises(ValueError, match="Catalog wheel"):
        build.stage_wheels(local, pins, target, store=store)
    assert (target / name).read_bytes() == b"release"


@pytest.mark.parametrize("change", ["seal", "batch", "schema", "unsafe", "conflict", "blob", "link", "size"])
def test_catalog_rejects_changed_or_noncanonical_references(tmp_path, change):
    manifest, digest = catalog(tmp_path, wheel("sample", b"one"), wheel("alt", b"two"))
    doc = json.loads(manifest.read_bytes())
    first = doc["items"]["0"]
    obj = doc["objects"][first["blob_sha256"]]
    if change == "seal":
        digest = "0" * 64
    elif change in {"batch", "schema"}:
        doc[change] = "incorrect"
    elif change == "unsafe":
        first["filename"] = "../sample.whl"
    elif change == "conflict":
        first["filename"] = doc["items"]["1"]["filename"]
    elif change == "blob":
        obj["path"] = "manifests/offline/catalog.json"
    elif change == "link":
        path = tmp_path / "materials" / obj["path"]
        original = path.rename(tmp_path / "unrelated")
        path.symlink_to(original)
    else:
        obj["bytes"] += 1
    manifest.write_text(json.dumps(doc))
    if change != "seal":
        digest = sha256(manifest.read_bytes()).hexdigest()
    with pytest.raises(ValueError):
        store = MaterialCatalog(manifest, digest, tmp_path)
        build.stage_wheels(None, [pin("sample", b"one")], tmp_path, store=store)


def test_npm_and_debian_are_selected_by_lock_and_rehashed(tmp_path):
    npm = sha512(b"npm")
    deb = sha256(b"debian").hexdigest()
    sealed = catalog(tmp_path, (b"npm", {"kind": "npm", "expected_sha512": npm.hexdigest()}),
                     (b"debian", {"kind": "deb"}))
    store = MaterialCatalog(*sealed, tmp_path)
    raw = {"packages": {"node_modules/test": {
        "resolved": "https://registry.npmjs.org/test/-/test.tgz",
        "integrity": "sha512-" + base64.b64encode(npm.digest()).decode(),
    }}}
    for example in ("ok", "broken"):
        ctx = tmp_path / example
        lock = ctx / "apps/web/package-lock.json"
        lock.parent.mkdir(parents=True)
        lock.write_text(json.dumps(raw))
        (ctx / "system.json").write_text(json.dumps({
            "packages": [{"url": "https://deb.debian.org/name.deb", "sha256": deb, "size": 6}],
        }))
        if example == "ok":
            assert build.web_packages(ctx, None, offline=True, store=store) == [npm.hexdigest()]
            assert build.debian_packages(ctx, None, offline=True, store=store) == [deb]
            assert (ctx / "debs" / (deb + ".deb")).read_bytes() == b"debian"
        else:
            store.blob(deb).write_bytes(b"baddeb")
            store.blob(sha256(b"npm").hexdigest()).write_bytes(b"bad")
            for stage in (build.web_packages, build.debian_packages):
                with pytest.raises(ValueError, match="digest"):
                    stage(ctx, None, offline=True, store=store)


@pytest.fixture
def committed_inputs(monkeypatch):
    revision = "9" * 40
    overridden = {}

    def frozen(root, *args):
        if args == ("rev-parse", "--verify", "--end-of-options", "HEAD^{commit}"):
            return revision.encode()
        assert args[:2] == ("cat-file", "blob") and args[2].startswith(revision + ":")
        name = args[2].partition(":")[2]
        return overridden[name] if name in overridden else (build.ROOT / name).read_bytes()

    monkeypatch.setattr(updates, "git", frozen)
    monkeypatch.setattr(MaterialCatalog, "blob", lambda *args: pytest.fail("index lookup read a payload"))
    return overridden


def test_offline_plan_lists_every_candidate_once_per_compatible_lock(tmp_path, committed_inputs, monkeypatch, capsys):
    path, digest = catalog(tmp_path, wheel("sample", b"unrelated"))
    args = ["plan", "--initial", "--material-catalog", str(path)]
    monkeypatch.setattr(sys, "argv", args)
    with pytest.raises(SystemExit):
        updates.main()
    args.extend(["--catalog-sha256", digest])
    updates.main()
    plan = json.loads(capsys.readouterr().out)
    result = plan["materials"]
    assert result["catalog_sha256"] == digest
    assert not result["payloads_checked"] and not result["base_images_checked"]
    selected = {role for role, row in plan["roles"].items() if row["action"] == "build"}
    rows = result["requirements"]
    assert {role for row in rows for role in row["roles"]} == set(result["base_inputs"]) == selected
    assert result["not_indexed"] == len(rows)
    assert {"wheel", "npm", "deb", "git-pack", "build-input"} == {row["kind"] for row in rows}
    auxiliary = [row for row in rows if row["kind"] == "build-input"]
    assert len({row["name"] for row in auxiliary}) == len(auxiliary) == 7
    for row in auxiliary:
        if row["name"] == "maniskill-physx-linux-amd64.tar":
            assert row["roles"] == ["bench-maniskill", "gen-maniskill", "policy-maniskill-torch"]
        elif row["name"].startswith("openpi-robocasa-"):
            assert row["roles"] == ["bench-robocasa", "policy-openpi-robocasa"]
        else:
            assert row["name"].startswith(("cuda_", "gcc-"))
            assert row["roles"] == ["bench-robotwin"]
    assert set(result["base_inputs"]["web"]) == {"NODE_IMAGE", "WEB_IMAGE"}
    assert result["base_inputs"]["worker-lerobot-export"]["EXPORT_PYTHON_IMAGE"] is None
    assert result["base_inputs"]["policy-groot"]["NATIVE_PYTHON_IMAGE"].startswith("docker.io/library/python@sha256:")
    assert any(row["kind"] == "git-pack" and "gen-robocasa-mimicgen" in row["roles"] for row in rows)
    assert any(row.get("filename") and "policy-groot" in row["roles"] for row in rows)
    common = [row for row in rows if row["name"].startswith("fastapi==") and row["python"] == "3.10"]
    assert len(common) == 1 and set(common[0]["roles"]) == selected - {"web"}


def test_material_review_combines_role_requirements_without_qualifying_any_file(tmp_path, committed_inputs):
    roles = ["control", "worker-data", "web", "worker-resource", "bench-maniskill", "policy-groot"]
    plan = updates.plan(build.ROOT, "HEAD", initial=True, roles=roles)
    plan["roles"]["control"]["action"] = "unchanged"
    plan["roles"]["policy-groot"]["action"] = "hold"
    store = MaterialCatalog(*catalog(tmp_path), None)
    rows = updates.material_review(build.ROOT, plan, store)["requirements"]
    assert not any({"control", "policy-groot"}.intersection(row["roles"]) for row in rows)
    assert all(not item["indexed"] for item in rows)
    source = next(x for x in rows if x["kind"] == "git-pack")
    wheel_row = next(x for x in rows if x["name"].startswith("fastapi==") and x["python"] == "3.10")
    npm = next(x for x in rows if x["kind"] == "npm")
    deb = next(x for x in rows if x["kind"] == "deb")
    store.npm[npm["sha512"]] = "a" * 64
    store.debs[deb["sha256"]] = deb["sha256"]
    store.packs[source["name"], "d" * 40] = ("a" * 64, "b" * 40)
    prefix = wheel_row["name"].replace("==", "-")
    store.wheels[prefix + "-cp312-cp312-linux_x86_64.whl"] = wheel_row["sha256"][0]
    store.wheels[prefix + "-py3-none-any.whl"] = "c" * 64
    misses = updates.material_review(build.ROOT, plan, store)
    assert misses["not_indexed"] == len(rows) - 2
    assert {x["kind"] for x in misses["requirements"] if x["indexed"]} == {"deb", "npm"}
    store.packs[source["name"], source["revision"]] = ("a" * 64, "b" * 40)
    store.wheels[prefix + "-py3-none-any.whl"] = wheel_row["sha256"][0]
    hits = updates.material_review(build.ROOT, plan, store)
    assert hits["not_indexed"] == len(rows) - 4
    assert any(x.get("matches") == wheel_row["sha256"][:1] and x["indexed"] for x in hits["requirements"])
    assert not store.receipt()["objects"]


def test_vendor_material_requires_the_registered_upstream_filename_and_digest(tmp_path, committed_inputs):
    plan = updates.plan(build.ROOT, "HEAD", initial=True, roles=["policy-groot"])
    store = MaterialCatalog(*catalog(tmp_path), None)

    def flash():
        rows = updates.material_review(build.ROOT, plan, store)["requirements"]
        return next(x for x in rows if x.get("filename") and x["name"].startswith("flash-attn=="))

    row = flash()
    digest, = row["sha256"]
    # The installer name alone cannot stand in for the upstream CUDA variant.
    version = row["name"].partition("==")[2]
    suffix = row["filename"].split("-", 2)[2]
    store.wheels[f"flash_attn-{version}-{suffix}"] = digest
    store.wheels[row["filename"]] = "f" * 64
    assert not flash()["indexed"]
    store.wheels[row["filename"]] = digest
    assert flash()["matches"] == [digest]


def test_plan_reports_broken_native_lock_before_listing_candidates(tmp_path, committed_inputs):
    plan = updates.plan(build.ROOT, "HEAD", initial=True, roles=["worker-resource"])
    entry = json.loads((build.ROOT / updates.CAPTURE).read_bytes())["system_packages"]
    key = updates.native_lock_path(updates.CAPTURE, entry)
    committed_inputs[key] = (build.ROOT / key).read_bytes() + b" "
    with pytest.raises(ValueError, match="lock differs"):
        updates.material_review(build.ROOT, plan, MaterialCatalog(*catalog(tmp_path), None))


def sparse_pack(tmp_path):
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    build.git(upstream, "init", "--quiet", "--template=")
    (upstream / "entry.py").write_bytes(b"# upstream\n")
    (upstream / "dataset.h5").write_bytes(b"large")
    build.git(upstream, "add", "--all")
    build.git(upstream, "-c", "user.email=test@example.invalid", "-c", "user.name=test",
              "-c", "commit.gpgSign=false", "commit", "-qm", "upstream")
    commit = build.git(upstream, "rev-parse", "HEAD")
    tree = build.git(upstream, "rev-parse", "HEAD^{tree}")
    code = build.git(upstream, "rev-parse", "HEAD:entry.py")
    pack = subprocess.check_output(["git", "-C", str(upstream), "pack-objects", "--stdout"],
                                   input=f"{commit}\n{tree}\n{code}\n".encode(), env=build.local_git_env())
    info = {"kind": "git-pack", "name": "native-src", "format": "git-pack-v2-sparse",
            "root_tree": tree, "version": commit}
    return pack, info


@pytest.mark.parametrize("change", [None, "tree", "commit", "corruption"])
def test_native_stages_only_selected_files_from_a_verified_pack(tmp_path, change):
    pack, info = sparse_pack(tmp_path)
    if change == "tree":
        info["root_tree"] = "f" * 40
    store = MaterialCatalog(*catalog(tmp_path, (pack, info), wheel("sample", b"release")), tmp_path)
    if change == "corruption":
        store.blob(sha256(pack).hexdigest()).write_bytes(b"z" * len(pack))
    ctx = tmp_path / "build"
    directory = ctx / "config/runtime-specs/example"
    directory.mkdir(parents=True)
    revision = "f" * 40 if change == "commit" else info["version"]
    (directory / "source.json").write_text(json.dumps({
        "revision": revision, "repository": "https://example.invalid/native.git",
    }))
    lock = directory / "lock.txt"
    lock.write_text(pin("sample", b"release"))
    recipe = directory / "image-build.json"
    recipe.write_text(json.dumps({
        "schema": "sim-platform-runtime-build.v1", "base_image": BASE,
        "runtimes": [{"name": "sample", "version": "3.10", "python": "/python", "imports": ["sample"],
                      "lock": lock.name, "lock_sha256": sha256(lock.read_bytes()).hexdigest()}],
        "sources": [{"family": "example", "name": "native-src", "checkout": "native-src", "paths": ["entry.py"]}],
    }))
    if change:
        with pytest.raises(ValueError, match="pack|tree"):
            build.native_materials(recipe, ctx, offline=True, store=store)
        assert not (ctx / "native-materials/sources").exists()
        return
    _, result = build.native_materials(recipe, ctx, offline=True, store=store)
    assert result["sources"][0]["commit"] == revision
    checkout = ctx / "native-materials/sources/native-src"
    assert (checkout / "entry.py").read_bytes() == b"# upstream\n"
    assert not (checkout / "dataset.h5").exists()
    assert build.git(checkout, "rev-parse", "HEAD") == revision
    assert not build.git(checkout, "status", "--porcelain", "--untracked-files=no")
    assert not build.git(checkout, "remote")
    assert store.repository("native-src", revision) == store.repository("native-src", revision)


def test_explicit_checkout_fills_only_missing_packs_and_must_be_the_root(tmp_path):
    _, info = sparse_pack(tmp_path)
    checkout = tmp_path / "upstream"
    store = MaterialCatalog(*catalog(tmp_path), tmp_path)
    selected = build.source_repository("upstream", info["version"], tmp_path, store)
    assert selected == checkout
    assert store.receipt()["sources"] == [
        {"checkout": "upstream", "commit": info["version"], "origin": "directory"}
    ]
    (checkout / "nested").mkdir()
    with pytest.raises(ValueError, match="repository root"):
        build.source_repository("nested", info["version"], checkout, store)
    (tmp_path / "alias").symlink_to(checkout)
    with pytest.raises(ValueError, match="indirect"):
        build.source_repository("alias", info["version"], tmp_path, store)


def test_catalog_source_cannot_be_redirected_or_masked_by_the_host(tmp_path, monkeypatch):
    pack, info = sparse_pack(tmp_path)
    catalog_args = catalog(tmp_path, (pack, info))
    store = MaterialCatalog(*catalog_args, tmp_path)
    sha = info["version"]
    checkout = tmp_path / "upstream"
    checkout.rename(tmp_path / "native-src")
    mock_index = tmp_path / "unrelated"
    mock_index.write_bytes(b"unrelated")
    for variable in ("GIT_INDEX_FILE", "GIT_DIR", "GIT_WORK_TREE", "GIT_OBJECT_DIRECTORY", "GIT_CONFIG_GLOBAL"):
        monkeypatch.setenv(variable, str(mock_index))
    repo = build.source_repository("native-src", sha, tmp_path, store)
    work = tmp_path / "checkout"
    build.sparse_source(repo, sha, ["entry.py"], work)
    assert mock_index.read_bytes() == b"unrelated"
    assert build.git(work, "rev-parse", "HEAD") == sha
    assert store.receipt()["sources"] == [{"checkout": "native-src", "commit": sha, "origin": "git-pack"}]
    store.blob(sha256(pack).hexdigest()).write_bytes(b"z" * len(pack))
    with pytest.raises(ValueError, match="Git pack differs"):
        build.source_repository("native-src", sha, tmp_path, MaterialCatalog(*catalog_args, tmp_path))


@pytest.mark.parametrize("kind", ["source", "wheel"])
def test_sealed_source_preflight_and_wheel_restaging_without_execution(tmp_path, monkeypatch, capsys, kind):
    from scripts.dev import prepare_mimicgen_sdists as prep

    spec = prep.registered("libero-replay")
    row = spec["sdists"][0]
    data = b"sealed"
    checksum = sha256(data).hexdigest()
    row.update(source_sha256=checksum, source_bytes=len(data), wheel_sha256=checksum)
    monkeypatch.setattr(prep, "registered", lambda recipe: {**spec, "sdists": [row]})
    monkeypatch.setattr(prep, "urlopen", lambda *a, **kw: pytest.fail("network access"))
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("unexpected external command"))
    manifest, digest = catalog(tmp_path, (data, {"kind": "sdist" if kind == "source" else "wheel",
                                                "filename": row[kind]}))
    args = ["prepare", "--recipe", "libero-replay", "--material-catalog", str(manifest),
            "--catalog-sha256", digest, "--output", str(tmp_path / "wheelhouse")]
    monkeypatch.setattr(sys, "argv", [*args, "--check-materials"])
    assert prep.main() == (2 if kind == "source" else 0)
    report = json.loads(capsys.readouterr().out)
    assert len(report["missing_build_wheels"]) == (3 if kind == "source" else 0)
    assert report["catalog"] == {"objects": [checksum], "sha256": digest}
    assert report["inputs"][0]["verified"] == ("source" if kind == "source" else "catalog-wheel")
    assert not (tmp_path / "wheelhouse").exists()
    blob = MaterialCatalog(manifest, digest, None).blob(checksum)
    if kind == "wheel":
        monkeypatch.setattr(sys, "argv", [*args, "--python", "target", "--uv", "uv", "--uv-cache", "cache"])
        assert prep.main() == 0
        output = tmp_path / "wheelhouse" / row[kind]
        assert output.read_bytes() == data and not output.samefile(blob)
    blob.write_bytes(b"broken")
    monkeypatch.setattr(sys, "argv", [*args[:-2], "--check-materials"])
    with pytest.raises(SystemExit):
        prep.main()


def test_reject_unlocked_unsafe_or_provisional_source_archives(tmp_path):
    raw, checksum = catalog(tmp_path, (b"x", {"kind": "sdist", "filename": "sample-1.tar.gz", "state": "missing"}))
    assert MaterialCatalog(raw, checksum, None).sdists == {}
    doc = json.loads(raw.read_bytes())
    for update in ({"expected_sha256": "0" * 64}, {"filename": "../sample-1.tar.gz"}):
        item = dict(doc["items"]["0"], state="cached", **update)
        raw.write_text(json.dumps({**doc, "items": {"0": item}}))
        with pytest.raises(ValueError):
            MaterialCatalog(raw, sha256(raw.read_bytes()).hexdigest(), None)


def test_build_wheel_pins_skip_candidates_and_detect_changed_catalog_bytes(tmp_path, monkeypatch):
    from scripts.dev import prepare_mimicgen_sdists as prep

    manifest, digest = catalog(tmp_path, wheel("wheel", b"first"), wheel("packaging", b"held", state="candidate"))
    lock = tmp_path / "native-builder.lock.txt"
    lock.write_text(pin("wheel", b"first") + "\n" + pin("packaging", b"held"))
    monkeypatch.setattr(prep, "BACKEND_LOCK", lock)
    spec = {"build_constraints": {"wheel": "1.0", "packaging": "1.0"}}
    store = MaterialCatalog(manifest, digest, None)
    files = prep.backend_inputs(spec, tmp_path, store)
    held = "packaging-1.0-py3-none-any.whl"
    assert files[held][0] is None
    (tmp_path / held).write_bytes(b"held")
    assert prep.backend_inputs(spec, tmp_path, store)[held][0] == tmp_path / held
    path, _ = files["wheel-1.0-py3-none-any.whl"]
    path.write_bytes(b"other")
    (tmp_path / "wheel-1.0-py3-none-any.whl").write_bytes(b"first")
    with pytest.raises(ValueError, match="different bytes"):
        prep.backend_inputs(spec, tmp_path, store)
