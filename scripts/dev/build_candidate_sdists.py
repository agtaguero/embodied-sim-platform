"""Inspect locked sdist inputs or build them twice in disposable offline CPython workers."""

import argparse
import base64
import csv
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
from tarfile import TarError
import tempfile
from zipfile import BadZipFile, ZipFile
import zlib

from packaging.utils import parse_wheel_filename

from . import build_libero_products as isolated, check_candidate_wheels as wheels, check_libero_products as review
from . import ingest_candidate_wheels as ingest, libero_toolchain, native_candidate_context as shared
from . import offline_docker as docker, offline_oci, sdist_products as products
from .image_materials import MaterialCatalog
from .material_targets import target_environment, target_tags


build = wheels.build
EXTRA = "config/requirements/candidate-sdist-builder.lock.txt"
BACKEND = "config/requirements/native-builder.lock.txt"
WORKER = "scripts/dev/sdist_worker.py"
SCRIPTS = (WORKER, "scripts/dev/build_candidate_sdists.py", "scripts/dev/sdist_products.py",
           isolated.WORKER, isolated.DRIVER, "scripts/dev/libero_products.py", "scripts/dev/check_libero_products.py")
BASES = {"3.10": "libero", "3.11": "robocasa"}
TOOL_BUDGET = 96 * 1024**2


def _images(store, read, base, limit, pythons):
    inputs, catalog = offline_oci.open_inputs(Path(base[0]), base[1])
    if catalog.root != store.root or type(limit) is not int or limit <= 0:
        raise ValueError("Expected a shared offline library and a positive layer budget")
    result = {}
    for version in pythons:
        spec = json.loads(read("config/runtime-specs/" + BASES[version] + "/image-inputs/evaluation.json"))
        reference = build.pinned(spec["runtime_python_image"])
        result[version] = offline_oci.inspect_base(store.root, reference, inputs["known_bases"][reference],
                                                   max_tar_bytes=limit)
    return result


def _tools(store, read, runtimes):
    backend, pins = wheels.wheel_pins(read(BACKEND))
    if backend.keys() != {"packaging", "wheel", "setuptools"}:
        raise ValueError("Unexpected wheel backend")
    extra = {}
    if "bench-robotwin" in runtimes:
        extra, additional = wheels.wheel_pins(read(EXTRA))
        if extra.keys() != {"cython"}:
            raise ValueError("Expected the Cython build tool lock")
        target = runtimes["bench-robotwin"]
        extra["numpy"] = target["versions"]["numpy"]
        pins.update(additional, numpy=target["pins"]["numpy"])
    versions = {**backend, **extra}
    tools = {}
    size, count = 0, 0
    for name, digest in pins.items():
        matches = [f for f, value in store.wheels.items() if value == digest]
        if len(matches) != 1:
            raise ValueError("Missing or ambiguous build tool: " + name)
        filename, = matches
        key, version, _, tags = parse_wheel_filename(filename)
        path = store.blob(digest)
        if key != name or str(version) != versions[name] or path.stat().st_size > 32 * 1024**2:
            raise ValueError("Wrong tool identity or size for " + name)
        info = wheels.inspect(store, filename, digest, True)
        targets = {"3.11"} if name in extra else {r["python"] for r in runtimes.values()}
        for python in targets:
            if (not tags & target_tags(python) or not info
                    or list(wheels.base_conflicts(name, info, versions, target_environment(python)))):
                raise ValueError("Wrong tool target or dependencies for " + name)
        with ZipFile(path) as archive:
            files, expanded = ingest.contents(archive, path.stat().st_size)
        size += expanded
        count += len(files)
        if size > TOOL_BUDGET or count > 6000:
            raise ValueError("Build tools exceed extraction budget")
        ingest.verify_records(path, filename)
        tools[name] = dict(filename=filename, sha256=digest, bytes=path.stat().st_size, expanded_bytes=expanded)
    return backend, extra, tools


