"""Inspect real declaration formats using isolated media fixtures. Never execute a wheel."""

from hashlib import sha256
import json
import stat
from types import SimpleNamespace
from zipfile import ZipFile, ZipInfo

import pytest

from scripts.dev import libero_recipe as proposal


build = proposal.materials.build
SPECS = proposal.LOCK.parents[2]
SYSTEM = SPECS / "maniskill/debian-bookworm-amd64.lock.json"
SELECTION = proposal.LOCK.with_name("sources.lock.json")
SOURCE = SPECS / "libero/source.json"


def media_fixture(path, pin, *, mode=stat.S_IFREG | 0o755, extra=False):
    data = b"simulated media binary"
    exe = ZipInfo(pin["member"])
    exe.external_attr = mode << 16
    with ZipFile(path, "w") as out:
        out.writestr(exe, data)
        out.writestr("imageio_ffmpeg-0.6.0.dist-info/WHEEL", b"Wheel-Version: 1.0\nTag: py3-none-manylinux2014_x86_64\n")
        if extra:
            out.writestr(exe.filename + "-old", b"second")
    pin.update(sha256=sha256(path.read_bytes()).hexdigest(), executable_sha256=sha256(data).hexdigest(), size=len(data))


def inputs(tmp_path, *, extra=False, mode=None):
    image = json.loads(proposal.LOCK.read_bytes())
    pin = image["media_tool"]
    wheel = tmp_path / pin["filename"]
    media_fixture(wheel, pin, extra=extra, **({} if mode is None else {"mode": mode}))
    revision = json.loads(SOURCE.read_bytes())["revision"]
    dist = tmp_path / "platform.whl"
    with ZipFile(dist, "w") as out:
        out.writestr("fastapi-1.0.dist-info/WHEEL", b"Wheel-Version: 1.0\nTag: py3-none-any\n")
    platform_pin = sha256(dist.read_bytes()).hexdigest()
    dummy = {"fastapi-1.0-py3-none-any.whl": platform_pin, "numpy-2.0-py3-none-any.whl": "1" * 64}
    store = SimpleNamespace(
        wheels={pin["filename"]: pin["sha256"], **dummy}, blob=lambda digest: dist if digest == platform_pin else wheel,
        packs={("libero-source", revision)}, debs={p["sha256"] for p in build.system_requirements(SYSTEM.read_bytes())},
    )
    docs = {proposal.LOCK: image, SELECTION: json.loads(SELECTION.read_bytes())}
    previous = dict(filename="imageio_ffmpeg-0.5.1-py3-none-any.whl", sha256="f" * 64)
    current = {"source_revision": revision, "wheels": {"imageio-ffmpeg==0.5.1": previous}, "payloads_checked": False}

    def read(path):
        if path.name == "platform-roles.json":
            return json.dumps(dict(runtime=["imageio-ffmpeg", "fastapi"], resource=["numpy"], development=["pytest"])).encode()
        if path.name == "local.lock.txt":
            return build.group_lock([
                "imageio-ffmpeg==0.6.0 --hash=sha256:" + pin["sha256"], "fastapi==1.0 --hash=sha256:" + platform_pin,
                "numpy==2.0 --hash=sha256:" + "1" * 64, "pytest==1.0 --hash=sha256:" + "2" * 64])
        return json.dumps(docs[path]).encode() if path in docs else path.read_bytes()

    return docs, store, read, current


@pytest.mark.parametrize("case", ["missing", "old-numpy", "arm", "wrong-digest", "changed", "alien-media"])
def test_platform_must_match_native_build_even_if_worker_packages_are_present(tmp_path, case):
    _, store, read, current = inputs(tmp_path)
    if case == "missing":
        del store.wheels["fastapi-1.0-py3-none-any.whl"]
    elif case == "old-numpy":
        store.wheels["numpy-1.26-py3-none-any.whl"] = store.wheels.pop("numpy-2.0-py3-none-any.whl")
    elif case == "arm":
        store.wheels["numpy-2.0-cp310-cp310-manylinux_2_17_aarch64.whl"] = store.wheels.pop("numpy-2.0-py3-none-any.whl")
    elif case == "wrong-digest":
        store.wheels["fastapi-1.0-py3-none-any.whl"] = "4" * 64
    elif case == "changed":
        current["payloads_checked"] = True
        (tmp_path / "platform.whl").write_bytes(b"changed")
    else:
        old = read

        def read(path):
            data = old(path)
            return data.replace(b"imageio-ffmpeg==0.6.0", b"imageio-ffmpeg==0.7.0") if path.name == "local.lock.txt" else data

        store.wheels["imageio_ffmpeg-0.7.0-py3-none-any.whl"] = next(iter(store.wheels.values()))
    with pytest.raises(ValueError):
        proposal.inspect(store, read, current)


