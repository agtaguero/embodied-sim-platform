"""Static checks shared by the standalone OpenPI and XPolicyLab workspaces."""

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib

if __package__:
    from . import build_capability_image as build
    from .material_targets import target_environment
else:
    import build_capability_image as build
    from material_targets import target_environment


ENV = target_environment("3.11")
CLIENT_DIR = "packages/openpi-client"
CLIENT_PROJECT = CLIENT_DIR + "/pyproject.toml"
INPUTS = {"pyproject.toml", CLIENT_PROJECT, "README.md", "LICENSE"}


def project_mismatches(project, versions):
    conflicts = {}
    for req in map(Requirement, project["dependencies"]):
        name = canonicalize_name(req.name)
        if req.marker and not req.marker.evaluate(ENV):
            continue
        if req.url or name not in versions or not req.specifier.contains(versions[name]):
            conflicts[name] = {"installed_reference": versions.get(name), "requested": str(req.specifier)}
    return conflicts


def inspect(files, versions, registered, checkout, *, subdirectory=""):
    """Inspect PEP 517 declarations and source layout without importing either project."""
    if not INPUTS <= files.keys():
        raise ValueError("Incomplete OpenPI packaging files")
    root = tomllib.loads(files["pyproject.toml"].decode())
    client = tomllib.loads(files[CLIENT_PROJECT].decode())
    uv = root["tool"]["uv"]
    member = uv["sources"]["openpi-client"]
    if (uv["workspace"] != {"members": ["packages/*"]}
            or member.keys() != {"workspace"} or member["workspace"] is not True
            or "openpi-client" not in root["project"]["dependencies"]
            or root["project"].get("readme") != "README.md" or root["project"].get("license") != {"file": "LICENSE"}
            or any(key in client["project"] for key in ("readme", "license"))):
        raise ValueError("Unexpected OpenPI workspace or packaging files")

    projects = {}
    for name, directory, data in (("openpi", ".", root), ("openpi-client", CLIENT_DIR, client)):
        project = data["project"]
        prefix = "" if directory == "." else directory + "/"
        module = prefix + "src/" + name.replace("-", "_") + "/__init__.py"
        if (project["name"] != name or project["version"] != versions[name] or project.get("dynamic")
                or not project.get("requires-python")
                or not SpecifierSet(project["requires-python"]).contains(ENV["python_full_version"])
                or module not in registered):
            raise ValueError("OpenPI editable metadata or source differs for " + name)
        if (data.get("build-system") != {"requires": ["hatchling"], "build-backend": "hatchling.build"}
                or "hatch" in data.get("tool", {})):
            raise ValueError("Unreviewed OpenPI build backend or build requirements for " + name)
        base = checkout + "/" + subdirectory if subdirectory else checkout
        editable = {"directory": base + "/" + directory if prefix else base,
                    "distribution": name, "version": project["version"]}
        if prefix or subdirectory:
            editable["checkout"] = checkout
        try:
            build.editable_packages({"editable_source": editable})
        except ValueError:
            accepts_path = False
        else:
            accepts_path = True
        projects[name] = dict(editable, source=directory, module=module, native_path_accepted=accepts_path,
                              declared_dependencies=len(project["dependencies"]),
                              build_system=data["build-system"], requires_python=project["requires-python"],
                              declaration_conflicts=project_mismatches(project, versions))
    return projects
