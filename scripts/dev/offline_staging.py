"""Stage a batch serially. Only validated package receipts survive the private scratch context."""

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

if __package__:
    from . import build_capability_image as build, image_materials, wheel_inputs
    from . import plan_image_updates as updates, plan_image_release as release
else:
    import build_capability_image as build
    import image_materials
    import plan_image_updates as updates
    import plan_image_release as release
    import wheel_inputs


def expected_materials(store, requirements):
    objects, sources = set(), set()
    for row in requirements:
        kind = row["kind"]
        if kind == "wheel":
            objects.update(row["matches"])
        elif kind == "build-input":
            if store.build_inputs.get(row["sha256"]) != row["name"]:
                raise ValueError("Wrong indexed build input")
            objects.add(row["sha256"])
        elif kind == "deb":
            objects.add(store.debs[row["sha256"]])
        elif kind == "npm":
            objects.add(store.npm[row["sha512"]])
        elif kind == "git-pack":
            key = row["name"], row["revision"]
            objects.add(store.packs[key][0])
            sources.add(key)
        else:
            raise ValueError("Unsupported offline material: " + kind)
    expected = {"sha256": store.checksum, "objects": sorted(objects)}
    if sources:
        expected["sources"] = [
            {"checkout": name, "commit": commit, "origin": "git-pack"} for name, commit in sorted(sources)
        ]
    return expected


def object_bytes(store, materials):
    """Count each selected blob once, without opening package contents."""
    return sum(store.blob(key).stat().st_size for key in materials["objects"])


def builder(root, commit, *, local_bases=False):
    # Execute only the known local tool, never a script extracted from the requested revision.
    if __package__:
        from . import maniskill_physics, openpi_recipe, openpi_sources, robocasa_image, robodojo_recipe, stage_robotwin
    else:
        import maniskill_physics
        import openpi_recipe
        import openpi_sources
        import robocasa_image
        import robodojo_recipe
        import stage_robotwin
    modules = [build, image_materials, wheel_inputs, maniskill_physics, openpi_recipe, openpi_sources, robocasa_image,
               robodojo_recipe, stage_robotwin, stage_robotwin.inputs, stage_robotwin.tools,
               stage_robotwin.tools.libero_toolchain]
    if local_bases:
        if __package__:
            from . import offline_docker, offline_oci, release_inventory, release_oci, release_registry
        else:
            import offline_docker
            import offline_oci
            import release_inventory
            import release_oci
            import release_registry
        modules.extend([offline_docker, offline_oci, release_oci, release_registry, release_inventory])
    for module in modules:
        source = Path(module.__file__).resolve()
        name = "scripts/dev/" + source.name
        local = root / name
        if (local != local.resolve() or not local.is_file()
                or local.read_bytes() != source.read_bytes() or source.read_bytes() != updates.git(
                    root, "cat-file", "blob", commit + ":" + name)):
            raise ValueError("Local staging builder differs from the source commit: " + name)
    return root / "scripts/dev/build_capability_image.py"


def verify(root, receipt, commit, role, recipe, arguments, materials, bindings=None):
    path = recipe["dockerfile"]
    if (receipt.get("schema") != "sim-platform-staged-materials.v1" or receipt["role"] != role
            or receipt["source_commit"] != commit or receipt["dockerfile"] != path
            or receipt["dockerfile_sha256"] != sha256(updates.git(root, "cat-file", "blob", commit + ":" + path)).hexdigest()
            or receipt.get("target") != recipe.get("target") or receipt["base_images"] != arguments
            or receipt.get("local_bases") != bindings
            or receipt["material_catalog"] != materials or receipt["base_images_checked"] is not False
            or receipt["target_interpreter_checked"] is not False
            or receipt["offline_materials"] != {"platform": "linux/amd64", "run_network": "none"}
            or any(k in receipt for k in ("local_tag", "local_id", "manifest_digest", "build_check", "build_mirrors"))):
        raise ValueError("Staging receipt differs from selected offline inputs for " + role)
    release.verify_packages(root, receipt, role, recipe)
    if receipt["capability"] == "native":
        # The publisher replays the offline build check. Load its native receipt validator
        # after the staging and publication modules have both finished initializing.
        if __package__:
            from .image_promotion import check_native_inputs
        else:
            from image_promotion import check_native_inputs
        check_native_inputs(receipt, recipe)


