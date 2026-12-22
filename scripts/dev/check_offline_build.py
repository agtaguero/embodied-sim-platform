"""Check committed image inputs, archived bases and (by request) local Docker visibility.

This command never pulls, imports, builds or releases images.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess

if __package__:
    from . import build_capability_image as build, offline_docker, offline_staging, plan_image_updates as updates
    from .image_materials import MaterialCatalog
    from .offline_oci import inspect_image, open_inputs, resolve_base
else:
    import build_capability_image as build
    import offline_docker
    import offline_staging
    import plan_image_updates as updates
    from image_materials import MaterialCatalog
    from offline_oci import inspect_image, open_inputs, resolve_base


DEFAULTS = ("PYTHON_IMAGE", "NODE_IMAGE", "WEB_IMAGE", "EXPORT_PYTHON_IMAGE")
CHAIN_SCHEMA = "sim-platform-catalog-chain.v1"
MAX_CHAIN_BYTES = 2**20


def catalog_arguments(parser):
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--extend-catalog", action="append", nargs=2, metavar=("FILE", "SHA256"), default=[],
                       help="Additive catalog and independent pin. Repeat in order from the original batch")
    group.add_argument("--catalog-chain", action="append", nargs=2, metavar=("FILE", "SHA256"),
                       help="One pinned catalog_chain.py manifest for these inputs")


def catalog_batch(name):
    if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", name):
        raise ValueError("Expected an ordinary catalog batch name")
    return name


def catalog_extensions(args, inputs, checksum):
    """Expand only the pinned list. Every consumer still verifies the inputs and each additive transition."""
    if not args.catalog_chain:
        return args.extend_catalog
    if len(args.catalog_chain) != 1:
        raise ValueError("Supply a single --catalog-chain")
    filename, pin = args.catalog_chain[0]
    path = Path(filename).absolute()
    if path != path.resolve() or not path.is_file():
        raise ValueError("Expected an ordinary catalog chain file")
    with path.open("rb") as stream:
        raw = stream.read(MAX_CHAIN_BYTES + 1)
    if len(raw) > MAX_CHAIN_BYTES or sha256(raw).hexdigest() != pin:
        raise ValueError("Oversized catalog chain or digest mismatch")

    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("Duplicate catalog chain field")
        return obj

    data = json.loads(raw, object_pairs_hook=unique)
    if (not isinstance(data, dict) or data.keys() != {"schema", "inputs_sha256", "extensions"}
            or data["schema"] != CHAIN_SCHEMA or data["inputs_sha256"] != checksum
            or not isinstance(data["extensions"], list) or not data["extensions"]):
        raise ValueError("Expected a catalog chain bound to these inputs")
    manifests = Path(inputs).absolute().parent.parent
    result = []
    for entry in data["extensions"]:
        if (not isinstance(entry, dict) or entry.keys() != {"batch", "sha256"}
                or not isinstance(entry["sha256"], str) or not re.fullmatch("[0-9a-f]{64}", entry["sha256"])):
            raise ValueError("Invalid catalog chain entry")
        result.append([str(manifests / catalog_batch(entry["batch"]) / "catalog.json"), entry["sha256"]])
    return result


def extended_catalog(manifest, store, extensions):
    """Accept only explicitly pinned additions to this batch, without changing the base archive ledger."""
    chain = [store.checksum]
    if not extensions:
        return manifest, store, chain

    def pinned(path, digest):
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != digest:
            raise ValueError("Catalog changed during extension check")
        return json.loads(raw)

    previous = pinned(manifest, store.checksum)
    for path, checksum in extensions:
        path = Path(path).absolute()
        if path.parent.parent != store.root / "manifests" or path != path.resolve():
            raise ValueError("Select an extension from the same material store")
        candidate = MaterialCatalog(path, checksum, None)
        current = pinned(path, checksum)
        if current.get("parent_sha256") != store.checksum or current.get("superseded"):
            raise ValueError("Expected a direct additive catalog extension")
        for section in ("items", "objects"):
            old, new = previous[section], current[section]
            if not old.keys() <= new.keys() or any(
                json.dumps(old[key], sort_keys=True) != json.dumps(new[key], sort_keys=True) for key in old
            ):
                raise ValueError("Catalog extension removed or changed earlier " + section)
        previous, manifest, store = current, path, candidate
        chain.append(checksum)
    return manifest, store, chain


def _docker(*args):
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=15, check=False)


def docker_driver(*, local=False):
    try:
        builder = [offline_docker.current_builder()] if local else []
        result = _docker("buildx", "inspect", *builder)
    except (OSError, ValueError, subprocess.SubprocessError):
        return "unavailable"
    if result.returncode:
        return "unavailable"
    drivers = [line.partition(":")[2].strip() for line in result.stdout.splitlines() if line.startswith("Driver:")]
    if drivers != ["docker"]:
        return "unsupported-driver"
    states = [line.partition(":")[2].strip() for line in result.stdout.splitlines() if line.startswith("Status:")]
    return "running" if states == ["running"] else "not-running"


def docker_image(reference, config):
    """Same exact reference as the builder, plus its expected image configuration."""
    try:
        result = _docker("image", "inspect", "--format", "{{.Os}}/{{.Architecture}} {{.Id}}", "--", reference)
    except (OSError, subprocess.TimeoutExpired):
        return "unavailable"
    if result.returncode:
        if re.search(r"no such (image|object)", result.stderr, re.I):
            return "missing"
        return "unavailable"
    fields = result.stdout.split()
    if len(fields) != 2:
        return "invalid-response"
    if fields[0] != "linux/amd64":
        return "wrong-platform"
    return "visible" if fields[1] == config else "wrong-config"


def check(root, commit, roles, path, checksum, defaults, *, verify_layers=False, check_docker=False, local_bases=False,
          base=None, state=None, stage_directory=None, min_free_bytes=None, max_tar_bytes=None, extensions=(),
          stage_peaks=None, engine_fd=None, staging_sizes=None):
    if max_tar_bytes is not None:
        if type(max_tar_bytes) is not int or max_tar_bytes <= 0:
            raise ValueError("--verify-diff-ids requires a positive per-base tar budget in bytes")
        verify_layers = True
    if (stage_directory is None) != (min_free_bytes is None):
        raise ValueError("Provide --stage-directory and --min-free-bytes together")
    inputs, store = open_inputs(path, checksum)
    manifest, store, chain = extended_catalog(store.root / inputs["material_catalog"], store, extensions)
    plan = updates.automatic_plan(root, commit, roles=roles, base=base, state=state)
    review = updates.material_review(root, plan, store)
    driver = "not-checked"
    if check_docker and review["base_inputs"]:
        driver = docker_driver(local=True) if local_bases else docker_driver()
    bases = {}
    output = {}

    def inspect(reference):
        record = inputs["known_bases"].get(reference)
        if record is None:
            return {"archive": "missing", "docker": "not-checked"}
        try:
            image = resolve_base(store.root, reference, record)
            metadata = inspect_image(image, verify_layers=verify_layers, max_tar_bytes=max_tar_bytes)
        except (KeyError, TypeError, AttributeError, ValueError, OSError, RuntimeError) as exc:
            return {"archive": "invalid", "error": str(exc), "docker": "not-checked"}
        docker = "not-checked"
        if local_bases:
            item = metadata["binding"] = offline_docker.binding(reference, image)
            if driver == "running":
                try:
                    docker = "visible" if offline_docker.matches(item, missing_ok=True) else "missing"
                except (OSError, ValueError, subprocess.SubprocessError):
                    docker = "unverified"
        elif driver == "running":
            docker = docker_image(reference, metadata["config"])
        return {"archive": "verified" if verify_layers else "metadata-only", "docker": docker, **metadata}

    for role, selection in plan["roles"].items():
        status = {k: selection[k] for k in ("action", "reason", "paths", "base", "unavailable_base") if k in selection}
        output[role] = status
        if selection["action"] != "build":
            status["blockers"] = [] if selection["action"] == "unchanged" else [
                selection.get("blocker", selection["reason"])
            ]
            continue
        needed = [x for x in review["requirements"] if role in x["roles"]]
        absent = [x["kind"] + "/" + x["name"] for x in needed if not x["indexed"]]
        blockers = ["not-indexed"] if absent else []
        arguments = {}
        for key, pinned in review["base_inputs"][role].items():
            reference = pinned if pinned is not None else defaults.get(key)
            if not reference:
                blockers.append("unbound:" + key)
                continue
            arguments[key] = build.pinned(reference)
            if reference not in bases:
                bases[reference] = inspect(reference)
            item = bases[reference]
            if item["archive"] in {"missing", "invalid"}:
                blockers.append("archive-" + item["archive"] + ":" + key)
            elif check_docker and item["docker"] != "visible":
                blockers.append("docker-" + (item["docker"] if driver == "running" else driver) + ":" + key)
        status.update(requirements=len(needed), missing=absent, base_images=arguments, blockers=blockers)
        if staging_sizes is not None and not blockers:
            materials = offline_staging.expected_materials(store, needed)
            staging_sizes[role] = offline_staging.object_bytes(store, materials)

    if stage_directory is not None:
        offline_staging.batch(root, plan, output, review, store, manifest, stage_directory, min_free_bytes,
                              local_inputs=(path, checksum, bases) if local_bases else None,
                              peaks=stage_peaks, engine_fd=engine_fd)
    staged = sorted(role for role, status in output.items() if "staging" in status)
    selected = sorted(role for role, status in output.items() if status["action"] != "unchanged")
    return {
        "schema": "sim-platform-offline-check.v1", "source_commit": plan["source_commit"],
        "selection": "accepted" if state else "comparison" if base is not None else "initial",
        "release_revision": state["current"]["revision"] if state else None,
        "deployment_paths": plan["deployment_paths"],
        "inputs_sha256": checksum, "inputs_source_commit": inputs.get("source_commit"),
        "catalog_sha256": store.checksum, "catalog_chain": chain, "requirements": len(review["requirements"]),
        "not_indexed": review["not_indexed"], "staged": staged,
        "package_payloads_checked": bool(staged) and staged == selected,
        "verify_layers": verify_layers, "max_tar_bytes": max_tar_bytes, "docker_driver": driver,
        "local_bases": local_bases, "bases": bases, "roles": output,
        "blocked": sorted(role for role, status in output.items() if status["blockers"]),
        "built": False, "deployed": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", required=True, type=Path)
    parser.add_argument("--inputs-sha256", required=True, help="Independently recorded input digest")
    catalog_arguments(parser)
    parser.add_argument("--commit", default="HEAD")
    parser.add_argument("--role", action="append", default=[])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--base", help="Preview changes from a local Git commit, without inferring deployment")
    mode.add_argument("--state", type=Path, help="Use per-role source commits in an accepted releases.json")
    for key in DEFAULTS:
        parser.add_argument("--" + key.lower().replace("_", "-"), help="Pinned reference for non-native targets")
    parser.add_argument("--verify-layers", action="store_true", help="Also hash the compressed OCI layers")
    parser.add_argument("--verify-diff-ids", metavar="MAX_TAR_BYTES", type=int,
                        help="Check compressed digests and ordered diff IDs, bounded per base, without extraction")
    parser.add_argument("--stage-directory", type=Path, help="New absolute scratch and receipt folder for serial staging")
    parser.add_argument("--min-free-bytes", type=int, help="Free-space reserve to check before staging each role")
    parser.add_argument("--check-docker", action="store_true", help="Probe current buildx driver and image store")
    parser.add_argument("--local-bases", action="store_true", help="Bind verified local aliases instead of upstream names")
    args = parser.parse_args()
    try:
        state = updates.accepted_state(args.state)
        report = check(
            build.ROOT, args.commit, args.role, args.inputs, args.inputs_sha256,
            {key: getattr(args, key.lower()) for key in DEFAULTS},
            verify_layers=args.verify_layers, check_docker=args.check_docker, base=args.base, state=state,
            stage_directory=args.stage_directory, min_free_bytes=args.min_free_bytes,
            max_tar_bytes=args.verify_diff_ids, local_bases=args.local_bases,
            extensions=catalog_extensions(args, args.inputs, args.inputs_sha256),
        )
    except (KeyError, TypeError, AttributeError, ValueError, OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2, sort_keys=True))
    return int(bool(report["blocked"]))


if __name__ == "__main__":
    raise SystemExit(main())
