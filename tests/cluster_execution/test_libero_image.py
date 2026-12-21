"""Exercise an unregistered LIBERO target in an isolated recipe tree, with no dependency installs."""

from hashlib import sha256
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from config.kubernetes.images import native_libero as target
from scripts.dev import build_capability_image as build, libero_recipe as proposal

FILES = "config/kubernetes/images/"
DESCRIPTOR = Path("config/runtime-specs/libero/candidate-image-build.json")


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
