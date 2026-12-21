"""Reassemble a held OpenPI or RoboCasa inference image offline without executing the runtime."""

import argparse
import csv
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
from tarfile import TarError
import tempfile
from zipfile import BadZipFile
import zlib

from . import build_openpi_lerobot as worker, check_openpi_materials as check, check_robocasa_inputs as robocasa
from . import native_candidate_context as shared, openpi_products as products, plan_image_updates as updates


build = check.build
SCHEMA = "sim-platform-openpi-context.v1"
TARGETS = {check.BASE_ROLE: "openpi-candidate", check.FORK_ROLE: "openpi-robocasa-candidate"}
DOCKERFILE = updates.IMAGES + "Dockerfile.native"
FRAGMENT = updates.IMAGES + "openpi.dockerfile.inc"
PROBE = updates.IMAGES + "native_openpi.py"


def recipe(read):
    return worker.native_spec(read)


def dockerfile(context, read):
    """Use the common native layers up to the source copy, with the pinned, temporary editable builder next."""
    native, fragment = read(DOCKERFILE), read(FRAGMENT)
    marker = b"RUN --network=none python /opt/native-build/install_native.py --install-sources\n"
    prefix, _, _ = native.partition(marker)
    if (native.count(marker) != 1 or prefix.count(b" AS native-dependencies\n") != 1
            or fragment.count(b"FROM native-dependencies AS native-runtime\n") != 1
            or not prefix.endswith(b"COPY --chown=1000:1000 native-materials/sources /app/.runtimes/sources\n")
            or any((context / name).read_bytes() != read(name) for name in (DOCKERFILE, FRAGMENT, PROBE))
            or any(fragment.count(("FROM native-runtime AS " + target + "\n").encode()) != 1
                   for target in TARGETS.values())):
        raise ValueError("Changed native source boundary or OpenPI candidate stages")
    body = prefix + fragment
    (context / DOCKERFILE).write_bytes(body)
    (context / "native-materials/platform-root").write_bytes(read(".sim-platform-root"))
    return sha256(body).hexdigest()


def assemble(store, context, spec, projection, role, lock, external, reserve):
    name = "policy-pi05-robocasa" if role == check.FORK_ROLE else "policy-pi05"
    family = context / updates.SPECS / "policy-pi05"
    with tempfile.NamedTemporaryFile(dir=family) as pins, tempfile.NamedTemporaryFile(dir=family) as descriptor:
        pins.write(lock)
        pins.flush()
        runtime = dict(name=name, python="/app/.runtimes/python/worker/bin/python3.11", version="3.11",
                       lock=Path(pins.name).name, lock_sha256=sha256(lock).hexdigest(),
                       imports=["grpc", "google.protobuf", "numpy", "openpi", "openpi_client"],
                       editable_sources=projection["editable_sources"], resolve_after_editables=True)
        definition = dict(spec, schema="sim-platform-runtime-build.v1", sources=[projection["source"]], runtimes=[runtime])
        descriptor.write(json.dumps(definition).encode())
        descriptor.flush()
        _, inventory = build.native_materials(Path(descriptor.name), context, wheelhouse=external, offline=True,
                                              store=store, min_free_bytes=reserve)
    return inventory


