"""Offline workstation handoff with synthetic archives and ZIPs. No services or installers."""

from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tarfile
from zipfile import ZipFile

import pytest

from scripts.dev import run_candidate_tool, workstation_kit as kit
from scripts.dev.image_materials import MaterialCatalog


BOOT = "scripts/dev/workstation-boot-amd64.lock.json"
SERVICES = "scripts/dev/regression-services-amd64.lock.json"
TOOLS = "scripts/dev/regression-tools-amd64.lock.json"
IMAGES = "config/kubernetes/images/catalog.json"
AIRGAP = "k3s-airgap-images-amd64.tar.zst"
HELM = "helm-v1-linux-amd64.tar.gz"
CHART = "nvidia-device-plugin-1.2.3.tgz"


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value) if isinstance(value, dict) else value)


def blob(store, data):
    digest = sha256(data).hexdigest()
    path = store / "blobs/sha256" / digest[:2] / digest
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return dict(sha256=digest, bytes=len(data))


def service_image(store, role, fault=None):
    platform = dict(os="linux", architecture="amd64")
    files = {"oci-layout": b'{"imageLayoutVersion":"1.0.0"}'}

    def entry(data, media):
        value = json.dumps(data).encode() if isinstance(data, dict) else data
        identity = sha256(value).hexdigest()
        files["blobs/sha256/" + identity] = value
        return dict(mediaType=media, digest="sha256:" + identity, size=len(value))

    config = entry(dict(platform, architecture="arm64") if fault == "configuration" else platform,
                   "application/vnd.oci.image.config.v1+json")
    layer = entry(role.encode(), "application/vnd.oci.image.layer.v1.tar")
    image = kit.oci.MANIFEST[0]
    manifest = entry(dict(schemaVersion=2, mediaType=image, config=config, layers=[layer]), image)
    manifest["platform"] = platform
    layout = dict(schemaVersion=2, mediaType=kit.oci.INDEX[0], manifests=[manifest])
    index = blob(store, json.dumps(layout).encode())
    if fault == "manifest":
        layout["manifests"] = [dict(manifest, digest="sha256:" + "f" * 64)]
    files["index.json"] = json.dumps(layout).encode()
    member = "blobs/sha256/" + layer["digest"][7:]
    if fault == "missing":
        del files[member]
    elif fault == "layer":
        files[member] = b"x" * len(files[member])
    buffer = BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as bundle:
        for name, data in files.items():
            item = tarfile.TarInfo(name)
            item.size = len(data)
            bundle.addfile(item, BytesIO(data))
    archive = blob(store, b"not an archive" if fault == "tar" else buffer.getvalue())
    return dict(manifest=manifest["digest"], index_sha256=index["sha256"], index_bytes=index["bytes"],
                archive_sha256=archive["sha256"], archive_bytes=archive["bytes"])


