"""Use real Git locks and the regular build reader. No external packages or Docker."""
import base64
from hashlib import sha256, sha512
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

import pytest

from scripts.dev import build_capability_image as build, ingest_image_materials as intake, plan_image_updates as plan
from scripts.dev.image_materials import MaterialCatalog


def wheel_bytes(tag="py3-none-any", body=b"sample"):
    with BytesIO() as data:
        with ZipFile(data, "w") as out:
            out.writestr("demo-1.0.dist-info/WHEEL", "Wheel-Version: 1.0\nTag: " + tag + "\n")
            out.writestr("demo.py", body)
        return data.getvalue()


WHEEL = "demo-1.0-py3-none-any.whl"
NPM = b"web fixture"
DEB = b"debian fixture"


@pytest.fixture
def batch(tmp_path):
    repo = tmp_path / "code"
    repo.mkdir()
    incoming = tmp_path / "input"
    incoming.mkdir()
    base = tmp_path / "store/manifests/before/catalog.json"
    base.parent.mkdir(parents=True)
    base.write_text(json.dumps({"schema": "sim-local.materials-catalog.v1", "batch": "before", "objects": {},
                                "items": {"pending": {"state": "candidate", "kind": "wheel"}}}))
    checksum = sha256(base.read_bytes()).hexdigest()

    def write(name, body):
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body if isinstance(body, str) else json.dumps(body))

    packages = {"schema": "sim-platform-debian-packages.v1",
                "packages": [{"name": "libexample", "version": "1", "size": len(DEB),
                              "url": "https://deb.debian.org/pool/libexample.deb", "sha256": sha256(DEB).hexdigest()}]}
    write("config/runtime-specs/capture-mujoco/system.json", packages)
    write(plan.CAPTURE, {"system_packages": {"lock": "system.json",
                                              "lock_sha256": sha256(json.dumps(packages).encode()).hexdigest()}})
    catalog = json.loads((build.ROOT / plan.CATALOG).read_bytes())
    # Keep a genuinely unregistered build recipe in this fixture as production roles graduate.
    catalog["bench-pending"] = {"dockerfile": plan.IMAGES + "Dockerfile.native", "target": "pending"}
    write(plan.CATALOG, catalog)
    data = wheel_bytes()
    other = wheel_bytes("cp310-cp310-win_amd64")
    line = "demo==1.0 --hash=sha256:" + sha256(data).hexdigest() + " --hash=sha256:" + sha256(other).hexdigest()
    write(plan.LOCKS + "local.lock.txt", "\n".join([line, "extra==1.0 --hash=sha256:" + "1" * 64,
                                                     "dev==1.0 --hash=sha256:" + "2" * 64]) + "\n")
    write(plan.LOCKS + "platform-roles.json", {"runtime": ["demo"], "resource": ["extra"], "development": ["dev"]})
    integrity = "sha512-" + base64.b64encode(sha512(NPM).digest()).decode()
    types = "sha512-" + base64.b64encode(sha512(b"declarations").digest()).decode()
    write("apps/web/package-lock.json", {"packages": {
        "node_modules/pkg": {"version": "1.0", "integrity": integrity,
                             "resolved": "https://registry.npmjs.org/pkg/-/pkg-1.0.tgz"},
        "node_modules/@types/pkg": {"version": "1.0", "integrity": types,
                                    "resolved": "https://registry.npmjs.org/@types/pkg/-/pkg-1.0.tgz"},
    }})

    def git(*args):
        return subprocess.check_output(["git", "-C", repo, *args], env=build.local_git_env()).decode().strip()

    git("init", "--quiet", "--template=")
    git("add", ".")
    git("-c", "user.email=test@example.invalid", "-c", "user.name=fixture", "commit", "-qm", "fixture")
    head = git("rev-parse", "HEAD")

    def run(roles=("web", "worker-resource"), reserve=0, digest=checksum, manifest=base):
        return intake.ingest(repo, head, roles, manifest, digest, incoming, reserve)

    return run, repo, incoming, base, checksum, data, other


