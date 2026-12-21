"""Build the three held LIBERO wheels twice in bounded, offline CPU containers."""

import argparse
import base64
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import stat
import subprocess
import sys
from tarfile import TarError
import tempfile
from time import monotonic
from zipfile import BadZipFile, ZipFile

from . import check_libero_products as check, libero_recipe, libero_toolchain
from . import native_candidate_context as shared, offline_docker as docker
from .build_staged_image import _unique
from .image_materials import MaterialCatalog


build = check.materials.build
ROLE = libero_recipe.ROLE
WORKER = "scripts/dev/libero_wheel_worker.py"
DRIVER = "scripts/dev/build_libero_products.py"
RUNS = ("first", "repeat")
LIMIT = check.products.LIMIT
TIMEOUT = 180
# egl-probe's unmodified setup.py calls "make -j". Keep its recursive Make jobserver bounded.
MAKE = b"""#!/bin/sh
if [ "$#" = 1 ] && [ "$1" = "-j" ]; then
    exec /input/gcc/usr/bin/make -j2
fi
exec /input/gcc/usr/bin/make "$@"
"""
ISOLATION = (
    "--pull=never", "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
    "--user=1000:1000", "--pids-limit=128", "--cpus=2", "--memory=3g", "--memory-swap=3g",
    "--log-driver=none", "--tmpfs=/tmp:rw,nosuid,noexec,nodev,size=512m,mode=1777",
    "--env=NVIDIA_VISIBLE_DEVICES=void", "--env=CUDA_VISIBLE_DEVICES=",
)


def inspect(store, read, base, limit):
    def absolute(path):
        return read(path.relative_to(build.ROOT).as_posix())

    inputs, profiles, settings, pins, versions = check.inspect(store, read=absolute, verify=True)
    image = libero_recipe.inspect(store, absolute, inputs)
    bases = shared.archive_bases(store, image["spec"], base, limit)
    compiler = libero_toolchain.locked(absolute)
    source_rows = json.loads(absolute(check.materials.LOCK))["packages"]
    sources = {p["name"]: dict(filename=p["filename"], sha256=p["sha256"], wheel=profiles[p["name"]]["wheel"])
               for p in source_rows if p["name"] in profiles}
    config = dict(sources=sources, backend=settings["build_constraints"], source_date_epoch=settings["source_date_epoch"],
                  wheel_umask=settings["wheel_umask"], wheel_limit=LIMIT)
    plan = dict(config=config, image=bases["runtime_python_image"],
                tools={key: dict(filename=name, sha256=digest) for key, (name, digest) in pins.items()},
                compiler_archive=compiler["archive"], timeout=TIMEOUT, isolation=list(ISOLATION),
                scripts={name: sha256(read(name)).hexdigest() for name in (WORKER, DRIVER)})
    return dict(inputs=inputs, profiles=profiles, settings=settings, versions=versions, compiler=compiler,
                image=image, bases=bases, plan=plan)