@pytest.fixture
def store(tmp_path, monkeypatch):
    root = tmp_path / "checkout"
    source = tmp_path / "materials"
    monkeypatch.setattr(kit, "ROOT", root)
    platform = "linux/amd64"
    files = {name: blob(source, name.encode()) for name in ("k3s", "install.sh", AIRGAP)}
    checksums = f"{files['k3s']['sha256']}  k3s\n{files[AIRGAP]['sha256']}  {AIRGAP}\n"
    files["sha256sum-amd64.txt"] = blob(source, checksums.encode())
    helm = blob(source, b"helm archive")
    files[HELM + ".sha256sum"] = blob(source, f"{helm['sha256']}  {HELM}\n".encode())
    save(root / TOOLS, dict(platform=platform, schema="sim-platform-software-tools.v1",
                            helm=dict(url="https://example.org/" + HELM, archive=helm["sha256"], size=helm["bytes"])))
    chart = {name: blob(source, name.encode()) for name in ("index.yaml", CHART)}
    wheels = {}
    for lock, packages in (("local", ("packaging", "pyyaml", "tomli")), ("postgres", ("psycopg", "typing-extensions"))):
        lines = []
        for name in packages:
            tag = "cp310-cp310-manylinux2014_x86_64" if name == "pyyaml" else "py3-none-any"
            dist = name.replace("-", "_")
            stream = BytesIO()
            with ZipFile(stream, "w") as wheel:
                wheel.writestr(f"{dist}-1.2.dist-info/WHEEL", f"Wheel-Version: 1.0\nTag: {tag}\n")
                if name == "pyyaml":
                    wheel.writestr("yaml/__init__.py", "import sys\nassert sys.flags.isolated\n"
                                   "__version__ = '1.2'\n__with_libyaml__ = False\n")
                else:
                    wheel.writestr(f"{dist}/__init__.py", "raise AssertionError('unexpected execution')")
            row = wheels[name] = dict(blob(source, stream.getvalue()), filename=f"{dist}-1.2-{tag}.whl")
            lines.append(f"{name}==1.2 --hash=sha256:{row['sha256']}\n")
        save(root / f"config/requirements/{lock}.lock.txt", "".join(lines))
    save(root / BOOT, dict(platform=platform, schema="sim-platform-workstation-boot.v1",
                           files=files, device_chart=chart, wheels=wheels))

    services, images = {}, {}
    archive = blob(source, b"distribution")
    services["distribution"] = dict(archive_sha256=archive["sha256"], archive_bytes=archive["bytes"],
                                    url="https://example.org/registry.tar.gz")
    for role in ("postgres", "seaweedfs"):
        row = services[role] = service_image(source, role)
        images[role] = dict(digest="sha256:" + row["index_sha256"], upstream="example.invalid/" + role)
    save(root / SERVICES, dict(platform=platform, schema="sim-platform-regression-services.v1", services=services))
    save(root / IMAGES, images)
    return source


def run(capsys, store, *args, status=0):
    assert kit.main(["--store", str(store), *map(str, args)]) == status
    return json.loads(capsys.readouterr().out)


def reject(capsys, store, *args):
    with pytest.raises(SystemExit, match="2"):
        kit.main(["--store", str(store), *map(str, args)])
    return capsys.readouterr().err


def copy(target, preview, reserve=0):
    return "--destination", target, "--min-free-bytes", reserve, "--selection-sha256", preview["selection_sha256"]


def test_repository_locks_can_be_previewed_without_site_git_or_a_store_inventory(tmp_path):
    result = subprocess.run([sys.executable, "-B", "-S", "-m", "scripts.dev.workstation_kit", "--store", str(tmp_path),
                             "--include-device-chart"], env={}, cwd=kit.ROOT, capture_output=True, timeout=15)
    assert result.returncode == 1, result.stderr
    report = json.loads(result.stdout)
    assert report["missing"] == sorted(report["selection"]["artifacts"])
    assert len(report["missing"]) == 18 and not any(tmp_path.iterdir())


def test_stdlib_transfer_verification_and_isolated_tools_from_a_new_checkout(store, tmp_path):
    # This checkout has neither .git nor a Python environment. Use only the real scripts and synthetic inputs.
    for source in Path(kit.__file__).parent.glob("*.py"):
        shutil.copyfile(source, kit.ROOT / "scripts/dev" / source.name)

    def launch(*args):
        return subprocess.run([sys.executable, "-B", "-S", *map(str, args)], cwd=kit.ROOT, timeout=15,
                              env={"TMPDIR": str(tmp_path), "PATH": ""}, check=True, capture_output=True)

    command = "-m", "scripts.dev.workstation_kit", "--store"
    preview = json.loads(launch(*command, store).stdout)
    target = tmp_path / "transferred"
    assert json.loads(launch(*command, store, *copy(target, preview)).stdout)["copied"]
    store.rename(tmp_path / "disconnected")
    moved = target / "materials"
    result = launch(*command, moved, "--verify", "--selection-sha256", preview["selection_sha256"])
    assert json.loads(result.stdout) == dict(preview, verified=True)
    plan = preview["selection"]
    run = launch("-I", "scripts/dev/run_candidate_tool.py", "--tools", moved / plan["tools_catalog"],
                 plan["tools_catalog_sha256"], "manage_release_images", "catalog")
    assert json.loads(run.stderr)["tools_catalog"] == plan["tools_catalog_sha256"]
    assert {row.split()[0] for row in run.stdout.splitlines()} == {b"postgres", b"seaweedfs"}


