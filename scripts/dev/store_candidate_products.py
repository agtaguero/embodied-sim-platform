"""Keep the original offline build products in content-addressed storage. No installation or promotion."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from . import build_libero_products, build_staged_image as staged, check_robocasa_inputs, check_robotwin_inputs
from . import ingest_image_materials as intake, native_candidate_context as shared, plan_image_updates as updates
from .image_materials import MaterialCatalog


SCHEMA = "sim-platform-offline-products.v1"
WHEEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]*\.whl")
PIN = re.compile("[0-9a-f]{64}")
SELECTION = {
    "bench-libero": {"libero"}, "bench-robotwin": {"sdists", "cuda"},
    "bench-robocasa": {"robocasa"}, "policy-openpi-robocasa": {"openpi", "robocasa"},
    "policy-openpi": {"openpi"}, "policy-octo": {"octo"},
    "bench-robodojo": {"bench-robodojo"}, "policy-pi05-robodojo": {"policy-pi05-robodojo"},
}
GROUPS = {"lerobot"}.union(*SELECTION.values())
# Only local products, locked compiler inputs and their small build records belong here.
MAX_FILE = 96 * 2**20
MAX_TOTAL = 256 * 2**20


def check_name(name):
    parts = name.split("/")
    if (len(parts) not in (2, 3) or parts[0] not in GROUPS
            or (len(parts) == 3 and (parts[0] not in {"libero", "sdists"} or parts[1] not in {"first", "repeat", "proposal"}))
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]*\.(?:whl|json|lock|txt|tar\.xz)", parts[-1])):
        raise ValueError("Unexpected offline product path")


def checked(path, pin, size=None):
    if (not PIN.fullmatch(pin) or path != path.resolve() or not path.is_file()
            or not 0 < path.stat().st_size <= MAX_FILE):
        raise ValueError("Invalid offline product")
    with path.open("rb") as stream:
        data = stream.read(MAX_FILE + 1)
    if (len(data) > MAX_FILE or (size is not None and size != len(data)) or sha256(data).hexdigest() != pin):
        raise ValueError("Product size or digest changed: " + path.name)
    return data


def collect(read, args):
    """Bind independent run bytes before deduplication. Runtime qualification stays with each role."""
    entries = {}
    sources = {}
    wheels = {}
    originals = set()

    def add(name, path, pin, size=None):
        check_name(name)
        if name in entries:
            raise ValueError("Duplicate offline product")
        data = checked(path, pin, size)
        if name.endswith(".whl"):
            info = path.stat()
            identity = (info.st_dev, info.st_ino)
            if info.st_nlink != 1 or identity in originals:
                raise ValueError("Double build outputs may not alias another file")
            originals.add(identity)
        entries[name] = dict(sha256=pin, bytes=len(data))
        sources.setdefault(pin, path)

    def evidence(group, pair, kind):
        directory, pin = pair
        root = Path(directory)
        path = root / ("review.json" if group == "lerobot" else "proposal/review.json")
        report = staged.pinned(path, pin)
        if (report["schema"] != kind or report["release_eligible"] is not False
                or report["installed"] is not False or report["qualified"] is not False):
            raise ValueError("Expected an isolated product receipt")
        add(group + "/" + path.relative_to(root).as_posix(), path, pin)
        return root, report

    def product(group, folder, filename, item):
        if not WHEEL.fullmatch(filename) or filename in wheels:
            raise ValueError("Unexpected or duplicate proposed filename")
        name = group + "/" + filename
        add(name, folder / filename, item["sha256"], item["bytes"])
        wheels[filename] = entries[name]

    root, lib = evidence("libero", args.libero, "sim-platform-libero-double-build.v1")
    lock = json.loads(read(updates.SPECS + "libero/image-inputs/evaluation-products.lock.json"))
    if build_libero_products.product_lock(lib) != lock:
        raise ValueError("LIBERO proof and committed products differ")
    for name, runs in lib["products"].items():
        filename = lib["plan"]["config"]["sources"][name]["wheel"]
        product("libero/proposal", root / "proposal", filename, lock["wheels"][name])
        for run in ("first", "repeat"):
            add("libero/" + run + "/" + filename, root / run / filename, runs[run]["raw_sha256"])
    add("libero/proposal/candidate-image-build.json", root / "proposal/candidate-image-build.json", lib["proposal_sha256"])
    add("libero/proposal/proposed.lock", root / "proposal/proposed.lock", lib["wheel_lock_sha256"])

    root, sdists = evidence("sdists", args.sdists, "sim-platform-candidate-sdist-products.v1")
    if sdists["raw_identical"] is not True:
        raise ValueError("Expected byte-identical sdist runs")
    for row in sdists["products"].values():
        name = row["filename"]
        product("sdists/proposal", root / "proposal", name, row)
        for run in ("first", "repeat"):
            add("sdists/" + run + "/" + name, root / run / name, row["sha256"], row["bytes"])
    add("sdists/proposal/proposed.lock", root / "proposal/proposed.lock", sdists["wheel_lock_sha256"])
    for name, pin in sdists["draft_locks"].items():
        add("sdists/proposal/" + name, root / "proposal" / name, pin)

    root, lerobot = evidence("lerobot", args.lerobot, "sim-platform-openpi-lerobot-build.v1")
    product("lerobot", root, lerobot["product"]["filename"], lerobot["product"])
    add("lerobot/proposed.lock", root / "proposed.lock", lerobot["lock_sha256"])

    def recipe(key):
        return json.loads(read(updates.SPECS + key))

    roles = {
        "openpi": recipe("policy-pi05/openpi-products.lock.json")["wheels"].values(),
        "octo": [recipe("policy-octo/image-inputs/candidate.json")["product"]],
        "bench-robodojo": recipe("robodojo/image-inputs/evaluation-products.lock.json")["products"].values(),
        "policy-pi05-robodojo": recipe("policy-robodojo-pi05/image-inputs/policy-products.lock.json")["products"].values(),
    }
    required = set()
    for group, items in roles.items():
        for row in items:
            name = row["filename"]
            if wheels.get(name) != {"sha256": row["sha256"], "bytes": row["bytes"]}:
                raise ValueError("Wheel differs from role lock: " + name)
            entries[group + "/" + name] = wheels[name]
            required.add(name)
    twin = recipe("robotwin/image-inputs/evaluation.json")["toppra"]
    if wheels.get(twin["filename"]) != {k: twin[k] for k in ("sha256", "bytes")}:
        raise ValueError("RoboTwin wheel differs from lock")
    required.add(twin["filename"])
    if set(wheels) != required | {row["wheel"] for row in lib["plan"]["config"]["sources"].values()}:
        raise ValueError("Unbound proposed products")
    for name, pin in check_robotwin_inputs.cuda_inputs(read("scripts/setup/cuda_build.py")).items():
        add("cuda/" + name, args.cuda_directory / name, pin)
    receipt, pin = args.source_receipt
    check_robocasa_inputs.original_receipt(Path(receipt), pin, recipe("policy-pi05-robocasa/source.json"))
    add("robocasa/source.json", Path(receipt), pin)
    return entries, sources


def validate(entries):
    unique = {}
    total = 0
    for name, row in entries.items():
        check_name(name)
        pin, size = row["sha256"], row["bytes"]
        if (not PIN.fullmatch(pin) or type(size) is not int or not 0 < size <= MAX_FILE
                or unique.setdefault(pin, size) != size):
            raise ValueError("Invalid offline product identity")
        total += size
    if not 0 < total <= MAX_TOTAL:
        raise ValueError("Unexpected product volume")
    return unique, total


def capacity(directory, reserve, size):
    if (directory.resolve() != directory or not directory.is_dir() or reserve < 0
            or shutil.disk_usage(directory).free < size + reserve):
        raise ValueError("Use ordinary storage with enough remaining capacity")


def blob(root, digest):
    return root / "blobs" / "sha256" / digest[:2] / digest


def seal(root, doc, sources, reserve, budget=None):
    unique, total = validate(doc["files"])
    if root.resolve() != root or not (root / "manifests").is_dir():
        raise ValueError("Expected an existing absolute material library")
    raw = intake.encode(doc)
    digest = sha256(raw).hexdigest()
    target = root / "manifests" / ("products-" + digest) / "index.json"
    missing = {}
    for pin, size in unique.items():
        path = blob(root, pin)
        if os.path.lexists(path):
            checked(path, pin, size)
        else:
            missing[pin] = size
    additional = sum(missing.values())
    info = dict(index_sha256=digest, files=len(doc["files"]), objects=len(unique), restored_bytes=total,
                stored_bytes=sum(unique.values()), append_bytes=additional, sealed=False, release_eligible=False)
    if budget is None:
        return info
    if budget != additional:
        raise ValueError("Specify the exact new product bytes from the preview")
    capacity(root, reserve, additional + len(raw))
    with tempfile.TemporaryDirectory(prefix=".products-", dir=root) as scratch:
        directory = Path(scratch)
        for pin, size in missing.items():
            staged._write_new(directory / pin, checked(sources[pin], pin, size))
        staged._write_new(directory / "index.json", raw)
        capacity(root, reserve, 0)
        added = sum(size for pin, size in missing.items() if intake.publish(directory / pin, blob(root, pin), pin))
        for pin, size in unique.items():
            checked(blob(root, pin), pin, size)
        intake.publish(directory / "index.json", target, digest)
    return dict(info, sealed=True, new_blob_bytes=added, index=target.relative_to(root).as_posix())


def restore(index, pin, output, reserve, roles=()):
    doc = staged.pinned(index, pin)
    if len(index.parents) < 3:
        raise ValueError("Expected a product index in the library")
    root = index.parents[2]
    if (index != root / "manifests" / ("products-" + pin) / "index.json" or doc["schema"] != SCHEMA
            or doc["release_eligible"] is not False or not re.fullmatch("[a-f0-9]{40}", doc["source_commit"])
            or os.path.lexists(output)):
        raise ValueError("Require an original product index and a fresh destination")
    entries = doc["files"]
    if roles:
        validate(entries)
        selected = set().union(*(SELECTION[role] for role in roles))
        entries = {k: v for k, v in entries.items() if k.split("/")[0] in selected}
        if selected != {name.split("/")[0] for name in entries}:
            raise ValueError("No products for requested role")
    unique, size = validate(entries)
    capacity(output.parent, reserve, size)
    if output.is_relative_to(root) or output.resolve() != output:
        raise ValueError("Restore outside the original library")
    # A pair of runs may deduplicate to one blob. Materialize independent files for the original run checks.
    with tempfile.TemporaryDirectory(dir=output.parent) as scratch:
        temp = Path(scratch)
        for name, row in entries.items():
            target = temp / name
            target.parent.mkdir(parents=True, exist_ok=True)
            staged._write_new(target, checked(blob(root, row["sha256"]), row["sha256"], row["bytes"]))
        capacity(output.parent, reserve, 0)
        # Acquire a new, empty destination without replacing a pre-existing folder.
        output.mkdir(mode=0o700)
        for member in sorted(temp.iterdir()):
            member.rename(output / member.name)
    return dict(index_sha256=pin, objects=len(unique), files=len(entries), restored_bytes=size,
                source_commit=doc["source_commit"], release_eligible=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = parser.add_subparsers(dest="action", required=True)
    save = actions.add_parser("save", allow_abbrev=False)
    for name in ("catalog", "libero", "sdists", "lerobot", "source-receipt"):
        save.add_argument("--" + name, required=True, nargs=2, metavar=("FILE_OR_DIR", "SHA256"))
    save.add_argument("--cuda-directory", type=Path, required=True)
    save.add_argument("--append-bytes", type=int)
    load = actions.add_parser("restore", allow_abbrev=False)
    load.add_argument("--index", required=True, nargs=2, metavar=("FILE", "SHA256"))
    load.add_argument("--output", required=True, type=Path)
    load.add_argument("--role", choices=sorted(SELECTION), action="append", default=[])
    for cli in (load, save):
        cli.add_argument("--min-free-bytes", type=int, required=True)
    args = parser.parse_args()
    try:
        if args.action == "restore":
            info = restore(Path(args.index[0]), args.index[1], args.output, args.min_free_bytes, args.role)
        else:
            store = MaterialCatalog(*args.catalog, None)
            commit = updates.revision(staged.build.ROOT, "HEAD")
            entries, sources = collect(shared.committed_reader(staged.build.ROOT, commit), args)
            doc = dict(schema=SCHEMA, files=entries, source_commit=commit, release_eligible=False)
            info = seal(store.root, doc, sources, args.min_free_bytes, args.append_bytes)
    except (KeyError, TypeError, AttributeError, ValueError, OSError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(json.dumps(info, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
