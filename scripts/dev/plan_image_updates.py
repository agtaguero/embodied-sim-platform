"""Plan role rebuilds from committed sources. No network, service or deployment access."""

from __future__ import annotations

import argparse
from functools import lru_cache
import json
from pathlib import Path
import posixpath
import re
import subprocess

if __package__:
    from . import build_capability_image as build, release_inventory as inventory
    from .release_site import image_bindings, records
else:
    import build_capability_image as build
    import release_inventory as inventory
    from release_site import image_bindings, records


IMAGES = "config/kubernetes/images/"
CATALOG = IMAGES + "catalog.json"
WORKSTATION = IMAGES + "workstation-release.json"
SPECS = "config/runtime-specs/"
LOCKS = "config/requirements/"
CAPTURE = SPECS + "capture-mujoco/image-build.json"
STANDARD = {role: name for name, role in build.STANDARD_ROLES.items()}
CONTROL_ONLY = (
    "local_platform/app/", "local_platform/migration/", "local_platform/persistence/migrations/",
    "local_platform/persistence/identity_migrations/", "local_platform/cluster_execution/ledger/",
)
CONTROL_MODULES = {
    "local_platform/cluster_execution/" + name + ".py"
    for name in ("executor", "service", "gpu_placement", "watch", "protocol", "store", "api", "display_probes")
}


def git(root, *args):
    return subprocess.check_output(
        ["git", "--no-replace-objects", "-C", str(root), *args],
        env=build.local_git_env(), stderr=subprocess.PIPE,
    )


def revision(root, name):
    try:
        return git(root, "rev-parse", "--verify", "--end-of-options", name + "^{commit}").decode().strip()
    except subprocess.CalledProcessError as exc:
        raise ValueError("Commit is unavailable locally: " + name) from exc


def control_only(path):
    return path.startswith(CONTROL_ONLY) or path in CONTROL_MODULES or path in {
        "local_platform/version.py", "local_platform/generation_control/api.py", "local_platform/data_assets/acquisition.py",
    }


def capability(role, recipe):
    if role == "web":
        return "web" if not recipe.get("target") and recipe["dockerfile"] == IMAGES + "Dockerfile.web" else None
    if role in STANDARD:
        expected = STANDARD[role]
        # The old export role pointed at cpu-data. Never turn that alias into an export build.
        if recipe.get("target") == expected and recipe["dockerfile"] == IMAGES + "Dockerfile.platform":
            return expected
        return None
    if "materials" in recipe and recipe["dockerfile"] == IMAGES + "Dockerfile.native":
        return "native"
    return None


def native_inputs(read, recipe, role):
    descriptor = recipe.get("materials")
    if role == "worker-resource":
        descriptor = CAPTURE
    if not descriptor:
        return set()
    if not re.fullmatch(r"config/runtime-specs/[\w-]+/[\w-]+\.json", descriptor):
        raise ValueError("Expected a registered native descriptor")
    spec = json.loads(read(descriptor))
    entries = [] if role == "worker-resource" else list(spec["runtimes"])
    entries += [runtime["vendor_wheels"] for runtime in entries if "vendor_wheels" in runtime]
    if "system_packages" in spec:
        entries.append(spec["system_packages"])
    paths = {descriptor}
    for entry in entries:
        path = posixpath.normpath(posixpath.join(posixpath.dirname(descriptor), entry["lock"]))
        if not path.startswith(SPECS):
            raise ValueError("Native lock outside runtime specifications")
        paths.add(path)
    return paths


def changed_paths(root, base, target):
    raw = git(root, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--ignore-submodules=none",
              "--name-only", "-z", base, target, "--")
    return [name.decode("utf-8", "surrogateescape") for name in raw.split(b"\0") if name]