def test_preview_reads_no_payload_and_copy_reads_each_once(store, tmp_path, capsys, monkeypatch):
    target = tmp_path / "portable kit"
    (store / "unrelated").write_text("private")
    opened = []

    def record(original):
        def tracked(path, *args, **kwargs):
            if Path(path).is_relative_to(store):
                opened.append(Path(path).relative_to(store).as_posix())
            return original(path, *args, **kwargs)
        return tracked

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", record(Path.open))
        patch.setattr(os, "open", record(os.open))
        preview = run(capsys, store)
        assert not opened and not preview["missing"] and not preview["verified"] and not preview["copied"]
        assert run(capsys, store, *copy(target, preview)) == dict(preview, copied=True)
    plan = preview["selection"]
    assert sorted(opened) == sorted(plan["artifacts"].values()) and len(opened) == 16
    assert not plan["device_chart"] and CHART not in plan["artifacts"]
    assert stat.S_IMODE(target.stat().st_mode) == 0o700
    moved = target / "materials"
    assert not (moved / "unrelated").exists() and str(tmp_path) not in json.dumps(preview)
    assert sha256((moved / "transfer.json").read_bytes()).hexdigest() == preview["selection_sha256"]
    assert sum((moved / path).stat().st_size for path in plan["files"]) == plan["unique_bytes"]
    assert not any((store / path).samefile(moved / path) for path in opened)
    store.rename(tmp_path / "offline")
    assert run(capsys, moved) == preview
    verified = run(capsys, moved, "--verify", "--selection-sha256", preview["selection_sha256"])
    assert verified == dict(preview, verified=True)
    tools = MaterialCatalog(moved / plan["tools_catalog"], plan["tools_catalog_sha256"], None)
    assert len(tools.wheels) == 5
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    for lock, packages in (("local", ("packaging", "pyyaml", "tomli")), ("postgres", ("psycopg", "typing-extensions"))):
        pins = run_candidate_tool.inputs((kit.ROOT / f"config/requirements/{lock}.lock.txt").read_bytes(), packages)
        assert run_candidate_tool.prepare(tools, scratch, pins).keys() == set(packages)


def test_chart_is_opt_in_and_bound_to_the_reviewed_selection(store, tmp_path, capsys):
    plain = run(capsys, store)
    option = "--include-device-chart"
    preview = run(capsys, store, option)
    assert preview["selection"]["artifacts"].keys() - plain["selection"]["artifacts"].keys() == {CHART, "index.yaml"}
    target = tmp_path / "kit"
    assert "selection changed" in reject(capsys, store, option, *copy(target, plain))
    assert not target.exists()
    run(capsys, store, option, *copy(target, preview))
    verify = "--verify", "--selection-sha256", preview["selection_sha256"]
    moved = target / "materials"
    assert "selection changed" in reject(capsys, moved, *verify)
    assert run(capsys, moved, option, *verify)["verified"]


def add_device_image(store, fault=None):
    source = kit.ROOT / BOOT
    boot = json.loads(source.read_bytes())
    boot["device_image"] = dict(repository="nvcr.io/nvidia/k8s-device-plugin", tag="v1.2.3", source_commit="a" * 40,
                                **service_image(store, "nvidia-device-plugin", fault))
    save(source, boot)
    return boot


@pytest.mark.parametrize("role,fault", [
    ("postgres", "manifest"), ("seaweedfs", "configuration"), ("nvidia-device-plugin", "layer"),
    ("nvidia-device-plugin", "missing"), ("nvidia-device-plugin", "tar"),
])
def test_matching_outer_checksums_do_not_certify_invalid_image_contents(store, tmp_path, capsys, role, fault):
    # Lock the exact bytes of an invalid archive. The transfer itself should still succeed.
    flags = []
    if role == "nvidia-device-plugin":
        add_device_image(store, fault)
        flags.append("--include-device-image")
    else:
        services = json.loads((kit.ROOT / SERVICES).read_bytes())
        row = services["services"][role] = service_image(store, role, fault)
        images = json.loads((kit.ROOT / IMAGES).read_bytes())
        images[role]["digest"] = "sha256:" + row["index_sha256"]
        save(kit.ROOT / IMAGES, images)
        save(kit.ROOT / SERVICES, services)
    preview = run(capsys, store, *flags)
    target = tmp_path / "invalid"
    run(capsys, store, *flags, *copy(target, preview))
    store.rename(tmp_path / "offline")
    error = reject(capsys, target / "materials", *flags, "--verify", "--selection-sha256", preview["selection_sha256"])
    assert "OCI" in error and role in error


