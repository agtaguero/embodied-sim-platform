"""Plan role rebuilds from committed sources. No network, service or deployment access."""

from __future__ import annotations

import argparse
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import posixpath
import re
import subprocess

if __package__:
    from . import build_capability_image as build, release_inventory as inventory
    from .image_materials import MaterialCatalog
    from .prepare_mimicgen_sdists import SPECS as SOURCE_BUILDS
    from . import release_site
else:
    import build_capability_image as build
    import release_inventory as inventory
    from image_materials import MaterialCatalog
    from prepare_mimicgen_sdists import SPECS as SOURCE_BUILDS
    import release_site


IMAGES = "config/kubernetes/images/"
CATALOG = IMAGES + "catalog.json"
WORKSTATION = IMAGES + "workstation-release.json"
SPECS = "config/runtime-specs/"
LIBERO_INPUTS = SPECS + "libero/evaluation-inputs.lock.json"
OPENPI_INPUTS = SPECS + "policy-pi05/image-inputs.lock.json"
OPENPI_BUILD_TOOLS = SPECS + "policy-pi05/image-build-tools.lock.json"
OPENPI_LEROBOT = SPECS + "policy-pi05/lerobot-source.lock.json"
ROBODOJO_SOURCES = SPECS + "robodojo/image-inputs/sources.lock.json"
EVALUATION_SOURCES = {
    role: SPECS + role.removeprefix("bench-") + "/image-inputs/sources.lock.json"
    for role in ("bench-libero", "bench-robocasa", "bench-robotwin", "policy-octo")
}
# Raw material locks do not enroll a role for building. Each one selects only its own review.
WHEEL_INPUTS = {
    "bench-robocasa": (
        SPECS + "robocasa/image-inputs/evaluation-linux-amd64-cp311.wheels.lock.txt",
    ),
    "bench-robodojo": (
        SPECS + "robodojo/image-inputs/evaluation-linux-amd64-cp311.wheels.lock.txt",
        SPECS + "robodojo/image-inputs/evaluation-sources.lock.json",
    ),
    "bench-robotwin": (
        SPECS + "robotwin/image-inputs/evaluation-linux-amd64-cp311.wheels.lock.txt",
        SPECS + "robotwin/image-inputs/evaluation-sources.lock.json",
    ),
    "policy-octo": (
        SPECS + "policy-octo/image-inputs/policy-linux-amd64-cp310.wheels.lock.txt",
        SPECS + "policy-octo/image-inputs/policy-sources.lock.json",
    ),
    "policy-openvla-oft": (
        SPECS + "policy-oft/image-inputs/policy-linux-amd64-cp310.wheels.lock.txt",
    ),
    "policy-pi05-robodojo": (
        SPECS + "policy-robodojo-pi05/image-inputs/policy-linux-amd64-cp311.wheels.lock.txt",
        SPECS + "policy-robodojo-pi05/image-inputs/policy-sources.lock.json",
    ),
}
LOCKS = "config/requirements/"
CAPTURE = SPECS + "capture-mujoco/image-build.json"
# Additional locks read by build.mimicgen_inputs. Its task definition also
# affects execution and stays in the conservative shared-input path.
MIMICGEN_LOCKS = {
    SPECS + "robocasa/mimicgen-" + name
    for name in ("image-compatibility.json", "packages.lock", "linux-amd64-cp311-cu126.lock.txt")
}
STANDARD = {role: name for name, role in build.STANDARD_ROLES.items()}
# Keep the original input families for provenance. Only the catalog decides what can build.
OPENPI_ROLES = {"policy-openpi", "policy-openpi-robocasa"}
RETIRED_BUILD_FRAGMENTS = {
    IMAGES + "octo.dockerfile.inc": {"policy-octo"},
    IMAGES + "openpi.dockerfile.inc": OPENPI_ROLES,
}
ROBODOJO_ROLES = {"bench-robodojo", "policy-pi05-robodojo"}
SDIST_ROLES = ROBODOJO_ROLES | OPENPI_ROLES | {"bench-robotwin", "policy-octo"}
NATIVE_PROPOSALS = SDIST_ROLES | {"bench-libero", "bench-robocasa", "policy-openvla-oft"}
MIGRATIONS = ("local_platform/persistence/migrations/", "local_platform/persistence/identity_migrations/")
CONTROL_ONLY = (
    "local_platform/app/", "local_platform/migration/", *MIGRATIONS, "local_platform/cluster_execution/ledger/",
)
CONTROL_MODULES = {
    "local_platform/cluster_execution/" + name + ".py"
    for name in ("executor", "service", "gpu_placement", "watch", "protocol", "store", "api", "display_probes",
                 "native_adapter", "native_checks", "artifact_store/api", "artifact_store/worker_api",
                 "artifact_store/garbage")
} | {
    # HTTP catalog queries are separate from the shared model registry and worker proof checks.
    "local_platform/models/serial_catalog.py", "local_platform/robotwin_serial/api.py",
    "local_platform/robocasa_serial/api.py",
} | {
    # The HTTP history reader is distinct from the worker's journal and video writers.
    "local_platform/runs/" + name + ".py" for name in ("api", "presentation", "live_episodes")
} | {
    # Resource retention operates on the controller's index. Inspection and unknown backends stay shared.
    "local_platform/resource_files/" + name + ".py" for name in ("gc", "gc_api", "object_cache")
} | {
    # Only the split app factory assembles these queues and controllers.
    # GenerationService, records and the worker registry remain shared.
    "local_platform/generation_control/" + name + ".py"
    for name in ("capture_controller", "capture_requests", "import_requests",
                 "plan_checks", "releases", "validation_requests")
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
        # Root ownership is acquired by the API, orchestrator and migration CLI only.
        "local_platform/persistence/freeze.py",
        "local_platform/maniskill_execution/cluster.py",
        "local_platform/version.py", "local_platform/generation_control/api.py", "local_platform/data_assets/acquisition.py",
        "local_platform/downloads.py", "local_platform/resource_files/api.py", "local_platform/data_assets/published.py",
        "local_platform/generation_control/export_download.py", "local_platform/generation_control/retained.py",
        "local_platform/generation_control/preview.py", "local_platform/generation_control/preview_sources.py",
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


def native_lock_path(descriptor, entry):
    path = posixpath.normpath(posixpath.join(posixpath.dirname(descriptor), entry["lock"]))
    if not path.startswith(SPECS):
        raise ValueError("Native lock outside runtime specifications")
    return path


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
    entries.extend(spec[name] for name in ("system_packages", "renderer_packages", "openpi_fork", "backend_wheels")
                   if name in spec)
    paths = {descriptor, *(native_lock_path(descriptor, entry) for entry in entries)}
    if role != "worker-resource" and any("compatibility" in runtime for runtime in spec["runtimes"]):
        paths.update(MIMICGEN_LOCKS)
    return paths


def changed_paths(root, base, target):
    raw = git(root, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--ignore-submodules=none",
              "--name-only", "-z", base, target, "--")
    return [name.decode("utf-8", "surrogateescape") for name in raw.split(b"\0") if name]


def database_migration(path):
    # Both scopes are checked by postgres.require_schema, including edits to an old version.
    directory, _, name = path.rpartition("/")
    return directory + "/" in MIGRATIONS and re.fullmatch(r"[0-9]{3}_.*\.sql", name) is not None


def check_control_rollback(root, current, target):
    """An image rollback does not restore either PostgreSQL database."""
    def controls(release):
        return {key: row for key, row in release["images"].items() if key.partition("/")[0] == "control"}

    def digests(rows):
        return {key: inventory.split_ref(row["source"])[1] for key, row in rows.items()}

    before, after = controls(current), controls(target)
    if digests(before) == digests(after):
        return
    commits = {row.get("source_commit") for row in (*before.values(), *after.values())}
    if not before or not after or None in commits:
        raise ValueError("Unverified PostgreSQL schema for changed control images; review joint recovery")
    try:
        origins = sorted(revision(root, commit) for commit in commits)
        changes = {path for origin in origins[1:] for path in changed_paths(root, origins[0], origin)
                   if database_migration(path)}
    except (ValueError, subprocess.CalledProcessError) as exc:
        raise ValueError("PostgreSQL migration history is unavailable; review joint recovery") from exc
    if changes:
        raise ValueError("PostgreSQL migrations differ; review joint recovery for " + ", ".join(sorted(changes)))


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
    locks = {SPECS + prefix + "-build-sdists.json": {role} for role, prefix in SOURCE_BUILDS.values()}
    if any(path.startswith(SPECS) for path in paths):
        # A batch can contain only the control plane. Classify other roles' locks too,
        # otherwise each of those locks would look like an unknown shared dependency.
        for commit, definitions in ((base, before), (target, catalog)):
            for role, recipe in definitions.items():
                for name in native_inputs(lambda p: read(commit, p), recipe, role):
                    locks.setdefault(name, set()).add(role)

    def affected(path):
        if path == "scripts/setup/bootstrap_tools.py":
            # GR00T imports its environment updater while verifying the native stage.
            # Other uses belong to local setup and fixture preparation, outside the image.
            return {"policy-groot"} | {r for r in python if capability(r, catalog[r]) is None}
        if path == "scripts/dev/maniskill_physics.py":
            return {"gen-maniskill", "bench-maniskill", "policy-maniskill-torch"}
        if path == "config/requirements/candidate-sdist-builder.lock.txt":
            return {"bench-robotwin"}
        if path in {"scripts/dev/build_candidate_sdists.py", "scripts/dev/sdist_products.py",
                    "scripts/dev/sdist_worker.py"}:
            return SDIST_ROLES
        # These scripts are pinned together in build_candidate_sdists.SCRIPTS, including the shared driver.
        if path in {"scripts/dev/build_libero_products.py", "scripts/dev/libero_wheel_worker.py",
                    "scripts/dev/check_libero_products.py", "scripts/dev/libero_products.py"}:
            return SDIST_ROLES | {"bench-libero"}
        if path in {ROBODOJO_SOURCES, "scripts/dev/robodojo_sources.py", "scripts/dev/robodojo_candidate.py",
                    "scripts/dev/robodojo_recipe.py", IMAGES + "native_robodojo.py",
                    SPECS + "robodojo/image-inputs/candidate.json"}:
            return ROBODOJO_ROLES
        if path in {SPECS + "robodojo/image-inputs/kit-extensions.lock.json",
                    SPECS + "robodojo/image-inputs/camera-materials.lock.json"}:
            # The controller derives PVC subPaths from the same locks the simulator verifies.
            return {"control", "bench-robodojo"}
        if path in {SPECS + "robodojo/image-inputs/evaluation-products.lock.json",
                    SPECS + "robodojo/image-inputs/evaluation-review.lock.json",
                    "scripts/dev/prepare_robodojo_kit.py"}:
            return {"bench-robodojo"}
        if path in {SPECS + "policy-robodojo-pi05/image-inputs/policy-products.lock.json",
                    SPECS + "policy-robodojo-pi05/image-inputs/policy-review.lock.json"}:
            return {"policy-pi05-robodojo"}
        if path == IMAGES + "native_worker.sh":
            return {"policy-octo", "policy-pi05-robodojo"}
        if path in {"scripts/dev/octo_candidate.py", IMAGES + "native_octo.py",
                    SPECS + "policy-octo/image-inputs/candidate.json"}:
            return {"policy-octo"}
        if path in {build.REPLAY_WHEELS, "scripts/dev/check_robocasa_replay_inputs.py"}:
            return {"replay-robocasa"}
        if path == "scripts/dev/check_candidate_sources.py":
            return set(EVALUATION_SOURCES) | {"bench-robodojo", "policy-pi05-robodojo"}
        if path == "scripts/dev/evaluation_sources.py":
            return set(EVALUATION_SOURCES)
        for role, definition in EVALUATION_SOURCES.items():
            if path == definition or (role in {"bench-robocasa", "bench-robotwin"}
                                      and path == definition.removesuffix("sources.lock.json") + "source.json"):
                return {role} | locks.get(path, set())
        # The offline launcher and candidate-only build commands stay outside normal
        # image contexts. Independently registered recipes use the staging builder.
        if path in {"scripts/dev/native_candidate_context.py", "scripts/dev/build_native_candidate.py",
                    "scripts/dev/build_native_batch.py", "scripts/dev/store_candidate_products.py",
                    "scripts/dev/run_candidate_tool.py"}:
            return NATIVE_PROPOSALS - native
        if path in {SPECS + "policy-oft/candidate-image-build.json", SPECS + "policy-oft/image-inputs/source.json",
                    "scripts/dev/check_oft_inputs.py", IMAGES + "native_oft.py"}:
            return {"policy-openvla-oft"}
        if path in {"scripts/dev/material_targets.py", "scripts/dev/check_candidate_wheels.py"}:
            return set(WHEEL_INPUTS) | {"policy-openpi", "policy-openpi-robocasa", "bench-libero"}
        if path in {"scripts/dev/check_robocasa_inputs.py", "scripts/dev/robocasa_image.py",
                    SPECS + "policy-pi05-robocasa/image-fork.lock.json"}:
            return {"bench-robocasa", "policy-openpi-robocasa"}
        if path in {"scripts/dev/robocasa_recipe.py",
                    "scripts/dev/probe_robocasa_candidate.py",
                    SPECS + "robocasa/image-inputs/evaluation.json", IMAGES + "native_robocasa.py"}:
            return {"bench-robocasa"}
        if path in {"scripts/dev/check_robotwin_inputs.py", "scripts/setup/cuda_build.py", "scripts/dev/robotwin_candidate.py",
                    "scripts/dev/robotwin_toolchain.py", IMAGES + "native_robotwin.py",
                    "scripts/dev/stage_robotwin.py", SPECS + "robotwin/image-inputs/evaluation-products.lock.json",
                    SPECS + "robotwin/image-inputs/evaluation.json", SPECS + "robotwin/image-inputs/curobo-v0.7.8.ref"}:
            return {"bench-robotwin"}
        for role, candidates in WHEEL_INPUTS.items():
            if path in candidates:
                return {role} | locks.get(path, set())
        if path in {LIBERO_INPUTS, SPECS + "libero/image-inputs/evaluation.json",
                    IMAGES + "native_libero.py", SPECS + "libero/image-inputs/evaluation-products.lock.json",
                    "scripts/dev/libero_candidate.py", "scripts/dev/libero_recipe.py",
                    "scripts/dev/check_libero_materials.py"}:
            return {"bench-libero"}
        if path in {SPECS + "libero/image-inputs/egl-toolchain.lock.json", "scripts/dev/libero_toolchain.py",
                    "scripts/dev/libero_abi.py"}:
            # The shared compiler and ELF checks cover toppra, pyliblzfse and evdev.
            # Both OpenPI policies reuse the RoboDojo policy's evdev wheel.
            return {"bench-libero", "bench-robotwin", *ROBODOJO_ROLES, *OPENPI_ROLES}
        # The evaluator reviews the replay source products, their runtime lock and the shared Debian set.
        if path == SPECS + "maniskill/debian-bookworm-amd64.lock.json":
            return locks.get(path, set()) | NATIVE_PROPOSALS
        if "replay-libero-cpu" in locks.get(path, ()):
            return locks.get(path, set()) | {"bench-libero"}
        if path == "scripts/dev/openpi_sources.py":
            return {"bench-robocasa", "policy-openpi", "policy-openpi-robocasa"}
        if path == "scripts/dev/openpi_workspace.py":
            return {"policy-openpi", "policy-openpi-robocasa", "policy-pi05-robodojo"}
        if path == ".sim-platform-root":
            return OPENPI_ROLES
        if path in {OPENPI_BUILD_TOOLS, "scripts/dev/check_openpi_materials.py", "scripts/dev/openpi_recipe.py",
                    SPECS + "policy-pi05/editable-backend.lock.txt"}:
            # Only the RoboDojo policy stages Hatchling. The simulator never reads these tools.
            return OPENPI_ROLES | {"policy-pi05-robodojo"}
        if path in {OPENPI_INPUTS, OPENPI_LEROBOT,
                    "scripts/dev/openpi_lerobot.py", "scripts/dev/ingest_openpi_source.py",
                    "scripts/dev/ingest_openpi_tools.py", "scripts/dev/build_openpi_lerobot.py",
                    "scripts/dev/openpi_wheel_worker.py", SPECS + "policy-pi05/openpi-native.json",
                    SPECS + "policy-pi05/openpi-products.lock.json",
                    IMAGES + "native_openpi.py", "scripts/dev/openpi_candidate.py", "scripts/dev/openpi_products.py"}:
            return OPENPI_ROLES
        if path == CATALOG:
            return {k for k in roles if before.get(k) != catalog[k]}
        if path == ".dockerignore":
            # Independent contexts contain selected Git paths. Root attributes still affect git archive.
            return {role for role in roles if capability(role, catalog[role]) is None}
        if path in {".gitattributes", "scripts/dev/build_capability_image.py",
                    "scripts/dev/image_materials.py", "scripts/dev/offline_oci.py", "scripts/dev/offline_docker.py"}:
            return roles
        if path == "config/version.json":
            return {"web", "control"}
        if path.startswith(("apps/web/tests/", "apps/web/scripts/")):
            return set()
        if path == "scripts/dev/pilot_image_checks.py":
            return {"control", "worker-data"}
        if path == "scripts/dev/check_export_image.py":
            return {"worker-lerobot-export"}
        if path.startswith("apps/web/") or path in {
            IMAGES + "install_web_packages.cjs", IMAGES + "nginx.conf", IMAGES + "check_web.sh",
        }:
            return {"web"}
        if path == IMAGES + "install_native.py":
            return native | {"worker-resource"} | NATIVE_PROPOSALS
        if path == IMAGES + "native_graphics.py":
            return native | NATIVE_PROPOSALS
        if path in {"scripts/dev/prepare_mimicgen_sdists.py", LOCKS + "native-builder.lock.txt"}:
            extras = SDIST_ROLES if path == LOCKS + "native-builder.lock.txt" else set()
            return {role for role, _ in SOURCE_BUILDS.values()} | {"bench-libero"} | extras
        if path in {"scripts/dev/prepare_worker_wheels.py", "scripts/dev/wheel_inputs.py"}:
            return native | (python & STANDARD.keys()) | NATIVE_PROPOSALS
        if path in build.HOST_LOCK_SOURCES:
            return locks.get(path, set()) | ({"policy-octo"} if path == build.OCTO_REQUIREMENTS else set())
        if path.startswith(LOCKS):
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
            # A stale worker baseline must not reopen an already applied database change.
            if "control" in roles and database_migration(path):
                deployment.append(path)
            return {"control"}
        # Older build commits include these stages. Only a deletion is a known
        # recipe change. A new file at either path still requires site review.
        if path in RETIRED_BUILD_FRAGMENTS and not git(root, "ls-tree", target, "--", path):
            return RETIRED_BUILD_FRAGMENTS[path]
        if path.startswith("config/kubernetes/") and path.rsplit("/", 1)[-1].startswith("Dockerfile"):
            proposals = NATIVE_PROPOSALS if path == IMAGES + "Dockerfile.native" else set()
            return {r for r in roles if catalog[r].get("dockerfile") == path} | proposals
        if path in build.HOST_VALIDATORS:
            return set()
        # The site uses independently pinned values, never the seed templates.
        if path == WORKSTATION or path in build.SITE_TEMPLATES:
            return set()
        if path.startswith("config/kubernetes/") and path != "config/kubernetes/runtime-bindings.json":
            deployment.append(path)
            return set()
        if path == "docs/validation/validation-capture-capabilities.json":
            return python
        if path.startswith(("docs/", "tests/", ".github/", "scripts/dev/", "scripts/QA/")) or path in {
            "README.md", "AGENTS.md", "config/README.md", "ruff.toml", "pytest.ini", ".gitignore",
            "contracts/README.md", "local_platform/README.md", "scripts/setup/README.md", "scripts/setup/reproduce.py",
        }:
            return set()
        # The worker registry includes several control-named modules and validation scripts.
        # Keep unclassified shared inputs in scope for every Python execution identity.
        return python if path.startswith(("local_platform/", "config/", "scripts/", "contracts/")) else roles

    for path in paths:
        for role in roles.intersection(affected(path)):
            changed[role].append(path)
    return changed, deployment


def _observed_main(state, values, main, observed):
    """Resolve only the primary Helm consumers enrolled against this exact release."""
    revision = state["current"]["revision"]
    if not isinstance(observed, dict) or observed.get("revision") != revision:
        raise ValueError("Expected a verified observation of the accepted revision")
    if observed.get("imageBindingsDigest") != release_site.bindings_digest(revision, release_site.image_overlay(values)):
        raise ValueError("Observed image bindings differ from the selected values")
    legacy = observed.get("legacyBindings")
    if not isinstance(legacy, dict):
        raise ValueError("Expected recorded legacy bindings")
    original = state["current"]["images"]
    canonical = dict(main)
    for position, row in legacy.items():
        if (not isinstance(row, dict) or set(row) != {"key", "legacy", "canonical"}
                or not all(isinstance(x, str) and x for x in row.values())
                or row["key"] not in original or main.get(position) != row["legacy"]):
            raise ValueError("Invalid or moved legacy consumer: " + position)
        registry, _, source = row["legacy"].partition("/")
        if not registry or "@" in registry or source != original[row["key"]]["source"]:
            raise ValueError("Different original source for legacy consumer: " + position)
        canonical[position] = row["canonical"]
    return canonical, legacy


def profile_checks(state, values, roles, site=None, observed=None):
    """Resolve every active binding by its registered role AND digest, including peers."""
    known = release_site.records(state)
    pins = {key.partition("/")[0] + "@" + digest for key, digest in known.items()}
    affected = set()

    def check(prefix, positions):
        for name, ref in positions.items():
            key = prefix + name
            registry, _, pin = ref.rpartition("/" + inventory.NAMESPACE + "/") if isinstance(ref, str) else ("", "", "")
            if not registry or "@" in registry or pin not in pins:
                raise ValueError("Unknown or stale release binding: " + key)
            role, _, digest = pin.partition("@")
            if name in {"images/control", "images/web"} and (name != "images/" + role or known.get(role) != digest):
                raise ValueError("Incorrect release role: " + key)
            if role in roles:
                affected.add(key)

    main = release_site.image_bindings(values)
    if values.get("releaseImageBindings") and values["releaseImageBindings"] != main:
        raise ValueError("Stale releaseImageBindings for main release")
    legacy = {}
    if observed is not None:
        if site is None:
            raise ValueError("Checking a release observation requires --site")
        main, legacy = _observed_main(state, values, main, observed)
    check("", main)
    auxiliary = values.get("releaseHelmValues", {})
    workloads = values.get("releaseWorkloadImages", {})
    if not isinstance(auxiliary, dict) or not isinstance(workloads, dict):
        raise ValueError("Expected auxiliary image bindings by target")
    for key, selection in auxiliary.items():
        if not isinstance(selection, dict) or set(selection) != {"images", "clusterConfiguration"}:
            raise ValueError("Incomplete auxiliary Helm selection: " + key)
        check("helm/" + key + "/", release_site.image_bindings(selection))
    check("workload/", workloads)
    if site is not None:
        enrolled = release_site.site_for_revision(site, values)
        if release_site.check_values(enrolled, state, values, legacy) != legacy:
            raise ValueError("Unused or changed legacy bindings in the release observation")
    return sorted(affected)


def plan(root, commit, *, initial=False, base=None, state=None, roles=(), values=None, site=None, observed=None):
    if sum((initial, base is not None, state is not None)) != 1:
        raise ValueError("Select an initial build, a base, or an accepted inventory")
    if values is not None and state is None:
        raise ValueError("Checking active bindings requires --state")
    if (site is not None or observed is not None) and values is None:
        raise ValueError("Checking a deployment site requires --values")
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
        "review_bindings": profile_checks(state, values, changes, site, observed) if values is not None else None,
    }


