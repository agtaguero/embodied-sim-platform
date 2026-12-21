"""Restage the RoboTwin evaluation candidate from locked offline inputs. No compilation here."""

import argparse
import configparser
import csv
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import subprocess
from tarfile import TarError
import tempfile
from types import SimpleNamespace
from zipfile import BadZipFile

from . import build_candidate_sdists as sdists, build_staged_image as staged, check_candidate_wheels as wheels
from . import check_robotwin_inputs as inputs, evaluation_sources, native_candidate_context as shared
from . import robotwin_toolchain as toolkit
from .image_materials import MaterialCatalog
from .ingest_image_materials import wheel_tags


ROLE = inputs.ROLE
SCHEMA = "sim-platform-robotwin-context.v1"
ROOT = "config/runtime-specs/robotwin/"
SPEC = ROOT + "image-inputs/evaluation.json"
TAG = ROOT + "image-inputs/curobo-v0.7.8.ref"
LOCK = "bench-robotwin.wheels.lock.txt"
build = inputs.build


def recipe(read):
    spec = json.loads(read(SPEC), object_pairs_hook=staged._unique)
    runtime = spec["runtime"]
    system = spec["system_packages"]
    if (spec["schema"] != "sim-platform-robotwin-image-inputs.v1" or spec["role"] != ROLE
            or spec["entrypoint"] != ["python", "-m", "local_platform.cluster_pod"]
            or spec["base_image"] == spec["runtime_python_image"]
            or system != {"lock": "../maniskill/debian-bookworm-amd64.lock.json",
                          "lock_sha256": sha256(read(shared.SYSTEM)).hexdigest()}
            or runtime["name"] != "robotwin" or runtime["version"] != "3.11"
            or runtime["python"] != "/app/.runtimes/python/worker/bin/python3.11"
            or runtime["lock"] != LOCK or runtime["install_ffmpeg_tool"] is not True
            or not {"torch", "toppra", "imageio_ffmpeg", "grpc", "google.protobuf"} <= set(runtime["imports"])
            or sha256(read(TAG)).hexdigest() != spec["curobo_tag_sha256"]):
        raise ValueError("Unexpected RoboTwin simulator recipe or cuRobo tag")
    for field in ("base_image", "runtime_python_image"):
        build.pinned(spec[field])
    return spec


def _product_proof(inspected, original):
    """Bind the RoboTwin portion of a shared build without requiring other roles' source packages."""
    plan = inspected["plan"]
    previous = original["plan"]
    config = plan["config"]
    ids = [original["containers"][run + "-3.11"] for run in sdists.isolated.RUNS]
    if (original["schema"] != "sim-platform-candidate-sdist-products.v1" or original["raw_identical"] is not True
            or len(set(ids)) != 2 or any(not re.fullmatch("[0-9a-f]{64}", value) for value in ids)
            or any(previous[key] != plan[key] for key in ("tools", "compiler_archive", "scripts", "timeout", "isolation"))
            or previous["images"]["3.11"] != plan["images"]["3.11"]
            or previous["inputs"][ROLE] != plan["inputs"][ROLE]
            or previous["config"]["sources"]["toppra"] != config["sources"]["toppra"]
            or previous["config"]["python_versions"]["3.11"] != config["python_versions"]["3.11"]
            or any(previous["config"][key] != val for key, val in config.items() if key not in {"sources", "python_versions"})):
        raise ValueError("Unverified toppra runs, source inputs or build tools")


def verify_toppra(inspected, spec, directory, checksum, target):
    if directory.resolve() != directory or not directory.is_dir():
        raise ValueError("Use the original ordinary double-build directory")
    proposal = directory / "proposal"
    original = staged.pinned(proposal / "review.json", checksum)
    _product_proof(inspected, original)
    runtime = inspected["runtimes"][ROLE]
    versions = runtime["versions"]
    pin = spec["toppra"]
    profile = inspected["profiles"]["toppra"]
    if pin["filename"] != profile["wheel"] or "toppra" in runtime["pins"]:
        raise ValueError("Unexpected toppra product name or duplicate pin")
    seen, outputs = set(), []
    for label in (*sdists.isolated.RUNS, "proposal"):
        path = directory / label / pin["filename"]
        if path.resolve() != path:
            raise ValueError("Indirect toppra output")
        outputs.append(sdists.review._read_wheel(path, seen))
    data, repeat, final = outputs
    if data != repeat or data != final or len(data) != pin["bytes"] or sha256(data).hexdigest() != pin["sha256"]:
        raise ValueError("Changed or inconsistent toppra wheels")
    backend = inspected["plan"]["config"]["backend"]["setuptools"]
    checked = sdists.products.product(data, profile, "3.11", versions, backend)
    lock = sdists._lock(versions, {**runtime["pins"], "toppra": pin["sha256"]})
    digest = sha256(lock).hexdigest()
    if (original["products"]["toppra"] != checked or original["draft_locks"][LOCK] != digest
            or digest != spec["runtime"]["lock_sha256"] or staged._read(proposal / LOCK) != lock):
        raise ValueError("RoboTwin wheel lock or original product receipt differs")
    sdists.isolated._write(target / pin["filename"], data)
    return lock, checked