def test_device_image_carries_its_chart_and_can_be_verified_after_disconnect(store, tmp_path, capsys):
    previous = run(capsys, store, "--include-device-chart")
    lock = add_device_image(store)["device_image"]
    assert run(capsys, store, "--include-device-chart") == previous
    flag = "--include-device-image"
    preview = run(capsys, store, flag)
    assert preview == run(capsys, store, flag, "--include-device-chart")
    selected = preview["selection"]
    assert selected["device_image"] == {k: lock[k] for k in ("repository", "tag", "source_commit", "manifest")}
    assert selected["device_chart"] and selected["manifests"]["nvidia-device-plugin"] == lock["manifest"]
    assert selected["artifacts"].keys() - previous["selection"]["artifacts"].keys() == {
        "nvidia-device-plugin.index", "nvidia-device-plugin.archive",
    }
    target = tmp_path / "gpu"
    assert "selection changed" in reject(capsys, store, flag, *copy(target, previous))
    assert run(capsys, store, flag, *copy(target, preview))["copied"]
    store.rename(tmp_path / "disconnected")
    moved = target / "materials"
    verify = "--verify", "--selection-sha256", preview["selection_sha256"]
    assert run(capsys, moved, flag, *verify)["verified"]
    assert "selection changed" in reject(capsys, moved, "--include-device-chart", *verify)
    payload = moved / selected["artifacts"]["nvidia-device-plugin.archive"]
    payload.write_bytes(b"!" * lock["archive_bytes"])
    assert "digest mismatch" in reject(capsys, moved, flag, *verify)


@pytest.mark.parametrize("field,invalid", [("repository", "example.invalid/device"), ("source_commit", "latest"),
                                          ("tag", "v1.2.4"), ("manifest", "v1.2.3")])
def test_device_image_must_have_a_matching_release_and_digest(store, capsys, field, invalid):
    boot = add_device_image(store)
    boot["device_image"][field] = invalid
    save(kit.ROOT / BOOT, boot)
    assert "device plugin" in reject(capsys, store, "--include-device-image")


def test_device_image_rejects_wrong_platform_manifest_before_copy(store, tmp_path, capsys):
    boot = add_device_image(store)
    boot["device_image"]["manifest"] = "sha256:" + "b" * 64
    save(kit.ROOT / BOOT, boot)
    target = tmp_path / "wrong"
    flag = "--include-device-image"
    preview = run(capsys, store, flag)
    assert "Unexpected linux/amd64 manifest" in reject(capsys, store, flag, *copy(target, preview))
    assert not target.exists()


def test_missing_objects_are_reported_together_and_block_copy(store, tmp_path, capsys):
    preview = run(capsys, store)
    missing = ["k3s", "postgres.index"]
    for name in missing:
        (store / preview["selection"]["artifacts"][name]).unlink()
    assert run(capsys, store, status=1) == dict(preview, missing=missing)
    target = tmp_path / "kit"
    assert "k3s, postgres.index" in reject(capsys, store, *copy(target, preview))
    assert not target.exists()


@pytest.mark.parametrize("fault", ["link", "parent", "size", "fifo", "source", "repo", "existing", "indirect",
                                  "reserve", "negative", "missing-pin", "no-reserve", "verify-pin", "relative",
                                  "store-link", "relative-target", "missing-parent"])