def accepted_state(path):
    if path is None:
        return None
    if path.name == "pending.json" or path.absolute() != path.resolve() or not path.is_file():
        raise ValueError("Select an ordinary accepted release file, never pending.json")
    state = inventory.read(path)
    if not isinstance(state, dict):
        raise ValueError("Expected an accepted release inventory")
    return state


def automatic_plan(root, commit, *, roles=(), base=None, state=None):
    """A diff is useful for preview. Only a known site origin can justify an incremental replacement."""
    result = plan(root, commit, roles=roles, initial=base is None and state is None, base=base, state=state)
    if state is None:
        return result
    images = state["current"]["images"]
    variants = {key.partition("/")[0] for key in images if "/" in key}

    @lru_cache(maxsize=None)
    def recipes_at(source):
        # A valid recipe for another role does not establish the accepted role's build origin.
        catalog = json.loads(git(root, "cat-file", "blob", source + ":" + CATALOG))
        return {name: item["dockerfile"] + ("#" + item["target"] if item.get("target") else "")
                for name, item in catalog.items() if "dockerfile" in item}

    ancestry = {}
    for role, row in result["roles"].items():
        previous = row["base"]
        if previous and previous not in ancestry:
            try:
                git(root, "merge-base", "--is-ancestor", previous, result["source_commit"])
                ancestry[previous] = True
            except subprocess.CalledProcessError as exc:
                if exc.returncode != 1:
                    raise
                ancestry[previous] = False
        if row.get("unavailable_base"):
            row.update(action="hold", blocker="unavailable-build-commit")
        elif row["reason"] == "unknown-build-commit":
            row.update(action="hold", blocker=row["reason"])
        elif previous and not ancestry[previous]:
            row.update(action="hold", blocker="non-ancestor-build-commit")
        elif previous and any(image["recipe"] != recipes_at(previous).get(role)
                              for key, image in images.items() if key.partition("/")[0] == role):
            row.update(action="hold", blocker="build-recipe-mismatch")
        elif role in variants and row["action"] == "build":
            row.update(action="hold", blocker="active-variants")
    return result


