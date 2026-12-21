from hashlib import sha256
import json
from pathlib import Path
import runpy
from zipfile import ZipFile

import pytest

from local_platform.cluster_execution.artifact_store import native_package, robotwin_inputs as inputs, source_layout
from scripts.dev import prepare_robotwin_source
from scripts.validation.verify_evaluation_scene_coverage import verify


EASY = "robotwin-native/serial-easy-v4-bundle"
HARD = "robotwin-native/serial-easy-hard-v4-bundle"


def fixture(root, layout, monkeypatch, *, installed_hard=False):
    root.mkdir()
    assets = root / inputs.SOURCE / "assets"
    spec = Path(__file__).resolve().parents[2] / "config/runtime-specs/robotwin/download_assets.py"
    installer = runpy.run_path(str(spec))
    for area in ("embodiments", "objects", "background_texture"):
        if area == "background_texture" and not installed_hard:
            continue
        (assets / area).mkdir(parents=True)
        (assets / (area + ".zip.revision")).write_text(installer["REVISION"] + "\n")
    installer["write_status"](assets)
    robot = root / inputs.MOUNTS["embodiment"]
    robot.mkdir()
    for side in ("left", "right"):
        (robot / f"curobo_{side}_tmp.yml").write_text(f"{side}: ${{ASSETS_PATH}}/file\n")
        (robot / f"curobo_{side}.yml").write_text("local to the original workstation")
    (assets / "objects/bottle.obj").write_bytes(b"fixture")
    (assets / "objects/skip.py").write_bytes(b"never packed")
    if installed_hard:
        (assets / "background_texture/table.png").write_bytes(b"scene")
    # Keep the registry and real installer receipts. Only the huge mesh index is a fixture.
    base = inputs.FULL_LAYOUT if layout == HARD else inputs.LAYOUT
    index = inputs.index_bytes(root, base)
    monkeypatch.setitem(inputs.INVENTORIES, base, (inputs.INVENTORIES[base][0], sha256(index).hexdigest()))
    return assets


@pytest.mark.parametrize("layout,installed_hard", [(EASY, False), (EASY, True), (HARD, True)])
def test_independent_bundle_mount_and_recovery(tmp_path, monkeypatch, layout, installed_hard):
    root = tmp_path / "checkout"
    assets = fixture(root, layout, monkeypatch, installed_hard=installed_hard)
    registered = source_layout.registration(layout)
    assert source_layout.layout(layout) == {"assets": inputs.SOURCE + "/assets"}
    archive = tmp_path / "source.zip"
    binding = native_package.prepare(root, layout, archive, registered)
    destination = tmp_path / "destination"
    for _ in range(2):
        native_package.unpack(archive, destination, binding, lambda: None, registered, runtime_root="/another/worker")
    mounted = destination / "assets"
    for name in ("runtime-assets.json", "embodiments.zip.revision", "objects.zip.revision"):
        assert (mounted / name).read_bytes() == (assets / name).read_bytes()
    for extra in ("background_texture.zip.revision", "background_texture/table.png"):
        assert (mounted / extra).exists() == (layout == HARD)
    assert not (mounted / "objects/skip.py").exists()
    assert (mounted / "objects/bottle.obj").read_bytes() == b"fixture"
    target = mounted / "embodiments/aloha-agilex/curobo_left.yml"
    assert target.read_text() == f"left: /another/worker/{inputs.SOURCE}/file\n"
    assert (assets / target.relative_to(mounted)).read_text() == "local to the original workstation"
    target.write_bytes(target.read_bytes().replace(b"worker", b"foobar"))
    with pytest.raises(ValueError):
        native_package.unpack(archive, destination, binding, lambda: None, registered, runtime_root="/another/worker")


@pytest.mark.parametrize("defect", ["missing", "revision", "archive", "incomplete", "hard-marker",
                                     "unregistered", "directory", "link"])