def inspect(store, read, roles, base, limit):
    def absolute(path):
        return read(path.relative_to(build.ROOT).as_posix())

    if not roles or len(roles) != len(set(roles)) or set(roles) - products.ROLES.keys():
        raise ValueError("Expected distinct sdist roles")
    inputs, runtimes, sources, profiles = {}, {}, {}, {}
    for role in sorted(roles):
        python, digest, versions, pins, archives, unresolved = wheels.candidates(role, absolute)
        selected = products.ROLES[role]
        if archives.keys() != selected | ({"antlr4-python3-runtime"} if role == "bench-robodojo" else set()):
            raise ValueError("Unexpected sdist set for " + role)
        runtimes[role] = dict(python=python, versions=versions, pins=pins)
        inputs[role] = dict(wheel_lock_sha256=digest, packages=len(versions), python=python,
                            source_lock_sha256=sha256(read(wheels.updates.WHEEL_INPUTS[role][1])).hexdigest(),
                            products=sorted(selected), separate_products=sorted(archives.keys() - selected),
                            unresolved=unresolved)
        for name in sorted(selected):
            row = archives[name]
            if (name in sources or row["bytes"] > products.SOURCE_LIMIT
                    or store.sdists.get(row["filename"]) != row["sha256"]):
                raise ValueError("Missing, oversized or conflicting source for " + name)
            with store.blob(row["sha256"]).open("rb") as stream:
                profiles[name] = products.source_profile(row, stream.read(products.SOURCE_LIMIT + 1))
            sources[name] = dict(filename=row["filename"], sha256=row["sha256"], bytes=row["bytes"],
                                 role=role, python=python, wheel=profiles[name]["wheel"])
    backend, extra, tools = _tools(store, read, runtimes)
    pythons = {r["python"] for r in runtimes.values()}
    compiler = libero_toolchain.locked(absolute) if sources.keys() & products.EXTENSIONS.keys() else None
    config = dict(python_versions={v: target_environment(v)["python_full_version"] for v in sorted(pythons)},
                  sources=sources, backend=backend, toppra_tools=extra, source_date_epoch=1700000000,
                  wheel_umask="022", wheel_limit=products.WHEEL_LIMIT, source_limit=products.EXPANDED_LIMIT)
    plan = dict(config=config, tools=tools, inputs=inputs, images=_images(store, read, base, limit, pythons),
                compiler_archive=compiler["archive"] if compiler else None, timeout=isolated.TIMEOUT,
                isolation=list(isolated.ISOLATION), scripts={key: sha256(read(key)).hexdigest() for key in SCRIPTS})
    if "evdev" in sources:
        plan["evdev_ecodes"] = "upstream ecodes_runtime.py on noexec tmpfs"
    return dict(plan=plan, profiles=profiles, compiler=compiler, runtimes=runtimes)


def stage(store, read, inspected, archive, directory, reserve):
    plan = inspected["plan"]
    if inspected["compiler"]:
        libero_toolchain.prepare(inspected["compiler"], archive=archive, stage=directory / "gcc", reserve=reserve)
    config = plan["config"]
    size, count = 0, 0
    for name, row in plan["tools"].items():
        # setuptools automatically imports Cython when present. Expose it only to toppra.
        root = directory / ("toppra-tools" if name in config["toppra_tools"] else "backend")
        with store.blob(row["sha256"]).open("rb") as stream:
            data = stream.read(row["bytes"] + 1)
        if sha256(data).hexdigest() != row["sha256"]:
            raise ValueError("Changed offline build tool")
        with ZipFile(BytesIO(data)) as wheel:
            files, expanded = ingest.contents(wheel, len(data))
            size += expanded
            count += len(files)
            if size > TOOL_BUDGET or count > 6000:
                raise ValueError("Build tools exceed extraction budget")
            for path, entry in files.items():
                isolated._write(root / path, wheel.read(entry), executable=bool(entry.external_attr >> 16 & 0o111))
    for row in config["sources"].values():
        with store.blob(row["sha256"]).open("rb") as stream:
            data = stream.read(products.SOURCE_LIMIT + 1)
        if sha256(data).hexdigest() != row["sha256"]:
            raise ValueError("Changed source archive")
        isolated._write(directory / row["filename"], data)
    raw = json.dumps(config, sort_keys=True).encode()
    for path in (WORKER, isolated.WORKER):
        isolated._write(directory / Path(path).name, read(path))
    isolated._write(directory / "build.json", raw)
    return sha256(raw).hexdigest()