def test_platform_checks_only_reuse_exact_verified_file_identities(tmp_path):
    _, store, read, current = inputs(tmp_path)
    image = proposal.inspect(store, read, current)
    assert not image["platform_payloads_checked"]
    current["payloads_checked"] = True
    current["wheels"]["numpy==2.0"] = dict(filename="numpy-2.0-py3-none-any.whl", sha256="1" * 64)
    image = proposal.inspect(store, read, current)
    assert image["platform_payloads_checked"]
    assert image["platform_groups"]["runtime"]["packages"] == 2
    assert image["platform_groups"]["resource"]["packages"] == 1
    assert image["platform_shared_with_evaluator"] == 1
    current["wheels"]["numpy==2.0"]["sha256"] = "a" * 64
    with pytest.raises(ValueError, match="Object digest"):
        proposal.inspect(store, read, current)


@pytest.mark.parametrize("key", ["BASE", "SYSTEM"])
def test_changed_runtime_invalidates_egl_version_evidence(tmp_path, monkeypatch, key):
    _, store, read, current = inputs(tmp_path)
    monkeypatch.setattr(proposal.libero_abi, key, "different")
    with pytest.raises(ValueError, match="Remeasure EGL"):
        proposal.inspect(store, read, current)


@pytest.mark.parametrize("fault", [
    None, "index", "archive", "wrong-stage", "foreign-catalog", "bad-oci", "zero-budget", "mix",
])
def test_archive_mode_checks_every_layer_before_reporting_readiness(tmp_path, monkeypatch, capsys, fault):
    from scripts.dev import check_candidate_sources as sources, check_libero_products as cli, offline_oci

    # Miniature catalog and an ordinary Debian payload. Git staging and OCI verification
    # have separate format tests. Here they have to receive these exact archive pins.
    folder = tmp_path / "manifests/example"
    folder.mkdir(parents=True)
    payload = b"deb-fixture"
    digest = sha256(payload).hexdigest()
    path = "blobs/sha256/" + digest[:2] + "/" + digest
    (tmp_path / path).parent.mkdir(parents=True)
    (tmp_path / path).write_bytes(b"bad-fixture" if fault == "archive" else payload)
    (folder / "catalog.json").write_text(json.dumps({
        "schema": "sim-local.materials-catalog.v1", "batch": "example",
        "objects": {digest: {"bytes": len(payload), "path": path}},
        "items": {"one": {"kind": "deb", "state": "cached", "blob_sha256": digest, "expected_sha256": digest}},
    }))
    catalog_pin = sha256((folder / "catalog.json").read_bytes()).hexdigest()
    system = json.loads(SYSTEM.read_bytes())
    system["packages"] = [dict(system["packages"][0], size=len(payload), sha256=digest)]
    content = json.dumps(system).encode()
    image = json.loads(proposal.LOCK.read_bytes())
    image["system_packages"]["lock_sha256"] = sha256(content).hexdigest()
    bases = {image[k]: {"batch": k} for k in ("base_image", "runtime_python_image")}
    index = folder / "inputs.json"
    index.write_text(json.dumps({"platform": "linux/amd64", "known_bases": bases,
                                 "material_catalog": "manifests/example/catalog.json", "catalog_sha256": catalog_pin}))
    pin = sha256(index.read_bytes()).hexdigest()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    selected = [{"name": "libero-source"}]
    seen = []

    def review(store, commit, *, read, verify):
        assert verify and store.checksum == catalog_pin and store.scratch.parent == scratch
        return {"image_inputs": {"spec": image, "sources": selected, "indexed_system_packages": 1,
                                 "media_payload_checked": True, "enrolled": False},
                "source_revision": "a" * 40, "payloads_checked": True, "built": False, "qualified": False}

    def stage(inputs, role, read, store, scratch_dir, reserve):
        assert inputs == selected and role == proposal.ROLE and store.scratch == scratch_dir and reserve == 55
        (scratch_dir / "dummy-source").mkdir()
        revision = "b" * 40 if fault == "wrong-stage" else "a" * 40
        return {"revisions": {"libero-source": revision}}, {}

    def inspect(root, ref, record, *, max_tar_bytes):
        assert root == tmp_path and record == bases[ref] and max_tar_bytes == 4096
        seen.append(ref)
        if fault == "bad-oci" and len(seen) == 2:
            raise ValueError("Second base differs")
        return {"diff_ids_checked": True, "layer_digests_checked": True, "layers": 1}

    monkeypatch.setattr(cli, "review", review)
    monkeypatch.setattr(sources, "stage", stage)
    monkeypatch.setattr(offline_oci, "inspect_base", inspect)
    monkeypatch.setattr(cli.materials.updates, "revision", lambda *a: "e" * 40)
    monkeypatch.setattr(cli.materials.updates, "git", lambda *a: content)
    args = ["--inputs", str(index), "--inputs-sha256", "0" * 64 if fault == "index" else pin,
            "--verify-diff-ids", "0" if fault == "zero-budget" else "4096",
            "--scratch-root", str(scratch), "--min-free-bytes", "55"]
    if fault == "mix":
        args.extend(["--first", str(tmp_path)])
    if fault == "foreign-catalog":
        args.extend(["--extend-catalog", str(tmp_path / "other/catalog.json"), catalog_pin])
    if fault:
        with pytest.raises(SystemExit) as exc:
            cli.main(args)
        error = {
            "index": "Wrong material input digest",
            "archive": "Debian package differs",
            "wrong-stage": "Expected the registered LIBERO checkout",
            "foreign-catalog": "extension from the same material store",
            "bad-oci": "Second base differs",
            "zero-budget": "positive tar budget",
            "mix": "Archive mode",
        }[fault]
        captured = capsys.readouterr()
        assert exc.value.code == 2 and captured.out == "" and error in captured.err
    else:
        assert cli.main(args) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["catalog_chain"] == [catalog_pin] and result["inputs_sha256"] == pin
        assert seen == list(bases)
        assert all(result["image_inputs"][k] for k in (
            "checkout_payload_checked", "system_payloads_checked", "base_images_checked"))
        assert not result["built"] and not result["qualified"] and not result["image_inputs"]["enrolled"]
    assert not list(scratch.iterdir()) and index.is_file()


