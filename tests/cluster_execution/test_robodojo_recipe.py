"""Exercise the standard RoboDojo staging and receipt path without Docker, Kit or installation."""

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from scripts.dev import build_capability_image as build, image_promotion as promotion
from scripts.dev import plan_image_updates as updates, robodojo_candidate as candidate, robodojo_recipe as recipe


def read(name):
    return (build.ROOT / name).read_bytes()


@pytest.mark.parametrize("role", [recipe.BENCH, recipe.POLICY])
def test_registered_role_needs_its_own_docker_target_and_approved_editables(role):
    entry = json.loads(read(updates.CATALOG))[role]
    descriptor = Path(entry["materials"])
    args = SimpleNamespace(capability="native", role=None, native_build=descriptor)
    assert build.native_recipe(args, build.ROOT) == (build.ROOT / descriptor, role, candidate.TARGETS[role])
    args.role = recipe.BENCH if role == recipe.POLICY else recipe.POLICY
    with pytest.raises(ValueError, match="belongs"):
        build.native_recipe(args, build.ROOT)
    spec = json.loads(read(descriptor))
    runtime, = spec["runtimes"]
    assert {k: spec[k] for k in candidate.recipe(read)} == candidate.recipe(read)
    packages = build.editable_packages(runtime)
    if role == recipe.BENCH:
        assert packages == json.loads(read(updates.ROBODOJO_SOURCES))["editable_sources"]
        assert "backend_wheels" not in spec
    else:
        assert [p["distribution"] for p in packages] == ["openpi-client", "openpi"]
        tools = candidate.openpi.build_tool_inputs(read)
        tools.pop("poetry-core")
        expected = candidate.locked_lines({k: row["version"] for k, row in tools.items()},
                                          {k: row["sha256"] for k, row in tools.items()})
        assert build.recipe_lock(build.ROOT / descriptor, spec["backend_wheels"]["lock"]) == expected
    assert "kit-extensions" not in json.dumps(spec)


@pytest.fixture(params=[recipe.BENCH, recipe.POLICY])
def staged(request, tmp_path, monkeypatch):
    role = request.param
    entry = json.loads(read(updates.CATALOG))[role]
    descriptor = entry["materials"]
    spec = json.loads(read(descriptor))
    runtime, = spec["runtimes"]
    review_path = candidate.PRODUCTS[role].replace("-products.", "-review.")
    review = json.loads(read(review_path))
    lock = read(updates.native_lock_path(descriptor, runtime))
    versions, pins = candidate.wheels.wheel_pins(lock)
    # Synthetic filenames stand in for the offline catalog. Keep every actual package and digest.
    worker = {name.replace("-", "_") + "-" + versions[name] + "-py3-none-any.whl": pin for name, pin in pins.items()}
    review["selection_sha256"]["worker"] = sha256(json.dumps(worker, sort_keys=True).encode()).hexdigest()
    files = {
        updates.LOCKS + "local.lock.txt", updates.LOCKS + "platform-roles.json", updates.SPECS + "robodojo/source.json",
        updates.CATALOG, *updates.native_inputs(read, entry, role), candidate.SPEC, candidate.PRODUCTS[role],
        candidate.PROFILES, candidate.dojo.POLICY_SPEC, updates.ROBODOJO_SOURCES, updates.OPENPI_BUILD_TOOLS,
        updates.SPECS + runtime["name"] + "/packages.lock",
    }
    for name in files:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(read(name))
    (tmp_path / review_path).write_text(json.dumps(review))
    records = [build.native_source_record(source, read)[0] for source in spec["sources"]]

    def stage(_wheelhouse, lines, destination, **kwargs):
        if destination.name == "backend":
            tools = candidate.openpi.build_tool_inputs(read)
            tools.pop("poetry-core")
            return {row["filename"]: row["sha256"] for row in tools.values()}
        assert lines == build.locked_wheel_requirements(lock)
        return worker

    monkeypatch.setattr(build, "stage_wheels", stage)
    monkeypatch.setattr(build, "stage_registered_sources", lambda *a, **kw: records)
    monkeypatch.setattr(build, "bind_editable", lambda *args: None)
    base, native = build.native_materials(tmp_path / descriptor, tmp_path, offline=True, store=object())
    monkeypatch.setattr(promotion, "committed_file", lambda commit, name: (tmp_path / name).read_bytes())
    groups = build.platform_groups(lambda name: read(updates.LOCKS + name), "native")
    receipt = {
        "role": role, "source_commit": "a" * 40, "native": native,
        "base_images": {"PYTHON_IMAGE": base, "NATIVE_PYTHON_IMAGE": spec["runtime_python_image"]},
        "native_recipe": {"path": descriptor, "sha256": sha256(read(descriptor)).hexdigest()},
        "platform_lock_sha256": {key: sha256(build.group_lock(lines)).hexdigest() for key, lines in groups.items()},
    }
    return entry, spec, receipt, versions, review