def material_review(root, result, store):
    """List every lock requirement for changed, buildable roles. Never read payloads or call Docker."""
    commit = result["source_commit"]
    requirements, bases = {}, {}

    @lru_cache(maxsize=None)
    def read(path):
        return git(root, "cat-file", "blob", commit + ":" + path)

    def add(role, kind, name, present, **details):
        item = {"kind": kind, "name": name, "indexed": present, **details}
        key = json.dumps(item, sort_keys=True)
        requirements.setdefault(key, {**item, "roles": set()})["roles"].add(role)

    def wheels(role, lines, version, vendor=None):
        for spec, allowed, names in build.wheel_matches(lines, store.wheels, version):
            pin = (vendor or {}).get(spec.partition("==")[0])
            if pin:
                names = [pin["filename"]]
            hits = sorted({store.wheels[name] for name in names if store.wheels.get(name) in allowed})
            add(role, "wheel", spec, bool(hits), python=version, sha256=sorted(allowed),
                filename=pin["filename"] if pin else None, matches=hits)

    def source(role, name, revision):
        add(role, "git-pack", name, (name, revision) in store.packs, revision=revision)

    def locked(descriptor, entry):
        content = read(native_lock_path(descriptor, entry))
        if sha256(content).hexdigest() != entry["lock_sha256"]:
            raise ValueError("Image material lock differs from the selected commit: " + descriptor)
        return content

    for role, row in sorted(result["roles"].items()):
        if row["action"] != "build":
            continue
        capability = row["capability"]
        if capability == "web":
            bases[role] = {"NODE_IMAGE": None, "WEB_IMAGE": None}
            lock = json.loads(read("apps/web/package-lock.json"))
            for key, checksum in build.npm_requirements(lock, offline=True):
                add(role, "npm", key.rsplit("node_modules/", 1)[-1], checksum in store.npm,
                    sha512=checksum, version=lock["packages"][key]["version"])
            continue
        bases[role] = {"PYTHON_IMAGE": None}
        if capability == "cpu-export":
            bases[role]["EXPORT_PYTHON_IMAGE"] = None
        groups = build.platform_groups(lambda name: read(LOCKS + name), capability)
        for group, lines in groups.items():
            wheels(role, lines, "3.11" if group == "export" else "3.10")
        if capability not in {"native", "cpu-resource"}:
            continue
        descriptor = CAPTURE if capability == "cpu-resource" else row["recipe"]["materials"]
        spec = json.loads(read(descriptor))
        for field in ("system_packages", "renderer_packages"):
            if field not in spec:
                continue
            entry = spec[field]
            packages = build.system_requirements(locked(descriptor, entry))
            for pkg in packages:
                add(role, "deb", pkg["name"], pkg["sha256"] in store.debs,
                    sha256=pkg["sha256"], version=pkg["version"], bytes=pkg["size"])
        if capability != "native":
            continue
        if "backend_wheels" in spec:
            if __package__:
                from . import openpi_recipe
            else:
                import openpi_recipe
            raw = locked(descriptor, spec["backend_wheels"])
            expected = openpi_recipe.backend(spec, read, raw)
            filenames = {f.split("-", 1)[0].replace("_", "-"): {"filename": f} for f in expected["wheels"]}
            wheels(role, build.locked_wheel_requirements(raw), spec["runtimes"][0]["version"], filenames)
        for row in build.locked_build_inputs(spec):
            add(role, "build-input", row["filename"], store.indexes_build_input(row),
                sha256=row["sha256"], bytes=row["bytes"])
        bases[role]["PYTHON_IMAGE"] = build.pinned(spec["base_image"])
        if "runtime_python_image" in spec:
            bases[role]["NATIVE_PYTHON_IMAGE"] = build.pinned(spec["runtime_python_image"])
        for runtime in spec["runtimes"]:
            lines = build.locked_wheel_requirements(locked(descriptor, runtime))
            version = runtime["version"]
            vendor = None
            if "vendor_wheels" in runtime:
                vendor = build.vendor_inventory(locked(descriptor, runtime["vendor_wheels"]), lines, version)
            wheels(role, lines, version, vendor)
            if "compatibility" in runtime:
                binding = build.mimicgen_inputs(read, runtime, lines)
                for item in binding["sources"].values():
                    source(role, item["directory"], item["revision"])
        for item in spec["sources"]:
            record, _ = build.native_source_record(item, read)
            source(role, item["checkout"], record["commit"])
    rows = [{**item, "roles": sorted(item["roles"])} for item in requirements.values()]
    rows.sort(key=lambda r: (r["kind"], r["name"], json.dumps(r, sort_keys=True)))
    return {
        "catalog_sha256": store.checksum, "payloads_checked": False, "base_images_checked": False,
        "base_inputs": bases, "requirements": rows, "not_indexed": sum(not r["indexed"] for r in rows),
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
    parser.add_argument("--site", type=Path, help="Also check enrolled consumers and formal image pins offline")
    parser.add_argument("--observed", type=Path, help="Verified observed-REV.json for enrolled legacy main references")
    parser.add_argument("--material-catalog", type=Path, help="List all build requirements against a local catalog")
    parser.add_argument("--catalog-sha256", help="Independent SHA-256 for --material-catalog")
    args = parser.parse_args()
    if (args.material_catalog is None) != (args.catalog_sha256 is None):
        parser.error("Supply --material-catalog and --catalog-sha256 together")
    try:
        result = plan(build.ROOT, args.commit, initial=args.initial, base=args.base, roles=args.role,
                      state=accepted_state(args.state),
                      values=inventory.read(args.values) if args.values else None,
                      site=inventory.read(args.site) if args.site else None,
                      observed=inventory.read(args.observed) if args.observed else None)
        if args.material_catalog:
            store = MaterialCatalog(args.material_catalog, args.catalog_sha256, None)
            result["materials"] = material_review(build.ROOT, result, store)
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
