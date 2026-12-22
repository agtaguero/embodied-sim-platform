"""Validate offline RoboTwin staging without invoking an installer, compiler, engine or device."""

from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import tarfile
from types import SimpleNamespace

import pytest

from config.kubernetes.images import native_robotwin as image
from scripts.dev import robotwin_candidate as candidate, robotwin_toolchain as tools


def read(path):
    return (candidate.build.ROOT / path).read_bytes()


def test_locked_role_composes_exactly_one_extra_wheel_and_original_release_tag():
    spec = candidate.recipe(read)
    python, _, versions, pins, archives, unresolved = candidate.wheels.candidates(candidate.ROLE, Path.read_bytes)
    assert python == "3.11" and set(archives) == {"toppra"} and not unresolved
    lock = candidate.sdists._lock(versions, dict(pins, toppra=spec["toppra"]["sha256"]))
    assert len(lock.splitlines()) == 154
    assert sha256(lock).hexdigest() == spec["runtime"]["lock_sha256"]
    record = json.loads(read(candidate.ROOT + "source.json"))["curobo"]
    assert read(candidate.TAG) == f"{record['revision']} refs/tags/{record['tag']}\n".encode()


@pytest.mark.parametrize("case", ["changed_tag", "system", "entrypoint", "version"])
def test_changed_recipe_or_capture_fails_before_staging(case):
    spec = candidate.recipe(read)
    if case == "entrypoint":
        spec["entrypoint"][-1] = "other"
    if case == "system":
        spec["system_packages"]["lock"] = "../../other"
    if case == "version":
        spec["runtime"]["version"] = "3.10"
    replacement = {candidate.SPEC: json.dumps(spec).encode()}
    if case == "changed_tag":
        replacement[candidate.TAG] = b"other"
    with pytest.raises(ValueError, match="recipe"):
        candidate.recipe(lambda key: replacement.get(key, read(key)))


def archive(entries):
    packed = BytesIO()
    with tarfile.open(fileobj=packed, mode="w:xz") as bundle:
        for key, data in entries:
            item = tarfile.TarInfo("cuda/" + key)
            if isinstance(data, str):
                item.type = tarfile.SYMTYPE
                item.linkname = data
                bundle.addfile(item)
            else:
                item.mode = 0o755 if key == "bin/nvcc" else 0o644
                item.size = len(data)
                bundle.addfile(item, BytesIO(data))
    return packed.getvalue()


@pytest.mark.parametrize("case", ["ok", "escape", "duplicate", "symlink", "missing", "digest", "excess"])
def test_cuda_extraction_only_creates_verified_internal_library_aliases(tmp_path, monkeypatch, case):
    entries = [(key, b"data") for key in sorted(tools.REQUIRED)]
    entries += list(tools.LINKS.items())
    if case == "escape":
        entries.append(("../outside", b"never"))
    if case == "duplicate":
        entries.append(entries[0])
    if case == "symlink":
        entries.append(("lib/malicious", "../outside"))
    if case == "missing":
        entries.pop()
    if case == "excess":
        monkeypatch.setattr(tools, "LIMIT", 2)
    payload = archive(entries)
    path = tmp_path / "cuda.tar.xz"
    path.write_bytes(payload)
    pins = {path.name: "0" * 64 if case == "digest" else sha256(payload).hexdigest()}
    output = tmp_path / "stage"
    if case == "ok":
        result = tools.cuda(tmp_path, pins, output)
        assert result["files"] == len(tools.REQUIRED)
        assert (output / "lib64/libcudart.so").read_bytes() == b"data"
        assert (output / "nvvm/lib64/libnvvm.so").read_bytes() == b"data"
        assert (output / "bin/nvcc").stat().st_mode & 0o100
        return
    with pytest.raises(ValueError):
        tools.cuda(tmp_path, pins, output)
    assert not (tmp_path / "outside").exists()
    assert not any(p.is_symlink() for p in output.rglob("*"))


