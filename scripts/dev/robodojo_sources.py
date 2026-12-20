"""RoboDojo source selections and native closure checks for the two execution roles."""

import ast
from hashlib import sha256
import json

from packaging.specifiers import SpecifierSet

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib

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


ISAACLAB = ("isaaclab", "isaaclab_assets", "isaaclab_tasks", "isaaclab_mimic", "isaaclab_rl")
SIM_PACKAGES = updates.SPECS + "robodojo/packages.lock"


def lab_requirements(module, setup, extension, version):
    """Read only the selected setup declaration and extension table. Never run setup.py."""
    try:
        tree = ast.parse(setup)
    except SyntaxError as exc:
        raise ValueError("Cannot parse IsaacLab editable installer") from exc
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
             and ast.unparse(node.func) in {"setup", "setuptools.setup"}]
    if len(calls) != 1 or calls[0].args:
        raise ValueError("Ambiguous IsaacLab editable installer")
    args = {item.arg: item.value for item in calls[0].keywords}
    reference = ast.parse('EXTENSION_TOML_DATA["package"]["version"]', mode="eval").body
    if (None in args or len(args) != len(calls[0].keywords) or not {"name", "packages", "version"} <= args.keys()
            or ast.literal_eval(args["name"]) != module or ast.literal_eval(args["packages"]) != [module]
            or ast.dump(args["version"]) != ast.dump(reference)
            or tomllib.loads(extension.decode())["package"]["version"] != version):
        raise ValueError("IsaacLab editable metadata differs from its lock")
    dependencies = []
    if module != "isaaclab_assets" and "install_requires" not in args:
        raise ValueError("Missing IsaacLab editable requirements")
    if "install_requires" in args:
        assignments = [n.value for n in tree.body if isinstance(n, ast.Assign) and len(n.targets) == 1
                       and isinstance(n.targets[0], ast.Name) and n.targets[0].id == "INSTALL_REQUIRES"]
        if ast.unparse(args["install_requires"]) != "INSTALL_REQUIRES" or len(assignments) != 1:
            raise ValueError("Unrecognized IsaacLab editable requirements")
        dependencies = ast.literal_eval(assignments[0])
        if not isinstance(dependencies, list) or not all(isinstance(s, str) for s in dependencies):
            raise ValueError("Invalid IsaacLab editable requirement list")
    python = ast.literal_eval(args["python_requires"]) if "python_requires" in args else ""
    return dependencies, python


def simulator_workspace(sources, records, read):
    """Check the simulator's editable installs in native setup order against its external pins."""
    lock = json.loads(read(updates.ROBODOJO_SOURCES))
    packages = build.editable_packages({"editable_sources": lock["editable_sources"]})
    expected = [item.replace("_", "-") for item in ISAACLAB] + ["nvidia-curobo"]
    raw = read(SIM_PACKAGES)
    versions = wheels.versions(BENCH, raw)
    if [p["distribution"] for p in packages] != expected or versions.keys() & set(expected):
        raise ValueError("Expected the six RoboDojo editable distributions in order without shadowing")
    projects, hashes = {}, {}
    for item in packages:
        name = item["distribution"]
        module = name.replace("-", "_")
        record, files = build.editable_owner(records, item)
        base = record["destination"]
        if name == "nvidia-curobo":
            if (base != ROOT + "/third_party/curobo" or "checkout" in item
                    or set(files) != {"setup.py", "pyproject.toml"}):
                raise ValueError("Expected the registered cuRobo editable installer")
            files.append("curobo/__init__.py")
        else:
            if (base != ROOT + "/third_party/IsaacLab" or item.get("layout") != "flat"
                    or item["directory"] != base + "/source/" + module):
                raise ValueError("Unexpected IsaacLab editable workspace")
            files.append("source/" + module + "/config/extension.toml")
        if not all(any(f == p or f.startswith(p + "/") for p in record["paths"]) for f in files):
            raise ValueError("Missing editable installer input for " + name)
        build.bind_editable(sources, records, item)
        build.verify_editable_files(sources / base, record["commit"], files[-1:])
        folder = sources / item["directory"]
        for filename in files:
            hashes[base + "/" + filename] = sha256((sources / base / filename).read_bytes()).hexdigest()
        data = tomllib.loads((folder / "pyproject.toml").read_text(encoding="utf-8"))
        backend = data["build-system"]
        if backend.keys() != {"requires", "build-backend"} or backend["build-backend"] != "setuptools.build_meta":
            raise ValueError("Unexpected RoboDojo editable build backend")
        if name == "nvidia-curobo":
            project = data["project"]
            if (project["name"] != name or project["dynamic"] != ["version"] or "version" in project
                    or data["tool"]["setuptools_scm"] != {"version_scheme": "no-guess-dev",
                                                          "local_scheme": "dirty-tag"}
                    or not (folder / ".git/shallow").is_file() or build.git(folder, "tag", "--list")):
                raise ValueError("Unexpected cuRobo editable version inputs")
            dependencies, python = project["dependencies"], project["requires-python"]
            basis = "setuptools-scm"
        else:
            if "project" in data:
                raise ValueError("Unexpected second IsaacLab editable declaration")
            dependencies, python = lab_requirements(module, (folder / "setup.py").read_bytes(),
                                                     (folder / "config/extension.toml").read_bytes(), item["version"])
            basis = "config/extension.toml"
        if not SpecifierSet(python).contains(workspace.ENV["python_full_version"]):
            raise ValueError("Incompatible RoboDojo editable Python version")
        projects[name] = {
            "version_source": basis, "requires_python": python, "build_system": backend,
            "build_conflicts": workspace.project_mismatches({"dependencies": backend["requires"]}, versions),
            "declared_dependencies": len(dependencies),
            "declaration_conflicts": workspace.project_mismatches({"dependencies": dependencies}, versions),
        }
    return {"editable_sources": packages, "projects": projects, "packaging_sha256": hashes,
            "package_pins": len(versions), "package_lock_sha256": sha256(raw).hexdigest(),
            "installed": False, "independent_build_ready": False}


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
        result["workspace"] = simulator_workspace(materials / "sources", records, read)
        verified = native.verify_sources(root)
        if verified["revisions"] != revisions:
            raise ValueError("Staged revisions differ from the native source contract")
        result.update(closures=verified["closures"], evaluation_shell_sha256=verified["evaluation_shell_sha256"])
    return result
