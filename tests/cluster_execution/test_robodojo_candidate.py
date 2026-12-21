"""RoboDojo software assembly, isolated profile exceptions and worker build boundaries."""

from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from config.kubernetes.images import native_robodojo as image
from scripts.dev import robodojo_candidate as candidate


BENCH, POLICY = candidate.BENCH, candidate.POLICY


def read(path):
    return (candidate.build.ROOT / path).read_bytes()


def test_bench_binds_the_external_revision_before_the_read_only_mount(tmp_path):
    from local_platform.robodojo.contracts import ASSET_REVISION
    from local_platform.robodojo.native import invocation

    root = tmp_path / "image"
    source = root / ".runtimes/sources/robodojo-source"
    source.mkdir(parents=True)
    spec = root / "config/runtime-specs/robodojo/asset-source.json"
    spec.parent.mkdir(parents=True)
    spec.write_bytes(read("config/runtime-specs/robodojo/asset-source.json"))
    image.bind_assets(root)
    link = source / "Assets"
    assert link.is_symlink() and not link.readlink().is_absolute() and not link.exists()
    assert not (root / ".runtimes/assets").exists()
    project = root.rename(tmp_path / "mounted")
    output = project / ".local-data/run"
    args = dict(task="stack_bowls", seed=0, run_id="one", policy_port=6010)
    with pytest.raises(FileNotFoundError):
        invocation(project, output, **args)
    assets = project / ".runtimes/assets/robodojo" / ASSET_REVISION / "Assets"
    assets.mkdir(parents=True)
    result = invocation(project, output, **args)
    assert (Path(result["source"]) / "Assets").resolve(strict=True) == assets
    assert not output.exists() and not list(assets.iterdir())


def test_bench_cannot_replace_assets_or_accept_a_different_pin(tmp_path):
    source = tmp_path / ".runtimes/sources/robodojo-source"
    source.mkdir(parents=True)
    spec = tmp_path / "config/runtime-specs/robodojo/asset-source.json"
    spec.parent.mkdir(parents=True)
    spec.write_text(json.dumps({"revision": "0" * 40}))
    link = source / "Assets"
    with pytest.raises(ValueError, match="revision"):
        image.bind_assets(tmp_path)
    assert not link.is_symlink()
    spec.write_bytes(read("config/runtime-specs/robodojo/asset-source.json"))
    link.symlink_to("../unregistered")
    with pytest.raises(FileExistsError):
        image.bind_assets(tmp_path)
    assert str(link.readlink()) == "../unregistered"


@pytest.mark.parametrize("role,count", [(BENCH, 295), (POLICY, 184)])
def test_registered_products_fill_exactly_the_remaining_slots(role, count):
    python, _, versions, pins, sources, missing = candidate.wheels.candidates(role, read)
    products = json.loads(read(candidate.PRODUCTS[role]))["products"]
    assert not missing and python == "3.11" and versions.keys() == sources.keys() | pins.keys()
    assert products.keys() == sources.keys()
    assert all(row["source_sha256"] == sources[name]["sha256"] for name, row in products.items())
    pins.update({k: v["sha256"] for k, v in products.items()})
    assert len(candidate.locked_lines(versions, pins).splitlines()) == count
    if role == BENCH:
        antlr = json.loads(read("config/runtime-specs/libero/image-inputs/evaluation-products.lock.json"))
        assert pins["antlr4-python3-runtime"] == antlr["wheels"]["antlr4-python3-runtime"]["sha256"]
    entry = json.loads(read(candidate.updates.CATALOG))[role]
    assert entry["dockerfile"] == candidate.updates.IMAGES + "Dockerfile.native"
    assert entry["target"] == candidate.TARGETS[role]
    recipe = json.loads(read(entry["materials"]))
    runtime, = recipe["runtimes"]
    assert recipe["sources"] == candidate.dojo.selection(read, role)
    assert runtime["name"] == candidate.wheels.PROFILES[role]
    assert read(candidate.updates.native_lock_path(entry["materials"], runtime)) == candidate.locked_lines(versions, pins)


@pytest.mark.parametrize("key", ["system_packages", "base_image", "sources_sha256", "dependency_profile_sha256"])
def test_review_rejects_base_or_contract_drift(key):
    doc = json.loads(read(candidate.SPEC))
    actual = candidate.recipe(read)
    assert actual["runtime_python_image"] == doc["runtime_python_image"]
    doc[key] = doc["runtime_python_image"]
    with pytest.raises(ValueError):
        candidate.recipe(lambda name: json.dumps(doc).encode() if name == candidate.SPEC else read(name))