def compare(root, base, target, catalog, roles):
    """Only compare roles with the same actual build commit, even after a partial promotion."""
    paths = changed_paths(root, base, target)
    changed = {role: [] for role in roles}
    deployment = []
    python = set(roles) - {"web"}
    native = {role for role in roles if "materials" in catalog[role]}

    @lru_cache(maxsize=None)
    def read(commit, path):
        return git(root, "cat-file", "blob", commit + ":" + path)

    @lru_cache(maxsize=None)
    def platform(commit, cap):
        return build.platform_groups(lambda name: read(commit, LOCKS + name), cap)

    before = json.loads(read(base, CATALOG)) if CATALOG in paths else catalog
    locks = {}
    if any(path.startswith(SPECS) for path in paths):
        # A batch can contain only the control plane. Classify other roles' locks too,
        # otherwise each of those locks would look like an unknown shared dependency.
        for commit, definitions in ((base, before), (target, catalog)):
            for role, recipe in definitions.items():
                for name in native_inputs(lambda p: read(commit, p), recipe, role):
                    locks.setdefault(name, set()).add(role)

    def affected(path):
        if path == CATALOG:
            return {k for k in roles if before.get(k) != catalog[k]}
        if path in {".dockerignore", ".gitattributes", "scripts/dev/build_capability_image.py"}:
            return roles
        if path == "config/version.json":
            return {"web", "control"}
        if path.startswith(("apps/web/tests/", "apps/web/scripts/")):
            return set()
        if path.startswith("apps/web/") or path in {IMAGES + "install_web_packages.cjs", IMAGES + "nginx.conf"}:
            return {"web"}
        if path == IMAGES + "install_native.py":
            return native | {"worker-resource"}
        if path == "scripts/dev/prepare_worker_wheels.py":
            return native | (python & STANDARD.keys())
        if path.startswith(LOCKS):
            if path.endswith(".in"):
                return set()
            if path == LOCKS + "local.lock.txt":
                # Unconverted roles still rely on the complete legacy environment.
                affected_roles = python - STANDARD.keys() - native
            elif path in {LOCKS + n for n in ("postgres.lock.txt", "artifacts.lock.txt", "platform-roles.json",
                                               "lerobot-export.lock.txt")}:
                affected_roles = set()
            else:
                return python
            for role in (python & STANDARD.keys()) | native:
                if path in {LOCKS + "artifacts.lock.txt", LOCKS + "postgres.lock.txt"} and role != "control":
                    continue
                if path == LOCKS + "lerobot-export.lock.txt" and role != "worker-lerobot-export":
                    continue
                cap = "native" if role in native else STANDARD[role]
                try:
                    if platform(base, cap) != platform(target, cap):
                        affected_roles.add(role)
                except (ValueError, KeyError, subprocess.CalledProcessError):
                    # An older revision may not have had split install groups.
                    affected_roles.add(role)
            return affected_roles
        if path in locks:
            return locks[path]
        if control_only(path):
            return {"control"}
        if path.startswith("config/kubernetes/") and path.rsplit("/", 1)[-1].startswith("Dockerfile"):
            return {r for r in roles if catalog[r].get("dockerfile") == path}
        if path == WORKSTATION:
            return set()
        if path.startswith("config/kubernetes/") and path != "config/kubernetes/runtime-bindings.json":
            deployment.append(path)
            return set()
        if path == "docs/validation/validation-capture-capabilities.json":
            return python
        if path.startswith(("docs/", "tests/", ".github/", "scripts/dev/", "scripts/QA/")) or path in {
            "README.md", "AGENTS.md", "config/README.md", "ruff.toml", "pytest.ini", ".gitignore",
        }:
            return set()
        # The worker registry includes several control-named modules and validation scripts.
        # Keep unclassified shared inputs in scope for every Python execution identity.
        return python if path.startswith(("local_platform/", "config/", "scripts/", "contracts/")) else roles

    for path in paths:
        for role in roles.intersection(affected(path)):
            changed[role].append(path)
    return changed, deployment