def review(store, read, role, commit, reserve, base, limit, directory, *, repack=None, receipt=None):
    fork = role == check.FORK_ROLE
    if role not in TARGETS or fork != (receipt is not None) or fork != (repack is not None) or reserve < 0:
        raise ValueError("Supply both the original receipt and repack only for the RoboCasa reference")
    if shutil.disk_usage(store.scratch).free < reserve + 128 * 1024**2:
        raise ValueError("Insufficient space for the OpenPI source and product review")

    def absolute(path):
        return read(path.relative_to(build.ROOT).as_posix())

    spec = recipe(read)
    inputs = check.check(store, read=absolute, verify=True, fork_digest=repack)
    selection, candidate = products.select(inputs, role)
    tools = check.build_toolchain(store, True, read=absolute)
    raw = read(products.LOCK)
    rows = products.pins(raw, inputs, tools)
    external = store.scratch / "products"
    lock = products.stage(directory, external, rows, inputs, candidate)
    family = "policy-pi05-robocasa" if fork else "policy-pi05"
    if sha256(lock).hexdigest() != json.loads(raw)["runtime_lock_sha256"][family]:
        raise ValueError("OpenPI worker closure differs from the reviewed product lock")
    policy = None
    if fork:
        (store.scratch / "sources").mkdir()
        policy = robocasa.policy_source(store, read, repack, receipt)

    present = {name: row["filename"] for name, row in inputs["distributions"].items() if name not in rows}
    expected = {row["filename"]: row["sha256"] for name, row in inputs["distributions"].items() if name in present}
    expected.update({row["filename"]: row["sha256"] for row in rows.values()})
    if len(expected) != candidate["package_count"] - 2:
        raise ValueError("Non-unique OpenPI worker materials")
    bases = shared.archive_bases(store, spec, base, limit)
    source_bytes = sum(row["bytes"] for row in rows.values()) + 32 * 1024**2
    context, platform = shared.prepare_platform(store, read, {"present": present}, commit, reserve,
                                                worker.CONFIG, source_bytes=source_bytes)
    inventory = assemble(store, context, spec, inputs["source"]["projection"], role, lock, external, reserve)
    runtime, = inventory["runtimes"]
    source, = inventory["sources"]
    if (runtime["staged_wheels"] != expected or source["commit"] != inputs["source"]["revision"]
            or source["destination"] != "openpi-source"):
        raise ValueError("Staged OpenPI materials differ from the reviewed context")
    materials = context / "native-materials"
    if fork:
        source_root = store.scratch / "sources/openpi-robocasa-source"
        if sha256((source_root / "installation.json").read_bytes()).hexdigest() != policy["receipt_sha256"]:
            raise ValueError("RoboCasa receipt changed")
        source_root.rename(materials / "sources/openpi-robocasa-source")
        inventory["openpi_fork"] = policy
    inventory["openpi_declaration_conflicts"] = candidate["declaration_conflicts"]
    (materials / "inventory.json").write_text(json.dumps(inventory, sort_keys=True) + "\n")
    backend = products.backend(store, tools, materials / "backend")
    debs = build.debian_packages(materials, None, offline=True, store=store)
    dockerfile_sha = dockerfile(context, read)
    if shutil.disk_usage(store.scratch).free < reserve:
        raise ValueError("OpenPI context exceeded its scratch budget")
    return dict(schema=SCHEMA, role=role, source_commit=commit, catalog_sha256=store.checksum,
                base_inputs_sha256=base[1], bases=bases, platform=platform, system_packages=debs, worker=expected,
                materials=store.receipt(), dockerfile_sha256=dockerfile_sha, products_sha256=sha256(raw).hexdigest(),
                products=rows, backend=backend, proposal_sha256=sha256(read(worker.CONFIG)).hexdigest(),
                input_lock_sha256=inputs["lock_sha256"], wheel_lock_sha256=runtime["lock_sha256"],
                tool_lock_sha256=tools["lock_sha256"], editable_sources=runtime["editable_sources"],
                runtime=runtime["name"], selection=selection, package_count=candidate["package_count"],
                declaration_conflicts=candidate["declaration_conflicts"], source=source, policy_source=policy,
                lerobot=inputs["lerobot"], upstream_metadata_satisfied=not fork,
                upstream_differences=inputs["robocasa"]["uv_differences"] if fork else {},
                editable_installation_checked=False, training_verified=False, inference_verified=False,
                built=False, enrolled=False, release_eligible=False)


def validate_scope(options, reviewed):
    directory = options.openpi_products
    if (options.role not in TARGETS or reviewed["role"] != options.role or reviewed["schema"] != SCHEMA
            or directory is None or not directory.is_dir() or directory.resolve() != directory
            or (options.role == check.FORK_ROLE) != (options.source_receipt is not None)
            or (options.role == check.FORK_ROLE) != (reviewed["policy_source"] is not None)):
        raise ValueError("OpenPI requires the reviewed product directory and only RoboCasa uses a source receipt")


def reassemble(store, read, options, expected, commit, base):
    validate_scope(options, expected)
    policy = expected["policy_source"]
    return review(store, read, options.role, commit, options.scratch_free_bytes, base, options.max_base_tar_bytes,
                  options.openpi_products, repack=policy["repack_sha256"] if policy else None,
                  receipt=(options.source_receipt, policy["receipt_sha256"]) if policy else None)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--role", choices=sorted(TARGETS), required=True)
    parser.add_argument("--material-catalog", type=Path, required=True)
    parser.add_argument("--catalog-sha256", required=True)
    parser.add_argument("--openpi-products", type=Path, required=True)
    parser.add_argument("--base-inputs", nargs=2, required=True, metavar=("FILE", "SHA256"))
    parser.add_argument("--max-base-tar-bytes", type=int, required=True)
    parser.add_argument("--scratch-directory", type=Path, required=True)
    parser.add_argument("--scratch-free-bytes", type=int, required=True)
    parser.add_argument("--fork-repack-sha256")
    parser.add_argument("--source-receipt", nargs=2, metavar=("FILE", "SHA256"))
    options = parser.parse_args(argv)
    try:
        commit = updates.revision(build.ROOT, "HEAD")
        read = shared.committed_reader(build.ROOT, commit)
        source = options.source_receipt
        receipt = (Path(source[0]), source[1]) if source else None
        with tempfile.TemporaryDirectory(dir=options.scratch_directory) as tmp:
            store = check.MaterialCatalog(options.material_catalog, options.catalog_sha256, Path(tmp))
            report = review(store, read, options.role, commit, options.scratch_free_bytes,
                            options.base_inputs, options.max_base_tar_bytes, options.openpi_products,
                            repack=options.fork_repack_sha256, receipt=receipt)
    except (KeyError, TypeError, ValueError, AttributeError, OSError, EOFError, BadZipFile, TarError, csv.Error,
            zlib.error, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
