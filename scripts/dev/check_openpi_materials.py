"""Verify OpenPI inputs from pinned source locks, without installing or running the packages."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
from urllib.parse import unquote
from zipfile import BadZipFile
import zlib

from packaging.markers import Marker
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name, parse_sdist_filename, parse_wheel_filename

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib

if __package__:
    from . import build_capability_image as build, openpi_sources as sources, plan_image_updates as updates
    from . import check_candidate_wheels as wheels, openpi_lerobot as lerobot, openpi_workspace as workspace
    from .image_materials import MaterialCatalog
    from .material_targets import target_environment, target_tags
else:
    import build_capability_image as build
    import check_candidate_wheels as wheels
    import openpi_lerobot as lerobot
    import openpi_sources as sources
    import openpi_workspace as workspace
    import plan_image_updates as updates
    from image_materials import MaterialCatalog
    from material_targets import target_environment, target_tags


LOCK = build.ROOT / updates.OPENPI_INPUTS
TOOLS_LOCK = build.ROOT / updates.OPENPI_BUILD_TOOLS
BASE_ROLE = "policy-openpi"
FORK_ROLE = "policy-openpi-robocasa"
GIT = lerobot.GIT
ENV = target_environment("3.11")
CLIENT_DIR = workspace.CLIENT_DIR
CLIENT_PROJECT = workspace.CLIENT_PROJECT
# Packaging inputs at the pinned base commit, separate from the runtime identity.
# The RoboCasa repack has its own hashes for these files in its full source manifest.
BASE_BUILD_FILES = {
    CLIENT_PROJECT: "cacd55394787338bef9d6e7c2e4ecaefd0bc90b3362ac48fe20d9a7f201147d6",
    "README.md": "567fc57766bd736664f50126cab8145af4071ca16cc5e238f2b11e369169c3b5",
    "LICENSE": "43070e2d4e532684de521b885f385d0841030efa2b1a20bafb76133a5e1379c1",
}


def selections(lock, packages, extra, transport):
    if (lock["schema"] != "sim-platform-openpi-inputs.v1" or lock["platform"] != "linux/amd64"
            or lock["python_version"] != ENV["python_full_version"] or lock["glibc"] != "2.36"
            or packages["python_version"] != lock["python_version"]):
        raise ValueError("Wrong OpenPI input lock, Python version or platform")
    versions = {canonicalize_name(p["name"]): p["version"] for p in packages["packages"]}
    non_files = {"lerobot", "openpi", "openpi-client"}
    if len(versions) != len(packages["packages"]) or not non_files <= versions.keys():
        raise ValueError("Invalid OpenPI package inventory")
    expected = versions.keys() - non_files
    tags, selected = target_tags(ENV["python_version"]), {}
    for group in ("shared", "robocasa_extra"):
        for filename, digest in lock[group].items():
            if not re.fullmatch("[a-f0-9]{64}", digest) or not re.fullmatch(r"[A-Za-z0-9_.+-]+", filename):
                raise ValueError("Invalid OpenPI object identity")
            if filename.endswith(".whl"):
                name, version, _, wheel_tags = parse_wheel_filename(filename)
                if not tags.intersection(wheel_tags):
                    raise ValueError("Incompatible OpenPI wheel " + filename)
            else:
                name, version = parse_sdist_filename(filename)
                if name not in {"antlr4-python3-runtime", "evdev"} or not filename.endswith(".tar.gz"):
                    raise ValueError("Unexpected OpenPI source distribution")
            if name in selected or (name in expected) != (group == "shared"):
                raise ValueError("Overlapping or misplaced OpenPI package " + name)
            if name in versions and str(version) != versions[name]:
                raise ValueError("OpenPI version differs for " + name)
            selected[name] = dict(filename=filename, version=str(version), sha256=digest, group=group)
    extras = set()
    for content, names in ((extra, {"packaging", "iniconfig", "pluggy", "pytest"}), (transport, {"grpcio"})):
        for line in build.locked_wheel_requirements(content):
            pin, checksum = line.split()
            name, version = pin.split("==")
            if name not in names:
                raise ValueError("Unexpected OpenPI supplement " + name)
            names.remove(name)
            row = selected[name]
            if (version != row["version"] or checksum != "--hash=sha256:" + row["sha256"]
                    or not row["filename"].endswith(".whl")):
                raise ValueError("Supplement differs for " + name)
            if name not in versions:
                extras.add(name)
        if names:
            raise ValueError("Incomplete OpenPI supplement")
    if expected | extras != selected.keys() or extras != {"iniconfig", "pluggy", "pytest"}:
        raise ValueError("OpenPI lock does not cover the base and fork supplement")
    return versions, selected


def upstream(files, lock, versions):
    project = tomllib.loads(files["pyproject.toml"].decode())
    packages = tomllib.loads(files["uv.lock"].decode())["package"]
    items = {}
    for p in packages:
        markers = p.get("resolution-markers")
        if markers is not None and not any(Marker(m).evaluate(ENV) for m in markers):
            continue
        name = canonicalize_name(p["name"])
        if name in items:
            raise ValueError("Ambiguous Linux package in OpenPI lock: " + name)
        items[name] = p
    rev = lock["lerobot"]
    if not re.fullmatch("[a-f0-9]{40}", rev) or project["tool"]["uv"]["sources"]["lerobot"] != {
        "git": GIT, "rev": rev,
    }:
        raise ValueError("Unexpected LeRobot Git source")
    for name, source in (
        ("openpi", {"editable": "."}), ("openpi-client", {"editable": CLIENT_DIR}),
        ("lerobot", {"git": f"{GIT}?rev={rev}#{rev}"}),
    ):
        if items[name]["source"] != source or items[name]["version"] != versions[name]:
            raise ValueError("Invalid OpenPI source dependency " + name)
    return project["project"], items


def resolve(row, package):
    if package["source"] != {"registry": "https://pypi.org/simple"} or package["version"] != row["version"]:
        raise ValueError("Registry or version differs for " + row["filename"])
    files = package["wheels"] if row["filename"].endswith(".whl") else [package["sdist"]]
    matches = [f for f in files if f["hash"] == "sha256:" + row["sha256"]
               and unquote(f["url"].rsplit("/", 1)[1]) == row["filename"]]
    if (len(matches) != 1 or type(matches[0]["size"]) is not int or matches[0]["size"] <= 0 or not re.fullmatch(
            r"https://files\.pythonhosted\.org/packages/[a-f0-9]{2}/[a-f0-9]{2}/[a-f0-9]{60}/[A-Za-z0-9_.+%-]+",
            matches[0]["url"])):
        raise ValueError("No unique official distribution for " + row["filename"])
    return {**row, "url": matches[0]["url"], "bytes": matches[0]["size"]}


def dependencies(packages, roots):
    """Follow the pinned Linux dependency edges and requested extras, excluding dev groups."""
    seen = set()
    pending = [(name, None) for name in roots]
    while pending:
        name, extra = pending.pop()
        if (name, extra) in seen:
            continue
        seen.add((name, extra))
        row = packages[name]
        edges = row.get("dependencies", ()) if extra is None else row.get("optional-dependencies", {})[extra]
        for edge in edges:
            if "marker" in edge and not Marker(edge["marker"]).evaluate(ENV):
                continue
            dep = canonicalize_name(edge["name"])
            if any(edge[k] != packages[dep][k] for k in ("version", "source") if k in edge):
                raise ValueError("OpenPI dependency branch differs for " + dep)
            pending.append((dep, None))
            pending.extend((dep, key) for key in edge.get("extra", []))
    active = {name: set() for name, _ in seen}
    for name, extra in seen:
        if extra is not None:
            active[name].add(canonicalize_name(extra))
    return {name: sorted(active[name]) for name in sorted(active)}


def fork_alternatives(store, packages, names, verify):
    """Report upstream-only candidates separately. They cannot silently replace observed inputs."""
    tags, result, checked = target_tags(ENV["python_version"]), {}, {}
    for name in sorted(names):
        pkg = packages[name]
        candidates = []
        for wheel in pkg.get("wheels", []):
            filename = unquote(wheel["url"].rsplit("/", 1)[1])
            if tags.intersection(parse_wheel_filename(filename)[3]):
                candidates.append(wheel)
        if not candidates and not pkg.get("wheels"):
            candidates = [pkg["sdist"]]
        if len(candidates) != 1:
            raise ValueError("Require an explicit upstream distribution choice for " + name)
        file = candidates[0]
        filename = unquote(file["url"].rsplit("/", 1)[1])
        parse = parse_wheel_filename if filename.endswith(".whl") else parse_sdist_filename
        distribution, version = parse(filename)[:2]
        if name != distribution or str(version) != pkg["version"] or not re.fullmatch("sha256:[a-f0-9]{64}", file["hash"]):
            raise ValueError("Unexpected fork distribution " + name)
        row = resolve(dict(filename=filename, version=str(version), sha256=file["hash"][7:]), pkg)
        info = wheels.inspect(store, filename, row["sha256"], verify, row["bytes"])
        row["indexed"] = bool(info)
        checked[name] = info
        result[name] = row
    return result, checked


def candidate(packages, active, files, checked, *, project_files):
    """Render just the wheel subset. Do not treat a source or a catalog entry as a built provider."""
    versions = {name: packages[name]["version"] for name in active}
    # The fork's two editable projects are the same in both proposals. The
    # dependencies selected for them are not. Only compare against active pins.
    direct = {}
    for name, path in (("openpi", "pyproject.toml"), ("openpi-client", CLIENT_PROJECT)):
        project = tomllib.loads(project_files[path].decode())["project"]
        if project["name"] != name or project["version"] != versions[name]:
            raise ValueError("Candidate editable project mismatch for " + name)
        direct[name] = workspace.project_mismatches(project, versions)
    lines, missing, sources, conflicts, filenames = [], [], {}, [], {}
    inspected = 0
    for name in sorted(active.keys() - {"openpi", "openpi-client", "lerobot"}):
        row = files[name]
        filename, info = row["filename"], checked[name]
        if row["version"] != versions[name]:
            raise ValueError("Candidate version mismatch for " + name)
        if not info:
            missing.append(name)
        if not filename.endswith(".whl"):
            distribution, version = parse_sdist_filename(filename)
            if distribution != name or str(version) != versions[name]:
                raise ValueError("Unexpected source distribution for " + name)
            sources[name] = filename
            continue
        filenames[filename] = row["sha256"]
        option = "[" + ",".join(active[name]) + "]" if active[name] else ""
        lines.append(f'{name}{option}=={row["version"]} --hash=sha256:{row["sha256"]}')
        if info and info is not True:
            inspected += 1
            conflicts.extend(wheels.base_conflicts(name, info, versions, ENV, extras=active))
    raw = ("\n".join(lines) + "\n").encode()
    requirements = build.locked_wheel_requirements(raw)
    for spec, hashes, matches in build.wheel_matches(requirements, filenames, ENV["python_version"]):
        if len(matches) != 1 or hashes != {filenames[matches[0]]}:
            raise ValueError("No unique candidate wheel for " + spec)
    return {
        "package_count": len(versions), "wheel_count": len(lines), "wheel_requirements": requirements,
        "wheel_requirements_sha256": sha256(raw).hexdigest(), "wheel_metadata_checked": inspected,
        "selected_extras": {name: items for name, items in active.items() if items},
        "source_archives": sources, "unlocked_products": sorted([*sources, "lerobot"]),
        "missing": missing, "missing_bytes": sum(files[k]["bytes"] for k in missing),
        "metadata_conflicts": conflicts, "declaration_conflicts": direct, "independent_build_ready": False,
    }


def build_projects(files, packages, versions, registered, checkout):
    if files.keys() != sources.PROJECT_FILES.union(BASE_BUILD_FILES):
        raise ValueError("Incomplete OpenPI packaging files")
    projects = workspace.inspect(files, versions, registered, checkout)
    for name, project in projects.items():
        if packages[name]["source"] != {"editable": project["source"]}:
            raise ValueError("OpenPI source differs for " + name)
    tools = projects["openpi"]["build_system"]["requires"]
    return {
        "projects": projects, "packaging_sha256": {path: sha256(raw).hexdigest() for path, raw in files.items()},
        "build_tools_in_uv_lock": {name: packages[name]["version"] for name in tools if name in packages},
    }


def base_projection(store, read, spec, projects, verify):
    """Validate the actual sparse checkout and both project locations. Never invoke the backend."""
    name = "openpi-source"
    paths = sorted(set(spec["files_sha256"]) | BASE_BUILD_FILES.keys())
    selection = {"family": "policy-pi05", "checkout": name, "name": name, "paths": paths}
    packages = [{k: projects[key][k] for k in ("directory", "checkout", "distribution", "version")
                 if k in projects[key]} for key in ("openpi-client", "openpi")]
    result = dict(source=selection, editable_sources=packages, checked=False)
    if verify:
        with tempfile.TemporaryDirectory(dir=store.scratch) as tmp:
            target = Path(tmp)
            records = build.stage_registered_sources(
                [selection], lambda path: read(build.ROOT / path), None, target, store=store)
            for package in build.editable_packages(result):
                build.bind_editable(target / "sources", records, package)
            root = target / "sources" / name
            for path, expected in {**spec["files_sha256"], **BASE_BUILD_FILES}.items():
                if sha256((root / path).read_bytes()).hexdigest() != expected:
                    raise ValueError("Staged OpenPI source differs from the source inventory: " + path)
            result.update(checked=True, commit=records[0]["commit"], file_count=len(paths))
    return result


def build_tool_inputs(read=Path.read_bytes):
    """The platform pins both PEP 517 backends separately from all three runtime proposals."""
    lock = json.loads(read(TOOLS_LOCK))
    if (lock["schema"] != "sim-platform-openpi-build-tools.v1"
            or lock["python_version"] != ENV["python_full_version"]):
        raise ValueError("Invalid OpenPI build tools lock")
    expected = {"editables", "hatchling", "packaging", "pathspec", "pluggy", "poetry-core", "trove-classifiers"}
    tools = {}
    for row in lock["wheels"]:
        filename = row["filename"]
        name, version, _, _ = parse_wheel_filename(filename)
        if (name not in expected or name in tools or filename != f"{name.replace('-', '_')}-{version}-py3-none-any.whl"
                or set(row) != {"filename", "sha256", "bytes", "url"}
                or type(row["bytes"]) is not int or row["bytes"] <= 0 or not re.fullmatch("[a-f0-9]{64}", row["sha256"])
                or not re.fullmatch(r"https://files\.pythonhosted\.org/packages/[a-f0-9]{2}/[a-f0-9]{2}/[a-f0-9]{60}/"
                                    + re.escape(filename), row["url"])):
            raise ValueError("Invalid OpenPI build tool: " + filename)
        tools[name] = dict(row, version=str(version))
    # This editable hook adds a dependency that is absent from Hatchling's wheel metadata.
    if (tools.keys() != expected or len({row["sha256"] for row in tools.values()}) != len(expected)
            or tools["hatchling"]["version"] != "1.27.0"
            or not SpecifierSet("~=0.3").contains(tools["editables"]["version"])):
        raise ValueError("Incomplete or unreviewed OpenPI build tools")
    return tools


def build_toolchain(store, verify, *, read=Path.read_bytes):
    raw = read(TOOLS_LOCK)
    tools = build_tool_inputs(lambda _: raw)
    versions = {name: row["version"] for name, row in tools.items()}
    found, missing, conflicts = {}, [], []
    for name, row in sorted(tools.items()):
        info = wheels.inspect(store, row["filename"], row["sha256"], verify, row["bytes"])
        if not info:
            missing.append(name)
            continue
        found[row["filename"]] = row["sha256"]
        if verify:
            conflicts.extend(wheels.base_conflicts(name, info, versions, ENV, extras=dict.fromkeys(versions, ())))
    return {"projects": ["openpi", "openpi-client", "lerobot"], "lock_sha256": sha256(raw).hexdigest(),
            "unlocked": [], "versions": versions, "missing_target_wheels": missing,
            "missing_bytes": sum(tools[name]["bytes"] for name in missing),
            "tag_matched_wheels": found, "wheel_requires_python_checked": verify and not missing,
            "dependencies_checked": verify and not missing, "metadata_conflicts": conflicts, "installed": False}


def fork_transfer(files, missing, fork):
    """Count only absent files, excluding the shared Git source and any unpinned build tools."""
    reference = {files[k]["sha256"]: files[k]["bytes"] for k in missing}
    alternate = {files[k]["sha256"]: files[k]["bytes"] for k in missing
                 if k not in fork["reference_only"] and k not in fork["uv_differences"]}
    for row in fork["alternative_inputs"].values():
        if not row["indexed"]:
            alternate[row["sha256"]] = row["bytes"]
    return {"upstream_missing_bytes": sum(alternate.values()),
            "union_missing_bytes": sum((reference | alternate).values())}


def check(store, *, read=Path.read_bytes, verify=False, fork_digest=None, staged_lerobot=None):
    raw = read(LOCK)
    lock = json.loads(raw)
    spec = json.loads(read(sources.BASE / "source.json"))
    versions, selected = selections(lock, json.loads(read(sources.BASE / "installed-packages.json")),
                                    read(sources.FORK / "runtime-extra.lock"),
                                    read(sources.BASE / "transport-requirements.txt"))
    if (spec["revision"] != lock["openpi"] or spec["python"] != ENV["python_version"]
            or not spec["core_dependencies"].items() <= versions.items()):
        raise ValueError("OpenPI source or core dependency mismatch")
    base_files = sources.base_files(store, spec, build_files=BASE_BUILD_FILES)
    _, pkgs = upstream(base_files, lock, versions)
    roots = ["openpi", "grpcio"]
    base = dependencies(pkgs, roots)
    if base.keys() != versions.keys():
        raise ValueError("Upstream OpenPI dependencies do not match the historical package set")
    layout = build_projects(base_files, pkgs, versions, spec["files_sha256"], "openpi-source")
    if any(p["declaration_conflicts"] for p in layout["projects"].values()):
        raise ValueError("OpenPI direct dependencies conflict with the reference")
    project, source = lerobot.source(store, read, lock["lerobot"], versions["lerobot"], staged=staged_lerobot)
    if project:
        source["candidates"] = {"base": lerobot.dependencies(project, pkgs, base)}
    report = {
        "schema": "sim-platform-openpi-check.v1", "lock_sha256": sha256(raw).hexdigest(),
        "catalog_sha256": store.checksum, "verified_indexed_payloads": verify,
        "source": {"revision": spec["revision"], "registered_files": len(spec["files_sha256"]), **layout,
                   "projection": base_projection(store, read, spec, layout["projects"], verify)},
        "lerobot": source,
        "roles": [BASE_ROLE], "base_package_count": len(base), "built": False, "installed": False, "deployed": False,
    }
    if fork_digest:
        fork = json.loads(read(sources.FORK / "source.json"))
        if fork["revision"] != lock["robocasa"]:
            raise ValueError("RoboCasa source revision mismatch")
        fork_files = sources.fork_files(store.root, fork_digest, fork, include=BASE_BUILD_FILES)
        _, fork_pkgs = upstream(fork_files, lock, versions)
        combined = {**versions, **{k: r["version"] for k, r in selected.items()}}
        layout = build_projects(fork_files, fork_pkgs, combined, {p["path"] for p in fork["files"]},
                                "openpi-robocasa-source")
        supplement = [*roots, "pytest", "iniconfig", "pluggy", "packaging"]
        reference = dependencies(pkgs, supplement)
        if reference.keys() != combined.keys():
            raise ValueError("RoboCasa supplement is not closed over the base package set")
        upstream_active = dependencies(fork_pkgs, supplement)
        if project:
            source["candidates"]["robocasa_reference"] = lerobot.dependencies(project, pkgs, reference)
            source["candidates"]["robocasa_upstream"] = lerobot.dependencies(project, fork_pkgs, upstream_active)
        upstream_set = upstream_active.keys()
        differences = {}
        for name, row in selected.items():
            if name not in upstream_set:
                continue
            if row["version"] != fork_pkgs[name]["version"]:
                differences[name] = {"reference": row["version"], "fork": fork_pkgs[name]["version"]}
            elif resolve(row, fork_pkgs[name]) != resolve(row, pkgs[name]):
                raise ValueError("OpenPI fork changed a distribution for " + name)
        additional = upstream_set - combined.keys()
        alternatives, alternatives_checked = fork_alternatives(
            store, fork_pkgs, additional | differences.keys(), verify)
        report["roles"].append(FORK_ROLE)
        report["robocasa"] = {
            "revision": fork["revision"], "registered_files": len(fork["files"]), **layout,
            "content_sha256": fork["content_sha256"], "repack_sha256": fork_digest,
            "upstream_archive_sha256": fork["archive_sha256"], "upstream_archive_verified": False,
            "uv_differences": differences,
            "declaration_basis": "robocasa_reference",
            "declaration_conflicts": layout["projects"]["openpi"]["declaration_conflicts"],
            "reference_count": len(combined), "upstream_count": len(upstream_set),
            "upstream_only": sorted(additional), "reference_only": sorted(combined.keys() - upstream_set),
            "alternative_inputs": alternatives,
            "alternative_missing_bytes": sum(v["bytes"] for v in alternatives.values() if not v["indexed"]),
        }

    files, missing, checked = {}, [], {}
    for name, row in sorted(selected.items()):
        if row["group"] != "shared" and not fork_digest:
            continue
        file = files[name] = resolve(row, pkgs[name])
        checked[name] = wheels.inspect(store, file["filename"], file["sha256"], verify, file["bytes"])
        if not checked[name]:
            missing.append(name)
    candidates = {"base": candidate(pkgs, base, files, checked, project_files=base_files)}
    if fork_digest:
        report["robocasa"].update(fork_transfer(files, missing, report["robocasa"]))
        candidates["robocasa_reference"] = candidate(pkgs, reference, files, checked, project_files=fork_files)
        candidates["robocasa_upstream"] = candidate(fork_pkgs, upstream_active, {**files, **alternatives},
                                                    {**checked, **alternatives_checked}, project_files=fork_files)
    report.update(
        distributions=files, missing=missing, missing_bytes=sum(files[k]["bytes"] for k in missing),
        indexed=len(files) - len(missing), candidates=candidates,
        unlocked_products=sorted({key for item in candidates.values() for key in item["unlocked_products"]}),
    )
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", default="HEAD")
    parser.add_argument("--material-catalog", required=True, type=Path)
    parser.add_argument("--catalog-sha256", required=True)
    parser.add_argument("--fork-repack-sha256", help="Also check the pinned local RoboCasa repack and supplement")
    parser.add_argument("--verify-payloads", action="store_true", help="Hash every indexed distribution and check wheel tags")
    args = parser.parse_args(argv)
    try:
        commit = updates.revision(build.ROOT, args.commit)

        def read(path):
            return updates.git(build.ROOT, "cat-file", "blob", commit + ":" + path.relative_to(build.ROOT).as_posix())

        with tempfile.TemporaryDirectory() as scratch:
            store = MaterialCatalog(args.material_catalog, args.catalog_sha256, scratch)
            report = check(store, read=read, verify=args.verify_payloads, fork_digest=args.fork_repack_sha256)
            # Runtime transfer plans can still be reproduced for commits predating the separate builder lock.
            report["build_toolchain"] = build_toolchain(store, args.verify_payloads, read=read)
    except (ValueError, KeyError, OSError, TypeError, AttributeError, EOFError, BadZipFile,
            tarfile.TarError, zlib.error, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(json.dumps(dict(report, source_commit=commit), indent=2, sort_keys=True))
    other = report.get("robocasa", {})
    return int(bool(report["missing"] or report["unlocked_products"] or not report["lerobot"]["pack_present"]
                    or report["build_toolchain"]["missing_target_wheels"] or report["build_toolchain"]["metadata_conflicts"]
                    or any(item["metadata_conflicts"] or any(item["declaration_conflicts"].values())
                           for item in report["candidates"].values())
                    or any(not item["native_path_accepted"] or item["declaration_conflicts"]
                           for source in (report["source"], other) for item in source.get("projects", {}).values())
                    or other.get("uv_differences")
                    or other.get("upstream_only") or other.get("reference_only")))


if __name__ == "__main__":
    raise SystemExit(main())
