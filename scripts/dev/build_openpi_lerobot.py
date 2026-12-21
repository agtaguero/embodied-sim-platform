"""Prepare the common LeRobot product. Only --build invokes isolated, offline Docker workers."""

import argparse
import csv
from email.parser import BytesHeaderParser
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import subprocess
import sys
from tarfile import TarError
import tempfile
from time import monotonic
from zipfile import BadZipFile, ZipFile
import zlib

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name

from . import check_openpi_materials as check, ingest_candidate_wheels as intake
from . import native_candidate_context as shared, offline_docker as docker, offline_oci
from . import openpi_lerobot as lerobot


build = check.build
CONFIG = check.updates.SPECS + "policy-pi05/openpi-native.json"
DRIVER = "scripts/dev/build_openpi_lerobot.py"
WORKER = "scripts/dev/openpi_wheel_worker.py"
WHEEL = "lerobot-0.1.0-py3-none-any.whl"
LIMIT = 2 * 1024**2
TIMEOUT = 90
ISOLATION = (
    "--pull=never", "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
    "--user=1000:1000", "--pids-limit=128", "--cpus=1", "--memory=1g", "--memory-swap=1g",
    "--log-driver=none", "--tmpfs=/tmp:rw,nosuid,noexec,nodev,size=64m,mode=1777",
    "--env=NVIDIA_VISIBLE_DEVICES=void", "--env=CUDA_VISIBLE_DEVICES=", "--env=HOME=/tmp",
    "--env=SOURCE_DATE_EPOCH=1700000000",
)


def native_spec(read):
    spec = json.loads(read(CONFIG))
    if (spec["schema"] != "sim-platform-openpi-native.v1"
            or build.pinned(spec["base_image"]) == build.pinned(spec["runtime_python_image"])
            or spec["system_packages"] != {"lock": "../maniskill/debian-bookworm-amd64.lock.json",
                                           "lock_sha256": sha256(read(shared.SYSTEM)).hexdigest()}):
        raise ValueError("Invalid OpenPI native inputs")
    return spec


def prepare(store, read, base, limit, directory, reserve):
    def absolute(path):
        return read(path.relative_to(build.ROOT).as_posix())

    # Validate the shared UV edge and selected extras without scanning the unrelated, large GPU payloads.
    inputs = check.check(store, read=absolute)
    source = inputs["lerobot"]
    if not source["source_verified"] or source["version"] != "0.1.0":
        raise ValueError("Missing reviewed LeRobot source")
    pin = lerobot.contract(absolute, source["revision"])
    checkout = directory / "project"
    lerobot.stage(store.repository(lerobot.CHECKOUT, pin["revision"]), pin, checkout, reserve)
    project, _ = lerobot.inspect(checkout, pin, source["version"])
    (checkout / ".git").rename(directory.parent / "omitted-git")
    backend = check.build_tool_inputs(absolute)["poetry-core"]
    info = check.wheels.inspect(store, backend["filename"], backend["sha256"], True, backend["bytes"])
    if not info or list(check.wheels.base_conflicts("poetry-core", info, {}, check.ENV)):
        raise ValueError("Missing or incompatible Poetry Core wheel")
    path = directory / "backend.whl"
    shutil.copyfile(store.blob(backend["sha256"]), path)
    if sha256(path.read_bytes()).hexdigest() != backend["sha256"]:
        raise ValueError("Changed Poetry Core bytes")
    intake.verify_records(path, backend["filename"])
    reference = native_spec(read)["runtime_python_image"]
    doc, catalog = offline_oci.open_inputs(Path(base[0]), base[1])
    if catalog.root != store.root:
        raise ValueError("Expected worker and materials from the same store")
    image = offline_oci.resolve_base(store.root, reference, doc["known_bases"][reference])
    verified = offline_oci.inspect_image(image, max_tar_bytes=limit)
    plan = dict(source=source, backend=backend, image=dict(verified, reference=reference, diff_ids=list(image.diff_ids)),
                wheel=WHEEL, python=check.ENV["python_full_version"], isolation=list(ISOLATION), timeout=TIMEOUT,
                scripts={name: sha256(read(name)).hexdigest() for name in (WORKER, DRIVER)})
    return project, plan