@pytest.mark.parametrize("fault", ["ok", "role", "source", "extra", "alias", "size", "altered", "missing", "shadow"])
def test_product_must_match_original_and_built_bytes(tmp_path, monkeypatch, fault):
    directory = tmp_path / "batch"
    directory.mkdir()
    name, data = "tree", b"wheel"
    path = directory / "tree-0.2.4-py3-none-any.whl"
    path.write_bytes(data)
    origin = tmp_path / "Tree-0.2.4.tar.gz"
    origin.write_bytes(b"source")
    pin = sha256(origin.read_bytes()).hexdigest()
    archives = {name: dict(filename=origin.name, version="0.2.4", bytes=6, sha256=pin)}
    row = dict(filename=path.name, bytes=len(data), sha256=sha256(data).hexdigest(),
               source_sha256=pin if fault != "source" else "0" * 64)
    lock = dict(role=POLICY if fault != "role" else BENCH, schema="sim-platform-robodojo-products.v1",
                products={name: row}, sdist_review_sha256="a" * 64)
    if fault == "extra":
        (directory / "unknown").touch()
    if fault == "alias":
        path.rename(tmp_path / "link")
        path.symlink_to(tmp_path / "link")
    if fault == "size":
        path.write_bytes(b"wheels")
    if fault == "altered":
        path.write_bytes(b"other")
    catalog = SimpleNamespace(sdists={} if fault == "missing" else {origin.name: pin}, blob=lambda _: origin,
                              wheels={path.name: "0" * 64} if fault == "shadow" else {})
    monkeypatch.setattr(candidate.sdist_products, "source_profile", lambda *a: {"wheel": path.name})
    monkeypatch.setattr(candidate.sdist_products, "product", lambda raw, *a: {"sha256": sha256(raw).hexdigest()})

    def reader(key):
        return json.dumps(lock).encode() if key == candidate.PRODUCTS[POLICY] else read(key)

    def verify():
        return candidate.product_pins(catalog, POLICY, reader, archives, directory, {name: "0.2.4"})

    if fault == "ok":
        assert verify() == {name: row}
    else:
        with pytest.raises(ValueError):
            verify()


def graph(root, role, fault):
    issuer, target, rule, selected = candidate.EXCEPTIONS[role]
    versions = {issuer: "5.1.0.0" if role == BENCH else "0.4.4", target: selected}
    if role == POLICY:
        versions.update(jax="0.5.3", fsspec="1.0")
    names, pins = {}, {}
    for name, version in versions.items():
        stem = name.replace("-", "_") + "-" + version
        file = root / (stem + "-py3-none-any.whl")
        metadata = f"Name: {name}\nVersion: {version}\n"
        if name == issuer:
            if fault != "absent":
                metadata += f"Requires-Dist: {target}{rule}\n"
            if fault == "modified":
                metadata += f"Requires-Dist: {target}>=0.1\n"
            if fault == "conflict":
                metadata += "Requires-Dist: another==1\n"
        if name in {"jax", "fsspec"}:
            key = "cuda12" if name == "jax" else "gcs"
            metadata += "Provides-Extra: " + key + "\n"
            if fault == "extra":
                metadata += f'Requires-Dist: unavailable; extra == "{key}"\n'
        with ZipFile(file, "w") as wheel:
            wheel.writestr(stem + ".dist-info/METADATA", metadata)
            wheel.writestr(stem + ".dist-info/WHEEL", "Tag: py3-none-any\n")
        pins[name] = names[file.name] = sha256(file.read_bytes()).hexdigest()
    if fault == "missing":
        names.pop(next(iter(names)))
    return names, versions, pins


@pytest.mark.parametrize("role", [BENCH, POLICY])
@pytest.mark.parametrize("fault", ["ok", "missing", "absent", "modified", "conflict"])
def test_only_recorded_profile_conflict_is_acceptable(tmp_path, role, fault):
    args = (role, read, tmp_path, *graph(tmp_path, role, fault))
    if fault == "ok":
        review = candidate.dependency_review(*args)
        assert review["base_dependency_conflicts"] == [candidate.EXCEPTIONS[role]]
        assert review["profile_review"]["exceptions"][0]["status"] == "recorded-conflict"
        if role == POLICY:
            assert review["selected_extras"] == {"jax": ["cuda12"], "fsspec": ["gcs"]}
    else:
        with pytest.raises(ValueError):
            candidate.dependency_review(*args)


def test_policy_workspace_extras_must_be_satisfied(tmp_path):
    with pytest.raises(ValueError):
        candidate.dependency_review(POLICY, read, tmp_path, *graph(tmp_path, POLICY, "extra"))