def stage(root, commit, role, selection, arguments, store, manifest, requirements, destination, reserve,
          local_inputs=None, *, peak=0, engine_fd=None):
    if not build.NAME.fullmatch(role):
        raise ValueError("Invalid role filename")
    script = builder(root, commit, local_bases=local_inputs is not None)
    materials = expected_materials(store, requirements)
    # This is a lower bound. Source expansion and repeated packages need separate site headroom.
    size = object_bytes(store, materials)
    if shutil.disk_usage(destination).free < reserve + max(size, peak):
        raise ValueError("Insufficient space for the selected objects and free-space reserve")
    recipe = selection["recipe"]
    with tempfile.TemporaryDirectory(dir=destination) as scratch:
        path = Path(scratch) / "receipt.json"
        command = [
            sys.executable, "-E", "-s", "-S", "-B", str(script), selection["capability"],
            "--check-materials", "--commit", commit, "--role", role, "--material-catalog", str(manifest),
            "--catalog-sha256", store.checksum, "--scratch-directory", scratch, "--receipt", str(path),
        ]
        bindings = None
        if local_inputs:
            inventory_path, checksum, bases = local_inputs
            command.extend(["--local-bases", str(inventory_path), checksum])
            bindings = {"inputs_sha256": checksum, "bindings": {ref: bases[ref]["binding"] for ref in arguments.values()}}
        if selection["capability"] == "native":
            command.extend(["--native-build", recipe["materials"]])
        else:
            for key, image in arguments.items():
                command.extend(["--" + key.lower().replace("_", "-"), image])
        result = subprocess.run(command, capture_output=True, text=True, env=build.local_git_env(),
                                pass_fds=() if engine_fd is None else (engine_fd,))
        if result.returncode:
            detail = result.stderr.strip().splitlines()
            raise ValueError(detail[-1] if detail else "Package staging failed")
        if not path.is_file() or path.is_symlink():
            raise ValueError("Expected an ordinary material staging receipt")
        raw = path.read_bytes()
        verify(root, json.loads(raw), commit, role, recipe, arguments, materials, bindings)
        target = destination / (role + ".json")
        os.link(path, target)
    return {"receipt": target.name, "sha256": sha256(raw).hexdigest(),
            "objects": len(materials["objects"]), "object_bytes": size}


def batch(root, plan, output, review, store, manifest, destination, reserve, *, local_inputs=None,
          peaks=None, engine_fd=None):
    """Keep success and failure independent, including the optional Docker store check."""
    if (reserve < 0 or destination.exists() or destination.is_symlink() or destination != destination.resolve()
            or not destination.parent.is_dir() or any(
                destination.is_relative_to(store.root / part) for part in ("blobs", "manifests")
            )):
        raise ValueError("Use a new absolute batch directory outside sealed inputs and a nonnegative reserve")
    candidates = [
        role for role, status in output.items()
        if status["action"] == "build" and all(reason.startswith("docker-") for reason in status["blockers"])
    ]
    if candidates:
        destination.mkdir(mode=0o700)
    for role in candidates:
        status = output[role]
        needed = [r for r in review["requirements"] if role in r["roles"]]
        try:
            status["staging"] = stage(
                root, plan["source_commit"], role, plan["roles"][role], status["base_images"],
                store, manifest, needed, destination, reserve, local_inputs,
                peak=peaks[role] if peaks is not None else 0, engine_fd=engine_fd,
            )
        except (KeyError, TypeError, AttributeError, ValueError, OSError, RuntimeError, subprocess.CalledProcessError) as exc:
            status["blockers"].append("staging-failed")
            status["staging_error"] = str(exc)
