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
    from . import build_capability_image as build, plan_image_updates as updates
    from .image_materials import MaterialCatalog
    from .offline_oci import inspect_base
else:
    import build_capability_image as build
    import plan_image_updates as updates
    from image_materials import MaterialCatalog
    from offline_oci import inspect_base


DEFAULTS = ("PYTHON_IMAGE", "NODE_IMAGE", "WEB_IMAGE", "EXPORT_PYTHON_IMAGE")


def open_inputs(path, checksum):
    path = path.absolute()
    if (path != path.resolve() or not path.is_file() or path.parent.parent.name != "manifests"
            or path.name != "inputs.json"):
        raise ValueError("Select an ordinary manifests/BATCH/inputs.json")
    data = path.read_bytes()
    if sha256(data).hexdigest() != checksum:
        raise ValueError("Wrong material input digest")
    inputs = json.loads(data)
    if (inputs["platform"] != "linux/amd64" or not isinstance(inputs["known_bases"], dict)
            or not re.fullmatch(r"manifests/[a-zA-Z0-9][a-zA-Z0-9._-]*/catalog\.json", inputs["material_catalog"])):
        raise ValueError("Expected linux/amd64 inputs and a catalog in this store")
    store = MaterialCatalog(path.parents[2] / inputs["material_catalog"], inputs["catalog_sha256"], None)
    return inputs, store


def _docker(*args):
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=15, check=False)


def docker_driver():
    try:
        result = _docker("buildx", "inspect")
    except (OSError, subprocess.TimeoutExpired):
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


def check(root, commit, roles, path, checksum, defaults, *, verify_layers=False, check_docker=False):
    inputs, store = open_inputs(path, checksum)
    plan = updates.plan(root, commit, roles=roles, initial=True)
    review = updates.material_review(root, plan, store)
    driver = docker_driver() if check_docker else "not-checked"
    verified = {} if verify_layers else None
    bases = {}
    output = {}

    def inspect(reference):
        record = inputs["known_bases"].get(reference)
        if record is None:
            return {"archive": "missing", "docker": "not-checked"}
        try:
            metadata = inspect_base(store.root, reference, record, verified=verified)
        except (KeyError, TypeError, AttributeError, ValueError, OSError, RuntimeError) as exc:
            return {"archive": "invalid", "error": str(exc), "docker": "not-checked"}
        docker = docker_image(reference, metadata["config"]) if driver == "running" else "not-checked"
        return {"archive": "verified" if verify_layers else "metadata-only", "docker": docker, **metadata}

    for role, selection in plan["roles"].items():
        if selection["action"] != "build":
            output[role] = {"blockers": [selection["blocker"]]}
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
        output[role] = {
            "requirements": len(needed), "missing": absent, "base_images": arguments, "blockers": blockers,
        }

    return {
        "schema": "sim-platform-offline-check.v1", "source_commit": plan["source_commit"],
        "inputs_sha256": checksum, "inputs_source_commit": inputs.get("source_commit"),
        "catalog_sha256": store.checksum, "requirements": len(review["requirements"]),
        "not_indexed": review["not_indexed"], "package_payloads_checked": False,
        "verify_layers": verify_layers, "docker_driver": driver, "bases": bases, "roles": output,
        "blocked": sorted(role for role, status in output.items() if status["blockers"]),
        "built": False, "deployed": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", required=True, type=Path)
    parser.add_argument("--inputs-sha256", required=True, help="Independently recorded input digest")
    parser.add_argument("--commit", default="HEAD")
    parser.add_argument("--role", action="append", default=[])
    for key in DEFAULTS:
        parser.add_argument("--" + key.lower().replace("_", "-"), help="Pinned reference for non-native targets")
    parser.add_argument("--verify-layers", action="store_true", help="Also hash the compressed OCI layers")
    parser.add_argument("--check-docker", action="store_true", help="Probe current buildx driver and image store")
    args = parser.parse_args()
    try:
        report = check(
            build.ROOT, args.commit, args.role, args.inputs, args.inputs_sha256,
            {key: getattr(args, key.lower()) for key in DEFAULTS},
            verify_layers=args.verify_layers, check_docker=args.check_docker,
        )
    except (KeyError, TypeError, AttributeError, ValueError, OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2, sort_keys=True))
    return int(bool(report["blocked"]))


if __name__ == "__main__":
    raise SystemExit(main())