def _write(path, content, *, executable=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(content)
    if executable:
        path.chmod(0o500)
    if path.read_bytes() != content:
        raise ValueError("Build input readback failed")


def stage(store, read, inspected, archive, directory, reserve):
    plan = inspected["plan"]
    libero_toolchain.prepare(inspected["compiler"], archive=archive, stage=directory / "gcc", reserve=reserve)
    budget, entries = 96 * 1024**2, 6000
    for row in plan["tools"].values():
        with store.blob(row["sha256"]).open("rb") as stream:
            data = stream.read(32 * 1024**2 + 1)
        if len(data) > 32 * 1024**2 or sha256(data).hexdigest() != row["sha256"]:
            raise ValueError("Invalid offline build wheel")
        with ZipFile(BytesIO(data)) as wheel:
            for entry in wheel.infolist():
                if entry.is_dir():
                    continue
                key = Path(entry.filename)
                mode = entry.external_attr >> 16
                budget -= entry.file_size
                entries -= 1
                if (not key.parts or key.is_absolute() or ".." in key.parts or str(key) != entry.orig_filename
                        or not stat.S_ISREG(mode) or budget < 0 or entries < 0):
                    raise ValueError("Unexpected or oversized build tool entry")
                _write(directory / "backend" / key, wheel.read(entry), executable=bool(mode & 0o111))
    config = plan["config"]
    for row in config["sources"].values():
        with store.blob(row["sha256"]).open("rb") as stream:
            data = stream.read(LIMIT + 1)
        if len(data) > LIMIT or sha256(data).hexdigest() != row["sha256"]:
            raise ValueError("Changed source archive")
        _write(directory / row["filename"], data)
    raw = json.dumps(config, sort_keys=True).encode()
    _write(directory / "bin/make", MAKE, executable=True)
    _write(directory / "worker.py", read(WORKER))
    _write(directory / "build.json", raw)
    return sha256(raw).hexdigest()


def _capture(container):
    """Enforce wall and byte limits even if a build writes outside the worker's JSON protocol."""
    deadline = monotonic() + TIMEOUT
    with subprocess.Popen(["docker", "start", "--attach", container], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process, selectors.DefaultSelector() as sel:
        output, log = bytearray(), bytearray()
        sel.register(process.stdout, selectors.EVENT_READ, (output, 4 * LIMIT + 4096))
        sel.register(process.stderr, selectors.EVENT_READ, (log, 2 * 1024**2))
        try:
            while sel.get_map():
                ready = sel.select(deadline - monotonic())
                if not ready:
                    raise TimeoutError("LIBERO wheel build timeout")
                for key, _ in ready:
                    buffer, limit = key.data
                    block = os.read(key.fd, 65536)
                    if not block:
                        sel.unregister(key.fileobj)
                    buffer.extend(block)
                    if len(buffer) > limit:
                        raise ValueError("LIBERO wheel output exceeded its byte limit")
            if process.wait(timeout=deadline - monotonic()):
                raise ValueError("LIBERO wheel build failed: " + log[-4096:].decode(errors="replace"))
        finally:
            if process.poll() is None:
                process.kill()
    return json.loads(output, object_pairs_hook=_unique)


def run(directory, checksum, plan, label, target):
    if label not in RUNS or "," in str(directory) or directory.resolve() != directory:
        raise ValueError("Invalid isolated wheel run or mount path")
    image = plan["image"]["config"]
    if not re.fullmatch("sha256:[a-f0-9]{64}", image):
        raise ValueError("Use the exact pinned CPython image")
    args = ["docker", "create", *ISOLATION, "--mount", f"type=bind,src={directory},dst=/input,readonly",
            "--entrypoint=/usr/local/bin/python3.10", image, "-ISB", "/input/worker.py", label, checksum]
    container = subprocess.check_output(args, timeout=30, text=True).strip()
    if not re.fullmatch("[0-9a-f]{64}", container):
        raise ValueError("Missing created container ID")
    try:
        result = _capture(container)
    finally:
        removed = subprocess.check_output(["docker", "container", "rm", "--force", container], timeout=30, text=True)
        if removed.strip() != container:
            raise ValueError("Unexpected container cleanup result")
    if not isinstance(result, dict) or result.keys() != plan["config"]["sources"].keys():
        raise ValueError("Incomplete wheel build")
    target.mkdir(mode=0o700)
    for name, row in plan["config"]["sources"].items():
        data = base64.b64decode(result[name], validate=True)
        if not 0 < len(data) <= LIMIT:
            raise ValueError("Invalid wheel output size")
        _write(target / row["wheel"], data)
    return container


def compare(directory, inspected, commit, containers, output, reserve):
    if (set(containers) != set(RUNS) or len(set(containers.values())) != len(RUNS)
            or not all(re.fullmatch("[a-f0-9]{64}", value) for value in containers.values())
            or not re.fullmatch("[a-f0-9]{40}", commit)):
        raise ValueError("Expected independent build containers and a source revision")
    inputs = inspected["inputs"]
    wheels, lock, receipts = check.compare(
        inspected["profiles"], inspected["versions"], inspected["settings"], inputs,
        directory / "first", directory / "repeat", output)
    drafts = libero_recipe.proposal(inspected["image"], lock)
    report = dict(schema="sim-platform-libero-double-build.v1", role=ROLE, source_commit=commit,
                  plan=inspected["plan"], containers=containers, products=receipts, catalog_sha256=inputs["catalog_sha256"],
                  wheel_lock_sha256=sha256(lock).hexdigest(), packages=inputs["packages"],
                  input_lock_sha256=inputs["lock_sha256"], source_revision=inputs["source_revision"],
                  proposal_sha256=sha256(drafts["candidate-image-build.json"]).hexdigest(),
                  installed=False, qualified=False, release_eligible=False)
    check.write_proposal(output, {**wheels, **drafts}, lock, report, reserve)
    return report


def product_lock(report):
    """Portable lock for code review. Exclude container IDs and discarded, path-dependent CMake files."""
    return dict(schema="sim-platform-libero-products.v1", role=ROLE, plan=report["plan"],
                input_lock_sha256=report["input_lock_sha256"], wheel_lock_sha256=report["wheel_lock_sha256"],
                wheels={name: {k: row["first"][k] for k in ("sha256", "bytes")}
                        for name, row in report["products"].items()})


def execute(store, read, commit, base, limit, archive, output, reserve, *, compile_wheels):
    if (not output.is_absolute() or output.resolve() != output or os.path.lexists(output)
            or not output.parent.is_dir() or reserve < 0 or (compile_wheels and os.getuid() != 1000)):
        raise ValueError("Expected UID 1000, a new absolute product directory and a storage reserve")
    # Compiler, unzipped build wheels, sources and two raw sets plus the canonical wheel set.
    if shutil.disk_usage(output.parent).free < reserve + 512 * 1024**2:
        raise ValueError("Insufficient space for isolated LIBERO products")
    inspected = inspect(store, read, base, limit)
    plan = inspected["plan"]
    with tempfile.TemporaryDirectory(dir=output.parent) as scratch:
        directory = Path(scratch)
        checksum = stage(store, read, inspected, archive, directory, reserve)
        if not compile_wheels:
            return dict(plan=plan, built=False)
        with docker.engine_lock():
            docker.require_local_engine()
            config = plan["image"]["config"]
            image = docker.inspect_local(config)
            if not image or image[:2] != (config, "linux/amd64"):
                raise ValueError("Load the verified worker Python base before compiling")
            if build.git(build.ROOT, "status", "--porcelain") or build.git(build.ROOT, "rev-parse", "HEAD") != commit:
                raise ValueError("Build products only from a clean reviewed checkout")
            output.mkdir(mode=0o700)
            containers = {}
            for label in RUNS:
                if shutil.disk_usage(directory).free < reserve + 9 * LIMIT + 1024**2:
                    raise ValueError("Insufficient space for the wheel outputs")
                print("Building isolated LIBERO products", label, file=sys.stderr, flush=True)
                containers[label] = run(directory, checksum, plan, label, output / label)
    report = compare(output, inspected, commit, containers, output / "proposal", reserve)
    digest = sha256((output / "proposal/review.json").read_bytes()).hexdigest()
    return dict(built=True, products_sha256=digest, proposed_products_lock=product_lock(report))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--material-catalog", type=Path, required=True)
    parser.add_argument("--catalog-sha256", required=True)
    parser.add_argument("--base-inputs", nargs=2, required=True, metavar=("FILE", "SHA256"))
    parser.add_argument("--max-base-tar-bytes", type=int, required=True)
    parser.add_argument("--compiler-archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--min-free-bytes", type=int, required=True)
    parser.add_argument("--build", action="store_true", help="Execute the pinned sources in two offline containers")
    args = parser.parse_args(argv)
    try:
        commit = build.git(build.ROOT, "rev-parse", "HEAD")
        read = shared.committed_reader(build.ROOT, commit)
        store = MaterialCatalog(args.material_catalog, args.catalog_sha256, None)
        result = execute(store, read, commit, args.base_inputs, args.max_base_tar_bytes, args.compiler_archive,
                         args.output, args.min_free_bytes, compile_wheels=args.build)
    except (ValueError, KeyError, TypeError, AttributeError, SyntaxError, OSError, BadZipFile, TarError,
            subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True))


def terminate(signum, _frame):
    # Unwind the active container and temporary input directory on cancellation.
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, terminate)
    main()
