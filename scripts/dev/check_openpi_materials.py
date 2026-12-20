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
from packaging.requirements import Requirement
from packaging.tags import compatible_tags, cpython_tags
from packaging.utils import canonicalize_name, parse_sdist_filename, parse_wheel_filename

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib

if __package__:
    from . import build_capability_image as build, openpi_sources as sources, plan_image_updates as updates
    from .image_materials import MaterialCatalog
    from .ingest_image_materials import available
else:
    import build_capability_image as build
    import openpi_sources as sources
    import plan_image_updates as updates
    from image_materials import MaterialCatalog
    from ingest_image_materials import available


LOCK = build.ROOT / updates.OPENPI_INPUTS
BASE_ROLE = "policy-openpi"
FORK_ROLE = "policy-openpi-robocasa"
GIT = "https://github.com/huggingface/lerobot"
ENV = {
    "python_version": "3.11", "python_full_version": "3.11.16", "implementation_version": "3.11.16",
    "implementation_name": "cpython", "platform_python_implementation": "CPython",
    "platform_machine": "x86_64", "sys_platform": "linux", "platform_system": "Linux",
    "os_name": "posix", "platform_release": "", "platform_version": "", "extra": "",
}


def target_tags():
    platforms = [f"manylinux_2_{minor}_x86_64" for minor in range(36, 4, -1)]
    platforms.extend(label + "_x86_64" for label in ("manylinux2014", "manylinux2010", "manylinux1", "linux"))
    return set(cpython_tags((3, 11), ["cp311"], platforms)) | set(compatible_tags((3, 11), "cp311", platforms))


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
    tags, selected = target_tags(), {}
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
        ("openpi", {"editable": "."}), ("openpi-client", {"editable": "packages/openpi-client"}),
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
    return {name for name, _ in seen}


def fork_alternatives(store, packages, names, verify):
    """Report upstream-only candidates separately. They cannot silently replace observed inputs."""
    tags, result = target_tags(), {}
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
        row["indexed"] = available(store, filename, row["sha256"], verify, row["bytes"])
        result[name] = row
    return result


def project_mismatches(project, versions):
    conflicts = {}
    for req in map(Requirement, project["dependencies"]):
        name = canonicalize_name(req.name)
        if req.marker and not req.marker.evaluate(ENV):
            continue
        if req.url or name not in versions or not req.specifier.contains(versions[name]):
            conflicts[name] = {"installed_reference": versions.get(name), "requested": str(req.specifier)}
    return conflicts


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


def check(store, *, read=Path.read_bytes, verify=False, fork_digest=None):
    raw = read(LOCK)
    lock = json.loads(raw)
    spec = json.loads(read(sources.BASE / "source.json"))
    versions, selected = selections(lock, json.loads(read(sources.BASE / "installed-packages.json")),
                                    read(sources.FORK / "runtime-extra.lock"),
                                    read(sources.BASE / "transport-requirements.txt"))
    if (spec["revision"] != lock["openpi"] or spec["python"] != ENV["python_version"]
            or not spec["core_dependencies"].items() <= versions.items()):
        raise ValueError("OpenPI source or core dependency mismatch")
    project, pkgs = upstream(sources.base_files(store, spec), lock, versions)
    base = dependencies(pkgs, ["openpi", "grpcio"])
    if base != versions.keys():
        raise ValueError("Upstream OpenPI dependencies do not match the historical package set")
    if project_mismatches(project, versions):
        raise ValueError("OpenPI direct dependencies conflict with the reference")
    report = {
        "schema": "sim-platform-openpi-check.v1", "lock_sha256": sha256(raw).hexdigest(),
        "catalog_sha256": store.checksum, "verified_indexed_payloads": verify,
        "source": {"revision": spec["revision"], "registered_files": len(spec["files_sha256"])},
        "roles": [BASE_ROLE], "base_package_count": len(base), "built": False, "installed": False, "deployed": False,
    }
    if fork_digest:
        fork = json.loads(read(sources.FORK / "source.json"))
        if fork["revision"] != lock["robocasa"]:
            raise ValueError("RoboCasa source revision mismatch")
        other, fork_pkgs = upstream(sources.fork_files(store.root, fork_digest, fork), lock, versions)
        combined = {**versions, **{k: r["version"] for k, r in selected.items()}}
        upstream_set = dependencies(fork_pkgs, ["openpi", "grpcio", "pytest", "iniconfig", "pluggy", "packaging"])
        differences = {}
        for name, row in selected.items():
            if name not in upstream_set:
                continue
            if row["version"] != fork_pkgs[name]["version"]:
                differences[name] = {"reference": row["version"], "fork": fork_pkgs[name]["version"]}
            elif resolve(row, fork_pkgs[name]) != resolve(row, pkgs[name]):
                raise ValueError("OpenPI fork changed a distribution for " + name)
        additional = upstream_set - combined.keys()
        alternatives = fork_alternatives(store, fork_pkgs, additional | differences.keys(), verify)
        report["roles"].append(FORK_ROLE)
        report["robocasa"] = {
            "revision": fork["revision"], "registered_files": len(fork["files"]),
            "content_sha256": fork["content_sha256"], "repack_sha256": fork_digest,
            "upstream_archive_sha256": fork["archive_sha256"], "upstream_archive_verified": False,
            "uv_differences": differences, "declaration_conflicts": project_mismatches(other, combined),
            "reference_count": len(combined), "upstream_count": len(upstream_set),
            "upstream_only": sorted(additional), "reference_only": sorted(combined.keys() - upstream_set),
            "alternative_inputs": alternatives,
            "alternative_missing_bytes": sum(v["bytes"] for v in alternatives.values() if not v["indexed"]),
        }

    files, missing, products = {}, [], []
    for name, row in sorted(selected.items()):
        if row["group"] != "shared" and not fork_digest:
            continue
        file = files[name] = resolve(row, pkgs[name])
        if not available(store, file["filename"], file["sha256"], verify, file["bytes"]):
            missing.append(name)
        if not file["filename"].endswith(".whl"):
            products.append(name)
    if fork_digest:
        report["robocasa"].update(fork_transfer(files, missing, report["robocasa"]))
    # Presence of a source commit alone would not prove a built LeRobot wheel.
    key = ("lerobot-source", lock["lerobot"])
    if key in store.packs:
        store.repository(*key)
    report.update(
        lerobot={"revision": key[1], "repository": GIT, "pack_present": key in store.packs},
        distributions=files, missing=missing, missing_bytes=sum(files[k]["bytes"] for k in missing),
        indexed=len(files) - len(missing), unlocked_products=sorted([*products, "lerobot"]),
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
    except (ValueError, KeyError, OSError, TypeError, AttributeError, EOFError, BadZipFile,
            tarfile.TarError, zlib.error, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(json.dumps(dict(report, source_commit=commit), indent=2, sort_keys=True))
    other = report.get("robocasa", {})
    return int(bool(report["missing"] or report["unlocked_products"] or not report["lerobot"]["pack_present"]
                    or other.get("uv_differences") or other.get("declaration_conflicts")
                    or other.get("upstream_only") or other.get("reference_only")))


if __name__ == "__main__":
    raise SystemExit(main())
