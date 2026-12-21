"""The image owns the CUDA library and must match both committed identities."""

from hashlib import sha256
import json
from pathlib import Path
import tarfile
from types import SimpleNamespace

import pytest

from scripts.dev import build_capability_image as build, maniskill_physics as physics, plan_image_release


ROOT = Path(__file__).resolve().parents[2]
RECIPE = Path("config/runtime-specs/maniskill/generation-image-build.json")


def example(tmp_path):
    path = tmp_path / "raw"
    path.write_bytes(b"example library")
    row = {"path": physics.LIBRARY, "size_bytes": path.stat().st_size, "sha256": sha256(path.read_bytes()).hexdigest()}
    return path, row


def reader(row):
    def read(path):
        assert path == physics.LOCK
        return json.dumps({"physx_library": row}).encode()
    return read


def test_ordinary_archive_is_reproducible_and_does_not_replace_a_previous_build(tmp_path):
    path, row = example(tmp_path)
    first = physics.prepare(path, tmp_path / "incoming", row)
    assert physics.prepare(path, tmp_path / "new", row) == first
    dest = tmp_path / "incoming" / physics.ARCHIVE
    assert first == {"filename": dest.name, "bytes": dest.stat().st_size, "sha256": sha256(dest.read_bytes()).hexdigest()}
    with tarfile.open(dest) as archive:
        member, = archive.getmembers()
        assert member.isfile() and member.name == physics.MEMBER and member.mode == 0o444
        assert archive.extractfile(member).read() == path.read_bytes()
    with pytest.raises(FileExistsError):
        physics.prepare(path, tmp_path / "incoming", row)
    assert sha256(dest.read_bytes()).hexdigest() == first["sha256"]
    with pytest.raises(ValueError, match="digest"):
        physics.prepare(path, tmp_path / "bad", dict(row, sha256="0" * 64))
    assert not list((tmp_path / "bad").iterdir())
    linked = tmp_path / "link"
    linked.symlink_to(path)
    with pytest.raises(ValueError, match="ordinary"):
        physics.prepare(linked, tmp_path / "bad", row)


@pytest.mark.parametrize("fault", ["none", "name", "payload", "short", "padding", "extra"])
def test_stage_enforces_canonical_payload_even_given_a_new_outer_pin(tmp_path, fault):
    path, row = example(tmp_path)
    item = physics.prepare(path, tmp_path / "incoming", row)
    archive = tmp_path / "incoming" / physics.ARCHIVE
    data = bytearray(archive.read_bytes())
    if fault in {"name", "payload", "padding"}:
        data[{"name": 0, "payload": 512, "padding": -1}[fault]] ^= 1
    if fault == "extra":
        data.extend(b"extra")
    if fault == "short":
        data = data[:513]
    archive.write_bytes(data)
    staged = tmp_path / "stage"
    staged.mkdir()
    item.update(sha256=sha256(data).hexdigest(), bytes=len(data))
    store = SimpleNamespace(blob=lambda digest: archive, indexes_build_input=lambda query: query == item)
    items = build.verify_build_inputs({"build_inputs": [item]}, store)
    if fault == "none":
        assert physics.stage(store, staged, items, reader(row)) == row
        assert (staged / physics.MEMBER).read_bytes() == path.read_bytes()
    else:
        with pytest.raises(ValueError, match="PhysX"):
            physics.stage(store, staged, items, reader(row))
        assert not list(staged.iterdir())


@pytest.mark.parametrize("role, recipe, target", [
    ("gen-maniskill", RECIPE, "maniskill-generation"),
    ("bench-maniskill", RECIPE.with_name("image-build.json"), "maniskill-bench"),
    ("policy-maniskill-torch", RECIPE.with_name("image-build.json"), "maniskill-policy"),
])
def test_build_and_promotion_use_the_same_library(role, recipe, target):
    spec = json.loads((ROOT / recipe).read_bytes())
    assert spec["build_inputs"] == json.loads((ROOT / RECIPE).read_bytes())["build_inputs"]
    args = SimpleNamespace(capability="native", role=role, native_build=recipe)
    assert build.native_recipe(args, ROOT) == (ROOT / recipe, args.role, target)
    row = physics.identity(lambda name: (ROOT / name).read_bytes())
    native = {"physx_library": row, "build_inputs": spec["build_inputs"]}
    plan_image_release.verify_backend(spec, native, args.role, str(recipe), reader(row))
    for changed in (dict(native, physx_library=dict(row, sha256="0" * 64)), dict(native, build_inputs=[]), {}):
        with pytest.raises(ValueError, match="PhysX"):
            plan_image_release.verify_backend(spec, changed, args.role, str(recipe), reader(row))
    with pytest.raises(ValueError, match="Unexpected PhysX"):
        plan_image_release.verify_backend(spec, native, role, "wrong.json", reader(row))
    with pytest.raises(ValueError, match="Unexpected PhysX"):
        plan_image_release.verify_backend(spec, native, "bench-libero", str(recipe), reader(row))
    historical = {k: v for k, v in spec.items() if k != "build_inputs"}
    plan_image_release.verify_backend(historical, {}, role, str(recipe), reader(row))
    with pytest.raises(ValueError, match="Unexpected PhysX"):
        plan_image_release.verify_backend(historical, native, role, str(recipe), reader(row))
    with pytest.raises(ValueError, match="PhysX"):
        physics.identity(reader(dict(row, path="other/lib.so")))
    with pytest.raises(ValueError, match="single"):
        physics.check_inputs([])