@pytest.mark.parametrize("case", ["ok", "same_id", "tool", "alias", "changed", "lock", "digest", "redirected"])
def test_role_verifies_only_its_own_original_and_repeat_product(tmp_path, monkeypatch, case):
    filename = "toppra-0.6.3-cp311-cp311-linux_x86_64.whl"
    data = b"inert example"
    pin = dict(filename=filename, sha256=sha256(data).hexdigest(), bytes=len(data))
    versions = {"toppra": "0.6.3", "torch": "2.7.1"}
    lock = candidate.sdists._lock(versions, dict(toppra=pin["sha256"], torch="b" * 64))
    digest = sha256(lock).hexdigest()
    spec = dict(toppra=pin, runtime=dict(lock_sha256=digest))
    plan = dict(images={"3.11": {}}, inputs={candidate.ROLE: {}}, timeout=1, isolation=[], tools={}, scripts={},
                compiler_archive={}, config=dict(backend={"setuptools": "80.9.0"}, python_versions={"3.11": "3.11.16"},
                                                 sources={"toppra": {"wheel": filename}}))
    inspected = dict(plan=plan, profiles={"toppra": dict(wheel=filename)},
                     runtimes={candidate.ROLE: dict(versions=versions, pins={"torch": "b" * 64})})
    ids = {"first-3.11": "a" * 64, "repeat-3.11": ("a" if case == "same_id" else "b") * 64}
    original = dict(plan=deepcopy(plan), containers=ids, schema="sim-platform-candidate-sdist-products.v1",
                    raw_identical=True, products={"toppra": pin}, draft_locks={candidate.LOCK: digest})
    original["plan"]["config"]["sources"]["evdev"] = {}
    if case == "tool":
        original["plan"]["tools"] = {"other": {}}
    for label in ("first", "repeat", "proposal"):
        folder = tmp_path / label
        if label == "repeat" and case == "redirected":
            folder.symlink_to(tmp_path / "first")
            continue
        folder.mkdir()
        path = folder / filename
        if label == "repeat" and case == "alias":
            path.hardlink_to(tmp_path / "first" / filename)
        else:
            path.write_bytes(b"changed" if label == "repeat" and case == "changed" else data)
    saved = json.dumps(original).encode()
    (tmp_path / "proposal/review.json").write_bytes(saved)
    (tmp_path / "proposal" / candidate.LOCK).write_bytes(b"bad" if case == "lock" else lock)
    monkeypatch.setattr(candidate.sdists.products, "product", lambda *args: pin)
    target = tmp_path / "verified"
    args = inspected, spec, tmp_path, "c" * 64 if case == "digest" else sha256(saved).hexdigest(), target
    if case == "ok":
        assert candidate.verify_toppra(*args) == (lock, pin)
        assert list(target.iterdir()) == [target / filename]
    else:
        with pytest.raises(ValueError):
            candidate.verify_toppra(*args)
        assert not target.exists()


def test_build_is_offline_editable_and_uses_an_explicit_target(tmp_path, monkeypatch):
    source = tmp_path / "repo"
    site = tmp_path / "site"
    tools_root = tmp_path / "tools"
    headers = tmp_path / "nvidia/cublas/include"
    headers.mkdir(parents=True)
    tools_root.mkdir()
    monkeypatch.setattr(image, "CUROBO", source)
    monkeypatch.setattr(image, "TOOLS", tools_root)
    monkeypatch.setattr(image, "SITE", site)
    monkeypatch.setattr(image.sysconfig, "get_path", lambda *_: str(tmp_path))
    monkeypatch.setattr(image.sysconfig, "get_config_var", lambda *_: ".so")
    monkeypatch.setattr(image.subprocess, "check_output", lambda args, **kw: "V12.8.93" if args[0] == "nvcc" else "11.4.0")
    commands = []

    def record(args, *, env, timeout, check):
        commands.append(args)
        assert {"--no-build-isolation", "--no-index", "--no-deps", "--editable", source, "--target", site} <= set(args)
        assert env["TORCH_CUDA_ARCH_LIST"] == "8.9+PTX" and env["MAX_JOBS"] == "1"
        assert env["CUDA_VISIBLE_DEVICES"] == "" and env["CPATH"] == str(headers)
        assert env["SETUPTOOLS_SCM_IGNORE_VCS_ROOTS"] == str(source)
        assert "PYTHONPATH" not in env and env["GIT_ALLOW_PROTOCOL"] == ""
        assert check and timeout > 0
        (site / "nvidia_curobo-0.7.8.dist-info").mkdir(parents=True)
        (site / "__editable__.nvidia_curobo-0.7.8.pth").write_text(str(source / "src") + "\n")
        folder = source / "src/curobo/curobolib"
        folder.mkdir(parents=True)
        for name in image.EXPORTS:
            (folder / (name + ".so")).write_bytes(b"inert")

    monkeypatch.setattr(image.subprocess, "run", record)
    config = dict(tools=dict(compiler_version="11.4.0"), target=dict(TORCH_CUDA_ARCH_LIST="8.9+PTX"),
                  curobo=dict(expected_version="0.7.8"))
    image.compile_curobo(config)
    assert len(commands) == 1
    directory = source / "src/curobo/curobolib"
    (directory / "extra.so").write_bytes(b"extra")
    with pytest.raises(ValueError, match="exactly five"):
        image.extension_files(directory, ".so")


