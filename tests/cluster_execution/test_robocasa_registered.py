"""The regular no-site builder and promotion must bind both source archives and the simulation scope."""

from copy import deepcopy
from hashlib import sha256
import json
import subprocess
import sys

import pytest

from scripts.dev import build_capability_image as build, image_promotion
from scripts.dev import openpi_sources as fork, robocasa_image as casa


RECIPE = "config/runtime-specs/robocasa/evaluation-image-build.json"
ROLE = "bench-robocasa"


def read(path):
    return (build.ROOT / path).read_bytes()


def test_staging_helpers_work_with_only_the_standard_library():
    code = """
import json
from pathlib import Path
import robocasa_image as casa
import openpi_sources as fork
read = lambda name: Path(name).read_bytes()
recipe = json.loads(read('config/runtime-specs/robocasa/evaluation-image-build.json'))
proof = fork.robocasa_fork_inputs(read, recipe)
assert proof['files'] == 150 and not proof['upstream_archive_verified'] and not proof['checkpoint_verified']
assert not casa.simulation_inputs(read, recipe, proof)['upstream_dependencies_satisfied']
"""
    subprocess.run([sys.executable, "-E", "-s", "-S", "-B", "-c",
                    "import sys; sys.path.insert(0,'scripts/dev')\n" + code],
                   cwd=build.ROOT, check=True, timeout=10)


@pytest.mark.parametrize("fault", [
    "pin", "receipt-name", "size", "missing", "extra", "loader", "active", "profile", "alias", "runtime", "role",
])
def test_distinct_source_pins_protocol_and_simulator_selection_are_mandatory(fault):
    recipe = json.loads(read(RECIPE))
    patch = {}
    role = ROLE
    if fault == "pin":
        recipe["openpi_fork"]["lock_sha256"] = "0" * 64
    elif fault == "receipt-name":
        recipe["build_inputs"][1]["filename"] = "installation.json"
    elif fault == "size":
        recipe["build_inputs"][0]["bytes"] += 1
    elif fault == "missing":
        recipe["build_inputs"].pop()
    elif fault == "extra":
        recipe["build_inputs"].append(recipe["build_inputs"][0])
    elif fault in {"loader", "active"}:
        protocol = fork.LOADER_PROTOCOL if fault == "loader" else fork.SIMULATION_PROTOCOL
        path = "config/evaluation-protocols/" + protocol + ".json"
        patch[path] = read(path) + b" "
    elif fault == "profile":
        recipe["robocasa_simulation"]["profile_sha256"] = "0" * 64
    elif fault == "alias":
        recipe["sources"][0]["checkout"] = "robocasa-source"
    elif fault == "runtime":
        recipe["runtimes"][0]["name"] = "generation-robocasa"
    elif fault == "role":
        role = "replay-robocasa"

    def reader(name):
        return patch[name] if name in patch else read(name)

    with pytest.raises(ValueError):
        casa.check_role(role, recipe)
        casa.simulation_inputs(reader, recipe, fork.robocasa_fork_inputs(reader, recipe))


def test_promotion_rechecks_the_original_receipt_scope_and_simulator_evidence(monkeypatch):
    recipe = json.loads(read(RECIPE))
    registration = json.loads(read("config/kubernetes/images/catalog.json"))[ROLE]
    runtime, = recipe["runtimes"]
    proof = fork.robocasa_fork_inputs(read, recipe)
    inventory = {
        "runtime_python_image": recipe["runtime_python_image"], "system_sha256": recipe["system_packages"]["lock_sha256"],
        "catalog_bindings": {}, "sources": [build.native_source_record(s, read)[0] for s in recipe["sources"]],
        "runtimes": [dict(build.runtime_environment(runtime), staged_wheels={})],
        "build_inputs": recipe["build_inputs"], "openpi_fork": proof,
        "robocasa_simulation": casa.simulation_inputs(read, recipe, proof),
    }
    receipt = {
        "role": ROLE, "source_commit": "a" * 40, "native": inventory,
        "material_catalog": {"objects": [row["sha256"] for row in recipe["build_inputs"]]},
        "native_recipe": {"path": RECIPE, "sha256": sha256(read(RECIPE)).hexdigest()},
        "base_images": {"PYTHON_IMAGE": recipe["base_image"], "NATIVE_PYTHON_IMAGE": recipe["runtime_python_image"]},
        "platform_lock_sha256": {k: sha256(build.group_lock(v)).hexdigest()
                                 for k, v in build.platform_requirements(build.ROOT / "config/requirements", "native").items()},
    }
    monkeypatch.setattr(image_promotion, "committed_file", lambda _, path: read(path))
    image_promotion.check_native_inputs(receipt, registration)
    for missing in ("material_catalog", "native"):
        bad = deepcopy(receipt)
        if missing == "material_catalog":
            bad[missing]["objects"].pop()
        else:
            bad[missing]["build_inputs"].pop()
        with pytest.raises(ValueError, match="Build input receipt"):
            image_promotion.check_native_inputs(bad, registration)
    for field, change in [
        ("openpi_fork", {"repack_sha256": "d" * 64}), ("openpi_fork", {"receipt_sha256": "a" * 64}),
        ("openpi_fork", {"upstream_archive_verified": True}), ("openpi_fork", {"checkpoint_verified": True}),
        ("robocasa_simulation", {"upstream_dependencies_satisfied": True}),
        ("robocasa_simulation", {"missing_upstream_requirements": []}),
        ("robocasa_simulation", {"controller_sha256": "e" * 64}),
    ]:
        bad = deepcopy(receipt)
        bad["native"][field].update(change)
        with pytest.raises(ValueError, match="RoboCasa"):
            image_promotion.check_native_inputs(bad, registration)
