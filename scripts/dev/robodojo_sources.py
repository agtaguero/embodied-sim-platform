"""RoboDojo source selections and native closure checks for the two execution roles."""

from hashlib import sha256
import json

from local_platform.robodojo import sources as native
from . import build_capability_image as build, check_candidate_wheels as wheels
from . import openpi_workspace as workspace, plan_image_updates as updates


BENCH = "bench-robodojo"
POLICY = "policy-pi05-robodojo"
ROOT = "robodojo-source"
ALIASES = {"third_party/IsaacLab": "robodojo-isaaclab-source", "third_party/curobo": "robodojo-curobo-source"}
POLICY_SPEC = updates.SPECS + "policy-robodojo-pi05/source.json"
POLICY_PACKAGES = updates.SPECS + "policy-robodojo-pi05/packages.lock"
WORKSPACE = "policy/Pi_05/openpi"


def selection(read, role):
    doc = json.loads(read(updates.ROBODOJO_SOURCES))
    sources = doc["sources"]
    if (role not in {BENCH, POLICY} or doc["schema"] != "sim-platform-robodojo-git.v1"
            or [s.get("component") for s in sources] != [None, "XPolicyLab", *ALIASES]):
        raise ValueError("Expected the registered RoboDojo source set")
    for source in sources:
        name = source.get("component")
        destination = ROOT + ("/" + name if name else "")
        if (source["family"] != "robodojo" or source["destination"] != destination or "protocol" in source
                or source["checkout"] != ALIASES.get(name, destination)
                or source["paths"] != sorted(set(source["paths"]))):
            raise ValueError("Invalid RoboDojo checkout or source selection")
        build.native_source_record(source, read)
    if role == POLICY:
        # Native evaluation checks the policy sources even with a remote peer.
        # The policy process itself needs no simulator checkout.
        return [{**sources[0], "paths": [".gitignore", ".gitmodules", "LICENSE", "env_cfg"]}, sources[1]]
    return sources


def policy_workspace(sources, records, registered, raw_lock):
    """Check the two nested projects used by setup, independent of the other OpenPI forks."""
    checkout = ROOT + "/XPolicyLab"
    prefix = "XPolicyLab/" + WORKSPACE + "/"
    members = {path[len(prefix):] for path in registered if path.startswith(prefix)}
    if not {"pyproject.toml", workspace.CLIENT_PROJECT} <= members:
        raise ValueError("Unregistered RoboDojo project metadata")
    files = {}
    for name in sorted(workspace.INPUTS):
        path = sources / checkout / WORKSPACE / name
        if path.absolute() != path.resolve() or not path.is_file():
            raise ValueError("Missing regular RoboDojo packaging file: " + name)
        files[name] = path.read_bytes()
    versions = wheels.versions(POLICY, raw_lock)
    providers = {"openpi-client": "0.1.0", "openpi": "0.1.0"}
    if versions.keys() & providers.keys():
        raise ValueError("Conflicting RoboDojo distribution and editable source")
    projects = workspace.inspect(files, versions | providers, members, checkout, subdirectory=WORKSPACE)
    ordered = [{k: projects[name][k] for k in ("checkout", "directory", "distribution", "version")}
               for name in providers]
    for package in build.editable_packages({"editable_sources": ordered}):
        build.bind_editable(sources, records, package)
    return {
        "projects": projects, "editable_sources": ordered,
        "packaging_sha256": {name: sha256(data).hexdigest() for name, data in files.items()},
        "package_pins": len(versions), "package_lock_sha256": sha256(raw_lock).hexdigest(),
        "build_tools_outside_inventory": sorted(set(projects["openpi"]["build_system"]["requires"]) - versions.keys()),
        "installed": False, "independent_build_ready": False,
    }


def verify(materials, records, read, role):
    root = materials / "sources" / ROOT
    revisions = {r["component"] or ".": r["commit"] for r in records}
    spec = json.loads(read(POLICY_SPEC))
    if (set(spec["source_revisions"]) != {".", "XPolicyLab"} or not spec["files_sha256"]
            or not spec["source_revisions"].items() <= revisions.items()):
        raise ValueError("Policy registration differs from the selected Git revisions")
    for name, expected in spec["files_sha256"].items():
        path = root / build.source_path(name)
        if (not name.startswith(("env_cfg/", "XPolicyLab/")) or path != path.resolve() or not path.is_file()
                or sha256(path.read_bytes()).hexdigest() != expected):
            raise ValueError("Policy file differs from the registered source: " + name)
    result = {"role": role, "revisions": revisions, "policy_files": len(spec["files_sha256"])}
    if role == POLICY:
        result["workspace"] = policy_workspace(materials / "sources", records, spec["files_sha256"],
                                               read(POLICY_PACKAGES))
    if role == BENCH:
        read(updates.SPECS + "robodojo/tasks.json")
        verified = native.verify_sources(root)
        if verified["revisions"] != revisions:
            raise ValueError("Staged revisions differ from the native source contract")
        result.update(closures=verified["closures"], evaluation_shell_sha256=verified["evaluation_shell_sha256"])
    return result