@pytest.mark.parametrize("case", ["ok", "missing_function", "shadowed"])
def test_final_worker_imports_the_checkout_codec_without_assets(tmp_path, monkeypatch, case):
    checkout = tmp_path / "checkout"
    # The upstream data directory is a namespace package. An installed regular package can shadow it.
    codec = checkout / "data/decode_image_bit.py"
    codec.parent.mkdir(parents=True)
    code = "def decode_image_bit(bits): return bits\n"
    if case != "missing_function":
        code += "def images_encoding(images): return images\n"
    codec.write_text(code)
    if case == "shadowed":
        other = tmp_path / "other/data"
        other.mkdir(parents=True)
        (other / "__init__.py").touch()
        (other / codec.name).write_text(code)
        monkeypatch.syspath_prepend(str(other.parent))
    monkeypatch.setattr(image, "CHECKOUT", checkout)
    for name in ("data", "data.decode_image_bit"):
        monkeypatch.delitem(image.sys.modules, name, raising=False)
    try:
        if case == "ok":
            image.verify_codec()
        else:
            with pytest.raises(ValueError, match="codec"):
                image.verify_codec()
    finally:
        for name in ("data.decode_image_bit", "data"):
            image.sys.modules.pop(name, None)


@pytest.mark.parametrize("present", [True, False])
def test_final_worker_finds_the_isolated_collector_without_importing_it(tmp_path, monkeypatch, present):
    monkeypatch.setattr(image, "CHECKOUT", tmp_path)
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "__init__.py").write_text("raise RuntimeError")
    if present:
        (scripts / "collect_data.py").write_text("raise RuntimeError")
        image.verify_collector()
    else:
        with pytest.raises(ValueError, match="collector"):
            image.verify_collector()


def test_installed_metadata_must_match_the_full_worker_and_editable(monkeypatch):
    spec = candidate.recipe(read)
    _, _, versions, pins, *_ = candidate.wheels.candidates(candidate.ROLE, Path.read_bytes)
    entries = {k.replace("-", "_") + "-" + versions[k] + "-py3-none-any.whl": v for k, v in pins.items()}
    entries[spec["toppra"]["filename"]] = spec["toppra"]["sha256"]
    versions.update({"pip": "24.0", "nvidia-curobo": "0.7.8"})
    observed = [SimpleNamespace(metadata={"Name": k}, version=v) for k, v in versions.items()]
    metadata = {"url": image.CUROBO.as_uri(), "dir_info": {"editable": True}}
    monkeypatch.setattr(image.metadata, "distributions", lambda **kw: observed)
    monkeypatch.setattr(image.metadata, "distribution", lambda *_: SimpleNamespace(read_text=lambda _: json.dumps(metadata)))
    monkeypatch.setattr(image, "FAMILY", candidate.build.ROOT / candidate.ROOT)
    args = spec, dict(curobo=dict(expected_version="0.7.8")), dict(runtimes=[dict(staged_wheels=entries)])
    image.verify_distributions(*args)
    metadata["url"] = "file:///other"
    with pytest.raises(ValueError, match="checkout"):
        image.verify_distributions(*args)
    observed.append(observed[0])
    with pytest.raises(ValueError, match="Duplicate"):
        image.verify_distributions(*args)
    entries[spec["toppra"]["filename"]] = "d" * 64
    with pytest.raises(ValueError, match="wheel set"):
        image.verify_distributions(*args)
