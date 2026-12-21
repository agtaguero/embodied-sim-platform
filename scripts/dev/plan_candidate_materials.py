"""Deduplicate missing Python inputs across candidate roles without fetching or executing them."""

import argparse
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
from zipfile import BadZipFile
import zlib

from packaging.specifiers import SpecifierSet
from packaging.utils import parse_sdist_filename, parse_wheel_filename
from packaging.version import Version

if __package__:
    from . import check_candidate_wheels as wheels, check_openpi_materials as openpi, plan_image_updates as updates
    from .image_materials import MaterialCatalog
    from .material_targets import target_environment, target_tags
else:
    import check_candidate_wheels as wheels
    import check_openpi_materials as openpi
    import plan_image_updates as updates
    from image_materials import MaterialCatalog
    from material_targets import target_environment, target_tags


PROFILES = {openpi.BASE_ROLE: "base", openpi.FORK_ROLE: "robocasa_reference"}
ROLES = sorted(set(wheels.INVENTORIES) | PROFILES.keys())


def collect(store, read, roles, repack):
    """Recompute needs from the pinned Git tree and current catalog, never from old role lists."""
    needs, holds = {}, {}
    for role in sorted(set(roles) & wheels.INVENTORIES.keys()):
        report = wheels.check(store, role, read=read)
        python, _, versions, pins, archives, unresolved = wheels.candidates(role, read)
        _, *source = updates.WHEEL_INPUTS[role]
        origins = wheels.wheel_origins(role, read(wheels.build.ROOT / source[0]), versions, pins) if source else {}
        holds[role] = list(unresolved.values())
        for name, pin in report["missing_sha256"].items():
            expected = {}
            if name in origins:
                expected = {key: origins[name][key] for key in ("filename", "url", "bytes")}
            if name in archives:
                a = archives[name]
                expected = {"filename": a["filename"], "url": a["source"], "bytes": a["bytes"]}
            needs.setdefault(pin, {})[role] = (name, versions[name], python, expected)
    if set(roles) & PROFILES.keys():
        if openpi.FORK_ROLE in roles and not repack:
            raise ValueError("RoboCasa reference requires --fork-repack-sha256")
        report = openpi.check(store, read=read, fork_digest=repack if openpi.FORK_ROLE in roles else None)
        for role in sorted(set(roles) & PROFILES.keys()):
            holds[role] = [] if report["lerobot"]["pack_present"] else [
                {"name": "lerobot", "revision": report["lerobot"]["revision"], "reason": "missing-git-source"}
            ]
            for name in report["candidates"][PROFILES[role]]["missing"]:
                row = report["distributions"][name]
                expected = {k: row[k] for k in ("filename", "url", "bytes")}
                needs.setdefault(row["sha256"], {})[role] = (name, row["version"], "3.11", expected)
    return needs, holds


def index_files(raw, checksum):
    """Parse a digest-bound local projection of public listings. It confers no execution rights."""
    if sha256(raw).hexdigest() != checksum:
        raise ValueError("Release inventory checksum mismatch")

    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate release key")
        return result

    data = json.loads(raw, object_pairs_hook=unique)
    if data["schema"] != "sim-platform-release-inventory.v1" or not isinstance(data["files"], list):
        raise ValueError("Invalid release inventory")
    found, names = {}, set()
    for item in data["files"]:
        pin, filename = item["sha256"], item["filename"]
        if (not re.fullmatch("[a-f0-9]{64}", pin) or not re.fullmatch("[a-f0-9]{64}", item["index_sha256"])
                or not re.fullmatch(r"[A-Za-z0-9_.+-]+", filename) or filename in names or pin in found
                or type(item["bytes"]) is not int or item["bytes"] <= 0
                or type(item["indexed_size"]) is not bool or type(item["yanked"]) is not bool
                or (item["requires_python"] is not None and not isinstance(item["requires_python"], str))):
            raise ValueError("Invalid or duplicate release file")
        names.add(filename)
        found[pin] = item
    return found