def _dependencies(directory, expected, runtime, pin):
    """Staging verified each digest. Read dependency metadata from those exact files, including extras."""
    def inspect(_store, filename, digest, verify):
        path = directory / filename
        wheel_tags(filename, path)
        return wheels.wheel_metadata(filename, path)

    pins = {**runtime["pins"], "toppra": pin}
    result, _ = wheels.review_wheels(SimpleNamespace(wheels=expected), "3.11", runtime["versions"], pins,
                                     verify=True, inspect_object=inspect)
    if (result["missing_sha256"] or result["base_dependency_conflicts"] or result["extra_dependency_conflicts"]
            or result["unverified_extras"] or result["present"].keys() != runtime["versions"].keys()):
        raise ValueError("Missing wheels or conflicting RoboTwin dependencies")
    return result


def compile_contract(materials, read, spec, runtime, present, target, tools):
    repo = materials / "sources/robotwin-curobo-source"
    source = json.loads(read(ROOT + "source.json"))["curobo"]
    proof = inputs.replay_tag(repo, source, materials.parent / TAG, spec["curobo_tag_sha256"])
    declarations = inputs.requirements(repo, runtime["versions"], present)
    if declarations["missing_declared_packages"]:
        raise ValueError("Missing declared cuRobo build or runtime requirements")
    extensions = inputs.extensions(repo)
    contract = dict(curobo={**source, **proof, **declarations, **extensions}, target=target, tools=tools)
    staged._write_new(materials / "robotwin-build.json", (json.dumps(contract, sort_keys=True) + "\n").encode())
    return contract