def test_immutable_local_intake_and_readback(batch, tmp_path):
    run, repo, incoming, base, checksum, data, _ = batch
    (incoming / WHEEL).write_bytes(data)
    # Two upstream URLs end with pkg-1.0.tgz. Neither package may overwrite the other.
    for data_file in (NPM, b"declarations"):
        (incoming / (sha512(data_file).hexdigest() + ".tgz")).write_bytes(data_file)
    (incoming / "libexample.deb").write_bytes(DEB)
    first = run()
    receipt = run()
    assert first == dict(receipt, new_blob_bytes=len(NPM) + len(b"declarations") + len(DEB) + len(data))
    assert receipt["new_blob_bytes"] == 0 and receipt["inputs"] == 4
    manifest = base.parent.parent / first["batch"] / "catalog.json"
    assert str(tmp_path) not in manifest.read_text() and "pending" not in manifest.read_text()
    old = MaterialCatalog(base, checksum, None)
    assert not old.wheels and not old.npm and not old.debs
    store = MaterialCatalog(manifest, receipt["catalog_sha256"], None)
    assert store.blob(sha256(data).hexdigest()).stat().st_ino != (incoming / WHEEL).stat().st_ino
    (incoming / WHEEL).write_bytes(b"changed after publication")
    target = tmp_path / "wheels"
    target.mkdir()
    lines = build.platform_requirements(repo / plan.LOCKS, "cpu-data")["runtime"]
    assert build.stage_wheels(None, lines, target, linux_python="3.10", store=store) == {WHEEL: sha256(data).hexdigest()}
    assert (target / WHEEL).read_bytes() == data
    assert build.web_packages(repo, None, offline=True, store=store) == sorted(
        sha512(payload).hexdigest() for payload in (NPM, b"declarations"))
    assert build.debian_packages(repo / Path(plan.CAPTURE).parent, None, offline=True, store=store) == [sha256(DEB).hexdigest()]
    assert all(store.blob(d).stat().st_mode & 0o222 == 0 for d in store.receipt()["objects"])


def test_partial_batches_use_git_and_preserve_the_first_release(batch):
    run, repo, incoming, base, checksum, data, _ = batch
    (repo / plan.LOCKS / "local.lock.txt").write_bytes(b"uncommitted")
    (incoming / WHEEL).write_bytes(data)
    first = run(["worker-data"])
    saved = base.parent.parent / first["batch"] / "catalog.json"
    (incoming / WHEEL).unlink()
    (incoming / "pkg.tgz").write_bytes(NPM)
    second = run(["web"], manifest=saved, digest=first["catalog_sha256"])
    later = base.parent.parent / second["batch"] / "catalog.json"
    current = MaterialCatalog(later, second["catalog_sha256"], None)
    assert current.wheels == {WHEEL: sha256(data).hexdigest()} and current.npm
    assert not MaterialCatalog(saved, first["catalog_sha256"], None).npm
    assert second["parent_sha256"] == first["catalog_sha256"]
    assert sha256(base.read_bytes()).hexdigest() == checksum


@pytest.mark.parametrize("fault", ["wrong", "renamed", "abi", "foreign", "deb", "npm", "duplicate", "link",
                                   "nested", "empty", "held", "reserve", "checksum", "unsupported"])
def test_batch_failure_does_not_publish_partial_catalog(batch, fault):
    run, _, incoming, base, _, data, other = batch
    args = {}
    if fault != "empty":
        (incoming / WHEEL).write_bytes(data)
    if fault == "wrong":
        (incoming / WHEEL).write_bytes(b"wrong bytes")
    elif fault == "renamed":
        (incoming / WHEEL).write_bytes(other)
    elif fault == "abi":
        (incoming / WHEEL.replace("py3-none-any", "cp311-cp311-linux_x86_64")).write_bytes(data)
    elif fault == "foreign":
        args["roles"] = ["web"]
    elif fault in {"deb", "npm"}:
        (incoming / ("z.deb" if fault == "deb" else "z.tgz")).write_bytes(b"bad")
    elif fault == "duplicate":
        for name in ("x.tgz", "y.tgz"):
            (incoming / name).write_bytes(NPM)
    elif fault == "link":
        (incoming / "z.tgz").symlink_to(incoming / WHEEL)
    elif fault == "nested":
        (incoming / "z").mkdir()
    elif fault == "held":
        args["roles"] = ["bench-pending"]
    elif fault == "reserve":
        args["reserve"] = 1 << 90
    elif fault == "checksum":
        args["digest"] = "a" * 64
    elif fault == "unsupported":
        (incoming / "z.zip").write_bytes(b"other")
    with pytest.raises(ValueError):
        run(**args)
    assert list(base.parent.parent.glob("*/catalog.json")) == [base]
    assert not list(base.parents[2].glob(".incoming-*")) and not (base.parents[2] / "blobs").exists()