def profile_checks(state, values, roles):
    """Resolve every active binding by its registered role AND digest, including peers."""
    known = records(state)
    affected = set()
    for key, ref in image_bindings(values).items():
        matches = {r.partition("/")[0] for r, digest in known.items()
                   if ref.endswith("/" + inventory.NAMESPACE + "/" + r.partition("/")[0] + "@" + digest)}
        if len(matches) != 1:
            raise ValueError("Unknown or stale release binding: " + key)
        if matches & roles:
            affected.add(key)
    return sorted(affected)


def plan(root, commit, *, initial=False, base=None, state=None, roles=(), values=None):
    if sum((initial, base is not None, state is not None)) != 1:
        raise ValueError("Select an initial build, a base, or an accepted inventory")
    if values is not None and state is None:
        raise ValueError("Checking active bindings requires --state")
    target = revision(root, commit)
    catalog = json.loads(git(root, "cat-file", "blob", target + ":" + CATALOG))
    project = {k for k, v in catalog.items() if "dockerfile" in v and "archive" not in v}
    if state is not None:
        inventory.validate(state, catalog)
        rows = state["current"]["images"]
    elif roles:
        rows = {}
    else:
        rows = json.loads(git(root, "cat-file", "blob", target + ":" + WORKSTATION))["current"]["images"]
    selected = set(roles) or {k.partition("/")[0] for k in rows} & project
    if not selected or selected - project:
        raise ValueError("Select at least one registered project role without archives or vendor images")
    shared = revision(root, base) if base is not None else None
    batches = {}
    output = {}
    for role in sorted(selected):
        recipe = catalog[role]
        cap = capability(role, recipe)
        row = {"capability": cap, "recipe": recipe, "base": shared, "paths": []}
        output[role] = row
        if state is not None:
            current = [v for k, v in rows.items() if k.partition("/")[0] == role]
            if len({v["source"].partition("@")[2] for v in current}) > 1:
                row.update(action="hold", reason="multiple-active-digests")
                continue
            origins = {v.get("source_commit") for v in current}
            row["base"] = origins.pop() if len(origins) == 1 else None
            if row["base"]:
                try:
                    revision(root, row["base"])
                except ValueError:
                    row.update(unavailable_base=row["base"], base=None)
            row["reason"] = "unknown-build-commit" if current else "new-role"
        else:
            row["reason"] = "initial" if initial else "compare"
        if row["base"]:
            batches.setdefault(row["base"], set()).add(role)
    deployment = set()
    for source, group in batches.items():
        changes, config = compare(root, source, target, catalog, group)
        deployment.update(config)
        for role, paths in changes.items():
            output[role].update(paths=paths, reason="inputs-changed" if paths else "no-input-change")
    for row in output.values():
        if "action" not in row:
            if row["reason"] == "no-input-change":
                row["action"] = "unchanged"
            elif row["capability"] is None:
                row.update(action="hold", blocker="no-independent-build")
            else:
                row["action"] = "build"
    changes = {k for k, v in output.items() if v["action"] != "unchanged"}
    return {
        "schema": "sim-platform-image-changes.v1", "source_commit": target, "roles": output,
        "deployment_paths": sorted(deployment),
        "review_bindings": profile_checks(state, values, changes) if values is not None else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", default="HEAD", help="Target local Git commit")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--initial", action="store_true")
    mode.add_argument("--base", help="Compare two Git revisions without inferring what is deployed")
    mode.add_argument("--state", type=Path, help="Accepted site releases.json, never pending.json")
    parser.add_argument("--role", action="append", default=[], help="Restrict to a role, repeatable")
    parser.add_argument("--values", type=Path, help="Check current site JSON image bindings against --state")
    args = parser.parse_args()
    if args.state and args.state.name == "pending.json":
        parser.error("Use the accepted release inventory, not a pending release")
    try:
        result = plan(build.ROOT, args.commit, initial=args.initial, base=args.base, roles=args.role,
                      state=inventory.read(args.state) if args.state else None,
                      values=inventory.read(args.values) if args.values else None)
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
