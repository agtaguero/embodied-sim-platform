"""Check the LIBERO evaluation inputs without installing, extracting or building any package."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import unquote, urlsplit

if __package__:
    from . import build_capability_image as build, plan_image_updates as updates, prepare_mimicgen_sdists as sources
    from .image_materials import MaterialCatalog
    from .ingest_image_materials import wheel_tags
else:
    import build_capability_image as build
    import plan_image_updates as updates
    import prepare_mimicgen_sdists as sources
    from image_materials import MaterialCatalog
    from ingest_image_materials import wheel_tags


LOCK = build.ROOT / updates.LIBERO_INPUTS


def requirements(read):
    expected = {}
    for path in ("requirements.txt", "reference-requirements.txt"):
        for line in read(LOCK.with_name(path)).decode().splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if not re.fullmatch(r"[\w.-]+==[\w.+!-]+", line):
                raise ValueError("Expected exact LIBERO requirements")
            name, version = line.split("==")
            name = re.sub("[-_.]+", "-", name.lower())
            if expected.setdefault(name, version) != version:
                raise ValueError("Two LIBERO requirement files have inconsistent pins for " + name)
    return expected


def validate_origin(row):
    name, version, filename = row["name"], row["version"], row["filename"]
    url = urlsplit(row["url"])
    if name in {"torch", "torchvision"}:
        prefix = r"https://download-r2\.pytorch\.org/whl/cpu/"
    else:
        prefix = r"https://files\.pythonhosted\.org/packages/[0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{60}/"
    if (not re.fullmatch(prefix + r"[a-zA-Z0-9_.+%\-]+", row["url"])
            or unquote(url.path.rsplit("/", 1)[1]) != filename
            or type(row["bytes"]) is not int or row["bytes"] <= 0
            or not re.fullmatch("[0-9a-f]{64}", row["sha256"])):
        raise ValueError("Invalid distribution identity for " + name)
    if filename.endswith(".whl"):
        fields = filename.split("-")
        if (len(fields) not in {5, 6} or re.sub("[-_.]+", "-", fields[0].lower()) != name
                or fields[1] != version or not build.linux_wheel_candidate(filename, "3.10")):
            raise ValueError("Incompatible wheel for " + name)
    else:
        suffix = "-" + version + ".tar.gz"
        if not filename.endswith(suffix) or re.sub("[-_.]+", "-", filename.removesuffix(suffix).lower()) != name:
            raise ValueError("Invalid source archive for " + name)


def available(store, filename, digest, verify, size=None):
    wheel = filename.endswith(".whl")
    current = (store.wheels if wheel else store.sdists).get(filename)
    if current is None:
        return False
    if current != digest:
        raise ValueError("Catalog digest differs for " + filename)
    if verify:
        path = store.blob(digest)
        if size is not None and path.stat().st_size != size:
            raise ValueError("Distribution size differs for " + filename)
        with path.open("rb") as stream:
            if build.copy_digest(stream) != digest:
                raise ValueError("Object digest differs for " + filename)
        if wheel:
            wheel_tags(filename, path)
    return True


def check(store, *, read=Path.read_bytes, verify=False):
    raw = read(LOCK)
    lock = json.loads(raw)
    shared = sources.registered("libero-replay", read=read)
    revision = json.loads(read(LOCK.with_name("source.json")))["revision"]
    if (lock["schema"] != "sim-platform-python-inputs.v1" or lock["role"] != "bench-libero"
            or lock["platform"] != "linux/amd64" or lock["python_version"] != shared["python_version"]
            or lock["source_revision"] != revision or not re.fullmatch("[a-f0-9]{40}", revision)):
        raise ValueError("Wrong evaluation role, platform, interpreter or LIBERO checkout")
    rows = lock["packages"]
    expected = requirements(read)
    if [row["name"] for row in rows] != sorted(expected) or any(expected[r["name"]] != r["version"] for r in rows):
        raise ValueError("Evaluation inputs must cover both LIBERO requirement files exactly once")

    cmake = lock["build_cmake"]
    validate_origin(cmake)
    if (cmake["name"], cmake["version"]) != ("cmake", "4.0.2") or not cmake["filename"].endswith(".whl"):
        raise ValueError("Expected the separate egl-probe CMake wheel")
    tools = sources.backend_pins(shared, read(sources.BACKEND_LOCK))
    tools["cmake"] = (cmake["filename"], cmake["sha256"])
    products = {row["name"]: row for row in shared["sdists"]}
    missing, wheels, unresolved = set(), {}, []
    # Build and runtime setuptools have distinct pins. Packaging and wheel may be shared.
    files = {}
    archives = 0
    for row in rows:
        validate_origin(row)
        name, version = row["name"], row["version"]
        filename, digest, size = row["filename"], row["sha256"], row["bytes"]
        files[filename] = (digest, size)
        if not filename.endswith(".whl"):
            archives += 1
            existing = products.get(name)
            if not existing:
                unresolved.append(name)
                continue
            if (filename, digest, size, version) != (
                existing["source"], existing["source_sha256"], existing["source_bytes"], existing["version"]
            ):
                raise ValueError("Evaluation archive differs from the shared source lock for " + name)
            filename, digest = existing["wheel"], existing["wheel_sha256"]
            files[filename] = (digest, None)
        wheels[name + "==" + version] = filename
    for filename, digest in tools.values():
        if files.setdefault(filename, (digest, cmake["bytes"] if filename == cmake["filename"] else None))[0] != digest:
            raise ValueError("Conflicting build and runtime pins for " + filename)
    for filename, (digest, size) in files.items():
        if not available(store, filename, digest, verify, size):
            missing.add(filename)
    return {
        "schema": "sim-platform-libero-input-check.v1", "role": lock["role"],
        "lock_sha256": sha256(raw).hexdigest(), "catalog_sha256": store.checksum, "source_revision": revision,
        "packages": len(rows), "raw_bytes": sum(r["bytes"] for r in rows), "source_packages": archives,
        "wheels": {k: {"filename": v, "sha256": files[v][0]} for k, v in wheels.items() if v not in missing},
        "build_inputs": {k: v[0] for k, v in tools.items()}, "unique_files": len(files),
        "missing": sorted(missing), "unlocked_products": unresolved, "payloads_checked": verify and not missing,
        "built": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", default="HEAD")
    parser.add_argument("--material-catalog", required=True, type=Path)
    parser.add_argument("--catalog-sha256", required=True)
    parser.add_argument("--verify-payloads", action="store_true")
    args = parser.parse_args(argv)
    try:
        commit = updates.revision(build.ROOT, args.commit)
        store = MaterialCatalog(args.material_catalog, args.catalog_sha256, None)

        def read(path):
            return updates.git(build.ROOT, "cat-file", "blob", commit + ":" + path.relative_to(build.ROOT).as_posix())

        result = check(store, verify=args.verify_payloads, read=read)
    except (ValueError, KeyError, OSError, TypeError, AttributeError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(json.dumps(dict(result, source_commit=commit), indent=2, sort_keys=True))
    return int(bool(result["missing"] or result["unlocked_products"]))


if __name__ == "__main__":
    raise SystemExit(main())
