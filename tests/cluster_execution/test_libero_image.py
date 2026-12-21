"""Check the registered LIBERO build against its source and product locks without installing packages."""

from hashlib import sha256
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from config.kubernetes.images import native_libero as target
from scripts.dev import build_capability_image as build, libero_recipe as proposal

FILES = "config/kubernetes/images/"
DESCRIPTOR = Path("config/runtime-specs/libero/evaluation-image-build.json")


def test_real_registered_libero_build_matches_all_reviewed_sources_and_products():
    from scripts.dev import evaluation_sources

    args = SimpleNamespace(capability="native", role=None, native_build=DESCRIPTOR)
    descriptor, role, stage = build.native_recipe(args, build.ROOT)
    assert (descriptor, role, stage) == (build.ROOT / DESCRIPTOR, "bench-libero", "libero-bench")
    product = json.loads(proposal.LOCK.with_name("evaluation-products.lock.json").read_bytes())
    shared = {item["name"]: item for item in proposal.materials.sources.registered("libero-replay")["sdists"]}
    pins = {}
    for raw in json.loads(proposal.materials.LOCK.read_bytes())["packages"]:
        name = raw["name"]
        if raw["filename"].endswith(".whl"):
            digest = raw["sha256"]
        elif name in shared:
            assert shared[name]["source_sha256"] == raw["sha256"]
            assert shared[name]["version"] == raw["version"]
            digest = shared[name]["wheel_sha256"]
        else:
            source = product["plan"]["config"]["sources"][name]
            assert source["sha256"] == raw["sha256"] and source["filename"] == raw["filename"]
            digest = product["wheels"][name]["sha256"]
        pins[name + "==" + raw["version"]] = digest
    expected = "".join(f"{key} --hash=sha256:{value}\n" for key, value in sorted(pins.items())).encode()
    assert len(pins) == len(set(pins.values())) == 99
    assert sha256(expected).hexdigest() == product["wheel_lock_sha256"]
    spec = json.loads(descriptor.read_bytes())
    worker, = spec["runtimes"]
    assert build.recipe_lock(descriptor, worker["lock"]) == expected
    image = dict(spec=json.loads(proposal.LOCK.read_bytes()),
                 sources=evaluation_sources.selection(lambda path: (build.ROOT / path).read_bytes(), role))
    draft = json.loads(proposal.proposal(image, expected)["candidate-image-build.json"])
    draft["runtimes"][0]["lock"] = "evaluation-linux-amd64-cp310-cpu.lock.txt"
    assert draft == spec
    args.role = "replay-libero-cpu"
    with pytest.raises(ValueError, match="belongs"):
        build.native_recipe(args, build.ROOT)


def test_paired_recipe_requires_explicit_enrollment(tmp_path):
    image = {"spec": json.loads(proposal.LOCK.read_bytes()), "sources": []}
    recipe = proposal.proposal(image, b"fixture==1.0\n")["candidate-image-build.json"]
    descriptor = tmp_path / DESCRIPTOR
    descriptor.parent.mkdir(parents=True)
    descriptor.write_bytes(recipe)
    path = tmp_path / FILES / "catalog.json"
    path.parent.mkdir(parents=True)
    catalog = {"bench-libero": {"dockerfile": FILES + "Dockerfile.libero-pair", "target": "libero"}}
    path.write_text(json.dumps(catalog))
    args = SimpleNamespace(capability="native", role=None, native_build=DESCRIPTOR)
    with pytest.raises(ValueError, match="recipe"):
        build.native_recipe(args, tmp_path)
    catalog["bench-libero"] = {"dockerfile": FILES + "Dockerfile.native", "target": "libero-bench",
                               "materials": DESCRIPTOR.as_posix()}
    path.write_text(json.dumps(catalog))
    for role in (None, "bench-libero"):
        args.role = role
        assert build.native_recipe(args, tmp_path) == (descriptor, "bench-libero", "libero-bench")
    args.role = "replay-libero-cpu"
    with pytest.raises(ValueError, match="belongs"):
        build.native_recipe(args, tmp_path)


def test_image_entry_and_media_do_not_require_a_policy_or_native_assets():
    config = json.loads(proposal.LOCK.read_bytes())
    text = (build.ROOT / FILES / "Dockerfile.native").read_text()
    body = text.split("FROM native-runtime AS libero-bench\n", 1)[1].split("\nFROM ", 1)[0]
    entry = body.split("ENTRYPOINT ", 1)[1].splitlines()[0]
    assert json.loads(entry) == config["entrypoint"]
    assert body.index("--link-media") < body.index("USER 1000:1000") < body.index("--verify")
    assert all("--network=none" in line for line in body.splitlines() if line.startswith("RUN "))


@pytest.fixture
def media(tmp_path, monkeypatch):
    root = tmp_path / "app"
    prefix = root / ".venv"
    pin = json.loads(proposal.LOCK.read_bytes())["media_tool"]
    binary = prefix / "site-packages" / pin["member"]
    binary.parent.mkdir(parents=True)
    content = b"an inert fixture"
    with os.fdopen(os.open(binary, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o700), "wb") as f:
        f.write(content)
    pin.update(executable_sha256=sha256(content).hexdigest(), size=len(content))
    dist = SimpleNamespace(version="0.6.0", files=[Path(pin["member"])], locate_file=lambda _: binary)
    monkeypatch.setattr(target, "distribution", lambda _: dist)
    return root, pin, binary, dist


