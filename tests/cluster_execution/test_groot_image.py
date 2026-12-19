"""The GR00T image can be prepared from immutable inputs without an installed policy."""
from argparse import Namespace
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import runpy
import sys
from zipfile import ZipFile

import pytest

from scripts.dev import build_capability_image as build, image_promotion as promote


FAMILY = Path("config/runtime-specs/policy-groot17")
RECIPE = FAMILY / "image-build.json"


def test_groot_registered_targets_and_official_inputs():
    recipe, role, target = build.native_recipe(
        Namespace(capability="native", native_build=RECIPE, role=None), build.ROOT
    )
    assert (role, target) == ("policy-groot", "groot-policy")
    spec = json.loads(recipe.read_bytes())
    runtime, = spec["runtimes"]
    assert runtime["name"] == "policy-groot17" and runtime["version"] == "3.12"
    raw = build.recipe_lock(recipe, runtime["lock"])
    assert sha256(raw).hexdigest() == runtime["lock_sha256"]
    lines = build.locked_wheel_requirements(raw)
    assert len(lines) == 82
    assert all("file://" not in line and " @ " not in line for line in lines)
    data = build.recipe_lock(recipe, runtime["vendor_wheels"]["lock"])
    assert sha256(data).hexdigest() == runtime["vendor_wheels"]["lock_sha256"]
    pins = build.vendor_inventory(data, lines, "3.12")
    assert set(pins) == {"torch", "torchvision", "flash-attn"}
    assert pins["flash-attn"]["install_as"] == "flash_attn-2.8.3-cp312-cp312-linux_x86_64.whl"
    for name in ("torch", "torchvision"):
        assert pins[name]["filename"] == pins[name]["install_as"]
    source, = spec["sources"]
    assert set(source["paths"]) == {"gr00t", "LICENSE", "ATTRIBUTIONS.md", "pyproject.toml", "uv.lock"}
    original = json.loads((recipe.parent / "source.json").read_bytes())
    assert build.registered_source(original, source["component"]) == (
        original["source_revision"], "https://github.com/NVIDIA/Isaac-GR00T.git"
    )
    with pytest.raises(ValueError, match="source URL"):
        build.registered_source({**original, "source_url": "file:///unregistered"}, "source")
    with pytest.raises(ValueError, match="belongs"):
        build.native_recipe(Namespace(capability="native", native_build=RECIPE, role="bench-libero"), build.ROOT)
    with pytest.raises(ValueError, match="wheelhouse"):
        build.stage_vendor_wheels(recipe, runtime, lines, None, recipe.parent)


def test_official_gr00t_lock_must_identify_all_three_vendor_files(monkeypatch):
    if sys.version_info < (3, 11):
        import tomli
        monkeypatch.setitem(sys.modules, "tomllib", tomli)
    folder = build.ROOT / FAMILY
    check = runpy.run_path(str(folder / "prepare_environment.py"))["official_wheels"]
    pins = json.loads((folder / "pinned-wheels.json").read_bytes())
    rows = [
        {"name": item["package"], "version": item["version"], "wheels": [
            {"url": item["url"], "size": item["size_bytes"], "hash": "sha256:" + item["sha256"]}
        ]} for item in pins
    ]
    assert check(build.ROOT, {"package": rows}) == pins
    for pos in range(len(pins)):
        altered = deepcopy(rows)
        altered[pos]["wheels"][0]["hash"] = "sha256:" + "0" * 64
        with pytest.raises(ValueError, match="official source lock"):
            check(build.ROOT, {"package": altered})


def vendor_fixture(tmp_path, *, metadata="Version: 2.8.3", tag="cp312-cp312-linux_x86_64"):
    cache, output = tmp_path / "cache", tmp_path / "target"
    cache.mkdir()
    output.mkdir()
    wheel = cache / "flash_attn-2.8.3+cu12torch2.9cxx11abiTRUE-cp312-cp312-linux_x86_64.whl"
    with ZipFile(wheel, "w") as z:
        prefix = "flash_attn-2.8.3.dist-info/"
        z.writestr(prefix + "METADATA", "Name: flash_attn\n" + metadata + "\n")
        z.writestr(prefix + "WHEEL", "Tag: " + tag + "\n")
    digest = sha256(wheel.read_bytes()).hexdigest()
    pin = dict(package="flash-attn", version="2.8.3", size_bytes=wheel.stat().st_size, sha256=digest,
               url="https://example.invalid/vendor/" + wheel.name)
    inventory = tmp_path / "pinned.json"
    inventory.write_text(json.dumps([pin]))
    settings = {"vendor_wheels": {"lock": inventory.name, "lock_sha256": sha256(inventory.read_bytes()).hexdigest()},
                "version": "3.12"}
    lines = ["flash-attn==2.8.3 --hash=sha256:" + digest]
    return wheel, output, settings, lines, pin