@pytest.mark.parametrize("fault", ["corrupt", "symlink", "wrong-type", "manifest"])
def test_never_replace_existing_files(batch, tmp_path, fault):
    run, _, incoming, base, _, data, _ = batch
    (incoming / WHEEL).write_bytes(data)
    h = sha256(data).hexdigest()
    target = base.parents[2] / "blobs/sha256" / h[:2] / h
    target.parent.mkdir(parents=True)
    if fault == "symlink":
        other = tmp_path / "outer"
        other.write_bytes(data)
        target.symlink_to(other)
    elif fault == "wrong-type":
        target.mkdir()
    elif fault == "manifest":
        receipt = run()
        target = base.parent.parent / receipt["batch"] / "catalog.json"
        target.chmod(0o600)
        target.write_bytes(b"existing")
    else:
        target.write_bytes(b"0" * len(data))
    with pytest.raises(ValueError):
        run()
    if fault == "manifest":
        assert target.read_bytes() == b"existing"
    else:
        assert list(base.parent.parent.glob("*/catalog.json")) == [base]


def test_source_and_backend_inputs_are_bound_to_the_requested_commit(batch, monkeypatch):
    _, _, _, base, checksum, _, _ = batch
    head = "a" * 40
    def git(root, *args):
        if args[0] == "rev-parse":
            return head.encode()
        assert args[:2] == ("cat-file", "blob") and args[2].startswith(head + ":")
        return (build.ROOT / args[2].partition(":")[2]).read_bytes()
    monkeypatch.setattr(plan, "git", git)
    store = MaterialCatalog(base, checksum, None)
    _, pins = intake.locked_inputs(build.ROOT, head, ["replay-libero-cpu"], store, set())
    spec = intake.sources.registered("libero-replay")
    assert {d for (k, d) in pins if k == "sdist"} == {r["source_sha256"] for r in spec["sdists"]}
    for name, digest in intake.sources.backend_pins(spec, intake.sources.BACKEND_LOCK.read_bytes()).values():
        assert name in pins[("wheel", digest)][0]
    row = spec["sdists"][0]
    assert pins["sdist", row["source_sha256"]] == (row["source"], row["source_bytes"])


def test_cli_rejects_unknown_batch_before_creating_files(batch, monkeypatch):
    _, repo, incoming, base, checksum, _, _ = batch
    monkeypatch.setattr(build, "ROOT", repo)
    monkeypatch.setattr(sys, "argv", ["intake", "--role", "absent", "--material-catalog", str(base),
                                     "--catalog-sha256", checksum, "--min-free-bytes", "0", "--incoming", str(incoming)])
    (incoming / "pkg.tgz").write_bytes(NPM)
    with pytest.raises(SystemExit) as error:
        intake.main()
    assert error.value.code == 2
    assert list(base.parent.parent.glob("*/catalog.json")) == [base]


def test_archive_replaced_after_capacity_check(batch, monkeypatch):
    run, _, incoming, base, _, data, _ = batch
    target = incoming / WHEEL
    target.write_bytes(data)
    locked = intake.locked_inputs

    def swap(*args):
        pins = locked(*args)
        copy = incoming / "replacement"
        copy.write_bytes(data)
        copy.replace(target)
        return pins

    monkeypatch.setattr(intake, "locked_inputs", swap)
    with pytest.raises(ValueError, match="capacity check"):
        run()
    assert list(base.parent.parent.glob("*/catalog.json")) == [base]