def test_installation_evidence_is_not_synthesized(tmp_path, monkeypatch, defect):
    root = tmp_path / "checkout"
    layout = HARD if defect == "hard-marker" else EASY
    assets = fixture(root, layout, monkeypatch, installed_hard=layout == HARD)
    marker = assets / "objects.zip.revision"
    if defect == "missing":
        marker.unlink()
    elif defect in {"directory", "link"}:
        marker.unlink()
        if defect == "link":
            marker.symlink_to(assets / "embodiments.zip.revision")
        else:
            marker.mkdir()
    elif defect == "revision":
        marker.write_text("0" * 40 + "\n")
    elif defect == "hard-marker":
        (assets / "background_texture.zip.revision").unlink()
    else:
        receipt = assets / "runtime-assets.json"
        doc = json.loads(receipt.read_text())
        if defect == "archive":
            doc["archives"]["objects.zip"][1] = "0" * 64
        elif defect == "incomplete":
            doc["completed"]["objects.zip"] = False
        else:
            doc["unregistered"] = "not part of the installer output"
        receipt.write_text(json.dumps(doc, indent=2) + "\n")
    dest = tmp_path / "source.zip"
    registered = source_layout.registration(layout)
    with pytest.raises(ValueError):
        native_package.prepare(root, layout, dest, registered)
    assert not dest.exists()


@pytest.mark.parametrize("layout", [EASY, inputs.LAYOUT])
def test_scene_check_verifies_relocated_yaml_without_rescanning_assets(tmp_path, monkeypatch, layout):
    root = tmp_path / "checkout"
    fixture(root, layout, monkeypatch)
    registered = source_layout.registration(layout)
    archive = tmp_path / "source.zip"
    binding = native_package.prepare(root, layout, archive, registered)
    destination = tmp_path / "destination"
    native_package.unpack(archive, destination, binding, lambda: None, registered, runtime_root="/another/worker")
    assert verify(layout, destination, runtime_root="/another/worker")["configurations"] == 50
    with pytest.raises(ValueError):
        verify(layout, destination, runtime_root="/wrong")
    robot = destination / ("assets/embodiments/aloha-agilex" if layout == EASY else "embodiment")
    yaml = robot / "curobo_right.yml"
    yaml.write_bytes(yaml.read_bytes().replace(b"worker", b"foobar"))
    with pytest.raises(ValueError):
        verify(layout, destination, runtime_root="/another/worker")
    yaml.write_bytes(yaml.read_bytes().replace(b"foobar", b"worker"))
    template = robot / "curobo_right_tmp.yml"
    template.write_bytes(template.read_bytes().replace(b"file", b"trap"))
    with pytest.raises(ValueError):
        verify(layout, destination, runtime_root="/another/worker")


def test_package_cli_keeps_inputs_and_refuses_overwrite(tmp_path, monkeypatch, capsys):
    root = tmp_path / "checkout"
    fixture(root, EASY, monkeypatch)
    target = tmp_path / "runtime-data.zip"
    args = ["--runtime-root", str(root), "--layout", EASY, "--output"]
    with pytest.raises(ValueError):
        prepare_robotwin_source.main([*args, str(root / target.name)])
    with pytest.raises(SystemExit):
        prepare_robotwin_source.main([*args, str(tmp_path / "other.zip")])
    prepare_robotwin_source.main([*args, str(target)])
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["layout"] == EASY
    with pytest.raises(ValueError):
        prepare_robotwin_source.main([*args, str(target)])
    assert sha256(target.read_bytes()).hexdigest() == receipt["archive"]["sha256"]


def test_bundle_checks_receipt_on_read_even_if_outer_lengths_match(tmp_path, monkeypatch):
    root = tmp_path / "checkout"
    fixture(root, EASY, monkeypatch)
    registered = source_layout.registration(EASY)
    archive = tmp_path / "source.zip"
    binding = native_package.prepare(root, EASY, archive, registered)
    tampered = tmp_path / "other.zip"
    with ZipFile(archive) as old, ZipFile(tampered, "w") as new:
        for item in old.infolist():
            data = old.read(item)
            if item.filename.endswith("objects.zip.revision"):
                data = b"0" * len(data)
            new.writestr(item.filename, data)
    with pytest.raises(ValueError):
        native_package.unpack(tampered, tmp_path / "dest", binding, lambda: None, registered)
    assert not (tmp_path / "dest").exists()