def capture(container):
    """Bound the attach channel as well as the worker. Always leave cleanup to the container owner."""
    deadline = monotonic() + TIMEOUT
    with subprocess.Popen(["docker", "start", "--attach", container], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process, selectors.DefaultSelector() as sel:
        data, log = bytearray(), bytearray()
        sel.register(process.stdout, selectors.EVENT_READ, data)
        sel.register(process.stderr, selectors.EVENT_READ, log)
        try:
            while sel.get_map():
                events = sel.select(deadline - monotonic())
                if not events:
                    raise TimeoutError("LeRobot wheel build timed out")
                for key, _ in events:
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        sel.unregister(key.fileobj)
                    key.data.extend(chunk)
                    if len(key.data) > LIMIT:
                        raise ValueError("LeRobot build output limit exceeded")
            if process.wait(timeout=deadline - monotonic()):
                raise ValueError("LeRobot wheel build failed: " + log[-4096:].decode(errors="replace"))
        finally:
            if process.poll() is None:
                process.kill()
    return bytes(data)


def run(directory, plan, worker):
    image = plan["image"]["config"]
    if (not re.fullmatch("sha256:[a-f0-9]{64}", image) or "," in str(directory) or directory.resolve() != directory
            or sha256(worker).hexdigest() != plan["scripts"][WORKER]):
        raise ValueError("Unexpected worker or invalid isolated mount")
    args = ["docker", "create", *ISOLATION, "--mount", f"type=bind,src={directory},dst=/input,readonly",
            "--entrypoint=/usr/local/bin/python3.11", image, "-ISB", "-c", worker.decode(), plan["python"],
            plan["source"]["content_sha256"], plan["backend"]["sha256"], WHEEL]
    container = subprocess.check_output(args, timeout=30, text=True).strip()
    if not re.fullmatch("[a-f0-9]{64}", container):
        raise ValueError("Missing created container ID")
    try:
        return container, capture(container)
    finally:
        removed = subprocess.check_output(["docker", "container", "rm", "--force", container], timeout=30, text=True)
        if removed.strip() != container:
            raise ValueError("Unexpected container cleanup result")


def requirements(rows):
    result = {}
    for req in map(Requirement, rows):
        if req.marker and not req.marker.evaluate(check.ENV):
            continue
        name = canonicalize_name(req.name)
        if name in result or req.url:
            raise ValueError("Unexpected dependency in the LeRobot product")
        result[name] = (req.specifier, sorted(map(canonicalize_name, req.extras)))
    return result


def validate(path, checkout, project, plan):
    """A reproducible wheel must also ship exactly the selected upstream package and license."""
    with ZipFile(path) as archive:
        files, total = intake.contents(archive, path.stat().st_size)
        folder = "lerobot-0.1.0.dist-info/"
        expected = {p.relative_to(checkout).as_posix(): p for p in (checkout / "lerobot").rglob("*") if p.is_file()}
        expected[folder + "LICENSE"] = checkout / "LICENSE"
        if (total > 2 * LIMIT or files.keys() != expected.keys() | {folder + n for n in ("WHEEL", "METADATA", "RECORD")}
                or any(archive.read(name) != source.read_bytes() for name, source in expected.items())):
            raise ValueError("LeRobot wheel contents differ from the source selection")
        header = BytesHeaderParser().parsebytes(archive.read(folder + "WHEEL"))
        if (header.get_all("Generator") != ["poetry-core " + plan["backend"]["version"]]
                or header.get_all("Tag") != ["py3-none-any"] or header["Root-Is-Purelib"].lower() != "true"):
            raise ValueError("Unexpected LeRobot wheel target or generator")
    records = intake.verify_records(path, WHEEL)
    info = check.wheels.wheel_metadata(WHEEL, path)
    if (SpecifierSet(info["Requires-Python"]) != SpecifierSet(project["requires-python"])
            or requirements(info.get_all("Requires-Dist", [])) != requirements(project["dependencies"])):
        raise ValueError("LeRobot product dependencies differ from the reviewed project")
    return dict(records, filename=WHEEL, bytes=path.stat().st_size, sha256=sha256(path.read_bytes()).hexdigest())


def execute(store, read, commit, base, limit, output, reserve, *, compile_wheel):
    if (not output.is_absolute() or output.resolve() != output or os.path.lexists(output)
            or not output.parent.is_dir() or reserve < 0 or limit <= 0 or (compile_wheel and os.getuid() != 1000)):
        raise ValueError("Expected UID 1000, a fresh absolute product directory and valid storage budgets")
    if shutil.disk_usage(output.parent).free < reserve + 64 * 1024**2:
        raise ValueError("Insufficient space for the LeRobot product")
    scratch = Path(store.scratch)
    directory = scratch / "input"
    directory.mkdir(mode=0o700)
    project, plan = prepare(store, read, base, limit, directory, reserve)
    report = dict(schema="sim-platform-openpi-lerobot-build.v1", source_commit=commit, catalog_sha256=store.checksum,
                  plan=plan, built=False, installed=False, qualified=False, release_eligible=False)
    if not compile_wheel:
        return report
    with docker.engine_lock():
        docker.require_local_engine()
        image = plan["image"]
        if docker.inspect_local(image["config"]) != (image["config"], "linux/amd64", image["diff_ids"]):
            raise ValueError("Load the pinned CPython 3.11 base before building")
        if build.git(build.ROOT, "status", "--porcelain") or build.git(build.ROOT, "rev-parse", "HEAD") != commit:
            raise ValueError("Build only from a clean reviewed checkout")
        print("Building LeRobot in two isolated CPU containers", file=sys.stderr, flush=True)
        first, data = run(directory, plan, read(WORKER))
        second, repeated = run(directory, plan, read(WORKER))
    if first == second or not 0 < len(data) <= LIMIT or data != repeated:
        raise ValueError("Expected byte-identical outputs from two independent containers")
    proposal = scratch / "proposal"
    proposal.mkdir(mode=0o700)
    product = proposal / WHEEL
    product.write_bytes(data)
    verified = validate(product, directory / "project", project, plan)
    lock = f'lerobot==0.1.0 --hash=sha256:{verified["sha256"]}\n'.encode()
    report.update(built=True, containers=[first, second], product=verified, lock_sha256=sha256(lock).hexdigest())
    (proposal / "proposed.lock").write_bytes(lock)
    (proposal / "review.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    output.mkdir(mode=0o700)
    for path in proposal.iterdir():
        with (output / path.name).open("xb") as dest:
            dest.write(path.read_bytes())
        if (output / path.name).read_bytes() != path.read_bytes():
            raise ValueError("Failed LeRobot product readback")
    return dict(report, review_sha256=sha256((output / "review.json").read_bytes()).hexdigest())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--material-catalog", type=Path, required=True)
    parser.add_argument("--catalog-sha256", required=True)
    parser.add_argument("--base-inputs", nargs=2, required=True, metavar=("FILE", "SHA256"))
    parser.add_argument("--max-base-tar-bytes", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--min-free-bytes", type=int, required=True)
    parser.add_argument("--build", action="store_true", help="Execute two bounded Docker builds after review")
    args = parser.parse_args(argv)
    try:
        commit = build.git(build.ROOT, "rev-parse", "HEAD")
        read = shared.committed_reader(build.ROOT, commit)
        with tempfile.TemporaryDirectory(dir=args.output.parent) as tmp:
            store = check.MaterialCatalog(args.material_catalog, args.catalog_sha256, tmp)
            report = execute(store, read, commit, args.base_inputs, args.max_base_tar_bytes, args.output,
                             args.min_free_bytes, compile_wheel=args.build)
    except (ValueError, KeyError, TypeError, AttributeError, OSError, EOFError, BadZipFile, TarError, csv.Error,
            subprocess.SubprocessError, zlib.error) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2, sort_keys=True))


def terminate(signum, _frame):
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, terminate)
    main()