def test_cli_prints_a_reusable_catalog_digest_without_local_paths(batch, monkeypatch, capsys):
    _, repo, incoming, base, checksum, data, _ = batch
    monkeypatch.setattr(build, "ROOT", repo)
    (incoming / WHEEL).write_bytes(data)
    monkeypatch.setattr(sys, "argv", ["intake", "--role", "worker-data", "--material-catalog", str(base),
                                     "--catalog-sha256", checksum, "--min-free-bytes", "0", "--incoming", str(incoming)])
    intake.main()
    text = capsys.readouterr().out
    assert str(repo.parent) not in text
    receipt = json.loads(text)
    path = base.parent.parent / receipt["batch"] / "catalog.json"
    assert MaterialCatalog(path, receipt["catalog_sha256"], None).wheels == {WHEEL: sha256(data).hexdigest()}


def test_partial_source_arrival_and_backend_readback(tmp_path, monkeypatch):
    release = b"source bytes"
    backend = wheel_bytes()
    checksum = sha256(release).hexdigest()
    whl_digest = sha256(backend).hexdigest()
    spec = intake.sources.registered("libero-replay")
    source = spec["sdists"][0]
    source.update(source_bytes=len(release), source_sha256=checksum)
    spec["build_constraints"] = {"demo": "1.0"}
    approved = {
        "config/runtime-specs/libero/generation-build-sdists.json": json.dumps(spec).encode(),
        "config/requirements/native-builder.lock.txt": f"demo==1.0 --hash=sha256:{whl_digest}\n".encode(),
    }

    def git(root, *args):
        if args[0] == "rev-parse":
            return b"f" * 40
        name = args[2].partition(":")[2]
        return approved[name] if name in approved else (root / name).read_bytes()

    monkeypatch.setattr(plan, "git", git)
    incoming = tmp_path / "intake"
    incoming.mkdir()
    (incoming / WHEEL).write_bytes(backend)
    (incoming / source["source"]).write_bytes(release)
    base = tmp_path / "store/manifests/empty/catalog.json"
    base.parent.mkdir(parents=True)
    base.write_text(json.dumps({"schema": "sim-local.materials-catalog.v1", "batch": "empty", "objects": {}, "items": {}}))
    digest = sha256(base.read_bytes()).hexdigest()
    receipt = intake.ingest(build.ROOT, "HEAD", ["replay-libero-cpu"], base, digest, incoming, 0)
    store = MaterialCatalog(base.parent.parent / receipt["batch"] / "catalog.json", receipt["catalog_sha256"], None)
    assert intake.sources.resolve(source, None, None, store) == ("source", release)
    assert store.wheels[WHEEL] == whl_digest
    assert intake.sources.resolve(spec["sdists"][1], None, None, store) == ("missing", None)


@pytest.mark.parametrize("tag,valid", [("local", False), ("", False), ("1", True), ("2rev", True)])
def test_numeric_wheel_build_tag_required(batch, tag, valid):
    run, _, incoming, base, _, data, _ = batch
    filename = WHEEL.replace("-py3", "-" + tag + "-py3")
    (incoming / filename).write_bytes(data)
    if not valid:
        with pytest.raises(ValueError, match="wheel build tag"):
            run()
        return
    receipt = run()
    path = base.parent.parent / receipt["batch"] / "catalog.json"
    store = MaterialCatalog(path, receipt["catalog_sha256"], None)
    assert store.wheels == {filename: sha256(data).hexdigest()}