def test_locked_vendor_variant_preserves_bytes_and_binds_install_name(tmp_path):
    wheel, output, runtime, lines, pin = vendor_fixture(tmp_path)
    old = wheel.read_bytes()

    def stage():
        return build.stage_vendor_wheels(tmp_path / "build.json", runtime, lines, wheel.parent, output)

    first = stage()
    assert stage() == first
    entry = first["flash-attn"]
    assert entry["filename"] == wheel.name and old == (output / entry["install_as"]).read_bytes()
    assert entry["sha256"] == sha256(old).hexdigest() == pin["sha256"]
    wheel.write_bytes(b"x" * len(old))
    with pytest.raises(ValueError, match="altered"):
        stage()
    assert (output / entry["install_as"]).read_bytes() == old
    runtime["vendor_wheels"]["lock_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="inventory differs"):
        stage()


@pytest.mark.parametrize("change", [
    {"metadata": "Version: 2.8.9"}, {"metadata": "Version: 2.8.3\nName: torch"},
    {"tag": "cp311-cp311-linux_x86_64"},
])
def test_registered_hash_does_not_override_wheel_metadata(tmp_path, change):
    wheel, output, runtime, lines, _ = vendor_fixture(tmp_path, **change)
    with pytest.raises(ValueError, match="metadata"):
        build.stage_vendor_wheels(tmp_path / "build.json", runtime, lines, wheel.parent, output)
    assert not list(output.iterdir())


@pytest.mark.parametrize("replacement", [
    "%2Fother.whl", "../other.whl", "flash_attn-2.8.4-cp312-cp312-linux_x86_64.whl",
    "torch-2.8.3-cp312-cp312-linux_x86_64.whl", "flash_attn-2.8.3-cp310-cp310-linux_x86_64.whl",
])
def test_vendor_lock_disallows_implicit_variant_and_untrusted_path(tmp_path, replacement):
    _, _, _, lines, pin = vendor_fixture(tmp_path)
    pin["url"] = "https://example.invalid/" + replacement
    with pytest.raises(ValueError, match="Vendor"):
        build.vendor_inventory(json.dumps([pin]), lines, "3.12")


def test_groot_promotion_rechecks_vendor_names_and_frozen_bytes(monkeypatch):
    def read(commit, name):
        assert commit == "a" * 40
        return (build.ROOT / name).read_bytes()

    monkeypatch.setattr(promote, "committed_file", read)
    recipe = json.loads((build.ROOT / "config/kubernetes/images/catalog.json").read_bytes())["policy-groot"]
    src = (build.ROOT / RECIPE).read_bytes()
    spec = json.loads(src)
    runtime, = spec["runtimes"]
    lines = build.locked_wheel_requirements((build.ROOT / FAMILY / runtime["lock"]).read_bytes())
    pins = build.vendor_inventory((build.ROOT / FAMILY / "pinned-wheels.json").read_bytes(), lines, "3.12")
    registered = json.loads((build.ROOT / FAMILY / "source.json").read_bytes())
    source = {
        "name": "groot17-source", "destination": "groot17-source", "catalog": "policy-groot17",
        "component": "source", "repository": registered["source_url"], "commit": registered["source_revision"],
        "paths": spec["sources"][0]["paths"],
    }
    receipt = {
        "role": "policy-groot", "source_commit": "a" * 40,
        "native_recipe": {"path": RECIPE.as_posix(), "sha256": sha256(src).hexdigest()},
        "base_images": {"PYTHON_IMAGE": spec["base_image"], "NATIVE_PYTHON_IMAGE": spec["runtime_python_image"]},
        "platform_lock_sha256": {
            group: sha256(build.group_lock(lines)).hexdigest()
            for group, lines in build.platform_requirements(build.ROOT / "config/requirements", "native").items()
        },
        "native": {"sources": [source], "runtime_python_image": spec["runtime_python_image"], "catalog_bindings": {},
                   "system_sha256": spec["system_packages"]["lock_sha256"], "runtimes": [{
            **build.runtime_environment(runtime), "vendor_wheels": pins,
            "staged_wheels": {x["install_as"]: x["sha256"] for x in pins.values()},
        }]},
    }
    promote.check_native_inputs(receipt, recipe)
    for changed in [[], [{**source, "commit": "0" * 40}], [{**source, "paths": ["gr00t"]}],
                    [{**source, "destination": "another"}], [{**source, "repository": "https://example.invalid"}]]:
        wrong = deepcopy(receipt)
        wrong["native"]["sources"] = changed
        with pytest.raises(ValueError, match="Native source"):
            promote.check_native_inputs(wrong, recipe)
    wrong = deepcopy(receipt)
    del wrong["native"]["sources"]
    with pytest.raises(ValueError, match="Native source"):
        promote.check_native_inputs(wrong, recipe)
    for key in ("vendor_wheels", "staged_wheels"):
        wrong = deepcopy(receipt)
        wrong["native"]["runtimes"][0][key].clear()
        with pytest.raises(ValueError, match="Vendor wheel"):
            promote.check_native_inputs(wrong, recipe)