def test_unsafe_paths_and_incomplete_instructions_fail_before_copy(store, tmp_path, capsys, monkeypatch, fault):
    preview = run(capsys, store)
    target = tmp_path / "kit"
    source = store / preview["selection"]["artifacts"]["k3s"]
    if fault == "link":
        source.symlink_to(source.rename(tmp_path / "outside"))
    elif fault == "parent":
        folder = store / "blobs"
        folder.symlink_to(folder.rename(tmp_path / "outside"))
    elif fault == "size":
        source.write_bytes(b"short or long")
    elif fault == "fifo":
        source.unlink()
        os.mkfifo(source)
    elif fault == "source":
        target = store / "kit"
    elif fault == "repo":
        target = kit.ROOT / "kit"
    elif fault == "existing":
        target.mkdir()
        (target / "keep").write_text("untouched")
    elif fault == "indirect":
        link = tmp_path / "redirect"
        link.symlink_to(tmp_path)
        target = link / "kit"
    elif fault == "relative":
        store = Path(".")
    elif fault == "store-link":
        store.symlink_to(store.rename(tmp_path / "indirect-store"))
    elif fault == "relative-target":
        monkeypatch.chdir(tmp_path)
        target = Path("relative-target")
    elif fault == "missing-parent":
        target = tmp_path / "absent" / "kit"
    args = copy(target, preview, {"reserve": 2**62, "negative": -1}.get(fault, 0))
    if fault == "missing-pin":
        args = args[:-2]
    elif fault == "no-reserve":
        args = args[:2] + args[4:]
    elif fault == "verify-pin":
        args = ("--verify",)
    reject(capsys, store, *args)
    if fault == "existing":
        assert (target / "keep").read_text() == "untouched"
    else:
        assert not target.exists()


@pytest.mark.parametrize("fault,reason", [
    ("digest", "digest mismatch"), ("reserve", "space during transfer"),
    ("last-reserve", "below reserve after transfer"), ("write", "broken medium"), ("rename", "cannot publish"),
])
def test_unverified_or_incomplete_copy_is_never_published(store, tmp_path, capsys, monkeypatch, fault, reason):
    preview = run(capsys, store)
    target = tmp_path / "failed"
    if fault == "digest":
        source = store / preview["selection"]["artifacts"][AIRGAP]
        source.write_bytes(b"x" * source.stat().st_size)
        assert run(capsys, store) == preview
    elif fault in ("reserve", "last-reserve"):
        usage = shutil.disk_usage

        def drain(path):
            result = usage(path)
            marker = "blobs" if fault == "reserve" else "transfer.json"
            return result._replace(free=0) if (path / marker).exists() else result

        monkeypatch.setattr(shutil, "disk_usage", drain)
    elif fault == "write":
        def broken_write(path, data):
            assert path.name == "transfer.json"
            raise OSError("broken medium")

        monkeypatch.setattr(Path, "write_bytes", broken_write)
    else:
        def fail_publish(path, destination):
            assert destination == target / "materials" and (path / "transfer.json").is_file()
            raise OSError("cannot publish")

        monkeypatch.setattr(Path, "rename", fail_publish)
    assert reason in reject(capsys, store, *copy(target, preview, reserve=1))
    assert not list(target.iterdir())


@pytest.mark.parametrize("fault", ["receipt", "catalog", "payload", "link", "pin"])
def test_received_paths_and_digests_cannot_override_the_checkout(store, tmp_path, capsys, fault):
    target = tmp_path / "kit"
    preview = run(capsys, store)
    run(capsys, store, *copy(target, preview))
    plan, pin = preview["selection"], preview["selection_sha256"]
    moved = target / "materials"
    if fault in ("receipt", "pin"):
        path = moved / "transfer.json"
        path.write_bytes(path.read_bytes().replace(b"blobs/", b"../xx/"))
        if fault == "pin":
            pin = sha256(path.read_bytes()).hexdigest()
    elif fault == "catalog":
        path = moved / plan["tools_catalog"]
        path.write_bytes(path.read_bytes().replace(b"cached", b"failed"))
    else:
        path = moved / plan["artifacts"]["seaweedfs.archive"]
        if fault == "link":
            path.symlink_to(path.rename(tmp_path / "untrusted"))
        else:
            path.write_bytes(b"x" * path.stat().st_size)
    reject(capsys, moved, "--verify", "--selection-sha256", pin)