def run(directory, checksum, plan, label, python, target):
    image = plan["images"][python]["config"]
    if (label not in isolated.RUNS or python not in BASES or not re.fullmatch("sha256:[a-f0-9]{64}", image)
            or "," in str(directory) or directory.resolve() != directory):
        raise ValueError("Invalid build run, image or mount")
    args = ["docker", "create", *isolated.ISOLATION, "--mount", f"type=bind,src={directory},dst=/input,readonly",
            "--entrypoint=/usr/local/bin/python" + python, image, "-ISB", "/input/sdist_worker.py", label, python, checksum]
    container = subprocess.check_output(args, timeout=30, text=True).strip()
    if not re.fullmatch("[0-9a-f]{64}", container):
        raise ValueError("Missing container ID")
    try:
        result = isolated._capture(container)
    finally:
        removed = subprocess.check_output(["docker", "container", "rm", "--force", container], timeout=30, text=True)
        if removed.strip() != container:
            raise ValueError("Unexpected container cleanup result")
    rows = {k: r for k, r in plan["config"]["sources"].items() if r["python"] == python}
    if not isinstance(result, dict) or result.keys() != rows.keys():
        raise ValueError("Incomplete candidate wheels")
    for name, row in rows.items():
        data = base64.b64decode(result[name], validate=True)
        if not 0 < len(data) <= products.WHEEL_LIMIT:
            raise ValueError("Invalid candidate wheel size")
        isolated._write(target / row["wheel"], data)
    return container


def _lock(versions, pins):
    if pins.keys() != versions.keys():
        raise ValueError("Incomplete wheel lock")
    data = "".join(f"{key}=={versions[key]} --hash=sha256:{pins[key]}\n" for key in sorted(pins)).encode()
    if wheels.wheel_pins(data) != (versions, pins):
        raise ValueError("Candidate wheel lock readback differed")
    return data


def compare(inspected, root, containers, commit, catalog, reserve):
    plan = inspected["plan"]
    rows = plan["config"]["sources"]
    runs = {f"{label}-{version}" for label in isolated.RUNS for version in plan["images"]}
    if (containers.keys() != runs or len(set(containers.values())) != len(runs)
            or not all(re.fullmatch("[a-f0-9]{64}", c) for c in containers.values())
            or not re.fullmatch("[a-f0-9]{40}", commit)):
        raise ValueError("Expected independent builds at a single reviewed revision")
    first, repeat = (root / label for label in isolated.RUNS)
    output = root / "proposal"
    review._directories(first, repeat, output, {r["wheel"] for r in rows.values()})
    proposed, receipts, seen = {}, {}, set()
    for name, row in rows.items():
        profile = inspected["profiles"][name]
        filename = row["wheel"]
        left, right = (review._read_wheel(folder / filename, seen) for folder in (first, repeat))
        if left != right:
            raise ValueError("Repeated wheel bytes differ for " + name)
        runtime = inspected["runtimes"][row["role"]]
        receipts[name] = products.product(left, profile, row["python"], runtime["versions"],
                                          plan["config"]["backend"]["setuptools"])
        proposed[filename] = left
    pins = {name: receipt["sha256"] for name, receipt in receipts.items()}
    lock = _lock({name: profile["version"] for name, profile in inspected["profiles"].items()}, pins)
    drafts = {}
    for role, inputs in plan["inputs"].items():
        if inputs["unresolved"] or inputs["separate_products"]:
            continue
        runtime = inspected["runtimes"][role]
        additions = {name: pins[name] for name in inputs["products"]}
        if additions.keys() & runtime["pins"].keys():
            raise ValueError("Refusing to replace a locked wheel")
        key = role + ".wheels.lock.txt"
        proposed[key] = _lock(runtime["versions"], {**runtime["pins"], **additions})
        drafts[key] = sha256(proposed[key]).hexdigest()
    report = dict(schema="sim-platform-candidate-sdist-products.v1", plan=plan, source_commit=commit,
                  catalog_sha256=catalog, containers=containers, raw_identical=True, products=receipts,
                  wheel_lock_sha256=sha256(lock).hexdigest(), draft_locks=drafts, runtime_wheels_checked=False,
                  installed=False, qualified=False, release_eligible=False)
    review.write_proposal(output, proposed, lock, report, reserve)
    return report