def test_same_filename_revision_needs_explicit_prior_digest_and_new_lock(batch):
    run, repo, incoming, base, _, data, _ = batch
    old = sha256(data).hexdigest()
    (incoming / WHEEL).write_bytes(data)
    first = run()
    saved = base.parent.parent / first["batch"] / "catalog.json"
    replacement = wheel_bytes(body=b"new content")
    current = sha256(replacement).hexdigest()
    (incoming / WHEEL).write_bytes(replacement)

    def advance(*selected):
        return intake.ingest(repo, "HEAD", ["worker-data"], saved, first["catalog_sha256"], incoming, 0,
                             supersede=selected)

    with pytest.raises(ValueError, match="selected roles"):
        advance(old)
    lock = repo / plan.LOCKS / "local.lock.txt"
    lock.write_text(lock.read_text().replace(old, current))
    subprocess.run(["git", "-C", repo, "-c", "user.email=test@example.invalid", "-c", "user.name=fixture",
                    "commit", "-qam", "new lock"], check=True, env=build.local_git_env())
    with pytest.raises(ValueError, match="another digest"):
        advance()
    with pytest.raises(ValueError, match="another digest"):
        advance("f" * 64)
    with pytest.raises(ValueError, match="Superseded digest"):
        advance(old, "a" * 64)
    second = advance(old)
    later = base.parent.parent / second["batch"] / "catalog.json"
    assert second["superseded"] == [old]
    prior = MaterialCatalog(saved, first["catalog_sha256"], None)
    updated = MaterialCatalog(later, second["catalog_sha256"], None)
    assert updated.wheels[WHEEL] == current and updated.blob(current).read_bytes() == replacement
    assert prior.wheels[WHEEL] == old and prior.blob(old).read_bytes() == data


def commit_source(repo, *names):
    def git(*args):
        return subprocess.check_output(["git", "-C", repo, *args], env=build.local_git_env()).decode().strip()

    if not (repo / ".git").is_dir():
        git("init", "--quiet", "--template=")
    git("add", "--", *names)
    git("-c", "user.name=fixture", "-c", "user.email=test@example.invalid", "commit", "-qm", "source identity")
    return git("rev-parse", "HEAD")


def auxiliary_inputs(repo, entries):
    descriptor = repo / json.loads((repo / plan.CATALOG).read_bytes())["bench-maniskill"]["materials"]
    descriptor.parent.mkdir(parents=True, exist_ok=True)
    descriptor.write_text(json.dumps({"sources": [], "runtimes": [], "base_image": "image@sha256:" + "1" * 64,
                                      "build_inputs": entries}))
    return commit_source(repo, "config")


def test_locked_build_inputs_survive_other_roles_and_deduplicate_reimport(batch, tmp_path):
    from scripts.dev import offline_staging

    _, repo, incoming, base, checksum, wheel, _ = batch
    data = {"repack.tar.gz": b"source", "original.json": b"{}", "gcc.tar": b"compiler", "cuda.tar.xz": b"tool"}
    rows = [{"filename": name, "sha256": sha256(raw).hexdigest(), "bytes": len(raw)} for name, raw in data.items()]
    rev = auxiliary_inputs(repo, rows)
    roles = ["bench-maniskill"]
    for name, raw in data.items():
        (incoming / name).write_bytes(raw)
    with pytest.raises(ValueError, match="does not match|Unsupported archive"):
        intake.ingest(repo, rev, ["web"], base, checksum, incoming, 0)
    first = intake.ingest(repo, rev, roles, base, checksum, incoming, 0)
    path = base.parent.parent / first["batch"] / "catalog.json"
    store = MaterialCatalog(path, first["catalog_sha256"], None)
    assert not store.sdists and not store.wheels
    assert first["inputs"] == 4 and first["new_blob_bytes"] == sum(map(len, data.values()))
    selection = plan.plan(repo, rev, initial=True, roles=roles)
    preview = plan.material_review(repo, selection, store)["requirements"]
    extra = [row for row in preview if row["kind"] == "build-input"]
    assert {row["name"] for row in extra if row["indexed"]} == set(data)
    assert not store.receipt()["objects"]
    assert build.verify_build_inputs({"build_inputs": rows}, store) == rows
    assert store.receipt() == offline_staging.expected_materials(store, extra)
    more = tmp_path / "web"
    more.mkdir()
    (more / WHEEL).write_bytes(wheel)
    second = intake.ingest(repo, rev, ["worker-resource"], path, first["catalog_sha256"], more, 0)
    after = base.parent.parent / second["batch"] / "catalog.json"
    extended = MaterialCatalog(after, second["catalog_sha256"], None)
    assert extended.build_inputs == store.build_inputs and second["new_blob_bytes"] == len(wheel)
    assert intake.ingest(repo, rev, roles, after, second["catalog_sha256"], incoming, 0)["new_blob_bytes"] == 0
    for mistake in ({"bytes": 99}, {"filename": "different.tar.gz"}, {"sha256": "a" * 64}):
        with pytest.raises(ValueError, match="Missing registered"):
            build.verify_build_inputs({"build_inputs": [dict(rows[0], **mistake)]}, store)
    # Size and pathname alone are insufficient even after another verified read.
    corrupted = tmp_path / "matching-size"
    corrupted.write_bytes(b"x" * rows[0]["bytes"])
    corrupted.replace(store.blob(rows[0]["sha256"]))
    with pytest.raises(ValueError, match="digest mismatch"):
        build.verify_build_inputs({"build_inputs": rows}, store)