def test_recording_binary_is_a_regular_link_to_the_platform_file(media):
    project, pin, binary, _ = media
    output = target.media(project, pin, link=True)
    assert output == project / ".runtimes/tools/bin/ffmpeg"
    assert not output.is_symlink() and output.samefile(binary)
    assert target.media(project, pin, link=False) == output
    with pytest.raises(FileExistsError):
        target.media(project, pin, link=True)
    output.unlink()
    output.write_bytes(binary.read_bytes())
    with pytest.raises(ValueError):
        target.media(project, pin, link=False)


@pytest.mark.parametrize("case", ["version", "modified", "size", "alias", "outside", "missing", "destination", "repoint"])
def test_foreign_or_changed_media_is_never_selected(media, case):
    project, pin, binary, dist = media
    out = project / ".runtimes/tools/bin/ffmpeg"
    if case == "version":
        dist.version = "0.5.1"
    elif case == "modified":
        binary.write_bytes(b"x" * pin["size"])
    elif case == "size":
        pin["size"] += 1
    elif case == "alias":
        alias = binary.with_name("alias")
        alias.symlink_to(binary)
        dist.locate_file = lambda _: alias
    elif case == "outside":
        other = project / "other"
        other.hardlink_to(binary)
        dist.locate_file = lambda _: other
    elif case == "missing":
        dist.files = []
    elif case == "destination":
        out.parent.mkdir(parents=True)
        out.write_bytes(b"keep")
    else:
        (project / ".runtimes").symlink_to(project / ".venv")
    with pytest.raises((ValueError, FileExistsError)):
        target.media(project, pin, link=True)
    assert out.read_bytes() == b"keep" if case == "destination" else not out.exists()


@pytest.mark.parametrize("case", ["ok", "runtime", "pin", "payload", "record", "extra", "executable", "library"])
def test_installed_products_bind_egl_files_and_resolve_dependencies(tmp_path, monkeypatch, case):
    from base64 import urlsafe_b64encode

    family = tmp_path / "config/runtime-specs/libero/image-inputs"
    family.mkdir(parents=True)
    site = tmp_path / ".runtimes/envs/libero/lib/python3.10/site-packages"
    folder = site / "egl_probe/build"
    folder.mkdir(parents=True)
    info = site / "egl_probe-1.0.2.dist-info"
    info.mkdir()
    metadata = []
    for name in ("query_devices", "test_device"):
        path = folder / name
        data = name.encode()
        path.write_bytes(data)
        path.chmod(0o700)
        pin = urlsafe_b64encode(sha256(data).digest()).rstrip(b"=").decode()
        metadata.append(f"egl_probe/build/{name},sha256={pin},{len(data)}\n")
    if case == "record":
        metadata.pop()
    if case == "payload":
        path.write_bytes(b"x" * len(data))
    if case == "extra":
        (folder / "Makefile").touch()
    if case == "executable":
        path.chmod(0o600)
    (info / "RECORD").write_text("".join(metadata))
    packages = {"antlr4-python3-runtime", "egl-probe", "robomimic"}
    tools = {name: {"wheel": name + ".whl"} for name in packages}
    pins = {name: {"sha256": sha256(name.encode()).hexdigest()} for name in packages}
    lock = dict(schema="sim-platform-libero-products.v1", role="bench-libero", wheel_lock_sha256="0" * 64,
                wheels=pins, plan={"config": {"sources": tools}})
    (family / "evaluation-products.lock.json").write_text(json.dumps(lock))
    staged = {tools[name]["wheel"]: row["sha256"] for name, row in pins.items()}
    if case == "pin":
        staged["egl-probe.whl"] = "c" * 64
    record = dict(name="other" if case == "runtime" else "libero", staged_wheels=staged, lock_sha256="0" * 64)
    (tmp_path / "inventory.json").write_text(json.dumps({"runtimes": [record]}))
    seen = []

    def load(command, timeout):
        assert command[:2] == ["/lib64/ld-linux-x86-64.so.2", "--list"] and timeout <= 15
        seen.append(command[2].name)
        return b"libc.so.6 => not found" if case == "library" else b"libc.so.6 => /lib/libc.so.6"

    monkeypatch.setattr(target.subprocess, "check_output", load)
    if case == "ok":
        target.check_products(tmp_path, tmp_path)
        assert seen == ["query_devices", "test_device"]
    else:
        with pytest.raises(ValueError):
            target.check_products(tmp_path, tmp_path)


def test_portable_product_lock_matches_current_source_and_tool_inputs():
    from scripts.dev import build_libero_products as driver

    lock = json.loads(proposal.LOCK.with_name("evaluation-products.lock.json").read_bytes())
    plan = lock["plan"]
    assert lock["input_lock_sha256"] == sha256(proposal.materials.LOCK.read_bytes()).hexdigest()
    assert plan["compiler_archive"] == driver.libero_toolchain.locked()["archive"]
    assert plan["scripts"] == {name: sha256((build.ROOT / name).read_bytes()).hexdigest()
                               for name in (driver.DRIVER, driver.WORKER)}
    assert set(lock["wheels"]) == set(plan["config"]["sources"]) == set(driver.check.products.TAGS)
    assert plan["image"]["manifest"] == json.loads(proposal.LOCK.read_bytes())["runtime_python_image"].split("@")[1]
