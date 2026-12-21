"""Rebuild the held Octo policy context from committed locks and verified offline inputs."""

import argparse
import csv
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import subprocess
from tarfile import TarError
import tempfile
from zipfile import BadZipFile, ZipFile
import zlib

from . import build_capability_image as build, check_candidate_wheels as wheels, evaluation_sources as sources
from . import ingest_candidate_wheels as intake, native_candidate_context as shared, plan_image_updates as updates
from .image_materials import MaterialCatalog


ROLE = "policy-octo"
TARGET = "octo-candidate"
SCHEMA = "sim-platform-octo-context.v1"
CONFIG = updates.SPECS + ROLE + "/image-inputs/candidate.json"
DOCKERFILE = updates.IMAGES + "Dockerfile.native"
FRAGMENT = updates.IMAGES + "octo.dockerfile.inc"
PROBE = updates.IMAGES + "native_octo.py"
PRODUCT = "ml-collections"
DOC = "docs/conf.py"


def recipe(read):
    spec = json.loads(read(CONFIG))
    lock, raw = updates.WHEEL_INPUTS[ROLE]
    product = spec["product"]
    archive, = json.loads(read(raw))["sdists"]
    if (spec["schema"] != "sim-platform-octo-candidate.v1" or spec["role"] != ROLE
            or build.pinned(spec["base_image"]) == build.pinned(spec["runtime_python_image"])
            or spec["system_packages"] != {"lock": "../maniskill/debian-bookworm-amd64.lock.json",
                                           "lock_sha256": sha256(read(shared.SYSTEM)).hexdigest()}
            or spec["wheel_lock_sha256"] != sha256(read(lock)).hexdigest()
            or spec["source_lock_sha256"] != sha256(read(raw)).hexdigest()
            or spec["git_lock_sha256"] != sha256(read(updates.EVALUATION_SOURCES[ROLE])).hexdigest()
            or archive["name"] != PRODUCT or archive["sha256"] != product["source_sha256"]
            or product["filename"] != f'ml_collections-{archive["version"]}-py3-none-any.whl'
            or not re.fullmatch("[a-f0-9]{64}", product["sha256"])
            or type(product["bytes"]) is not int or not 0 < product["bytes"] <= 1024**2
            or spec["docs_conf_sha256"].keys() != {PRODUCT, "optax"}):
        raise ValueError("Wrong Octo base, source or distribution pins")
    return spec


def runtime_lock(spec, review, versions, hashes):
    if (review["role"] != ROLE or review["target"] != "linux/amd64" or review["python"] != "3.10"
            or review["wheel_lock_sha256"] != spec["wheel_lock_sha256"]
            or review["present_payloads_checked"] is not True or review["source_products_unlocked"] != [PRODUCT]
            or not len(review["present"]) == review["packages"] == len(versions) == review["wheel_pins"] + 1
            or review["present"].keys() != versions.keys() or hashes.keys() != versions.keys() - {PRODUCT}
            or review["requested_extras"] != {"jax": ["cuda12-pip"]}
            or review["selected_extras"] != {"jax": ["cuda12-pip"], "etils": ["epath", "epy"]}
            or any(review[key] for key in ("missing_sha256", "unresolved", "base_dependency_conflicts",
                                           "extra_dependency_conflicts", "unverified_extras"))):
        raise ValueError("Incomplete or conflicting Octo wheel inventory")
    hashes = {**hashes, PRODUCT: spec["product"]["sha256"]}
    # Preserve the original JAX extra spelling for the pip bundled in the pinned CPython image.
    extras = {"jax": "[cuda12_pip]", "etils": "[epath,epy]"}
    rows = [f"{name}{extras.get(name, '')}=={version} --hash=sha256:{hashes[name]}"
            for name, version in sorted(versions.items())]
    raw = ("\n".join(rows) + "\n").encode()
    if sha256(raw).hexdigest() != spec["runtime_lock_sha256"] or build.locked_wheel_requirements(raw) != rows:
        raise ValueError("Octo runtime lock differs from its reviewed version")
    return raw