@pytest.mark.parametrize("fault", ["duplicate", "digest", "path", "bool", "field", "wheel", "empty"])
def test_build_inputs_reject_ambiguous_or_invalid_entries(fault):
    row = {"filename": "sample.tar", "sha256": "0" * 64, "bytes": 1}
    variants = {
        "duplicate": [row, dict(row, sha256="1" * 64)], "digest": [row, dict(row, filename="copy.tar")],
        "path": [dict(row, filename="../input.json")], "bool": [dict(row, bytes=True)],
        "field": [dict(row, other="extra")], "wheel": [dict(row, filename=WHEEL)], "empty": [],
    }
    with pytest.raises(ValueError, match="build input"):
        build.locked_build_inputs({"build_inputs": variants[fault]})


@pytest.mark.parametrize("fault", ["payload", "name", "size"])
def test_only_the_committed_build_bundle_can_be_ingested(batch, fault):
    _, repo, incoming, base, checksum, *_ = batch
    pin = {"filename": "repack.tar.gz", "sha256": sha256(b"data").hexdigest(), "bytes": 5 if fault == "size" else 4}
    rev = auxiliary_inputs(repo, [pin])
    name = "unrelated.tar.gz" if fault == "name" else pin["filename"]
    (incoming / name).write_bytes(b"fake" if fault == "payload" else b"data")
    with pytest.raises(ValueError, match="does not match"):
        intake.ingest(repo, rev, ["bench-maniskill"], base, checksum, incoming, 0)
    assert {p.name for p in base.parent.parent.iterdir()} == {"before"}


def native_inputs(repo, upstream, revision, *, paths=None, digest=None, nested=None):
    images = json.loads((repo / plan.CATALOG).read_bytes())
    recipe = repo / images["bench-maniskill"]["materials"]
    recipe.parent.mkdir(parents=True, exist_ok=True)
    files = paths or ["policy.py"]
    catalog = repo / "config/evaluation-protocols/pinned.json"
    catalog.parent.mkdir(parents=True, exist_ok=True)
    selected = [{"path": f, "sha256": digest or sha256((upstream / f).read_bytes()).hexdigest()} for f in files]
    catalog.write_text(json.dumps({"sources": [{"id": "test", "repository": "https://example.invalid/policy",
                                                "revision": revision, "files": selected}]}))
    sources = [{"name": "policy", "family": "test", "checkout": "upstream", "protocol": "pinned", "paths": files}]
    if nested:
        record = repo / "config/runtime-specs/test/source.json"
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(json.dumps({"submodules": {"native": {"revision": nested}}}))
        sources.append({"name": "child", "family": "test", "checkout": "upstream/child", "component": "native",
                        "destination": "policy/child", "paths": ["entry.py"]})
    recipe.write_text(json.dumps({"sources": sources, "runtimes": [], "base_image": "image@sha256:" + "1" * 64}))
    return commit_source(repo, "config")