def review(store, read, commit, reserve, base, limit, products, products_sha256, compiler_archive, cuda_directory, arch_list):
    if store.scratch is None or store.scratch.resolve() != store.scratch or reserve < 0:
        raise ValueError("Use a private scratch directory and a nonnegative reserve")
    inputs.architecture_list(arch_list)
    spec = recipe(read)
    inspected = sdists.inspect(store, read, [ROLE], base, limit)
    runtime = inspected["runtimes"][ROLE]
    if runtime["python"] != "3.11" or inspected["plan"]["inputs"][ROLE]["unresolved"]:
        raise ValueError("RoboTwin needs the complete CPython 3.11 inventory")
    if shutil.disk_usage(store.scratch).free < reserve + toolkit.SPACE:
        raise ValueError("Insufficient staging capacity")
    house = store.scratch / "verified"
    lock, product = verify_toppra(inspected, spec, products, products_sha256, house)
    report, _ = wheels.review_wheels(store, "3.11", runtime["versions"], runtime["pins"], verify=False)
    if report["missing_sha256"] or store.wheels.get(product["filename"], product["sha256"]) != product["sha256"]:
        raise ValueError("Missing or conflicting RoboTwin distributions")
    target = inputs.torch_target(store, runtime["pins"]["torch"], report["present"]["torch"],
                                 runtime["versions"], arch_list)
    sources = evaluation_sources.selection(read, ROLE)
    records = [build.native_source_record(source, read)[0] for source in sources]
    packs = [(source["checkout"], row["commit"]) for source, row in zip(sources, records, strict=True)]
    if len(set(packs)) != 3 or not set(packs) <= store.packs.keys():
        raise ValueError("All three original RoboTwin source packs are required")
    extra = toolkit.SPACE + product["bytes"] + 3 * sum(store.blob(store.packs[key][0]).stat().st_size for key in packs)
    bases = shared.archive_bases(store, spec, base, limit)
    if bases["runtime_python_image"] != inspected["plan"]["images"]["3.11"]:
        raise ValueError("Use the reviewed CPython worker that built toppra")
    context, platform = shared.prepare_platform(store, read, report, commit, reserve, SPEC, source_bytes=extra)
    descriptor = {key: spec[key] for key in ("base_image", "runtime_python_image", "system_packages")}
    descriptor.update(schema="sim-platform-runtime-build.v1", sources=sources, runtimes=[spec["runtime"]])
    with tempfile.TemporaryDirectory(dir=(context / SPEC).parents[2]) as tmp:
        staged._write_new(Path(tmp) / LOCK, lock)
        path = Path(tmp) / "candidate-image-build.json"
        staged._write_new(path, json.dumps(descriptor).encode())
        image, inventory = build.native_materials(path, context, offline=True, store=store, wheelhouse=house,
                                                 min_free_bytes=reserve)
    expected = {name: store.wheels[name] for name in report["present"].values()}
    expected[product["filename"]] = product["sha256"]
    worker, = inventory["runtimes"]
    if (image != spec["base_image"] or worker["staged_wheels"] != expected or inventory["sources"] != records
            or worker["lock_sha256"] != spec["runtime"]["lock_sha256"]):
        raise ValueError("Staged RoboTwin inventory differs from the selected wheels or sources")
    materials = context / "native-materials"
    checked = _dependencies(materials / "wheels", expected, runtime, product["sha256"])
    checkout = evaluation_sources.verify(materials, records, read, ROLE)
    debs = build.debian_packages(materials, None, offline=True, store=store)
    tools = toolkit.stage(read, compiler_archive, cuda_directory, materials / "robotwin-tools", reserve)
    contract = compile_contract(materials, read, spec, runtime, checked["present"], target, tools)
    receipt = store.receipt()
    if receipt.get("sources") != [dict(checkout=k, commit=r, origin="git-pack") for k, r in sorted(packs)]:
        raise ValueError("Unexpected RoboTwin checkout origin")
    if shutil.disk_usage(store.scratch).free < reserve:
        raise ValueError("RoboTwin context exceeded the staging budget")
    return dict(schema=SCHEMA, role=ROLE, source_commit=commit, catalog_sha256=store.checksum, materials=receipt,
                proposal_sha256=sha256(read(SPEC)).hexdigest(), products_sha256=products_sha256,
                wheel_lock_sha256=worker["lock_sha256"], worker=expected, selected_extras=checked["selected_extras"],
                base_inputs_sha256=base[1], bases=bases, platform=platform, system_packages=debs, sources=records,
                checkout=checkout, torch_cuda_arch_list=arch_list, compiler_inputs=contract, toppra=product,
                double_build_checked=True, compiled=False, built=False, runtime_assets_checked=False,
                enrolled=False, release_eligible=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--material-catalog", type=Path, required=True)
    parser.add_argument("--catalog-sha256", required=True)
    parser.add_argument("--scratch-directory", type=Path, required=True)
    parser.add_argument("--scratch-free-bytes", type=int, required=True)
    parser.add_argument("--base-inputs", nargs=2, required=True, metavar=("FILE", "SHA256"))
    parser.add_argument("--max-base-tar-bytes", type=int, required=True)
    parser.add_argument("--sdist-products", type=Path, required=True)
    parser.add_argument("--products-sha256", required=True)
    parser.add_argument("--compiler-archive", type=Path, required=True)
    parser.add_argument("--cuda-directory", type=Path, required=True)
    parser.add_argument("--torch-cuda-arch-list", type=inputs.architecture_list, required=True)
    args = parser.parse_args(argv)
    try:
        commit = build.git(build.ROOT, "rev-parse", "HEAD")
        read = shared.committed_reader(build.ROOT, commit)
        with tempfile.TemporaryDirectory(dir=args.scratch_directory) as scratch:
            store = MaterialCatalog(args.material_catalog, args.catalog_sha256, Path(scratch))
            result = review(store, read, commit, args.scratch_free_bytes, args.base_inputs, args.max_base_tar_bytes,
                            args.sdist_products, args.products_sha256, args.compiler_archive, args.cuda_directory,
                            args.torch_cuda_arch_list)
    except (ValueError, TypeError, KeyError, OSError, AttributeError, SyntaxError, BadZipFile, TarError, csv.Error,
            configparser.Error, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
