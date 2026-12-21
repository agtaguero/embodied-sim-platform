"""Reassemble the locked OpenVLA-OFT candidate without importing, installing or publishing it."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from zipfile import BadZipFile

from . import build_capability_image as build, check_candidate_wheels as wheels
from . import native_candidate_context as shared, plan_image_updates as updates
from .image_materials import MaterialCatalog


ROLE = "policy-openvla-oft"
SPEC = updates.SPECS + "policy-oft/candidate-image-build.json"
SCHEMA = "sim-platform-oft-context.v1"


def recipe(read):
    spec = json.loads(read(SPEC))
    worker, = spec["runtimes"]
    lock, = updates.WHEEL_INPUTS[ROLE]
    imports = {"torch", "torchvision", "transformers", "tokenizers", "peft", "timm", "numpy",
               "tensorflow", "safetensors", "grpc", "google.protobuf"}
    if (build.pinned(spec["base_image"]) == build.pinned(spec["runtime_python_image"])
            or spec["system_packages"] != {"lock": "../maniskill/debian-bookworm-amd64.lock.json",
                                          "lock_sha256": sha256(read(shared.SYSTEM)).hexdigest()}
            or worker["version"] != "3.10" or worker["python"] != "/app/.runtimes/python/worker/bin/python3.10"
            or worker["lock_sha256"] != sha256(read(lock)).hexdigest() or not imports <= set(worker["imports"])):
        raise ValueError("Unexpected OFT base, interpreter, imports or package locks")
    return spec


def review(store, read, commit, reserve, receipt, limit):
    spec = recipe(read)
    report = wheels.check(store, ROLE, read=lambda path: read(path.relative_to(build.ROOT).as_posix()), verify=True)
    providers = report["unverified_editables"]
    if (report["role"] != ROLE or report["target"] != "linux/amd64" or report["python"] != "3.10"
            or report["wheel_lock_sha256"] != spec["runtimes"][0]["lock_sha256"]
            or report["present_payloads_checked"] is not True or set(providers) != {"transformers"}
            or not len(report["present"]) == report["packages"] == report["wheel_pins"] > 0
            or report["missing_sha256"] != {} or report["unresolved"] != {} or report["source_products_unlocked"] != []
            or report["base_dependency_conflicts"] != [] or report["extra_dependency_conflicts"] != []
            or report["unverified_extras"] != {}):
        raise ValueError(f"OFT wheel review incomplete or conflicting ({len(report['missing_sha256'])} missing)")
    # check_candidate_wheels binds the provider to both source declarations.
    # Do not allow a local working directory to stand in for either pack.
    sources = [build.native_source_record(row, read)[0] for row in spec["sources"]]
    packs = [(row["destination"], row["commit"]) for row in sources]
    provider = providers["transformers"]
    if (len(packs) != 2 or (provider["directory"], provider["revision"]) != packs[1]
            or any(key not in store.packs for key in packs)):
        raise ValueError("OFT requires both locked Git packs and the selected Transformers revision")
    source_bytes = sum(2 * store.blob(store.packs[key][0]).stat().st_size for key in packs)
    bases = shared.archive_bases(store, spec, receipt, limit)
    context, platform = shared.prepare_platform(store, read, report, commit, reserve, SPEC, source_bytes=source_bytes)
    base, inventory = build.native_materials(context / SPEC, context, offline=True, store=store, min_free_bytes=reserve)
    runtime, = inventory["runtimes"]
    expected = {name: store.wheels[name] for name in report["present"].values()}
    if (base != spec["base_image"] or runtime["staged_wheels"] != expected
            or inventory["sources"] != sources):
        raise ValueError("Staged OFT materials differ from the reviewed sources or wheels")
    debs = build.debian_packages(context / "native-materials", None, offline=True, store=store)
    materials = store.receipt()
    if materials.get("sources") != [dict(checkout=k, commit=r, origin="git-pack") for k, r in sorted(packs)]:
        raise ValueError("OFT checkout origin changed")
    if shutil.disk_usage(store.scratch).free < reserve:
        raise ValueError("Temporary OFT context exceeded its storage budget")
    return dict(schema=SCHEMA, source_commit=commit, role=ROLE, catalog_sha256=store.checksum,
                proposal_sha256=sha256(read(SPEC)).hexdigest(), base_inputs_sha256=receipt[1], bases=bases,
                platform=platform, worker=expected, wheel_lock_sha256=report["wheel_lock_sha256"],
                system_packages=debs, materials=materials, sources=sources, source_checkouts_checked=True,
                editable_provider=provider, editable_installation_checked=False, built=False, enrolled=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--material-catalog", type=Path, required=True)
    parser.add_argument("--catalog-sha256", required=True)
    parser.add_argument("--scratch-directory", type=Path, required=True)
    parser.add_argument("--scratch-free-bytes", type=int, required=True)
    parser.add_argument("--base-inputs", nargs=2, required=True, metavar=("FILE", "SHA256"))
    parser.add_argument("--max-base-tar-bytes", type=int, required=True)
    options = parser.parse_args(argv)
    try:
        commit = updates.revision(build.ROOT, "HEAD")
        read = shared.committed_reader(build.ROOT, commit)
        receipt = Path(options.base_inputs[0]), options.base_inputs[1]
        with tempfile.TemporaryDirectory(dir=options.scratch_directory) as scratch:
            store = MaterialCatalog(options.material_catalog, options.catalog_sha256, Path(scratch))
            result = review(store, read, commit, options.scratch_free_bytes, receipt, options.max_base_tar_bytes)
    except (OSError, ValueError, TypeError, KeyError, BadZipFile, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