def test_git_intake_packs_only_selected_committed_code_and_registered_gitlinks(batch, tmp_path):
    _, repo, checkouts, prior, checksum, *_ = batch
    root = checkouts / "upstream"
    nested = root / "child"
    nested.mkdir(parents=True)
    (nested / "entry.py").write_text("code")
    sub = commit_source(nested, "entry.py")
    (root / "policy.py").write_text("original")
    (root / "unselected.bin").write_bytes(b"model")
    commit_source(root, "policy.py", "unselected.bin")
    build.git(root, "update-index", "--add", "--cacheinfo", "160000," + sub + ",child")
    (root / "about").write_text("docs")
    revision = commit_source(root, "about")
    head = native_inputs(repo, root, revision, nested=sub)
    (root / "policy.py").write_text("worktree edit")
    roles = ["bench-maniskill", "policy-maniskill-torch"]

    def insert(base, pin):
        return intake.ingest_sources(repo, head, roles, base, pin, checkouts, 0)

    first = insert(prior, checksum)
    assert first["inputs"] == 2 and first["new_blob_bytes"] > 0
    assert insert(prior, checksum) == {**first, "new_blob_bytes": 0}
    manifest = prior.parent.parent / first["batch"] / "catalog.json"
    assert str(tmp_path) not in manifest.read_text()
    store = MaterialCatalog(manifest, first["catalog_sha256"], tmp_path)
    assert set(store.packs) == {("upstream", revision), ("upstream/child", sub)}
    bare = store.repository("upstream", revision)
    assert build.git(bare, "show", "HEAD:policy.py") == "original"
    assert build.git(bare, "rev-list", "--count", "HEAD") == "1"
    assert build.git(store.repository("upstream/child", sub), "show", "HEAD:entry.py") == "code"
    unselected = build.git(root, "rev-parse", revision + ":unselected.bin")
    assert unselected not in build.git(bare, "cat-file", "--batch-all-objects", "--batch-check=%(objectname)").splitlines()
    assert (root / "policy.py").read_text() == "worktree edit"
    root.rename(tmp_path / "unavailable")
    assert insert(manifest, first["catalog_sha256"])["new_blob_bytes"] == 0
    assert not MaterialCatalog(prior, checksum, None).packs


@pytest.mark.parametrize(("failure", "reason"), [
    ("digest", "evaluation protocol"), ("capacity", "Insufficient capacity"), ("wrong-gitlink", "gitlink"),
    ("pointer", "Git LFS pointer"), ("weights.hdf5", "datasets"), ("dataset.tar.gz", "datasets"),
    ("non-native", "native image recipes"), ("alias", "indirect native repository"),
])
def test_git_intake_rejects_unverified_source_before_publishing(batch, tmp_path, monkeypatch, failure, reason):
    _, repo, checkouts, prior, checksum, *_ = batch
    root = checkouts / "upstream"
    root.mkdir()
    selected = failure if reason == "datasets" else "policy.py"
    (root / selected).write_text("version https://git-lfs.github.com/spec/v1\n" if failure == "pointer" else "original")
    revision = commit_source(root, selected)
    pin = "0" * 64 if failure == "digest" else None
    bad = None
    if failure == "wrong-gitlink":
        child = root / "child"
        child.mkdir()
        (child / "entry.py").write_text("code")
        bad = commit_source(child, "entry.py")
    if failure == "capacity":
        from types import SimpleNamespace
        monkeypatch.setattr(intake.shutil, "disk_usage", lambda _: SimpleNamespace(free=65536))
    head = native_inputs(repo, root, revision, digest=pin, paths=[selected], nested=bad)
    if failure == "alias":
        new = root.rename(tmp_path / "moved")
        root.symlink_to(new, target_is_directory=True)
    role = "control" if failure == "non-native" else "bench-maniskill"
    with pytest.raises(ValueError, match=reason):
        intake.ingest_sources(repo, head, [role], prior, checksum, checkouts, 0)
    assert list(prior.parent.parent.iterdir()) == [prior.parent]
    assert not (prior.parents[2] / "blobs").exists()
    assert not list(prior.parents[2].glob(".incoming-*"))
