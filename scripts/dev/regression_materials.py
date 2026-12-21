"""Stage a disposable offline software-test environment without packaging a checkout or connecting to Docker."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

if __package__:
    from . import build_capability_image as build, check_offline_build as offline
    from . import offline_docker, plan_image_updates as updates
else:
    import build_capability_image as build
    import check_offline_build as offline
    import offline_docker
    import plan_image_updates as updates


# Reuse the Python 3.10 bookworm base plus the Git and software rendering libraries tested with it.
DESCRIPTOR = "config/runtime-specs/maniskill/image-build.json"
TOOLS = ("scripts/dev/Dockerfile.regression", "config/kubernetes/images/install_native.py",
         "config/kubernetes/images/native_worker.sh")
LOCKS = ("local", "postgres", "artifacts")
TOOL_LOCK = "scripts/dev/regression-bookworm-amd64.lock.json"


def wheel_constraints(read, filenames):
    """Resolve every active wheel lock before considering any local intake or build."""
    constraints = {}
    for group in LOCKS:
        lines = build.locked_wheel_requirements(read("config/requirements/" + group + ".lock.txt"))
        for spec, hashes, names in build.wheel_matches(lines, filenames, "3.10"):
            name = re.sub("[-_.]+", "-", spec.split("==")[0].partition("[")[0]).lower()
            previous, allowed, _ = constraints.setdefault(name, (spec, hashes, names))
            allowed.intersection_update(hashes)
            if spec != previous or not allowed:
                raise ValueError("Conflicting regression package declarations for " + name)
    return [constraints[name] for name in sorted(constraints)]


def requirements(read, store):
    packages = []
    for spec, hashes, names in wheel_constraints(read, store.wheels):
        found = [f for f in names if store.wheels[f] in hashes]
        if len(found) != 1:
            raise ValueError("Expected exactly one locked CPython 3.10 wheel for " + spec)
        packages.append(spec + " --hash=sha256:" + store.wheels[found[0]])
    return packages


def system_lock(read, recipe):
    """Add software-test utilities without adding them to the runtime images."""
    lock = recipe["system_packages"]
    locked = read(updates.native_lock_path(DESCRIPTOR, lock))
    if sha256(locked).hexdigest() != lock["lock_sha256"]:
        raise ValueError("Debian dependencies differ from the recipe")
    tools = read(TOOL_LOCK)
    base, extra = json.loads(locked), json.loads(tools)
    target = {"distribution": "debian", "codename": "bookworm", "architecture": "amd64"}
    if any(doc.get(key) != value for doc in (base, extra) for key, value in target.items()):
        raise ValueError("Expected matching Bookworm amd64 system locks")
    packages = [*build.system_requirements(locked), *build.system_requirements(tools)]
    if len({item["name"] for item in packages}) != len(packages):
        raise ValueError("Duplicate package in the regression system locks")
    return dict(base, packages=packages)


def stage(root, commit, output, reserve, inputs, extensions):
    if not re.fullmatch(r"[0-9a-f]{40}", commit) or updates.revision(root, commit) != commit:
        raise ValueError("Select an exact local source commit")
    if (not output.is_absolute() or output.resolve() != output or output.is_relative_to(root.resolve())
            or not output.parent.is_dir() or output.exists() or reserve < 0):
        raise ValueError("Use a new absolute private directory outside the checkout and a nonnegative reserve")

    def read(path):
        return updates.git(root, "cat-file", "blob", commit + ":" + path)

    path, checksum = inputs
    spec, store = offline.open_inputs(Path(path), checksum)
    manifest, store, chain = offline.extended_catalog(store.root / spec["material_catalog"], store, extensions)
    if output.is_relative_to(store.root):
        raise ValueError("Do not write the test environment into the artifact store")
    recipe = json.loads(read(DESCRIPTOR))
    ref = recipe["base_image"]
    base = offline.resolve_base(store.root, ref, spec["known_bases"][ref])
    offline.inspect_image(base, max_tar_bytes=1024**3)
    bindings = {"inputs_sha256": checksum, "bindings": {ref: offline_docker.binding(ref, base)}}
    contexts, routed = offline_docker.build_contexts(bindings, {"PYTHON_IMAGE": ref})
    materials = {Path(name).name: read(name) for name in TOOLS}
    materials["Dockerfile"] = materials.pop("Dockerfile.regression")
    combined = system_lock(read, recipe)
    materials["system.json"] = (json.dumps(combined, sort_keys=True) + "\n").encode()
    debs = combined["packages"]
    lines = requirements(read, store)
    materials["requirements.txt"] = ("\n".join(lines) + "\n").encode()
    size = sum(len(raw) for raw in materials.values()) + sum(item["size"] for item in debs)
    size += sum(store.blob(line.rsplit(":", 1)[1]).stat().st_size for line in lines)
    if shutil.disk_usage(output.parent).free < size + reserve:
        raise ValueError("Insufficient space for the regression materials and reserve")
    output.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(dir=output) as work:
        context = Path(work) / "context"
        (context / "wheels").mkdir(parents=True)
        for name, content in materials.items():
            (context / name).write_bytes(content)
        packages = build.debian_packages(context, None, offline=True, store=store)
        wheels = build.stage_wheels(None, lines, context / "wheels", linux_python="3.10", store=store)
        if shutil.disk_usage(output).free < reserve:
            raise ValueError("Insufficient free space after staging regression inputs")
        context.rename(output / "context")
    return dict(schema="sim-platform-regression-materials.v1", source_commit=commit, catalog_chain=chain,
                catalog_path=str(manifest.relative_to(store.root)),
                local_bases=bindings, build_options=[*contexts, "--build-arg", "PYTHON_IMAGE=" + routed["PYTHON_IMAGE"]],
                inputs_bytes=size, wheels=wheels, debs=packages,
                files={k: sha256(v).hexdigest() for k, v in materials.items()}, built=False, tested=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--inputs", required=True, nargs=2, metavar=("FILE", "SHA256"))
    offline.catalog_arguments(parser)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--min-free-bytes", required=True, type=int)
    args = parser.parse_args(argv)
    try:
        extensions = offline.catalog_extensions(args, *args.inputs)
        result = stage(build.ROOT, args.commit, args.output, args.min_free_bytes, args.inputs, extensions)
    except (KeyError, ValueError, OSError, TypeError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