def stage_product(directory, destination, spec, versions, extras):
    if directory.resolve() != directory or not directory.is_dir():
        raise ValueError("Expected an ordinary, absolute Octo product directory")
    row = spec["product"]
    name, digest = row["filename"], row["sha256"]
    source = directory / name
    destination.mkdir(mode=0o700)
    target = destination / name
    if source.stat().st_size != row["bytes"] or build.stage_local_wheel(source, target, {digest}) != digest:
        raise ValueError("Changed ml-collections product")
    records = intake.verify_records(target, name)
    intake.materials.wheel_tags(name, target)
    info = wheels.wheel_metadata(name, target)
    active = {key: extras.get(key, []) for key in versions}
    if list(wheels.base_conflicts(PRODUCT, info, versions, wheels.target_environment("3.10"), extras=active)):
        raise ValueError("The built ml-collections wheel has incompatible dependencies")
    return records


def shared_documentation(product, optax, expected):
    """These wheels both ship a Sphinx config. No shared runtime file may be hidden by the overlap."""
    with ZipFile(product) as ml, ZipFile(optax) as optimizer:
        archives = {PRODUCT: ml, "optax": optimizer}
        files = [{entry.filename for entry in z.infolist() if not entry.is_dir()} for z in archives.values()]
        if files[0] & files[1] != {DOC}:
            raise ValueError("Unexpected shared files between ml-collections and optax")
        for name, archive in archives.items():
            if (archive.getinfo(DOC).file_size > 16384 or sha256(archive.read(DOC)).hexdigest() != expected[name]):
                raise ValueError("Changed Sphinx document in " + name)
    return expected


def dockerfile(context, read):
    data = read(DOCKERFILE)
    marker = b"# Keep per-commit metadata out of the shared runtime and its validation steps."
    prefix, _, _ = data.partition(marker)
    fragment = read(FRAGMENT)
    if (data.count(marker) != 1 or not prefix.rstrip().endswith(b"RUN python /opt/native-build/install_native.py --verify-sources")
            or any((context / name).read_bytes() != read(name) for name in (DOCKERFILE, FRAGMENT, PROBE))
            or fragment.count(("FROM native-runtime AS " + TARGET + "\n").encode()) != 1):
        raise ValueError("Unexpected native runtime boundary or Octo stage")
    body = prefix + fragment
    (context / DOCKERFILE).write_bytes(body)
    return sha256(body).hexdigest()


def assemble(store, context, spec, selection, lock, external, reserve):
    folder = context / updates.SPECS / ROLE
    with tempfile.NamedTemporaryFile(dir=folder) as pins, tempfile.NamedTemporaryFile(dir=folder) as descriptor:
        pins.write(lock)
        pins.flush()
        runtime = dict(name=ROLE, version="3.10", python="/app/.runtimes/python/worker/bin/python3.10",
                       lock=Path(pins.name).name, lock_sha256=spec["runtime_lock_sha256"],
                       imports=["numpy", "grpc", "google.protobuf", "ml_collections", "octo"],
                       editable_source=sources.editable_project("policy-octo-source"), resolve_after_editables=True)
        definition = {key: spec[key] for key in ("base_image", "runtime_python_image", "system_packages")}
        definition.update(schema="sim-platform-runtime-build.v1", runtimes=[runtime], sources=selection)
        descriptor.write(json.dumps(definition).encode())
        descriptor.flush()
        _, inventory = build.native_materials(Path(descriptor.name), context, wheelhouse=external, offline=True,
                                              store=store, min_free_bytes=reserve)
    return inventory