def check_file(item, requirements):
    filename = item["filename"]
    if filename.endswith(".whl"):
        name, version, _, tags = parse_wheel_filename(filename)
    else:
        name, version = parse_sdist_filename(filename)
        tags = None
    # Only the previously reviewed public paths are accepted. Do not copy arbitrary URLs to reports.
    url = item["url"]
    pypi = r"https://files\.pythonhosted\.org/packages/[a-f0-9]{2}/[a-f0-9]{2}/[a-f0-9]{60}/"
    if re.fullmatch("isaacsim(?:-[a-z0-9-]+)?", name):
        valid = tags and url == f"https://pypi.nvidia.com/{name}/{filename}"
    elif ((name == "triton" and url == "https://download-r2.pytorch.org/whl/" + filename)
          or (name == "jaxlib" and url == "https://storage.googleapis.com/jax-releases/cuda12/" + filename)):
        valid = tags and all(expected.get("url") == url for *_, expected in requirements.values())
    elif name in {"torch", "torchvision", "torchaudio"} and version.local == "cu128":
        valid = tags and url == "https://download-r2.pytorch.org/whl/cu128/" + filename.replace("+", "%2B")
    else:
        valid = re.fullmatch(pypi + re.escape(filename), url)
    if not valid:
        raise ValueError("Unrecognized official distribution URL for " + filename)
    if item["yanked"]:
        raise ValueError("Withdrawn distribution " + filename)
    marker = SpecifierSet(item["requires_python"] or "")
    for role, (package, locked, python, expected) in requirements.items():
        if (name != package or version != Version(locked) or not expected.items() <= item.items()
                or (tags is None and not expected) or (tags is not None and not tags & target_tags(python))
                or not marker.contains(target_environment(python)["python_full_version"])):
            raise ValueError(f"Incompatible release for {role} / {package}")


def summarize(needs, holds, inventory=None):
    """Count one file per SHA and expose per-role costs before and after sharing."""
    rows = []
    for digest, by_role in sorted(needs.items()):
        if len({(k, Version(v)) for k, v, _, _ in by_role.values()}) != 1:
            raise ValueError("Conflicting package identities for one SHA-256")
        name, version, _, _ = next(iter(by_role.values()))
        row = {"name": name, "version": version, "sha256": digest, "roles": sorted(by_role)}
        if inventory is not None:
            if digest not in inventory:
                raise ValueError("Missing release listing for " + name)
            item = inventory[digest]
            check_file(item, by_role)
            row.update({k: item[k] for k in ("filename", "url", "bytes", "indexed_size", "requires_python")})
        rows.append(row)

    def cost(entries):
        return None if inventory is None else sum(r["bytes"] for r in entries)

    budgets = {}
    for role, unresolved in sorted(holds.items()):
        own = [r for r in rows if role in r["roles"]]
        budgets[role] = {
            "files": len(own), "standalone_bytes": cost(own),
            "exclusive_bytes": cost(r for r in own if len(r["roles"]) == 1),
            "unresolved": unresolved,
        }
    return {
        "scope": "missing-pinned-python-files", "roles": budgets,
        "profiles": {k: v for k, v in PROFILES.items() if k in holds},
        "distinct_files": len(rows), "distinct_bytes": cost(rows),
        "bytes_without_index_size": cost(r for r in rows if not r["indexed_size"]),
        "role_file_count": sum(len(r["roles"]) for r in rows),
        "unshared_bytes": cost(r for r in rows for _ in r["roles"]),
        "files": rows, "payloads_verified": False, "download_authorized": False, "built": False,
    }


def resolve(store, revision, roles, inventory_path, inventory_sha256, repack):
    """Bind a candidate plan to the selected commit, immutable listings and catalog."""
    root = wheels.build.ROOT
    commit = updates.revision(root, revision)
    if not roles or not set(roles) <= set(ROLES):
        raise ValueError("Select known candidate roles")

    @lru_cache(maxsize=None)
    def read(path):
        return updates.git(root, "cat-file", "blob", commit + ":" + path.relative_to(root).as_posix())

    inventory = index_files(inventory_path.read_bytes(), inventory_sha256) if inventory_path else None
    needs, holds = collect(store, read, roles, repack)
    result = summarize(needs, holds, inventory)
    result.update(source_commit=commit, catalog_sha256=store.checksum, inventory_sha256=inventory_sha256,
                  fork_repack_sha256=repack if openpi.FORK_ROLE in holds else None)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", default="HEAD")
    parser.add_argument("--role", choices=ROLES, action="append", help="Limit the union to these role(s)")
    parser.add_argument("--material-catalog", type=Path, required=True)
    parser.add_argument("--catalog-sha256", required=True)
    parser.add_argument("--fork-repack-sha256", help="Required for the OpenPI RoboCasa reference profile")
    parser.add_argument("--release-inventory", type=Path, help="Optional pinned local listing for size estimates")
    parser.add_argument("--inventory-sha256")
    args = parser.parse_args(argv)
    if (args.release_inventory is None) != (args.inventory_sha256 is None):
        parser.error("--release-inventory and --inventory-sha256 must be supplied together")
    try:
        with tempfile.TemporaryDirectory() as scratch:
            store = MaterialCatalog(args.material_catalog, args.catalog_sha256, scratch)
            result = resolve(store, args.commit, args.role or ROLES, args.release_inventory,
                             args.inventory_sha256, args.fork_repack_sha256)
    except (ValueError, KeyError, TypeError, AttributeError, OSError, EOFError, BadZipFile,
            subprocess.CalledProcessError, tarfile.TarError, zlib.error) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