@pytest.mark.parametrize("role", [BENCH, POLICY])
@pytest.mark.parametrize("fault", ["ok", "new", "silent", "success", "profile", "drift"])
def test_raw_pip_check_and_installed_profile_must_agree(tmp_path, role, fault):
    report = candidate.dependency_review(role, read, tmp_path, *graph(tmp_path, role, "ok"))
    proof = report["profile_review"]
    row, = proof["exceptions"]
    diagnostic = ("isaacsim-kernel 5.1.0.0 has requirement fastapi==0.115.7, but you have fastapi 0.121.3.\n"
                  if role == BENCH else
                  "lerobot 0.4.4 has requirement rerun-sdk<0.27.0,>=0.24.0, but you have rerun-sdk 0.22.1.\n")
    exception = dict(package=row["package"], installed=row["selected"], requirement=row["requirement"])
    observed = dict(environment=proof["profile"], passed=True, failures=[],
                    upstream_compatibility_exceptions=[exception])
    if fault == "new":
        diagnostic += "another conflict\n"
    if fault == "silent":
        diagnostic = ""
    if fault == "profile":
        observed["failures"].append("additional failure")
    if fault == "drift":
        exception["installed"] = "1"
    if fault == "ok":
        image.check_diagnostics(1, diagnostic, proof, observed)
    else:
        with pytest.raises(ValueError):
            image.check_diagnostics(0 if fault == "success" else 1, diagnostic, proof, observed)


@pytest.mark.parametrize("role", [BENCH, POLICY])
def test_registered_targets_run_separate_unprivileged_checks(role):
    text = read("config/kubernetes/images/Dockerfile.native").decode().split("FROM native-with-python AS robodojo-tools")[1]
    text = text.split("FROM native-dependencies AS robotwin-curobo-build")[0]
    assert "OMNI_KIT_ACCEPT_EULA" not in text
    assert "prepare_robodojo_kit" not in text and "materialize_robodojo_kit" not in text
    assert all(line.startswith("RUN --network=none ") for line in text.splitlines() if line.startswith("RUN "))
    assert text.index("USER 1000:1000") < text.index("native_robodojo.py --sources")
    target = text.split("FROM robodojo-software AS " + candidate.TARGETS[role])[1].split("\nFROM ")[0]
    assert "native_robodojo.py --verify " + candidate.wheels.PROFILES[role] in target
    setup = "RUN --network=none sh config/kubernetes/images/native_worker.sh"
    if role == POLICY:
        assert target.index("USER root") < target.index(setup) < target.index("USER 1000:1000")
        assert target.index("USER 1000:1000") < target.index("native_robodojo.py --verify")
        assert "USER root" not in target.split("USER 1000:1000")[1]
    else:
        assert setup not in target
    expected = "local_platform.cluster_pod" if role == BENCH else "local_platform.cluster_execution.robodojo_peer"
    assert f'ENTRYPOINT ["python","-m","{expected}"]' in target