def review(store, read, commit, reserve, base, limit, directory):
    def absolute(path):
        return read(path.relative_to(build.ROOT).as_posix())

    spec = recipe(read)
    selection = sources.selection(read, ROLE)
    packs = []
    for item in selection:
        record, _ = build.native_source_record(item, read)
        packs.append((item["checkout"], record["commit"]))
    if any(key not in store.packs for key in packs):
        raise ValueError("Require both Octo and Simpler policy Git packs")
    _, _, versions, hashes, _, _ = wheels.candidates(ROLE, absolute)
    report = wheels.check(store, ROLE, verify=True, read=absolute)
    lock = runtime_lock(spec, report, versions, hashes)
    product = spec["product"]
    if reserve < 0 or shutil.disk_usage(store.scratch).free < reserve + 2 * product["bytes"]:
        raise ValueError("Insufficient space for ml-collections verification")
    external = store.scratch / "products"
    records = stage_product(directory, external, spec, versions, report["selected_extras"])
    present = {key: value for key, value in report["present"].items() if key != PRODUCT}
    source_bytes = product["bytes"] + sum(2 * store.blob(store.packs[key][0]).stat().st_size for key in packs)
    bases = shared.archive_bases(store, spec, base, limit)
    context, platform = shared.prepare_platform(store, read, {"present": present}, commit, reserve,
                                                CONFIG, source_bytes=source_bytes)
    inventory = assemble(store, context, spec, selection, lock, external, reserve)
    materials = context / "native-materials"
    proof = sources.verify(materials, inventory["sources"], read, ROLE)
    runtime, = inventory["runtimes"]
    expected = {name: store.wheels[name] for name in present.values()}
    expected[product["filename"]] = product["sha256"]
    if runtime["staged_wheels"] != expected or proof["revisions"] != dict(packs):
        raise ValueError("Staged Octo packages or sources differ from the reviewed selection")
    docs = shared_documentation(materials / "wheels" / product["filename"], materials / "wheels" / present["optax"],
                                spec["docs_conf_sha256"])
    debs = build.debian_packages(materials, None, offline=True, store=store)
    digest = dockerfile(context, read)
    if shutil.disk_usage(store.scratch).free < reserve:
        raise ValueError("Temporary Octo context exceeded its storage budget")
    return dict(schema=SCHEMA, source_commit=commit, role=ROLE, catalog_sha256=store.checksum,
                proposal_sha256=sha256(read(CONFIG)).hexdigest(), base_inputs_sha256=base[1], bases=bases,
                platform=platform, worker=expected, wheel_lock_sha256=runtime["lock_sha256"], sources=proof,
                editable_source=runtime["editable_source"], dockerfile_sha256=digest,
                system_packages=debs, materials=store.receipt(), selected_extras=report["selected_extras"],
                source_checkouts_checked=True, product=dict(product, **records), docs_conf_sha256=docs,
                editable_installation_checked=False, built=False, enrolled=False, release_eligible=False)


def validate_scope(options, reviewed):
    directory = options.octo_products
    if (options.role != ROLE or reviewed["role"] != ROLE or reviewed["schema"] != SCHEMA
            or directory is None or not directory.is_dir() or directory.resolve() != directory
            or options.source_receipt is not None):
        raise ValueError("Octo requires the sealed product directory and two catalog Git packs")


def reassemble(store, read, options, expected, commit, base):
    validate_scope(options, expected)
    return review(store, read, commit, options.scratch_free_bytes, base, options.max_base_tar_bytes, options.octo_products)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--material-catalog", type=Path, required=True)
    parser.add_argument("--catalog-sha256", required=True)
    parser.add_argument("--octo-products", type=Path, required=True)
    parser.add_argument("--base-inputs", nargs=2, required=True, metavar=("FILE", "SHA256"))
    parser.add_argument("--max-base-tar-bytes", type=int, required=True)
    parser.add_argument("--scratch-directory", type=Path, required=True)
    parser.add_argument("--scratch-free-bytes", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        commit = updates.revision(build.ROOT, "HEAD")
        read = shared.committed_reader(build.ROOT, commit)
        with tempfile.TemporaryDirectory(dir=args.scratch_directory) as tmp:
            store = MaterialCatalog(args.material_catalog, args.catalog_sha256, Path(tmp))
            result = review(store, read, commit, args.scratch_free_bytes, args.base_inputs,
                            args.max_base_tar_bytes, args.octo_products)
    except (ValueError, TypeError, OSError, EOFError, KeyError, AttributeError, SyntaxError, BadZipFile, TarError,
            csv.Error, zlib.error, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