@pytest.mark.parametrize("fault", ["payload-link", "receipt-replaced", "catalog-edited"])
def test_verification_refuses_changed_inputs_even_after_the_first_check(store, tmp_path, capsys, monkeypatch, fault):
    target = tmp_path / "kit"
    preview = run(capsys, store)
    run(capsys, store, *copy(target, preview))
    moved = target / "materials"
    original = kit.copy_digest
    changed = False

    def replace_during_hash(stream):
        nonlocal changed
        if not changed:
            changed = True
            if fault == "payload-link":
                payload = moved / preview["selection"]["artifacts"]["seaweedfs.archive"]
                payload.symlink_to(payload.rename(tmp_path / "moved"))
            elif fault == "receipt-replaced":
                path = moved / "transfer.json"
                replacement = tmp_path / "other"
                replacement.write_bytes(path.read_bytes())
                replacement.replace(path)
            else:
                path = moved / kit.TOOLS
                path.write_bytes(path.read_bytes().replace(b"cached", b"failed"))
        return original(stream)

    monkeypatch.setattr(kit, "copy_digest", replace_during_hash)
    reject(capsys, moved, "--verify", "--selection-sha256", preview["selection_sha256"])
    assert changed


@pytest.mark.parametrize("name", ["postgres.index", "sha256sum-amd64.txt"])
def test_metadata_corruption_fails_before_creating_a_destination(store, tmp_path, capsys, name):
    target = tmp_path / "kit"
    preview = run(capsys, store)
    path = store / preview["selection"]["artifacts"][name]
    path.write_bytes(b"x" * path.stat().st_size)
    assert "digest" in reject(capsys, store, *copy(target, preview))
    assert not target.exists()


@pytest.mark.parametrize("fault", ["manifest", "sha256sum-amd64.txt", HELM + ".sha256sum"])
def test_checksums_and_platform_must_agree_even_when_each_file_is_pinned(store, tmp_path, capsys, fault):
    if fault == "manifest":
        path = kit.ROOT / SERVICES
        data = json.loads(path.read_bytes())
        data["services"]["postgres"]["manifest"] = "sha256:" + "a" * 64
    else:
        path = kit.ROOT / BOOT
        data = json.loads(path.read_bytes())
        data["files"][fault] = blob(store, b"a" * 64 + b"  k3s\n")
    save(path, data)
    preview = run(capsys, store)
    target = tmp_path / "kit"
    error = reject(capsys, store, *copy(target, preview))
    assert ("manifest" if fault == "manifest" else "checksum mismatch") in error
    assert not target.exists()


@pytest.mark.parametrize("filename", [BOOT, TOOLS, SERVICES, IMAGES, "config/requirements/postgres.lock.txt"])
def test_input_locks_cannot_redirect_to_an_external_file(store, tmp_path, capsys, filename):
    file = kit.ROOT / filename
    file.symlink_to(file.rename(tmp_path / "outside"))
    assert "Indirect" in reject(capsys, store)


def test_rejects_a_duplicate_lock_field_instead_of_using_the_last_value(store, capsys):
    lock = kit.ROOT / BOOT
    lock.write_text('{"files": {}, ' + lock.read_text()[1:])
    assert "Duplicate" in reject(capsys, store)


@pytest.mark.parametrize("fault", ["architecture", "wheel", "service", "unexpected", "helm-size", "bool-size"])
def test_boot_inventory_must_match_platform_locks(store, capsys, fault):
    path = kit.ROOT / {"service": IMAGES, "helm-size": TOOLS}.get(fault, BOOT)
    data = json.loads(path.read_bytes())
    if fault == "architecture":
        row = data["wheels"]["pyyaml"]
        row["filename"] = row["filename"].replace("x86_64", "aarch64")
    elif fault == "wheel":
        data["wheels"]["psycopg"]["sha256"] = "0" * 64
    elif fault == "service":
        data["postgres"]["digest"] = "sha256:" + "0" * 64
    elif fault == "helm-size":
        data["helm"]["size"] = 64 * 2**20 + 1
    elif fault == "bool-size":
        data["files"]["k3s"]["bytes"] = True
    else:
        data["files"]["../secret"] = data["files"]["k3s"]
    save(path, data)
    reject(capsys, store)
