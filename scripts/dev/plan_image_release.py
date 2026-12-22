"""Assemble a release from matched offline staging and build receipts, with no Docker or cluster access."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess

if __package__:
    from . import build_capability_image as build, plan_image_updates as updates, release_inventory as inventory
    from .release_site import records
else:
    import build_capability_image as build
    import plan_image_updates as updates
    import release_inventory as inventory
    from release_site import records


def fingerprint(data):
    # The builder uses the first 12 hex digits for the local tag. Keep all 64 for promotion.
    return sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()


def verify_wheels(lines, wheels, version):
    if not isinstance(wheels, dict) or any(not name.endswith(".whl") or "/" in name for name in wheels):
        raise ValueError("Invalid staged wheel inventory")
    used = set()
    for spec, accepted, names in build.wheel_matches(lines, wheels, version):
        if not names or any(wheels[n] not in accepted for n in names):
            raise ValueError("Missing or unverified staged wheel for " + spec)
        used.update(names)
    if used != wheels.keys():
        raise ValueError("Unregistered staged wheel")


def verify_backend(spec, native, role, descriptor, read):
    """Use the same committed backend tool identities for staging and publication."""
    if __package__:
        from . import maniskill_physics
    else:
        import maniskill_physics
    # Older committed descriptors had no archive. Preserve their receipts for
    # rollback and retirement without accepting a library they never declared.
    if role in maniskill_physics.TARGETS and "build_inputs" in spec:
        if descriptor != maniskill_physics.TARGETS[role][0]:
            raise ValueError("Unexpected PhysX recipe for role")
        items = build.locked_build_inputs(spec)
        maniskill_physics.check_inputs(items)
        if native.get("build_inputs") != items or native.get("physx_library") != maniskill_physics.identity(read):
            raise ValueError("PhysX receipt differs from the committed ManiSkill library or archive")
    elif "physx_library" in native:
        raise ValueError("Unexpected PhysX receipt")
    if "backend_wheels" in spec or role in {"policy-openpi", "policy-openpi-robocasa"}:
        if __package__:
            from . import openpi_recipe
        else:
            import openpi_recipe
        entry = spec.get("backend_wheels")
        if not entry:
            raise ValueError("Missing editable backend lock")
        raw = read(updates.native_lock_path(descriptor, entry))
        if native.get("backend_wheels") != openpi_recipe.backend(spec, read, raw):
            raise ValueError("Editable backend receipt differs from the committed tools")
        if role in openpi_recipe.ROLES.values():
            if (openpi_recipe.ROLES.get(spec["runtimes"][0]["name"]) != role
                    or native.get("openpi_declaration_conflicts") != openpi_recipe.policy_inputs(spec, native, read)):
                raise ValueError("OpenPI role or inference declarations differ from the reviewed recipe")
    elif "backend_wheels" in native or "openpi_declaration_conflicts" in native:
        raise ValueError("Undeclared editable backend or OpenPI inference records")
    if role in updates.ROBODOJO_ROLES:
        if __package__:
            from . import robodojo_recipe
        else:
            import robodojo_recipe
        if native.get("robodojo") != robodojo_recipe.proof(role, spec, native, read):
            raise ValueError("RoboDojo receipt differs from the reviewed software")
    elif "robodojo" in native:
        raise ValueError("Unexpected RoboDojo software receipt")
    if role == "bench-robotwin":
        if __package__:
            from . import stage_robotwin
        else:
            import stage_robotwin
        if native.get("robotwin") != stage_robotwin.compile_receipt(read, spec, native):
            raise ValueError("RoboTwin compiler input receipt differs from the build commit")
    elif "robotwin" in native:
        raise ValueError("Unexpected RoboTwin compiler receipt")


def verify_packages(root, inputs, role, recipe):
    def read(path):
        return updates.git(root, "cat-file", "blob", inputs["source_commit"] + ":" + path)

    capability = updates.capability(role, recipe)
    if not capability or inputs.get("capability") != capability:
        raise ValueError("Expected an independent build for " + role)
    bases = inputs["base_images"]
    if not isinstance(bases, dict):
        raise ValueError("Expected pinned base images")
    if capability != "native":
        expected = {"NODE_IMAGE", "WEB_IMAGE"} if capability == "web" else {"PYTHON_IMAGE"}
        if capability == "cpu-export":
            expected.add("EXPORT_PYTHON_IMAGE")
        if set(bases) != expected:
            raise ValueError("Incorrect base image set for " + role)
    for image in bases.values():
        build.pinned(image)
    if "local_bases" in inputs:
        if __package__:
            from .offline_docker import validate_bindings
        else:
            from offline_docker import validate_bindings
        validate_bindings(inputs["local_bases"], bases)
    releases = {}
    if capability == "web":
        lock = json.loads(read("apps/web/package-lock.json"))
        releases["npm_sha512"] = sorted({h for _, h in build.npm_requirements(lock, offline=True)})
    else:
        groups = build.platform_groups(lambda name: read(updates.LOCKS + name), capability)
        locks = {k: sha256(build.group_lock(v)).hexdigest() for k, v in groups.items()}
        staged = inputs.get("local_wheels", {})
        if (inputs.get("platform_lock_sha256") != locks or not isinstance(staged, dict)
                or staged.keys() != groups.keys()):
            raise ValueError("Platform group locks differ from the selected commit for " + role)
        for group, lines in groups.items():
            verify_wheels(lines, staged[group], "3.11" if group == "export" else "3.10")
        if capability in {"cpu-resource", "native"}:
            descriptor = recipe["materials"] if capability == "native" else updates.CAPTURE
            spec = json.loads(read(descriptor))
            if capability == "native":
                verify_backend(spec, inputs["native"], role, descriptor, read)
                for runtime, row in zip(spec["runtimes"], inputs["native"]["runtimes"], strict=True):
                    raw = read(updates.native_lock_path(descriptor, runtime))
                    if sha256(raw).hexdigest() != runtime["lock_sha256"]:
                        raise ValueError("Runtime lock differs from the selected commit for " + role)
                    verify_wheels(build.locked_wheel_requirements(raw), row["staged_wheels"], runtime["version"])
            checksums = []
            for field in ("system_packages", "renderer_packages"):
                if field not in spec:
                    continue
                system = spec[field]
                raw = read(updates.native_lock_path(descriptor, system))
                if sha256(raw).hexdigest() != system["lock_sha256"]:
                    raise ValueError("System lock differs from the selected commit for " + role)
                checksums.extend(item["sha256"] for item in build.system_requirements(raw))
            if len(checksums) != len(set(checksums)):
                raise ValueError("Duplicate Debian package across image layers")
            releases["debian_sha256"] = sorted(checksums)
    if inputs.get("local_releases", {}) != releases:
        raise ValueError("Offline package digests differ from the selected commit for " + role)


def receipt_lock(root, receipt, commit, recipe):
    role = receipt["role"]
    outputs = {"schema", "local_tag", "local_id", "manifest_digest", "local_oci"}
    inputs = {k: v for k, v in receipt.items() if k not in outputs}
    if (receipt.get("schema") != "sim-platform-image-receipt.v1" or receipt["source_commit"] != commit
            or receipt["dockerfile"] != recipe["dockerfile"] or receipt.get("target") != recipe.get("target")
            or inputs.get("offline_materials") != {"platform": "linux/amd64", "run_network": "none"}
            or "build_check" in inputs or "build_mirrors" in inputs):
        raise ValueError("Expected a complete offline build at the selected commit for " + role)
    key = fingerprint(inputs)
    date = build.git(root, "show", "-s", "--format=%cs", commit).replace("-", "")
    if receipt["local_tag"] != f"sim-platform-build/{role}:build-{date}-g{commit[:12]}-{key[:12]}":
        raise ValueError("Candidate tag differs from the sealed build inputs for " + role)
    verify_packages(root, inputs, role, recipe)
    return {"inputs_sha256": key, "receipt_sha256": fingerprint(receipt)}


def required(root, commit, state, roles):
    result = updates.automatic_plan(root, commit, state=state, roles=roles)
    held = {role: row.get("blocker", row["reason"])
            for role, row in result["roles"].items() if row["action"] == "hold"}
    if held:
        details = ", ".join(f"{role} ({reason})" for role, reason in sorted(held.items()))
        if "non-ancestor-build-commit" in held.values():
            details += ". The release must descend from every known active build commit"
        raise ValueError("Resolve held roles before automatic release: " + details)
    changes = {role: row["recipe"] for role, row in result["roles"].items() if row["action"] == "build"}
    if not changes:
        raise ValueError("No image rebuild is required")
    return changes


def assemble(root, state, commit, revision, roles, pairs, check_receipt):
    if bool(roles) != (state is None) or len(set(roles)) != len(roles):
        raise ValueError("List every --role for initial deployment only. Updates cover the active inventory")
    commit = updates.revision(root, commit)
    changes = required(root, commit, state, roles)
    images = records(state) if state else {}
    locked = {}
    for staged, receipt in pairs:
        role = receipt["role"]
        if role in locked or role not in changes:
            raise ValueError("Unexpected or duplicate build for " + role)
        if (staged.get("schema") != "sim-platform-staged-materials.v1"
                or staged.get("base_images_checked") is not False or staged.get("target_interpreter_checked") is not False):
            raise ValueError("Expected the offline material staging report for " + role)
        pair = receipt_lock(root, receipt, commit, changes[role])
        inputs = {k: v for k, v in staged.items() if k not in {"schema", "base_images_checked", "target_interpreter_checked"}}
        if fingerprint(inputs) != pair["inputs_sha256"]:
            raise ValueError("Staged inputs differ from the build receipt for " + role)
        check_receipt(receipt, changes)
        locked[role] = pair
        images[role] = receipt["manifest_digest"]
    if locked.keys() != changes.keys():
        missing = sorted(changes.keys() - locked.keys())
        raise ValueError("Missing required builds: " + ", ".join(missing))
    lock = {"source_commit": commit, "state_sha256": fingerprint(state), "builds": locked}
    plan = {"revision": revision, "images": images, "rebuild": lock}
    verify_plan(root, state, plan)
    return plan


def verify_plan(root, state, plan):
    """Recompute the role set and reject a stale state or an unplanned replacement."""
    lock = plan["rebuild"]
    images = plan["images"]
    rev = plan["revision"]
    if not isinstance(images, dict) or not images or not isinstance(lock["builds"], dict):
        raise ValueError("Expected an inventory with named builds")
    if (not inventory.REVISION.fullmatch(rev) or state and int(rev[1:]) <= int(state["current"]["revision"][1:])
            or lock["state_sha256"] != fingerprint(state)):
        raise ValueError("The accepted release or revision changed. Replan the image update")
    commit = lock["source_commit"]
    if not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise ValueError("Expected a full build commit")
    if "delivery" in lock:
        if __package__:
            from . import site_release_plan
        else:
            import site_release_plan
        site_release_plan.verify_binding(root, state, plan)
    changes = required(root, commit, state, () if state else images.keys())
    existing = records(state) if state else {}
    if (changes.keys() != lock["builds"].keys() or set(images) != changes.keys() | existing.keys()
            or any(images[name] != digest for name, digest in existing.items() if name not in changes)):
        raise ValueError("The release must include all and only the required builds")
    return changes


def verify_receipt(root, plan, receipt, changes):
    role, lock = receipt["role"], plan["rebuild"]
    if (role not in changes or plan["images"][role] != receipt["manifest_digest"]
            or receipt_lock(root, receipt, lock["source_commit"], changes[role]) != lock["builds"][role]):
        raise ValueError("Candidate receipt differs from the planned build for " + role)


def main(argv=None):
    if __package__:
        from . import site_release_plan
        from .image_promotion import check_receipt
    else:
        import site_release_plan
        from image_promotion import check_receipt
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--initial", action="store_true")
    mode.add_argument("--state", type=Path)
    parser.add_argument("--role", action="append", default=[])
    parser.add_argument("--commit", required=True)
    parser.add_argument("--revision", required=True)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--pair", type=Path, nargs=2, action="append", metavar=("STAGED", "BUILT"))
    site_release_plan.arguments(parser, source)
    args = parser.parse_args(argv)
    try:
        result = site_release_plan.from_cli(args, build.ROOT, check_receipt)
        if result is None:
            state = updates.accepted_state(args.state)
            pairs = ((inventory.read(a), inventory.read(b)) for a, b in args.pair)
            result = assemble(build.ROOT, state, args.commit, args.revision, args.role, pairs, check_receipt)
    except (OSError, TypeError, KeyError, ValueError, AttributeError, RuntimeError, subprocess.CalledProcessError) as exc:
        if args.handoff:
            # Config errors can contain site references. Never print private Helm overrides in event logs.
            parser.error("Cannot verify the pinned local event, accepted site inputs and next Helm revision")
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