def test_renderer_is_separate_from_shared_system_and_covered_at_publication(staged, tmp_path):
    entry, spec, receipt, *_ = staged
    role = receipt["role"]
    materials = tmp_path / "native-materials"
    renderer = materials / "renderer"
    assert sha256((materials / "system.json").read_bytes()).hexdigest() == spec["system_packages"]["lock_sha256"]
    if role == recipe.POLICY:
        assert "renderer_packages" not in spec and not renderer.exists()
        receipt["native"]["renderer_sha256"] = "0" * 64
        with pytest.raises(ValueError):
            promotion.check_native_inputs(receipt, entry)
        return
    stamp = spec["renderer_packages"]
    path = updates.native_lock_path(entry["materials"], stamp)
    assert path in updates.native_inputs(read, entry, role)
    assert (renderer / "system.json").read_bytes() == read(path)
    assert sha256(read(path)).hexdigest() == receipt["native"]["renderer_sha256"] == stamp["lock_sha256"]
    packages = build.system_requirements(read(path))
    assert {pkg["name"] for pkg in packages} == {"libglu1-mesa", "libopengl0", "libxt6"}
    assert not {pkg["name"] for pkg in packages} & {
        pkg["name"] for pkg in build.system_requirements((materials / "system.json").read_bytes())
    }
    promotion.check_native_inputs(receipt, entry)
    (tmp_path / path).write_bytes(read(path) + b" ")
    with pytest.raises(ValueError, match="locks differ"):
        promotion.check_native_inputs(receipt, entry)


def test_renderer_must_survive_offline_replay_and_duplicate_debs_are_rejected(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    hashes = []
    for name, folder in [("shared", tmp_path), ("graphics", tmp_path / "renderer")]:
        folder.mkdir(exist_ok=True)
        digest = sha256(name.encode()).hexdigest()
        hashes.append(digest)
        (cache / (digest + ".deb")).write_bytes(name.encode())
        package = dict(url="https://deb.debian.org/debian/" + name + ".deb", size=len(name), sha256=digest)
        (folder / "system.json").write_text(json.dumps({"packages": [package]}))
    assert build.debian_packages(tmp_path, cache, offline=True) == sorted(hashes)
    for name, folder, digest in zip(["shared", "graphics"], [tmp_path, tmp_path / "renderer"], hashes, strict=True):
        assert (folder / "debs" / (digest + ".deb")).read_bytes() == name.encode()
    other = tmp_path / "duplicate"
    (other / "renderer").mkdir(parents=True)
    for folder in [other, other / "renderer"]:
        (folder / "system.json").write_bytes((tmp_path / "system.json").read_bytes())
    with pytest.raises(ValueError, match="Duplicate"):
        build.debian_packages(other, cache, offline=True)
    missing = tmp_path / "missing"
    (missing / "renderer").mkdir(parents=True)
    (missing / "system.json").write_text("{}")
    (missing / "renderer/system.json").write_bytes((tmp_path / "renderer/system.json").read_bytes())
    with pytest.raises(ValueError, match="Missing hash-verified"):
        build.debian_packages(missing, None, offline=True, store=SimpleNamespace(debs={}))


def test_standard_inventory_and_private_backend_are_readable_without_site_packages(staged, tmp_path):
    entry, spec, receipt, versions, review = staged
    role, native = receipt["role"], receipt["native"]
    materials = tmp_path / "native-materials"
    assert json.loads((materials / "inventory.json").read_bytes()) == native
    proof = native["robodojo"]
    assert proof["profile"] == review["profile_review"]
    assert proof["packages"] == versions and proof["policy_files"] == 112
    expected = read(updates.native_lock_path(entry["materials"], spec["backend_wheels"])) if role == recipe.POLICY else b""
    assert (materials / "backend/requirements.txt").read_bytes() == expected
    assert len(proof["backend"]) == (6 if role == recipe.POLICY else 0)
    promotion.check_native_inputs(receipt, entry)
    program = """
from pathlib import Path
import json, sys
sys.path.insert(0, sys.argv[1])
import robodojo_recipe
root = Path(sys.argv[2])
role, spec, native = json.load(sys.stdin)
result = robodojo_recipe.proof(role, spec, native, lambda name: (root / name).read_bytes())
assert result == native["robodojo"]
assert not {"packaging", "tomli"} & sys.modules.keys()
"""
    subprocess.run([sys.executable, "-I", "-S", "-B", "-c", program, build.ROOT / "scripts/dev", tmp_path],
                   input=json.dumps([role, spec, native]), text=True, check=True)


@pytest.mark.parametrize("fault", ["proof", "worker", "source", "backend", "profile", "products", "editable", "lock"])
def test_publication_rejects_changes_to_reviewed_software(staged, tmp_path, fault):
    entry, spec, receipt, _, _ = staged
    role, native = receipt["role"], receipt["native"]
    promotion.check_native_inputs(receipt, entry)
    if fault == "proof":
        native["robodojo"]["profile"]["exceptions"][0]["status"] = "resolved"
    elif fault == "worker":
        wheels = native["runtimes"][0]["staged_wheels"]
        wheels["renamed-1.0-py3-none-any.whl"] = wheels.pop(next(iter(wheels)))
    elif fault == "source":
        native["sources"][0]["paths"].append("data")
    elif fault == "backend":
        if "backend_wheels" in native:
            native["backend_wheels"]["wheels"].popitem()
        else:
            native["backend_wheels"] = {"wheels": {}}
    elif fault == "profile":
        (tmp_path / candidate.PROFILES).write_bytes(read(candidate.PROFILES) + b" ")
    elif fault == "products":
        (tmp_path / candidate.PRODUCTS[role]).write_bytes(b"{}")
    elif fault == "editable":
        native["runtimes"][0]["editable_sources"].reverse()
    else:
        path = tmp_path / updates.native_lock_path(entry["materials"], spec["runtimes"][0])
        path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(ValueError):
        promotion.check_native_inputs(receipt, entry)