def execute(store, read, roles, commit, base, limit, archive, output, reserve, *, compile_wheels):
    inspected = inspect(store, read, roles, base, limit)
    plan = inspected["plan"]
    if inspected["compiler"] and not archive:
        raise ValueError("Provide the locked GCC archive for native extensions")
    if not compile_wheels:
        if inspected["compiler"]:
            libero_toolchain.prepare(inspected["compiler"], archive=archive)
        return dict(plan=plan, built=False, source_commit=commit, catalog_sha256=store.checksum)
    if (not output or output.resolve() != output or os.path.lexists(output) or not output.parent.is_dir()
            or reserve is None or reserve < 0 or os.getuid() != 1000):
        raise ValueError("Expected UID 1000, a new absolute product directory and a storage reserve")
    if shutil.disk_usage(output.parent).free < reserve + 512 * 1024**2:
        raise ValueError("Insufficient space for isolated candidate wheels")
    containers = {}
    with tempfile.TemporaryDirectory(dir=output.parent) as scratch:
        directory = Path(scratch)
        checksum = stage(store, read, inspected, archive, directory, reserve)
        with docker.engine_lock():
            docker.require_local_engine()
            for row in plan["images"].values():
                image = docker.inspect_local(row["config"])
                if not image or image[:2] != (row["config"], "linux/amd64"):
                    raise ValueError("Load each verified CPython base before compiling")
            if build.git(build.ROOT, "status", "--porcelain") or build.git(build.ROOT, "rev-parse", "HEAD") != commit:
                raise ValueError("Build only from a clean reviewed checkout")
            output.mkdir(mode=0o700)
            for label in isolated.RUNS:
                target = output / label
                target.mkdir(mode=0o700)
                for python in sorted(plan["images"]):
                    if shutil.disk_usage(directory).free < reserve + 3 * products.WHEEL_LIMIT * len(inspected["profiles"]):
                        raise ValueError("Insufficient space for candidate wheel outputs")
                    key = f"{label}-{python}"
                    print("Building isolated candidate wheels", key, file=sys.stderr, flush=True)
                    containers[key] = run(directory, checksum, plan, label, python, target)
    report = compare(inspected, output, containers, commit, store.checksum, reserve)
    return dict(built=True, products_sha256=sha256((output / "proposal/review.json").read_bytes()).hexdigest(),
                products=report["products"], draft_locks=report["draft_locks"], qualified=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--role", choices=sorted(products.ROLES), action="append")
    parser.add_argument("--material-catalog", type=Path, required=True)
    parser.add_argument("--catalog-sha256", required=True)
    parser.add_argument("--base-inputs", nargs=2, required=True, metavar=("FILE", "SHA256"))
    parser.add_argument("--max-base-tar-bytes", type=int, required=True)
    parser.add_argument("--compiler-archive", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--min-free-bytes", type=int)
    parser.add_argument("--build", action="store_true", help="Build twice in offline containers, writing drafts only")
    args = parser.parse_args(argv)
    try:
        commit = build.git(build.ROOT, "rev-parse", "HEAD")
        read = shared.committed_reader(build.ROOT, commit)
        store = MaterialCatalog(args.material_catalog, args.catalog_sha256, None)
        result = execute(store, read, args.role or sorted(products.ROLES), commit, args.base_inputs,
                         args.max_base_tar_bytes, args.compiler_archive, args.output, args.min_free_bytes,
                         compile_wheels=args.build)
    except (ValueError, KeyError, TypeError, AttributeError, SyntaxError, OSError, BadZipFile, TarError, csv.Error,
            EOFError, zlib.error, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, isolated.terminate)
    main()