@pytest.mark.parametrize("role", [BENCH, POLICY])
@pytest.mark.parametrize("fault", ["ok", "missing", "origin", "checkout", "assembly", "editable", "reserve"])
def test_review_reassembles_isolated_pins_and_holds_unqualified_roles(tmp_path, role, fault, monkeypatch):
    version, _, versions, raw, sources, _ = candidate.wheels.candidates(role, read)
    products = json.loads(read(candidate.PRODUCTS[role]))["products"]
    pins = {**raw, **{k: v["sha256"] for k, v in products.items()}}
    present = {n: f"{n.replace('-', '_')}-{versions[n]}-py3-none-any.whl" for n in raw}
    worker = {f: raw[n] for n, f in present.items()}
    worker.update({r["filename"]: r["sha256"] for r in products.values()})
    assert version == "3.11"
    report = dict(present=present, missing_sha256={"foo": "digest"} if fault == "missing" else {})
    declared = candidate.dojo.selection(read, role)
    records = [candidate.build.native_source_record(s, read)[0] for s in declared]
    packs = {(s["checkout"], r["commit"]): ("pack", "tree") for s, r in zip(declared, records, strict=True)}
    origins = [dict(checkout=key, commit=rev, origin="git-pack") for key, rev in sorted(packs)]
    if fault == "origin":
        origins[0]["origin"] = "directory"
    store = SimpleNamespace(scratch=tmp_path, checksum="b" * 64, packs=packs, blob=lambda _: Path(__file__),
                            receipt=lambda: {"sources": origins})
    monkeypatch.setattr(candidate.wheels, "check", lambda *a, **k: report)
    monkeypatch.setattr(candidate, "product_pins", lambda *a: products)
    monkeypatch.setattr(candidate.shared, "archive_bases", lambda *a: {})
    root = tmp_path / "context"
    (root / candidate.updates.SPECS).mkdir(parents=True)
    monkeypatch.setattr(candidate.shared, "prepare_platform", lambda *a, **k: (root, {}))
    monkeypatch.setattr(candidate, "stage_backend", lambda *a: {})
    monkeypatch.setattr(candidate.build, "debian_packages", lambda *a, **k: 72)

    def native(file, context, **kwargs):
        assert kwargs["offline"] is True and kwargs.get("source_directory") is None
        assert kwargs["wheelhouse"] == tmp_path / "products" and kwargs["store"] == store
        doc = json.loads(file.read_bytes())
        runtime, = doc["runtimes"]
        assert runtime["name"] == candidate.wheels.PROFILES[role] and doc["sources"] == declared
        lock = (file.parent / runtime["lock"]).read_bytes()
        assert candidate.wheels.wheel_pins(lock) == (versions, pins)
        assert sha256(lock).hexdigest() == runtime["lock_sha256"]
        (context / "native-materials").mkdir()
        selected = {} if fault == "assembly" else worker
        return doc["base_image"], dict(runtimes=[dict(runtime, staged_wheels=selected)],
                                       sources=[] if fault == "checkout" else records)

    def checkout(materials, staged, reader, selected):
        assert staged == records and selected == role
        drifts = {"unknown": "version"} if fault == "editable" else {}
        return dict(policy_files=112, workspace=dict(package_pins=len(versions), editable_sources=[],
                    projects={"editable": dict(declaration_conflicts=drifts)}))

    monkeypatch.setattr(candidate.build, "native_materials", native)
    monkeypatch.setattr(candidate.dojo, "verify", checkout)
    monkeypatch.setattr(candidate, "dependency_review", lambda *a: dict(profile_review={}))
    args = (store, read, "c" * 40, 2**62 if fault == "reserve" else 0, (Path("base"), "d" * 64), 500,
            role, tmp_path / "products")
    if fault == "ok":
        reviewed = candidate.review(*args)
        assert reviewed["worker"] == worker and reviewed["source_checkouts_checked"]
        assert not any(reviewed[k] for k in ("simulator_startup_checked", "release_eligible", "built", "enrolled",
                                             "upstream_dependencies_satisfied", "editable_installation_checked"))
        assert not list((root / candidate.updates.SPECS).iterdir())
        assert json.loads((root / "native-materials/inventory.json").read_bytes())["robodojo"]["role"] == role
    else:
        with pytest.raises(ValueError):
            candidate.review(*args)


def test_unsupported_profile_and_impossible_pins_do_not_reach_staging(tmp_path):
    with pytest.raises(ValueError):
        candidate.review(None, None, "", 0, None, 0, "bench-robotwin", tmp_path)
    with pytest.raises(ValueError):
        candidate.locked_lines({"a": "1", "b": "1"}, dict(a="1" * 64, b="1" * 64))
    with pytest.raises(ValueError):
        candidate.locked_lines({"a": "1"}, {})


def test_cli_selects_only_one_role_and_releases_its_private_directory(tmp_path, monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(candidate.updates, "revision", lambda *_: "c" * 40)
    monkeypatch.setattr(candidate, "MaterialCatalog", lambda m, d, scratch: SimpleNamespace(scratch=scratch))

    def review(store, reader, commit, reserve, base, limit, role, products):
        assert base == (tmp_path / "base", "d" * 64)
        assert (role, reserve, limit, products) == (POLICY, 2048, 118, tmp_path / "products")
        assert store.scratch.parent == tmp_path and store.scratch.is_dir()
        seen.append(store.scratch)
        return dict(built=False)

    monkeypatch.setattr(candidate, "review", review)
    args = ["--material-catalog", "catalog", "--catalog-sha256", "c" * 64, "--base-inputs", str(tmp_path / "base"),
            "d" * 64, "--max-base-tar-bytes", "118", "--scratch-directory", str(tmp_path), "--scratch-free-bytes", "2048",
            "--role", POLICY]
    with pytest.raises(SystemExit):
        candidate.main(args)
    candidate.main(args + ["--robodojo-products", str(tmp_path / "products")])
    assert json.loads(capsys.readouterr().out) == dict(built=False) and len(seen) == 1 and not seen[0].exists()