def test_draft_reads_both_native_locks_without_overwriting_simulator(tmp_path):
    docs, store, read, current = inputs(tmp_path)
    image = proposal.inspect(store, read, current)
    assert image["indexed_system_packages"] == len(store.debs)
    assert image["media_payload_checked"]
    assert not any(image[k] for k in ("checkout_payload_checked", "system_payloads_checked", "base_images_checked",
                                      "enrolled"))
    lock = ("imageio-ffmpeg==0.5.1 --hash=sha256:" + "1" * 64 + "\n").encode()
    folder = tmp_path / "libero"
    folder.mkdir()
    for name, data in {**proposal.proposal(image, lock), "proposed.lock": lock}.items():
        (folder / name).write_bytes(data)
    descriptor = folder / "candidate-image-build.json"
    spec = json.loads(descriptor.read_bytes())
    assert spec["sources"] == docs[SELECTION]["sources"]
    sim, tool = spec["runtimes"]
    assert sim["name"] == "libero" and not sim.get("install_ffmpeg_tool")
    assert sim["editable_source"]["directory"] == "libero-source"
    assert tool["name"] != sim["name"] and tool["install_ffmpeg_tool"]
    for entry, version in ((sim, "0.5.1"), (tool, "0.6.0")):
        raw = build.recipe_lock(descriptor, entry["lock"])
        assert sha256(raw).hexdigest() == entry["lock_sha256"]
        assert raw.startswith(("imageio-ffmpeg==" + version + " ").encode())
        assert len(build.locked_wheel_requirements(raw)) == 1
    assert build.recipe_lock(descriptor, sim["lock"]) == lock
    assert docs[proposal.LOCK]["media_tool"]["sha256"].encode() in build.recipe_lock(descriptor, tool["lock"])


@pytest.mark.parametrize("case", [
    "role", "entrypoint", "version", "base", "runtime", "system", "system-identity", "missing-deb",
    "pack", "revision", "source", "partial", "assets", "alias", "unlocked", "tool", "member", "size",
    "payload", "archive", "mode", "symlink", "duplicate", "redirect", "download",
])
def test_bad_inputs_cannot_enter_an_image_draft(tmp_path, case):
    mode = {"mode": stat.S_IFREG | 0o644, "symlink": stat.S_IFLNK | 0o777}.get(case)
    docs, store, read, current = inputs(tmp_path, mode=mode, extra=case == "duplicate")
    spec = docs[proposal.LOCK]
    pin = spec["media_tool"]
    source, = docs[SELECTION]["sources"]
    if case == "missing-deb":
        store.debs.pop()
    elif case == "pack":
        store.packs.clear()
    elif case == "revision":
        current["source_revision"] = "a" * 40
        store.packs.add(("libero-source", current["source_revision"]))
    elif case == "partial":
        source["paths"].remove("setup.py")
    elif case == "assets":
        source["paths"] = sorted(source["paths"] + ["libero/libero/assets"])
    elif case == "unlocked":
        current["wheels"].clear()
    elif case == "archive":
        store.blob(pin["sha256"]).write_bytes(b"bad")
    elif case not in {"mode", "symlink", "duplicate"}:
        obj, key, value = {
            "role": (spec, "role", "replay-libero-cpu"),
            "redirect": (spec, "target", "native"),
            "download": (pin, "url", "https://example.invalid/other"),
            "entrypoint": (spec, "entrypoint", ["python", "-m", "local_platform.cluster_pod"]),
            "version": (spec, "python_version", "3.10.22"),
            "base": (spec, "base_image", "python@sha256:" + "7" * 64),
            "runtime": (spec, "runtime_python_image", "python:latest"),
            "system": (spec["system_packages"], "lock", "/tmp/another.json"),
            "system-identity": (spec["system_packages"], "lock_sha256", "0" * 64),
            "alias": (source, "name", "replay-source"),
            "source": (source, "checkout", "libero-other"),
            "tool": (pin, "filename", "another.whl"),
            "member": (pin, "member", "imageio_ffmpeg/binaries/ffmpeg-other"),
            "size": (pin, "size", pin["size"] + 1),
            "payload": (pin, "executable_sha256", "0" * 64),
        }[case]
        obj[key] = value
    with pytest.raises(ValueError):
        proposal.inspect(store, read, current)
